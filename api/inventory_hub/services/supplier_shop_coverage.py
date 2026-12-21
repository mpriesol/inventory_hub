"""Read-only shop coverage from dated catalogues and active Hub identities."""
import asyncio
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timezone
import sqlite3

from sqlalchemy import select, text

from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier, Shop, Supplier
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.product_consolidation_models import ProductCanonicalAlias
from inventory_hub.services import atomer_catalog_checkpoint, atomer_source_state
from inventory_hub.services.ai_content_upgates import meta_value
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.order_collection import target_fingerprint
from inventory_hub.services.product_identity import (
    IdentityIndex, RemoteIdentity, VERIFIED_BARCODE_TYPES, barcode_keys, verified_barcodes,
)
from inventory_hub.services.sku_policy import brand_key
from inventory_hub.services.upgates import UpgatesParameterError, variant_attributes
from inventory_hub.services.supplier_readiness_detail import Breakdown, item_counts
from inventory_hub.services.supplier_catalog_coverage import active_offers


def _xtrek_upgates(shop_id, *, strict=False):
    """Only xTrek's own Upgates cache. Atomer has no Upgates native IDs."""
    from inventory_hub.routers import upgates_sync as pull

    cache = pull._cache_load("xtrek")
    if (not shop_id or not isinstance(cache, dict) or not isinstance(cache.get('pulled_at'), str)
            or not isinstance(cache.get('products'), list)):
        return None
    try:
        observed = datetime.fromisoformat(cache["pulled_at"])
    except ValueError:
        return None
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return _bike_leaves(shop_id, cache["products"], observed, strict=strict)


def _biketrek(shop_id, *, strict=False, reviewed_variants=frozenset()):
    # The checkpoint reader accepts only complete local observations. Import
    # previews also save a full listing for BIKETREK. Neither path pulls a shop.
    from inventory_hub.routers import upgates_sync as pull

    directory = pull._cache_path("biketrek").parent / "atomer-card-catalog-v1"
    try:
        archived, checked = atomer_catalog_checkpoint.archived_parents(
            directory, target_fingerprint("biketrek"), identities_only=True, include_supplier=True)
        observed = datetime.fromisoformat(checked) if checked else None
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        archived, observed = {}, None
    # Avoid keeping two full catalogues in memory. An import cache older
    # than the certified checkpoint cannot improve its observation date.
    path = pull._cache_path("biketrek")
    old = _bike_leaves(shop_id, list(archived.values()), observed, strict=strict, reviewed_variants=reviewed_variants)
    del archived
    if old and (not path.exists() or path.stat().st_mtime <= observed.timestamp()):
        return old
    cache = pull._cache_load("biketrek")
    if isinstance(cache, dict) and cache.get("products"):
        try:
            pulled = datetime.fromisoformat(cache["pulled_at"])
            if pulled.tzinfo is None:
                pulled = pulled.replace(tzinfo=timezone.utc)
            if not old or observed < pulled:
                return _bike_leaves(shop_id, cache["products"], pulled, strict=strict, reviewed_variants=reviewed_variants) or old
        except (KeyError, ValueError, TypeError):
            pass
    return old


