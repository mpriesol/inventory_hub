# inventory_hub/routers/upgates_sync.py
"""
"Stiahnuť z Upgates" — pull products from an Upgates shop into the local DB.

Import scope (per approved design):
- COMPLETE raw product payload (descriptions, images incl. titles, prices,
  metas, SEO, labels, parameters, variants...) is stored losslessly in
  shop_product_content — the vault used later for transferring products to
  another shop (xTrek on Upgates, Atomer export).
- Structured fields initialize NEW canonical products only:
  products.name/brand/weight_g, variant parameters ->
  product_variant_attributes. Remote parent groups remain shop-specific;
  pull never creates or changes canonical ProductGroup membership.
  Per-shop prices, availability and remote quantities remain shop_products
  snapshots; existing canonical product fields are preserved. Consistent,
  previously missing verified EAN/UPC identifiers may be appended.
- Identity uses explicit shop mapping, then unique exact shared SKU, then
  validated EAN/UPC. Contradictory evidence is reported per family.
- NEW products and EXISTING products (update_existing=true): product data
  only. Remote stock remains a shop snapshot, never a physical receipt or
  an acquisition cost. A separate post-cutover policy may confirm an initial
  zero for brand-new physical cards without using the imported quantities.
- Legacy include_stock=true requests are rejected before any import work.

Endpoints:
  GET  /shops/{shop}/upgates/products/preview
  POST /shops/{shop}/upgates/products/import
       body: {"codes": [...] | "all": true | "leaves": [{"code": "...", "token": "..."}],
              "update_existing": bool = false,
              "existing_only": bool = false,
              "include_stock": false}
  GET  /shops/{shop}/upgates/status
"""
from __future__ import annotations

import json
import hashlib
import asyncio
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select, func, text
from sqlalchemy.exc import IntegrityError, DataError
from sqlalchemy.ext.asyncio import AsyncSession

from inventory_hub.database import get_session
from inventory_hub.settings import settings
from inventory_hub.db_models import (
    Product, ProductIdentifier, Shop,
)
from inventory_hub.db_models_ext import (
    ShopProduct, ShopProductContent, ProductVariantAttribute,
    StockBalance,
)
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.new_card_tracking import add_new_cards, new_card_zero_configured
from inventory_hub.services.product_identity import (
    IDENTITY_WRITE_LOCK, RemoteIdentity, flag_prefix_collisions, load_identity_index, verified_barcodes,
)
from inventory_hub.services.upgates import (
    UpgatesClient, UpgatesError, UpgatesParameterError, product_title, variant_params_text,
)

router = APIRouter(prefix="/shops", tags=["upgates-sync"])


# ── Helpers ──────────────────────────────────────────────────────────────

async def _get_shop(db: AsyncSession, shop_code: str) -> Shop:
    result = await db.execute(select(Shop).where(Shop.code == shop_code))
    shop = result.scalar_one_or_none()
    if not shop:
        raise HTTPException(404, detail=f"Shop not found in DB: {shop_code}")
    return shop


# ── Catalog cache ────────────────────────────────────────────────────────
# A full Upgates listing costs ~1 API call per 100 products (17 calls for
# ~1700 products) and API calls are billed. We cache the pulled catalog on
# disk per shop; import and post-import refresh read the cache (0 calls).
# A fresh pull happens only when the cache is older than the TTL or the
# user explicitly asks for it (refresh=true).

PREVIEW_CACHE_TTL_S = 600     # preview reuses cache up to 10 min old
IMPORT_CACHE_TTL_S = 1800     # import reuses cache up to 30 min old


def _cache_path(shop_code: str) -> Path:
    return Path(settings.INVENTORY_DATA_ROOT) / "shops" / shop_code / "cache" / "upgates_products.json"


def _cache_load(shop_code: str) -> Optional[Dict[str, Any]]:
    path = _cache_path(shop_code)
    try:
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _cache_save(shop_code: str, products: List[Dict[str, Any]]) -> None:
    path = _cache_path(shop_code)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "pulled_at": datetime.utcnow().isoformat(),
            "products": products,
        }, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _cache_age_s(cache: Dict[str, Any]) -> Optional[int]:
    try:
        pulled = datetime.fromisoformat(cache["pulled_at"])
        return int((datetime.utcnow() - pulled).total_seconds())
    except Exception:
        return None