def _bike_leaves(shop_id, products, observed, *, strict=False, reviewed_variants=frozenset()):
    from inventory_hub.routers import upgates_sync as pull

    if not observed or observed > datetime.now(timezone.utc) or not products or not isinstance(products, list):
        return None
    leaves = []
    for family in pull._pull_families(shop_id, products):
        parent = family["payload"]
        if (parent.get("variants_exists_yn") is True and not parent.get("variants")
                or family["reasons"] & {"remote_id_duplicate", "remote_identity_invalid"}):
            return None
        for identity, child in family["leaves"]:
            names = {meta_value(m, "sk") for row in (parent, child) for m in row.get("metas") or []
                     if m.get("key") == "supplier_name"} - {None, ""}
            brand = child.get("manufacturer") or parent.get("manufacturer") or ""
            if not isinstance(brand, str):
                brand = ""
            title = next((d.get("title") or d.get("name") for row in (child, parent)
                          for d in row.get("descriptions") or [] if isinstance(d, dict) and d.get("language") == "sk"
                          and isinstance(d.get("title") or d.get("name"), str) and (d.get("title") or d.get("name"))), "")
            conflict = "remote_code_duplicate" in family["reasons"]
            if strict:
                # Upgates reports barcode collisions for the entire family, including
                # siblings with no barcode at all. Only an individually reviewed
                # barcode-free leaf can be independent of that sibling conflict.
                reasons = family["reasons"]
                if (reasons == {"remote_barcode_duplicate"} and identity.is_variant
                        and not identity.barcodes and brand_key(brand) == "tilak"
                        and (identity.parent_code, identity.code, identity.external_id) in reviewed_variants):
                    reasons = set()
                conflict = (conflict or bool(reasons) or not identity.external_id
                            or not identity.external_product_id or parent.get("set_yn", False) is not False
                            or parent.get("variants_exists_yn", bool(parent.get("variants"))) is not bool(parent.get("variants")))
                if identity.is_variant:
                    try:
                        attrs = variant_attributes(child, strict=True)
                    except UpgatesParameterError:
                        conflict = True
                    else:
                        if title and attrs:
                            title += " · " + " / ".join(a["value"] for a in attrs)
                        if (child.get("product_code") and child["product_code"] != identity.parent_code
                                or child.get("product_id") and str(child["product_id"]) != identity.external_product_id):
                            conflict = True
            leaves.append((identity, brand, names, conflict, title or ""))
    return "upgates_cache", observed.isoformat(), leaves


def _atomer(source, observed, rows, refs=None):
    if source == "upload":
        admin = atomer_source_state.parse_admin(rows)
        if refs is not None:
            refs.update(atomer_source_state._admin_refs(admin))
        rows = atomer_source_state.catalog_with_admin([], admin, complete=True)
        inherited = {key: item.get("brand") for key, item in admin.items() if not item.get("conflict")}
        source = "atomer_admin"
    else:
        inherited = {row["code"]: row.get("brand") for row in rows if not row.get("conflict")}
    parents = {parent for row in rows if (parent := row.get("parent_code") or row.get("parent"))
               and row["code"] != parent and parent != "0"}
    occurrences = Counter(row["code"] for row in rows)
    leaves = []
    for row in rows:
        code = row["code"]
        if not code or not isinstance(code, str):
            return None
        if code in parents:
            continue
        parent = row.get("parent_code") or row.get("parent") or ""
        if parent in ("0", code):
            parent = ""
        identity = RemoteIdentity(0, code, parent_code=parent, barcodes=(row.get("ean") or "",))
        conflict = occurrences[code] > 1 or row.get("conflict") or any(reason.startswith(("source_identity", "source_duplicate", "source_parent"))
                                              for reason in row.get("reasons", []))
        brand = row.get("brand") or inherited.get(parent)
        leaves.append((identity, brand if isinstance(brand, str) else "", set(), conflict, row.get("name") or ""))
    return (source, observed.isoformat(), leaves) if leaves else None


def _overlay(full, latest, refs):
    # A buyers export omits hidden products. Keep the last complete universe,
    # adding new leaves but never overriding contradictory identifiers.
    merged = {row[0].code: row for row in full[2]}
    parents = {item[0].parent_code for item in full[2] if item[0].parent_code}
    occurrences = Counter(row[0].code for row in latest[2])
    for incoming in latest[2]:
        item, brand, labels, conflict, name = incoming
        conflict = conflict or occurrences[item.code] > 1
        if refs.get(item.code, item.code) in parents:
            continue
        parent = refs.get(item.parent_code, item.parent_code)
        if parent is None or parent == item.code:
            conflict = True
            parent = ""
        item = replace(item, parent_code=parent)
        old = merged.get(item.code)
        if old:
            prior, old_brand, _, blocked, previous_name = old
            left, right = barcode_keys(prior.barcodes), barcode_keys(item.barcodes)
            conflict = (blocked or conflict or bool(left and right and not left.intersection(right))
                        or bool(brand and old_brand and brand_key(brand) != brand_key(old_brand))
                        or bool(prior.parent_code and parent and prior.parent_code != parent))
            item = prior if conflict else replace(item, parent_code=parent or prior.parent_code,
                                                  barcodes=prior.barcodes if left and not right else item.barcodes)
            brand, name = old_brand or brand, name or previous_name
        merged[item.code] = (item, brand, labels, conflict, name)
    parents.update(row[0].parent_code for row in merged.values() if row[0].parent_code and not row[3])
    return "atomer_combined", full[1], [row for key, row in merged.items() if key not in parents]


async def _xtrek(db, archive=None):
    # Keep the older full export even after a later buyers refresh. Cached
    # identities contain no descriptions, prices or supplier credentials.
    result = (await db.execute(text("""
        SELECT * FROM (
          (SELECT CASE WHEN document->'coverage'->>'kind'='admin_complete' THEN 'atomer_admin'
                       ELSE 'atomer_buyers' END AS source, source_fetched_at AS observed,
                  document->'source' AS items, document->'coverage'->>'admin_source_at' AS admin_at
           FROM atomer_availability_runs WHERE status IN ('ready','exported') AND product_ids IS NULL
             AND source_fetched_at IS NOT NULL AND trigger <> 'opening' AND document ? 'source'
           ORDER BY source_fetched_at DESC, created_at DESC LIMIT 1)
          UNION ALL
          (SELECT 'atomer_buyers', imported_at, identities, NULL FROM atomer_progress_sources
           ORDER BY imported_at DESC LIMIT 1)
        ) snapshots ORDER BY observed DESC LIMIT 1
    """))).first()
    upload = (await db.execute(text("""
        SELECT imported_at, source_sha256 FROM atomer_availability_admin_sources WHERE complete
    """))).first()
    latest = full = None
    if result:
        try:
            observed = min(result.observed, datetime.fromisoformat(result.admin_at)) if result.admin_at else result.observed
            latest = await asyncio.to_thread(_atomer, result.source, observed, result.items)
        except (AttributeError, TypeError, KeyError, ValueError):
            pass
    if upload and (not latest or result.source != "atomer_admin" or observed < upload.imported_at):
        key = (upload.imported_at, upload.source_sha256)
        refs = {}
        if archive is not None:
            full, refs = archive.get(key, (None, refs))
        if not full:
            raw = await db.scalar(text("""
                SELECT content FROM atomer_availability_admin_sources
                WHERE complete AND source_sha256=:sha AND imported_at=:observed
            """), dict(sha=upload.source_sha256, observed=upload.imported_at))
            if raw:
                try:
                    full = await asyncio.to_thread(_atomer, "upload", upload.imported_at, raw, refs)
                except (AttributeError, TypeError, KeyError, ValueError):
                    pass
                if full and archive is not None:
                    archive.clear()
                    archive[key] = full, refs
        if full and (not latest or observed <= upload.imported_at):
            return full
        if full:
            return await asyncio.to_thread(_overlay, full, latest, refs)
    return latest


async def _supplier_barcodes(db, snapshots):
    # A catalogue GTIN can locate a supplier for statistics only. Never assign
    # an ambiguous GTIN and never create a product_supply_sources relation.
    def barcode_values():
        return {value for _, _, leaves in snapshots.values() for identity, *_ in leaves
                for raw in verified_barcodes(identity.barcodes)
                for value in ProductIdentifierService.gtin_equivalents(raw)}

    values = await asyncio.to_thread(barcode_values)
    owners = defaultdict(set)
    if values:
        rows = await db.execute(text("""
            SELECT DISTINCT sp.ean, s.code, sp.brand FROM supplier_products sp JOIN suppliers s ON s.id=sp.supplier_id
            WHERE s.is_active AND sp.is_active AND NOT sp.is_discontinued AND sp.ean IS NOT NULL
              AND (sp.ean=ANY(CAST(:values AS text[])) OR sp.ean ~ '[/,;[:space:]]')
        """), {"values": list(values)})
        for ean, code, brand in rows:
            for key in barcode_keys((ean,)):
                owners[key].add((code, brand))
    return owners