def _fetch_upgates_products(
    shop_code: str, ttl_s: int, force_refresh: bool = False,
    exact_codes=None, preview_delta: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Return (products, meta). meta: source cache/api, pulled_at, cache_age_s."""
    if not force_refresh:
        cache = _cache_load(shop_code)
        if cache:
            age = _cache_age_s(cache)
            if age is not None and age <= ttl_s:
                return cache.get("products") or [], {
                    "source": "cache", "pulled_at": cache.get("pulled_at"), "cache_age_s": age,
                }
    try:
        client = UpgatesClient.from_shop(shop_code)
        if shop_code=='xtrek' and (exact_codes is not None or preview_delta):
            from inventory_hub.services.atomer_catalog_observation import selection_products
            from inventory_hub.services.migration_upgates_export import ExportError
            from inventory_hub.services.product_publication_source import plain
            try:
                products=selection_products(client,_cache_load(shop_code),exact_codes)
                if products is None:
                    products=list(client.iter_products())
                else:
                    products=plain(products)
            except ExportError as exc:
                raise HTTPException(502, detail=str(exc)) from None
            finally:
                client.session.close()
        else:
            products = list(client.iter_products())
    except UpgatesError as e:
        raise HTTPException(502, detail=str(e))
    _cache_save(shop_code, products)
    return products, {"source": "api", "pulled_at": datetime.utcnow().isoformat(), "cache_age_s": 0}


def _product_key(p: Dict[str, Any]) -> str:
    """
    Stable selection key for an Upgates product. Real data contains products
    with an EMPTY parent code whose variants do have codes — key falls back
    to the first variant code so such products can be listed and imported.
    """
    code = str(p.get("code") or "").strip()
    if code:
        return code
    for v in p.get("variants") if isinstance(p.get("variants"), list) else []:
        if isinstance(v, dict) and str(v.get("code") or "").strip():
            return str(v["code"]).strip()
    return ""


def _variant_params(v: Dict[str, Any]) -> List[Tuple[str, str]]:
    from inventory_hub.services.upgates import variant_attributes
    return [(item["name"], item["value"]) for item in variant_attributes(v, strict=True)]


def _main_price(obj: Dict[str, Any]) -> Optional[Decimal]:
    """First price_with_vat found in the prices structure (tolerant)."""
    def walk(node: Any):
        if isinstance(node, dict):
            for key in ("price_with_vat", "price"):
                if key in node and node[key] not in (None, ""):
                    try:
                        return Decimal(str(node[key]))
                    except Exception:
                        pass
            for v in node.values():
                r = walk(v)
                if r is not None:
                    return r
        elif isinstance(node, list):
            for v in node:
                r = walk(v)
                if r is not None:
                    return r
        return None
    return walk(obj.get("prices"))


def _weight_g(obj: Dict[str, Any]) -> Optional[int]:
    w = obj.get("weight")
    try:
        return int(Decimal(str(w))) if w not in (None, "") else None
    except Exception:
        return None


def _to_decimal(val: Any) -> Optional[Decimal]:
    try:
        return Decimal(str(val)) if val not in (None, "") else None
    except Exception:
        return None


def _remote_id(value: Any) -> Optional[str]:
    return str(value).strip() if value not in (None, "", "None", 0) else None


def _remote_barcodes(obj: Dict[str, Any]) -> tuple[str, ...]:
    value = obj.get("ean") or []
    return tuple(str(v) for v in (value if isinstance(value, list) else [value]) if v)


def _pull_families(shop_id: int, products: List[Dict[str, Any]]) -> list[dict]:
    """Preflight the whole remote listing; never silently collapse duplicate codes."""
    families = []
    selection_codes, leaf_codes, ids, barcodes = {}, {}, {}, {}

    def register(index, key, position, reason):
        if not key:
            return
        if key in index:
            families[position]["reasons"].add(reason)
            families[index[key]]["reasons"].add(reason)
        else:
            index[key] = position

    for position, raw in enumerate(products):
        p = raw if isinstance(raw, dict) else {}
        key = _product_key(p)
        family = {"code": key, "payload": p, "leaves": [], "reasons": set()}
        families.append(family)
        variants = p.get("variants") or []
        if not key or len(key) > 100 or not isinstance(variants, list):
            family["reasons"].add("remote_identity_invalid")
            continue
        register(selection_codes, key.casefold(), position, "remote_code_duplicate")
        if variants and p.get("code"):
            register(leaf_codes, str(p["code"]).strip().casefold(), position, "remote_code_duplicate")
        # Parent IDs identify the remote family, even though only variants sell.
        register(ids, (False, _remote_id(p.get("product_id"))) if _remote_id(p.get("product_id")) else None,
                 position, "remote_id_duplicate")
        for obj in variants if variants else [p]:
            if not isinstance(obj, dict):
                family["reasons"].add("remote_identity_invalid")
                continue
            code = str(obj.get("code") or "").strip()
            external_id = _remote_id(obj.get("variant_id") if variants else p.get("product_id"))
            if not code or len(code) > 100 or external_id and len(external_id) > 100:
                family["reasons"].add("remote_identity_invalid")
                continue
            identity = RemoteIdentity(shop_id, code, bool(variants), external_id,
                                      key if variants else None, _remote_barcodes(obj),
                                      external_product_id=_remote_id(p.get("product_id")))
            family["leaves"].append((identity, obj))
            register(leaf_codes, code.casefold(), position, "remote_code_duplicate")
            if variants and external_id:
                register(ids, (True, external_id), position, "remote_id_duplicate")
            for barcode in verified_barcodes(identity.barcodes):
                register(barcodes, barcode, position, "remote_barcode_duplicate")
        if not family["leaves"]:
            family["reasons"].add("remote_identity_invalid")
    return families


def _mark_resolved_duplicates(families: list[dict], index) -> None:
    owners = {}
    for family in families:
        for identity, _ in family["leaves"]:
            resolution = index.resolve(identity)
            if resolution.product_id is None:
                continue
            if resolution.product_id in owners:
                family["reasons"].add("local_mapping_conflict")
                owners[resolution.product_id]["reasons"].add("local_mapping_conflict")
            else:
                owners[resolution.product_id] = family


def _family_resolution(family: dict, index) -> tuple[list, Optional[dict]]:
    resolutions = [index.resolve(identity) for identity, _ in family["leaves"]]
    reasons = set(family["reasons"])
    if new_card_zero_configured() and any(r.status == "unresolved" for r in resolutions):
        # Never turn a bundle or an incomplete variant parent into a tracked SKU.
        raw = family["payload"]
        variants = bool(raw.get("variants"))
        if raw.get("set_yn", False) is not False or raw.get("variants_exists_yn", variants) is not variants:
            reasons.add("remote_identity_invalid")
    candidates = set(family.get("prefix_candidates", ()))
    for resolution in resolutions:
        reasons.update(resolution.reasons)
        candidates.update(resolution.candidate_product_ids)
        if any(getattr(mapping, "shared_stock", False)
               for mapping in index.by_product.get(resolution.product_id, [])):
            # A sale GTIN/quantity is not a physical-card GTIN/quantity. The
            # ordinary pull has no reviewed factor or per-sale editor contract.
            reasons.add("shared_stock_sale_requires_group_workflow")
    # This ordinary registration workflow supports one leaf per canonical card.
    matched = [r.product_id for r in resolutions if r.product_id is not None]
    if len(matched) != len(set(matched)):
        reasons.add("local_mapping_conflict")
    conflict = {"code": family["code"], "reasons": sorted(reasons),
                "candidate_product_ids": sorted(candidates)} if reasons else None
    return resolutions, conflict


def _leaf_selection(family: dict, identity, obj: dict) -> dict:
    """Bind an explicit leaf choice to its native identity and available variant axes."""
    evidence = [family["code"], identity.code, identity.is_variant,
                identity.external_product_id, identity.external_id,
                sorted(identity.barcodes), obj.get("parameters_new"), obj.get("parameters"),
                family["payload"].get("manufacturer")]
    token = hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()
    return {"code": identity.code, "token": token}


def _parse_leaf_selection(payload: dict) -> Optional[dict]:
    if "leaves" not in payload:
        return None
    leaves = payload["leaves"]
    if (not isinstance(leaves, list) or not 1 <= len(leaves) <= 2000
            or payload.get("codes") or payload.get("all")
            or payload.get("update_existing")):
        raise HTTPException(400, detail="'leaves' vyžaduje 1–2000 konkrétnych položiek bez codes/all/update_existing")
    selected = {}
    for leaf in leaves:
        if (not isinstance(leaf, dict) or set(leaf) != {"code", "token"}
                or not isinstance(leaf["code"], str) or not 1 <= len(leaf["code"]) <= 100
                or not isinstance(leaf["token"], str) or len(leaf["token"]) != 64
                or leaf["code"] in selected):
            raise HTTPException(400, detail="Neplatná alebo opakovaná položka v 'leaves'")
        selected[leaf["code"]] = leaf["token"]
    return selected


@router.get("/{shop_code}/upgates/products/preview")
async def preview_upgates_products(
    shop_code: str,
    refresh: bool = False,
    db: AsyncSession = Depends(get_session),
):
    """Preview new/linkable families and explicit conflicts without database writes."""
    shop = await _get_shop(db, shop_code)
    products, meta = await asyncio.to_thread(_fetch_upgates_products, shop_code,
                                             ttl_s=PREVIEW_CACHE_TTL_S, force_refresh=refresh, preview_delta=not refresh)
    families = _pull_families(shop.id, products)
    index = await load_identity_index(db, shop.id, [i for f in families for i, _ in f["leaves"]])
    _mark_resolved_duplicates(families, index)
    await flag_prefix_collisions(db, families, index)
    new_items, conflicts = [], []
    known_count = 0
    for family in families:
        resolutions, conflict = _family_resolution(family, index)
        if conflict:
            conflicts.append(conflict)
            continue
        if all(r.status == "mapped" for r in resolutions):
            known_count += 1
            continue
        p = family["payload"]
        identity_status = "partial" if any(r.status == "mapped" for r in resolutions) else (
            "identified" if any(r.status == "identified" for r in resolutions) else "new")
        new_items.append({
            "key": family["code"], "code": family["code"], "title": product_title(p),
            "manufacturer": p.get("manufacturer") or "", "variants_count": len(p.get("variants") or []),
            "availability": p.get("availability") or "", "stock": p.get("stock"),
            "identity_status": identity_status,
            "linkable_existing_count": sum(r.status == "identified" for r in resolutions),
            "new_card_count": sum(r.product_id is None for r in resolutions),
            "leaves": [{"selection": _leaf_selection(family, identity, obj),
                        "title": variant_params_text(obj) or identity.code,
                        "ean": ", ".join(identity.barcodes),
                        "identity_status": "identified" if r.product_id is not None else "new",
                        "product_id": identity.external_product_id,
                        "variant_id": identity.external_id if identity.is_variant else None}
                       for (identity, obj), r in zip(family["leaves"], resolutions)
                       if r.status != "mapped"],
        })
    return {
        "shop": shop_code, "total_in_upgates": len(products), "already_in_db": known_count,
        "without_any_code": sum(not f["code"] for f in families),
        "new_count": len(new_items), "new_products": new_items,
        "conflict_count": len(conflicts), "conflicts": conflicts,
        "catalog_source": meta["source"], "catalog_pulled_at": meta["pulled_at"], "catalog_age_s": meta["cache_age_s"],
    }


@router.post("/{shop_code}/upgates/products/import")
async def import_upgates_products(
    shop_code: str,
    payload: Dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_session),
):
    """Link/create products and refresh per-shop snapshots; never overwrite canonical content or stock."""
    if payload.get("include_stock", False) is not False:
        raise HTTPException(400, detail=("Import produktov nemení fyzický sklad. Pošli 'include_stock': false "
                                       "alebo tento parameter vynechaj. Počiatočné zásoby vyžadujú "
                                       "samostatný overený príjem s nákupnou cenou."))
    existing_only = payload.get("existing_only", False)
    if not isinstance(existing_only, bool):
        raise HTTPException(400, detail="'existing_only' musí byť boolean")
    if existing_only and payload.get("update_existing", False) is not False:
        raise HTTPException(400, detail="'existing_only' nemožno kombinovať s 'update_existing'")
    wanted = payload.get("codes") or []
    if not isinstance(wanted, list) or any(not isinstance(code, str) for code in wanted):
        raise HTTPException(400, detail="'codes' musí byť zoznam produktových kódov")
    import_all = payload.get("all") is True
    update_existing = payload.get("update_existing") is True
    selected_leaves = _parse_leaf_selection(payload)
    if not wanted and not import_all and not update_existing and selected_leaves is None:
        raise HTTPException(400, detail="Zadaj 'codes', 'all': true alebo 'update_existing': true")
    shop = await _get_shop(db, shop_code)
    products, _ = await asyncio.to_thread(_fetch_upgates_products, shop_code, ttl_s=IMPORT_CACHE_TTL_S,
                                         force_refresh=selected_leaves is not None, exact_codes=selected_leaves)
    return await register_observed_products(db, shop, products, wanted=wanted, import_all=import_all,
                                            update_existing=update_existing, existing_only=existing_only,
                                            selected_leaves=selected_leaves, shop_code=shop_code)


async def register_observed_products(db, shop, products, *, selected_leaves, wanted=(),
                                     import_all=False, update_existing=False, existing_only=False,
                                     canonical_skus=None, shop_code=None, created_ids=None):
    """Internal path for verified native observations; no remote reads or transaction commits."""
    shop_code = shop_code or shop.code
    canonical_skus = canonical_skus or {}
    families = _pull_families(shop.id, products)
    if selected_leaves is not None:
        found = {i.code for f in families for i, _ in f["leaves"]}
        if set(selected_leaves) - found:
            raise HTTPException(409, detail="Vybraná položka už nie je v Upgates. Obnov náhľad.")
    # Same transaction lock as catalog registration; do not race mappings across shops.
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    identities = [i for f in families for i, _ in f["leaves"]]
    index = await load_identity_index(db, shop.id, identities)
    _mark_resolved_duplicates(families, index)
    if not existing_only:
        await flag_prefix_collisions(db, families, index, selected=selected_leaves, canonical_skus=canonical_skus)
    # update_existing controls refresh behavior, not the explicitly selected scope.
    selected = [f for f in families if (selected_leaves is not None and any(
        i.code in selected_leaves for i, _ in f["leaves"])) or import_all or f["code"] in wanted or (
        not wanted and update_existing and any(index.by_code.get(i.code.casefold()) or
                                index.by_external_id.get((i.is_variant, i.external_id))
                                for i, _ in f["leaves"]))]
    missing = sorted(set(wanted) - {f["code"] for f in families})
    skipped = [{"code": code, "reason": "not found in Upgates"} for code in missing]
    conflicts = []
    stats = {"created_products": 0, "created_variants": 0, "updated_products": 0,
             "linked_products": 0, "content_saved": 0, "stock_initialized": 0, "ean_conflicts": 0,
             "skipped_unresolved": 0}
    now = datetime.utcnow()
    source = f"upgates:{shop_code}"
    imported_product_ids = set()

    for family in selected:
        resolutions, conflict = _family_resolution(family, index)
        if selected_leaves is not None and any(
            i.code in selected_leaves and (not i.external_product_id or not i.external_id
                or _leaf_selection(family, i, obj)["token"] != selected_leaves[i.code])
            for i, obj in family["leaves"]
        ):
            conflict = {"code": family["code"], "reasons": ["remote_selection_changed"],
                        "candidate_product_ids": []}
        if not conflict and all(r.status == "mapped" for r in resolutions) and not update_existing:
            skipped.append({"code": family["code"], "reason": "already mapped (update_existing=false)"})
            continue
        if conflict:
            conflicts.append(conflict)
            skipped.append({"code": family["code"], "reason": ", ".join(conflict["reasons"])})
            continue
        # Validate the complete family first, then limit writes to unlinked,
        # positively identified cards. Unknown siblings must never be allocated
        # in this mode, even if the preview is stale or the caller selects all.
        leaves = list(zip(family["leaves"], resolutions))
        if selected_leaves is not None:
            leaves = [(leaf, r) for leaf, r in leaves
                      if leaf[0].code in selected_leaves and r.status != "mapped"]
            if not leaves:
                skipped.append({"code": family["code"], "reason": "selected leaves already mapped"})
                continue
        if existing_only:
            stats["skipped_unresolved"] += sum(r.product_id is None for _, r in leaves)
            leaves = [(leaf, r) for leaf, r in leaves
                      if r.status == "identified" and r.product_id is not None]
            if not leaves:
                skipped.append({"code": family["code"], "reason": "no unlinked existing cards"})
                continue
        p, code = family["payload"], family["code"]
        variants = bool(p.get("variants"))
        created_rows, mapping_rows, new_identifiers = [], [], []
        linked = 0
        try:
            # Any failed variant rolls back this complete family, including its vault content.
            async with db.begin_nested():
                # A POS parent may contain thousands of unrelated products.
                # Only ShopProduct records channel grouping; existing canonical
                # groups stay intact and new leaves have no inferred group.
                leaf_products = []
                for (identity, obj), resolution in leaves:
                    if resolution.product_id is None:
                        title = product_title(p)
                        suffix = variant_params_text(obj) or identity.code
                        product = Product(sku=canonical_skus.get(identity.code, identity.code), name=(f"{title} – {suffix}" if variants else title or identity.code)[:500],
                                          brand=str(p.get("manufacturer") or "")[:100] or None,
                                          weight_g=_weight_g(obj), group_id=None, created_from_source=source)
                        created_rows.append(product)
                    else:
                        product = index.products[resolution.product_id]
                    leaf_products.append(product)
                if created_rows:
                    await add_new_cards(db, created_rows)
                from inventory_hub.product_editor_models import ProductEditorOverride
                leaf_ids = [product.id for product in leaf_products]
                attributed = set(await db.scalars(select(ProductVariantAttribute.product_id)
                    .where(ProductVariantAttribute.product_id.in_(leaf_ids))))
                manual_barcodes = dict((await db.execute(select(ProductEditorOverride.product_id,
                    ProductEditorOverride.data["variant"]["eans"]).where(ProductEditorOverride.product_id.in_(leaf_ids)))).all())
                for ((identity, obj), resolution), product in zip(leaves, leaf_products):
                    params = _variant_params(obj) if variants else []
                    # An EAN-linked shop alias is not authoritative for canonical
                    # axes. Backfill only the same exact shared physical SKU.
                    if product.id not in attributed and (identity.code == product.sku or resolution.product_id is None):
                        for order, (name, value) in enumerate(params):
                            db.add(ProductVariantAttribute(product_id=product.id, attribute_name=name,
                                                           attribute_value=value, display_order=order))
                    # The shared resolver has approved ownership and existing
                    # barcode evidence. Append missing verified identifiers only;
                    # never replace an existing identifier or its primary flag.
                    for position, barcode in enumerate(verified_barcodes(identity.barcodes)):
                        allowed = manual_barcodes.get(product.id)
                        if isinstance(allowed, list) and barcode not in allowed:
                            continue  # An explicit operator correction is not undone by an old shop snapshot.
                        if barcode not in index.product_barcodes.get(product.id, set()):
                            identifier = ProductIdentifier(
                                product_id=product.id, value=barcode,
                                identifier_type=ProductIdentifierService.classify_barcode(barcode),
                                is_primary=resolution.product_id is None and position == 0,
                            )
                            db.add(identifier)
                            new_identifiers.append(identifier)
                    mappings = index.by_product.get(product.id, [])
                    mapping = mappings[0] if mappings else ShopProduct(shop_id=shop.id, product_id=product.id)
                    if not mappings:
                        db.add(mapping)
                        if resolution.status == "identified":
                            linked += 1
                    mapping.external_code = identity.code
                    mapping.parent_code = code if variants else None
                    mapping.is_variant, mapping.is_listed = variants, True
                    if identity.external_product_id:
                        mapping.external_product_id = identity.external_product_id
                    if variants and identity.external_id:
                        mapping.external_variant_id = identity.external_id
                    elif not variants:
                        mapping.external_variant_id = None
                    mapping.shop_availability = str(obj.get("availability") or "") or None
                    mapping.shop_stock = _to_decimal(obj.get("stock"))
                    price = _main_price(obj)
                    if price is not None:
                        mapping.shop_price = price
                    mapping.last_pull_at = now
                    mapping_rows.append(mapping)
                content = (await db.execute(select(ShopProductContent).where(
                    ShopProductContent.shop_id == shop.id, ShopProductContent.external_code == code,
                ))).scalar_one_or_none()
                if content is None:
                    db.add(ShopProductContent(shop_id=shop.id, external_code=code, data=p, pulled_at=now))
                else:
                    content.data, content.pulled_at = p, now
                await db.flush()
        except (IntegrityError, DataError, UpgatesParameterError):
            conflict = {"code": code, "reasons": ["identity_changed"], "candidate_product_ids": []}
            conflicts.append(conflict)
            skipped.append({"code": code, "reason": "identity_changed"})
            # Savepoint rollback can expire previously mapped ORM rows. Reload only on this exceptional path.
            index = await load_identity_index(db, shop.id, identities)
            continue
        for product in created_rows:
            if created_ids is not None:
                created_ids.add(product.id)
            index.products[product.id] = product
            index.by_sku[product.sku.casefold()].add(product.id)
        for identifier in new_identifiers:
            index.by_barcode[identifier.value].add(identifier.product_id)
            index.product_barcodes[identifier.product_id].add(identifier.value)
        for mapping in mapping_rows:
            index.add_mapping(mapping)
        stats["created_products"] += bool(created_rows)
        stats["created_variants"] += len(created_rows) if variants else 0
        stats["updated_products"] += not bool(created_rows)
        stats["linked_products"] += linked
        stats["content_saved"] += 1
        imported_product_ids.update(leaf_ids)

    from inventory_hub.services.supplier_links import reconcile_product_links
    link_reports = await reconcile_product_links(db, imported_product_ids)
    return {"shop": shop_code, **stats, "existing_only": existing_only, "ean_conflict_details": [], "skipped": skipped,
            "supplier_links": {"linked": sum(report["linked"] for report in link_reports),
                "conflicts": [conflict for report in link_reports for conflict in report["conflicts"]]},
            "conflict_count": len(conflicts), "conflicts": conflicts,
            "message": (f"Nové: {stats['created_products']} produktov ({stats['created_variants']} variantov), "
                        f"priradené: {stats['linked_products']}, obnovené záznamy: {stats['updated_products']}, "
                        f"konflikty: {len(conflicts)}; fyzický sklad nezmenený")}


@router.get("/{shop_code}/upgates/status")
async def upgates_connection_status(shop_code: str, db: AsyncSession = Depends(get_session)):
    """Quick connection check (1 item) — verifies credentials and base URL."""
    await _get_shop(db, shop_code)
    try:
        client = UpgatesClient.from_shop(shop_code)
        return client.check_connection()
    except UpgatesError as e:
        raise HTTPException(502, detail=str(e))


# ============================================================================
# PUSH: upload products from local DB into a target shop (BikeTrek / xTrek)
# ============================================================================

SERVER_ASSIGNED_KEYS = {"product_id", "url", "urls", "admin_url", "seo_url"}
VARIANT_SERVER_KEYS = {"variant_id", "product_id", "url"}
REMOTE_STOCK_KEYS = {"stock", "stocks", "stock_increment", "stock_position", "variants_stock"}


def _build_push_payload(content: Dict[str, Any], local_stock: Dict[str, float]) -> Dict[str, Any]:
    """
    Upgates product payload for POST /products, built from the vault content.
    Server-assigned identifiers are stripped; stock values are replaced by
    LOCAL stock (local DB is the source of truth for quantities).
    """
    p = {k: v for k, v in content.items() if k not in SERVER_ASSIGNED_KEYS | REMOTE_STOCK_KEYS}
    code = str(p.get("code") or "")
    if not p.get("variants") and code in local_stock:
        p["stock"] = local_stock[code]
    variants = []
    for v in p.get("variants") or []:
        if not isinstance(v, dict):
            continue
        nv = {k: x for k, x in v.items() if k not in VARIANT_SERVER_KEYS | REMOTE_STOCK_KEYS}
        vcode = str(nv.get("code") or "")
        if vcode in local_stock:
            nv["stock"] = local_stock[vcode]
        variants.append(nv)
    if variants:
        p["variants"] = variants
    return p


def _push_family_has_canonical_codes(data: dict, products: list[Product]) -> bool:
    if not str(data.get("code") or "").strip():
        return False
    leaves = data.get("variants") or [data]
    if not isinstance(leaves, list) or any(not isinstance(leaf, dict) for leaf in leaves):
        return False
    codes = [str(leaf.get("code") or "") for leaf in leaves]
    return bool(codes) and all(codes) and len(codes) == len(set(codes)) and set(codes) == {p.sku for p in products}


@router.post("/{shop_code}/upgates/products/push")
async def push_products_to_shop(
    shop_code: str,
    payload: Dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_session),
):
    """
    Upload selected local products into the target shop via Upgates API
    (POST /products, batches of max 100 per request per API docs).

    Body: {"skus": ["PL-ABC", ...]}
    Content source: shop_product_content vault (pulled from any shop).
    Products without vault content (e.g. created from an invoice and not
    yet listed anywhere) are skipped with a reason. Stock values sent are
    the LOCAL stock balances. Raw request/response of every batch is
    logged to shops/{shop}/logs/ for diagnosis.
    """
    shop = await _get_shop(db, shop_code)
    skus: List[str] = payload.get("skus") or []
    if not isinstance(skus, list) or not skus or any(not isinstance(sku, str) for sku in skus):
        raise HTTPException(400, detail="Zadaj 'skus'")
    selected_skus = set(skus)

    try:
        client = UpgatesClient.from_shop(shop_code)
    except UpgatesError as e:
        raise HTTPException(502, detail=str(e))

    # Resolve SKUs -> parent external codes + collect local stock per sku
    parents: Dict[str, Dict[str, Any]] = {}   # parent_code -> vault data
    local_stock: Dict[str, float] = {}
    skipped: List[Dict[str, str]] = []
    resolved_products: Dict[str, List[Product]] = {}  # parent -> local products

    for sku in skus:
        product = (await db.execute(select(Product).where(Product.sku == sku))).scalar_one_or_none()
        if not product:
            skipped.append({"sku": sku, "reason": "nie je v lokálnej DB"})
            continue
        sp = (await db.execute(select(ShopProduct).where(
            ShopProduct.product_id == product.id).limit(1))).scalar_one_or_none()
        parent = (sp.parent_code or sp.external_code) if sp else None
        if not parent:
            skipped.append({"sku": sku, "reason": "bez obsahu — produkt zatiaľ nie je zalistovaný v žiadnom shope (vznikol z faktúry)"})
            continue
        if parent not in parents:
            content = (await db.execute(select(ShopProductContent).where(
                ShopProductContent.shop_id == sp.shop_id,
                ShopProductContent.external_code == parent).limit(1))).scalar_one_or_none()
            if not content or not isinstance(content.data, dict):
                skipped.append({"sku": sku, "reason": f"chýba uložený obsah pre {parent} — spusti Stiahnuť z Upgates"})
                continue
            parents[parent] = content.data
            # Map ALL local sibling variants of this parent — the push sends
            # the complete product incl. every variant, so every local row
            # must get a target-shop mapping.
            siblings = (await db.execute(
                select(Product)
                .join(ShopProduct, ShopProduct.product_id == Product.id)
                .where(ShopProduct.shop_id == sp.shop_id,
                       (ShopProduct.parent_code == parent) | (ShopProduct.external_code == parent))
                .distinct()
            )).scalars().all()
            resolved_products[parent] = list(siblings)
        if not any(pr.id == product.id for pr in resolved_products.get(parent, [])):
            resolved_products.setdefault(parent, []).append(product)

    # Duplicate-target guard: skip parents already mapped in the target shop
    to_send: List[Dict[str, Any]] = []
    for parent, data in parents.items():
        family_products = resolved_products[parent]
        shared = await db.scalar(select(ShopProduct.id).where(
            ShopProduct.product_id.in_([product.id for product in family_products]),
            ShopProduct.shared_stock.is_(True)).limit(1))
        if shared is not None:
            skipped.append({"sku": parent, "reason": "shared_stock_sale_requires_group_workflow"})
            continue
        if any(product.sku not in selected_skus for product in family_products):
            skipped.append({"sku": parent, "reason": "selection_expands_family"})
            continue
        if not _push_family_has_canonical_codes(data, family_products):
            skipped.append({"sku": parent, "reason": "identity_alias_push_blocked"})
            continue
        existing = (await db.execute(select(ShopProduct.id).where(
            ShopProduct.shop_id == shop.id,
            ((ShopProduct.external_code == parent) | (ShopProduct.parent_code == parent) |
             ShopProduct.product_id.in_([product.id for product in family_products]))).limit(1))).scalar_one_or_none()
        if existing is not None:
            skipped.append({"sku": parent, "reason": f"už existuje v shope {shop_code}"})
            continue
        # Every sibling is sent, so every quantity must come from canonical balances.
        from inventory_hub.services.stock_tracking import confirmed_stock
        known_family = True
        for product in family_products:
            bal = (await db.execute(select(func.sum(StockBalance.qty_on_hand - StockBalance.qty_reserved - StockBalance.qty_quarantined)).where(
                StockBalance.product_id == product.id, confirmed_stock()))).scalar()
            if bal is None:
                skipped.append({"sku": product.sku, "reason": "Skladový stav nie je potvrdený inventúrou alebo novým príjmom."})
                known_family = False
            else:
                local_stock[product.sku] = float(bal)
        if not known_family:
            continue
        to_send.append(_build_push_payload(data, local_stock))

    now = datetime.utcnow()
    pushed = 0
    batches: List[Dict[str, Any]] = []
    log_dir = Path(settings.INVENTORY_DATA_ROOT) / "shops" / shop_code / "logs"

    for i in range(0, len(to_send), 100):
        batch = to_send[i:i + 100]
        try:
            resp = await asyncio.to_thread(client.post, "products", {"products": batch})
        except UpgatesError as e:
            batches.append({"batch": i // 100 + 1, "sent": len(batch), "error": str(e)})
            continue
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / f"upgates_push_batch{i // 100 + 1}.json").write_text(
                json.dumps({"request": {"products": batch}, "response": resp},
                           ensure_ascii=False, indent=2)[:2_000_000], encoding="utf-8")
        except Exception:
            pass
        msgs = resp.get("messages") or []
        batches.append({"batch": i // 100 + 1, "sent": len(batch), "messages": msgs})
        # Optimistic mapping for sent parents without error messages
        sent_codes = {str(p.get("code")) for p in batch}
        error_codes = {str(m.get("code")) for m in msgs if isinstance(m, dict) and m.get("code")}
        for parent in sent_codes - error_codes:
            for product in resolved_products.get(parent, []):
                sp = (await db.execute(select(ShopProduct).where(
                    ShopProduct.shop_id == shop.id,
                    ShopProduct.product_id == product.id).limit(1))).scalar_one_or_none()
                if sp is None:
                    db.add(ShopProduct(
                        shop_id=shop.id, product_id=product.id,
                        external_code=product.sku,
                        parent_code=parent if product.sku != parent else None,
                        is_variant=product.sku != parent,
                        last_pull_at=now,
                    ))
            pushed += 1
    await db.flush()

    return {
        "shop": shop_code,
        "pushed_products": pushed,
        "skipped": skipped,
        "batches": batches,
        "message": f"Odoslaných {pushed} produktov do {shop_code}"
                   + (f", preskočených {len(skipped)}" if skipped else ""),
    }