def _counts(leaves, index, sources, detail, barcodes, codes, shop, legacy=None):
    total, matched = Counter(), Counter()
    unknown = Counter()
    audit = Counter()
    verified = set()
    differences = []
    identified = []
    for identity, brand, labels, conflict, name in leaves:
        resolved = index.resolve(identity)
        card = index.products.get(resolved.product_id)
        if card and card.item_type != "stock":
            continue
        card_brand = detail.brand(card.brand) if card else ""
        shop_brand = detail.brand(brand)
        label = shop_brand or card_brand
        if label and card_brand and label != card_brand:
            conflict = True
        linked = bool(card and not conflict)
        variant = (bool(identity.parent_code and identity.parent_code != identity.code)
                   if identity.is_variant is None else identity.is_variant)
        mapped = False
        if linked and variant and identity.parent_code and identity.parent_code != identity.code:
            detail.variant_cards.add(card.id)
        if shop == "xtrek":
            if legacy is not None:
                legacy[identity.code] = (card.id if linked else None, barcode_keys(identity.barcodes), bool(conflict))
        else:
            if linked and resolved.mapping_id and identity.external_id:
                mapped = any(m.id == resolved.mapping_id and m.native_id == identity.external_id
                             and m.external_product_id == identity.external_product_id
                             and (not variant or m.parent_code == identity.parent_code)
                             for m in index.by_product[card.id])
            if mapped:
                verified.add(resolved.mapping_id)
            elif linked and len(identified) < 100:
                identified.append(dict(product_id=card.id, sku=card.sku, code=identity.code,
                                       parent=identity.parent_code if variant else None))
            audit["mapped" if mapped else "identified" if linked else "conflicts"
                  if conflict or resolved.status == "conflict" else "unresolved"] += 1
            if legacy is not None and identity.code in legacy:
                prior, old_keys, blocked = legacy[identity.code]
                keys = barcode_keys(identity.barcodes)
                audit["same_code"] += 1
                if keys and old_keys:
                    audit["comparable"] += 1
                    audit["different_gtin"] += int(keys.isdisjoint(old_keys))
                if linked and prior and not blocked:
                    audit["both_resolved"] += 1
                    audit["different_card"] += int(card.id != prior)
                if len(differences) < 50 and ((keys and old_keys and keys.isdisjoint(old_keys))
                        or (linked and prior and not blocked and card.id != prior)):
                    differences.append(dict(code=identity.code, atomer_gtin=sorted(old_keys),
                        upgates_gtin=sorted(keys), atomer_card=prior, upgates_card=card.id if linked else None))
        suppliers = sources.get(resolved.product_id)
        if not suppliers and shop_brand in detail.preferred and not (card_brand and card_brand != shop_brand):
            # The operator assigns responsibility, never a GTIN, card or source link.
            suppliers = {detail.preferred[shop_brand]}
        if not suppliers:
            candidates = {detail.shop_supplier(key, label) for key in labels}
            if label in detail.owners:
                candidates.add(detail.owners[label])
            if card_brand in detail.owners:
                candidates.add(detail.owners[card_brand])
            # An EAN shared by different manufacturers cannot by itself
            # attribute the shop row (or its stock card) to this supplier.
            independent = bool(candidates)
            offers = {offer for key in barcode_keys(identity.barcodes) for offer in barcodes.get(key, ())}
            candidates.update(code for code, _ in offers)
            if len(candidates) != 1 or None in candidates:
                unknown[shop_brand, linked, variant] += 1
                continue
            brands = {detail.brand(value) for _, value in offers} - {""}
            if not independent and brands and (len(brands) > 1 or (label and label not in brands)):
                unknown[shop_brand, linked, variant] += 1
                continue
            if not label and len(brands) == 1 and not conflict:
                label = next(iter(brands))
            suppliers = candidates
        suppliers = suppliers & codes
        if not suppliers:
            unknown[shop_brand, linked, variant] += 1
            continue
        total.update(suppliers)
        if linked:
            matched.update(suppliers)
        issue = "conflict" if conflict or resolved.status == "conflict" else "unresolved"
        for code in suppliers:
            if linked:
                detail.card(code, label, card.id, code in sources.get(card.id, ()))
            gap = (identity.code, name, next(iter(identity.barcodes), ""), issue)
            if variant and not identity.parent_code:
                detail.counts[code, label, shop, "unknown_parent"] += 1
            detail.record(code, label, shop, 1, int(linked), () if linked else (gap,),
                          variants=int(variant), linked_variants=int(linked and variant), mapped=int(mapped),
                          families=(identity.parent_code,) if variant and identity.parent_code else ())
    if shop != "xtrek":
        saved = sum(map(len, index.by_product.values()))
        detail.shop_audit[shop] = dict(saved=saved, verified=len(verified), unverified=saved-len(verified),
            identified_cards=identified,
            **{k: audit[k] for k in ("mapped", "identified", "conflicts", "unresolved")})
        if legacy is not None:
            detail.shop_audit[shop]["atomer"] = {k: audit[k] for k in (
                "same_code", "comparable", "different_gtin", "both_resolved", "different_card")}
            detail.shop_audit[shop]["atomer"]["differences"] = differences
    return total, matched, unknown


async def shop_coverage(db, supplier_codes: set[str], *, detail=None, archive=None):
    if not supplier_codes:
        return {}, {"biketrek": None, "xtrek": None}
    if detail is None:
        detail = Breakdown()
        await detail.register(db, supplier_codes)
    shops = dict((await db.execute(select(Shop.code, Shop.id).where(Shop.code.in_(("biketrek", "xtrek"))))).all())
    sources = defaultdict(set)
    links = active_offers()
    query = (select(links.c.card_id, Supplier.code)
             .join(Supplier, Supplier.id == links.c.supplier_id).where(Supplier.is_active).distinct())
    for card, code in await db.execute(query):
        sources[card].add(code)
    products = (await db.execute(select(Product.id, Product.sku, Product.item_type, Product.brand,
                                        Product.stock_unit, Product.is_active, Product.group_id))).all()
    aliases = dict((await db.execute(select(ProductCanonicalAlias.retired_product_id,
                                            ProductCanonicalAlias.canonical_product_id))).all())
    for card in products:
        if not card.is_active or card.item_type != "stock" or card.id in aliases:
            continue
        if card.group_id is not None:
            detail.variant_cards.add(card.id)
        label = detail.brand(card.brand)
        direct = sources.get(card.id, set())
        for code in (direct or {detail.owners.get(label)}) & supplier_codes:
            detail.card(code, label, card.id, code in direct)
    result = {code: {} for code in supplier_codes}
    unattributed = {}
    snapshots = {}
    for shop in ("xtrek", "xtrek_upgates", "biketrek"):
        native = "xtrek" if shop == "xtrek_upgates" else shop
        if shop != "xtrek":
            try:
                reader = _biketrek if shop == "biketrek" else _xtrek_upgates
                snapshot = await asyncio.to_thread(reader, shops.get(native, 0))
            except (OSError, KeyError, TypeError, ValueError, AttributeError):
                # Missing or malformed snapshots must never mean an empty shop.
                snapshot = None
        else:
            snapshot = await _xtrek(db, archive)
        if snapshot:
            snapshots[shop] = snapshot
            continue
        if shop == "xtrek":
            unattributed[shop] = None
            for code in supplier_codes:
                result[code][shop] = dict(total=None, missing=None, linked=None, as_of=None, source="unavailable")
            continue
        listed = await db.execute(select(ShopProduct.product_id, ShopProduct.is_variant, ShopProduct.parent_code,
            ShopProduct.external_code, ShopProduct.native_id, ShopProduct.external_product_id).where(
            ShopProduct.shop_id == shops.get(native), ShopProduct.retired_at.is_(None), ShopProduct.is_listed))
        kinds = defaultdict(set)
        for card, variant, parent, sku, leaf_id, parent_id in listed:
            kinds[card].add(variant)
            if variant and parent and parent != sku and leaf_id and parent_id:
                detail.variant_cards.add(card)
        counts, variants, ambiguous = Counter(), Counter(), set()
        for card, flags in kinds.items():
            direct = sources.get(card, ())
            counts.update(direct)
            if len(flags) != 1:
                ambiguous.update(direct)
            elif True in flags:
                variants.update(direct)
        if shop != "xtrek_upgates":
            unattributed[shop] = None
        for code in supplier_codes:
            result[code][shop] = dict(total=None, missing=None, linked=counts[code], as_of=None, source="hub_links",
                                      split=item_counts(None, counts[code], None, None,
                                                        None if code in ambiguous else variants[code]))
    if snapshots:
        barcodes = await _supplier_barcodes(db, snapshots)
        # One compact projection for both identity indexes, including aliases
        # and inactive owners so contradictory evidence remains a conflict.
        identifiers = (await db.execute(select(ProductIdentifier.product_id, ProductIdentifier.identifier_type,
                                                ProductIdentifier.value).where(ProductIdentifier.identifier_type.in_(
            (*VERIFIED_BARCODE_TYPES, IdentifierType.internal_sku))))).all()
        legacy = {} if "xtrek" in snapshots else None
        for shop, (source, as_of, leaves) in snapshots.items():
            shop_id = 0 if shop == "xtrek" else shops.get("xtrek" if shop == "xtrek_upgates" else shop, 0)
            mappings = []
            if shop_id:
                mappings = (await db.execute(select(
                    ShopProduct.id, ShopProduct.shop_id, ShopProduct.product_id, ShopProduct.external_code,
                    ShopProduct.native_id.label("native_id"), ShopProduct.is_variant, ShopProduct.parent_code,
                    ShopProduct.external_product_id, ShopProduct.shared_stock, ShopProduct.sale_to_stock_factor,
                    ShopProduct.sale_barcodes,
                ).where(ShopProduct.shop_id == shop_id, ShopProduct.retired_at.is_(None)))).all()
            index = await asyncio.to_thread(IdentityIndex, shop_id, products, mappings, identifiers,
                                            canonical_aliases=aliases)
            totals, matched, unknown = await asyncio.to_thread(
                _counts, leaves, index, sources, detail, barcodes, supplier_codes, shop,
                legacy if shop != "biketrek" else None)
            if shop in detail.shop_audit:
                detail.shop_audit[shop]["as_of"] = as_of
            if shop == "xtrek" and shops.get("xtrek"):
                # Independently compare all saved new-shop codes to the legacy
                # export, even when the Upgates listing is absent or outdated.
                saved = await db.execute(select(ShopProduct.external_code, ShopProduct.product_id).where(
                    ShopProduct.shop_id == shops["xtrek"], ShopProduct.retired_at.is_(None)))
                audit = Counter()
                for sku, pid in saved:
                    audit["saved"] += 1
                    if sku not in legacy:
                        continue
                    audit["same_code"] += 1
                    prior, keys, blocked = legacy[sku]
                    known = barcode_keys(index.product_barcodes.get(pid, ()))
                    if known and keys:
                        audit["comparable"] += 1
                        audit["different_gtin"] += int(keys.isdisjoint(known))
                    if prior and not blocked:
                        audit["both_resolved"] += 1
                        audit["different_card"] += int(prior != pid)
                detail.shop_audit["atomer_vs_saved"] = {k: audit[k] for k in (
                    "saved", "same_code", "comparable", "different_gtin", "both_resolved", "different_card")}
            del index
            detail.unassigned[shop] = unknown
            unattributed[shop] = unknown.total()
            for code in supplier_codes:
                total = totals[code] if totals[code] or (not unknown and source != "atomer_buyers") else None
                missing = total - matched[code] if total is not None else None
                result[code][shop] = dict(total=total, missing=missing, linked=matched[code], as_of=as_of, source=source,
                                          partial=bool(unknown or source == "atomer_buyers"))
    return result, unattributed
