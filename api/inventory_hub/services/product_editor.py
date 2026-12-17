"""Protected local merchandising editor; no feeds, shop writes, or ledger edits."""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import unicodedata
from urllib.parse import urlsplit
from uuid import UUID
from types import SimpleNamespace

from pydantic import ValidationError
from sqlalchemy import case, delete, exists, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.exc import IntegrityError

from inventory_hub.db_models import Product, ProductGroup, ProductIdentifier, Shop, Supplier, SupplierProduct, Warehouse
from inventory_hub.db_models_ext import ProductSupplySource, ProductVariantAttribute, ShopProduct, ShopProductContent, StockBalance, StockMovement
from inventory_hub.product_editor_models import ProductEditorAudit, ProductEditorOverride, ProductEditorSave
from inventory_hub.product_consolidation_models import ProductCanonicalAlias
from inventory_hub.product_editor_types import EditorRowPatch, ProductEditorSaveRequest, ProductCardCreateRequest, navigation_url, safe_text
from inventory_hub.fifo_models import FifoLayer, FifoState
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, RemoteIdentity, load_identity_index
from inventory_hub.services.upgates import variant_attributes
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.new_card_tracking import add_new_cards
from inventory_hub.services.supplier_availability import project as supplier_availability_projection
from inventory_hub.services.stock_evidence import physical_stock_evidence
from inventory_hub.services.stock_tracking import confirmed_stock, current_layer
from inventory_hub.stock_tracking_models import StockTracking
from inventory_hub.services.item_units import definition_locked, definition_lock_condition
from inventory_hub.services.canonical_products import aliases_for, current_product_condition


class EditorError(Exception):
    def __init__(self, code, status=409, *, reasons=(), candidate_product_ids=()):
        self.code, self.status = code, status
        self.reasons, self.candidate_product_ids = list(reasons), list(candidate_product_ids)
        super().__init__(code)


def now():
    return datetime.now(timezone.utc)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _decimal(value):
    return format(value, "f") if isinstance(value, Decimal) else None if value is None else str(value)


def _fold(value):
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(char))


def _sql_fold(value):
    return func.translate(func.lower(value), "áäčďéěíĺľňóôŕřšťúůýž", "aacdeeillnoorrstuuyz")


def _image(value):
    if not isinstance(value, str) or len(value) > 2000 or any(ord(char) < 32 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password else None
    except ValueError:
        return None


def _navigation_url(value):
    try:
        return navigation_url(value)
    except (TypeError, ValueError):
        return None


def _description(value):
    try:
        value = safe_text(value, maximum=20000)
        return value if value and value.strip() else None
    except ValueError:
        return None


async def _warehouse(db, code, *, lock=False):
    if code is None:
        return None
    statement = select(Warehouse).where(Warehouse.code == code, Warehouse.is_active.is_(True))
    if lock:
        statement = statement.with_for_update(read=True)
    row = await db.scalar(statement.execution_options(populate_existing=True))
    if row is None:
        raise EditorError("product_editor_warehouse_missing", 404)
    return {"id": row.id, "code": row.code, "name": row.name}


async def options(db):
    shops = (await db.scalars(select(Shop).where(Shop.is_active.is_(True), Shop.platform == "upgates").order_by(Shop.code))).all()
    warehouses = (await db.scalars(select(Warehouse).where(Warehouse.is_active.is_(True)).order_by(Warehouse.code))).all()
    effective_brand = func.coalesce(ProductEditorOverride.data["common"]["brand"].astext, Product.brand)
    brands = (await db.scalars(select(effective_brand).select_from(Product).outerjoin(ProductEditorOverride,
        ProductEditorOverride.product_id == Product.id).where(effective_brand.is_not(None), effective_brand != "")
        .distinct().order_by(effective_brand))).all()
    return {"shops": [{"id": row.id, "code": row.code, "name": row.name} for row in shops],
            "warehouses": [{"id": row.id, "code": row.code, "name": row.name, "is_default": row.is_default} for row in warehouses],
            "brands": sorted({brand.strip().lower(): brand.strip() for brand in reversed(brands) if brand.strip()}.values(), key=str.casefold), "page_sizes": [25, 50, 100], "currency": "EUR", "price_basis": "incl_vat",
            "external_write_enabled": False}


# Extract only selected fields in SQL. A POS parent can have thousands of
# variants; its complete JSON and sibling images never leave PostgreSQL here.
OBSERVED_SQL = """
SELECT sp.id,
 substring(CASE WHEN link.value IS NOT NULL THEN link.value->>'name' ELSE
   coalesce(jsonb_path_query_first(leaf.value, '$.descriptions[*] ? (@.language == "sk").title') #>> '{}',
   jsonb_path_query_first(c.data, '$.descriptions[*] ? (@.language == "sk").title') #>> '{}') END, 1, 500) AS name,
 substring(coalesce(
   jsonb_path_query_first(CASE WHEN sp.is_variant THEN leaf.value ELSE c.data END,
     '$.descriptions[*] ? (@.language == "sk").long_description') #>> '{}',
   (CASE WHEN sp.is_variant THEN leaf.value ELSE c.data END)->>'description'), 1, 20000) AS description,
 CASE WHEN c.data->'active_yn' = 'false'::jsonb THEN false
      WHEN jsonb_typeof(coalesce(leaf.value->'active_yn', c.data->'active_yn')) = 'boolean'
      THEN (coalesce(leaf.value->'active_yn', c.data->'active_yn') #>> '{}')::boolean ELSE NULL END AS visible,
 substring(coalesce(jsonb_path_query_first(leaf.value, '$.images[*] ? (@.main_yn == true).url') #>> '{}',
   leaf.value #>> '{images,0,url}', leaf.value #>> '{image,url}',
   CASE WHEN jsonb_typeof(leaf.value->'image') = 'string' THEN leaf.value->>'image' END,
   jsonb_path_query_first(c.data, '$.images[*] ? (@.main_yn == true).url') #>> '{}',
   c.data #>> '{images,0,url}'), 1, 2001) AS image_url,
 coalesce(nullif(nullif(leaf.value->'parameters_new', 'null'::jsonb), '[]'::jsonb),
   nullif(leaf.value->'parameters', 'null'::jsonb), '[]'::jsonb) AS parameters,
 substring(CASE WHEN link.value IS NOT NULL THEN link.value->>'shop_url' ELSE
   coalesce(jsonb_path_query_first(leaf.value, '$.descriptions[*] ? (@.language == "sk").url') #>> '{}',
   jsonb_path_query_first(c.data, '$.descriptions[*] ? (@.language == "sk").url') #>> '{}',
   c.data #>> '{descriptions,0,url}', c.data->>'url') END, 1, 2001) AS shop_url,
 substring(CASE WHEN link.value IS NOT NULL THEN link.value->>'shop_admin_url' ELSE
   coalesce(leaf.value->>'admin_url', c.data->>'admin_url') END, 1, 2001) AS shop_admin_url
FROM shop_products sp
JOIN shop_product_content c ON c.shop_id = sp.shop_id
 AND c.external_code = CASE WHEN sp.is_variant THEN sp.parent_code ELSE sp.external_code END
LEFT JOIN LATERAL (SELECT jsonb_path_query_first(c.data, '$.variants[*] ? (@.code == $code)',
 jsonb_build_object('code', sp.external_code)) AS value) leaf ON sp.is_variant
LEFT JOIN LATERAL (SELECT c.data->'_hub_link_metadata'->
 ((CASE WHEN sp.is_variant THEN 'variant:' ELSE 'product:' END) || (CASE WHEN sp.is_variant THEN sp.external_variant_id ELSE sp.external_product_id END)) AS value) link
 ON link.value->>'external_id' = (CASE WHEN sp.is_variant THEN sp.external_variant_id ELSE sp.external_product_id END) AND link.value->'is_variant' = to_jsonb(sp.is_variant)
 AND link.value->>'code' = sp.external_code
 AND link.value->>'parent_code' = CASE WHEN sp.is_variant THEN sp.parent_code ELSE sp.external_code END
WHERE sp.product_id = ANY(:ids) AND sp.retired_at IS NULL
"""


def _make_row(facts, data, revision, warehouse, stock):
    common = {"name": facts["name"], "brand": facts["brand"], "internal_note": None, "image_url": facts["image_url"],
              "description": facts.get("description"), **data.get("common", {})}
    variant = {"sale_price_gross": None, "vat_rate": None, "note": None, "attributes": facts["attributes"], "eans": facts["eans"], "sku": facts["sku"], **data.get("variant", {})}
    warehouse_values = ({"code": warehouse["code"], "location": None, "min_quantity": facts.get("warehouse_min_quantity"),
                         **data.get("warehouses", {}).get(warehouse["code"], {})} if warehouse else None)
    shops = []
    for shop in facts["shops"]:
        overrides = {"name": None, "sale_price_gross": None, "visible": None, "shop_url": None, "shop_admin_url": None,
                     **data.get("shops", {}).get(shop["shop_code"], {})}
        effective = {"name": overrides["name"] if overrides["name"] is not None else common["name"],
                     "sale_price_gross": overrides["sale_price_gross"] if overrides["sale_price_gross"] is not None else variant["sale_price_gross"],
                     "visible": overrides["visible"] if overrides["visible"] is not None else shop["observed"]["visible"]}
        for key in ("shop_url", "shop_admin_url"):
            effective[key] = _navigation_url(overrides[key]) if overrides[key] is not None else _navigation_url(shop.get(key))
        desired = set()
        shop_overrides = data.get("shops", {}).get(shop["shop_code"], {})
        for key in ("name", "sale_price_gross", "visible"):
            if key in shop_overrides or key in data.get("common", {}) or key in data.get("variant", {}):
                desired.add(key)
        desired.update({"ean"} if "eans" in data.get("variant", {}) else set())
        desired.update({"attributes"} if "attributes" in data.get("variant", {}) else set())
        desired.update({"image_url"} if "image_url" in data.get("common", {}) else set())
        values = publication_values(common, variant, effective)
        receipts = data.get("published", {}).get(shop["shop_code"], {})
        published = sorted(key for key, receipt in receipts.items() if receipt.get("value") == values.get(key))
        shops.append({**shop, "shop_url": effective["shop_url"], "shop_admin_url": effective["shop_admin_url"],
                      "overrides": overrides, "effective": effective, "published_fields": published,
                      "state": ("published" if desired <= set(published) else "saved_unpublished") if desired else "inherited"})
    return {"id": facts["id"], "sku": facts["sku"], "is_active": facts["is_active"], "group": facts["group"],
            "canonical_product_id": facts.get("canonical_product_id", facts["id"]),
            "retired": facts.get("retired", False),
            "item_type": facts.get("item_type", "stock"), "stock_unit": facts.get("stock_unit", "pcs"),
            "item_definition_locked": facts.get("item_definition_locked", False),
            "supplier_linked": facts.get("supplier_linked", False),
            "attributes": variant["attributes"], "eans": facts["eans"], "supplier_codes": facts["supplier_codes"],
            "suppliers": facts.get("suppliers", []),
            "image_url": common["image_url"], "revision": revision,
            "snapshot_hash": _digest({"warehouse_code": warehouse["code"] if warehouse else None,
                                      "facts": {key: value for key, value in facts.items() if key != "supplier_availability"}}),
            "supplier_availability": facts.get("supplier_availability"),
            "availability_override": deepcopy(data.get("availability")),
            "common": common, "variant": variant, "warehouse": warehouse_values, "stock": stock,
            "shops": shops, "overrides": deepcopy(data), "_facts": facts, "_warehouse": warehouse}


def _public(row):
    return {key: value for key, value in row.items() if not key.startswith("_")}


def supplier_link_condition():
    """An explicit binding (even paused).

    A supplier SKU identifier alone is not a binding. This is a card filter,
    not an assertion that the supplier is currently orderable or in stock.
    """
    return exists(select(ProductSupplySource.id).where(ProductSupplySource.product_id == Product.id))


async def _rows(db, ids, warehouse):
    if not ids:
        return {}
    products = (await db.execute(select(Product.id, Product.sku, Product.name, Product.brand, Product.is_active,
        Product.item_type, Product.stock_unit,
        supplier_link_condition().label("supplier_linked"),
        ProductGroup.id.label("group_id"), ProductGroup.code.label("group_code"), ProductGroup.name.label("group_name"),
        func.substr(ProductGroup.main_image_url, 1, 2001).label("group_image"))
        .outerjoin(ProductGroup, Product.group_id == ProductGroup.id).where(Product.id.in_(ids)))).all()
    overrides = {row.product_id: row for row in (await db.scalars(select(ProductEditorOverride)
        .where(ProductEditorOverride.product_id.in_(ids)).execution_options(populate_existing=True))).all()}
    locked_definitions = set(await db.scalars(select(Product.id).where(Product.id.in_(ids), definition_lock_condition(Product.id))))
    identifiers = defaultdict(list)
    canonical_aliases = await aliases_for(db, ids)
    identity_ids = set(ids) | {old for old, keeper in canonical_aliases.items() if keeper in ids}
    for row, supplier_code in (await db.execute(select(ProductIdentifier, Supplier.code).outerjoin(Supplier,
            ProductIdentifier.supplier_id == Supplier.id).where(ProductIdentifier.product_id.in_(identity_ids))
            .order_by(ProductIdentifier.is_primary.desc(), ProductIdentifier.id))).all():
        identifiers[row.product_id].append((row, supplier_code))
        keeper = canonical_aliases.get(row.product_id)
        if keeper in ids:
            identifiers[keeper].append((row, supplier_code))
    attributes = defaultdict(list)
    for row in (await db.scalars(select(ProductVariantAttribute).where(ProductVariantAttribute.product_id.in_(ids))
            .order_by(ProductVariantAttribute.display_order, ProductVariantAttribute.attribute_name))).all():
        attributes[row.product_id].append({"name": row.attribute_name, "value": row.attribute_value})
    shops = (await db.scalars(select(Shop).where(Shop.is_active.is_(True), Shop.platform == "upgates").order_by(Shop.code))).all()
    mappings = defaultdict(lambda: defaultdict(list))
    for row in (await db.scalars(select(ShopProduct).where(ShopProduct.product_id.in_(ids),
            ShopProduct.retired_at.is_(None)).order_by(ShopProduct.id))).all():
        mappings[row.product_id][row.shop_id].append(row)
        if row.shared_stock:
            locked_definitions.add(row.product_id)
    observed = {row["id"]: row for row in (await db.execute(text(OBSERVED_SQL), {"ids": list(ids)})).mappings().all()}
    sources = defaultdict(list)
    source_active = ProductSupplySource.is_active & SupplierProduct.is_active & Supplier.is_active
    supplier_query = select(Product.id.label("product_id"), Supplier.id.label("supplier_id"),
        Supplier.code.label("supplier_code"), Supplier.name.label("supplier_name"),
        SupplierProduct.id.label("supplier_product_id"), SupplierProduct.supplier_sku,
        ProductSupplySource.is_primary, source_active.label("is_active"),
        func.substr(SupplierProduct.attributes["catalog"]["url"].astext, 1, 2001).label("product_url"),
        func.substr(SupplierProduct.description, 1, 20000).label("description"),
        func.substr(func.coalesce(SupplierProduct.images[0]["url"].astext, SupplierProduct.images[0].astext), 1, 2001).label("image_url"),
        SupplierProduct.attributes["catalog"]["variant_attributes"].label("attributes")).select_from(Product)
    supplier_query = supplier_query.join(ProductSupplySource, ProductSupplySource.product_id == Product.id).join(
        SupplierProduct, SupplierProduct.id == ProductSupplySource.supplier_product_id).join(Supplier, SupplierProduct.supplier_id == Supplier.id)
    for source in (await db.execute(supplier_query.where(Product.id.in_(ids))
            .order_by(source_active.desc(), ProductSupplySource.is_primary.desc(), ProductSupplySource.priority,
                      Supplier.code, SupplierProduct.supplier_sku))).mappings().all():
        sources[source["product_id"]].append(dict(source))
    supplier_availability = await supplier_availability_projection(db, ids)
    balances, fifo_states, fifo_values, tracking = {}, set(), {}, {}
    if warehouse:
        tracking = {row.product_id: row for row in (await db.scalars(select(StockTracking).where(
            StockTracking.product_id.in_(ids), StockTracking.warehouse_id == warehouse["id"]))).all()}
        evidence = physical_stock_evidence()
        for balance, verified in (await db.execute(select(StockBalance, evidence).where(StockBalance.product_id.in_(ids),
                StockBalance.warehouse_id == warehouse["id"]))).all():
            balances[balance.product_id] = (balance, verified)
        fifo_states = set(await db.scalars(select(FifoState.product_id).where(FifoState.product_id.in_(ids),
            FifoState.warehouse_id == warehouse["id"])))
        if fifo_states:
            remaining = FifoLayer.quantity_remaining
            sums = select(FifoLayer.product_id,
                func.sum(remaining).label("quantity"),
                func.sum(case((FifoLayer.stock_status == "quarantine", remaining), else_=0)).label("quarantine"),
                func.sum(case((FifoLayer.cost_status == "known", func.round(remaining * FifoLayer.unit_cost, 4)), else_=0)).label("known_value"),
                func.sum(case((FifoLayer.cost_status == "provisional", func.round(remaining * FifoLayer.unit_cost, 4)), else_=0)).label("provisional_value"),
                func.sum(case((FifoLayer.cost_status == "unknown", remaining), else_=0)).label("unknown_qty"),
                func.sum(case((FifoLayer.cost_status == "provisional", remaining), else_=0)).label("provisional_qty"))
            fifo_values = {row.product_id: row for row in (await db.execute(sums.where(current_layer(), FifoLayer.product_id.in_(fifo_states),
                FifoLayer.warehouse_id == warehouse["id"]).group_by(FifoLayer.product_id))).all()}
    result = {}
    for product in products:
        group = SimpleNamespace(id=product.group_id, code=product.group_code, name=product.group_name,
                                main_image_url=product.group_image) if product.group_id else None
        codes = {(code, identifier.value) for identifier, code in identifiers[product.id]
                 if str(getattr(identifier.identifier_type, "value", identifier.identifier_type)) == "supplier_sku"}
        codes.update((source["supplier_code"], source["supplier_sku"]) for source in sources[product.id])
        shop_values, image_urls, descriptions = [], [], []
        fallback_attributes = []
        for shop in shops:
            sale_mappings = mappings[product.id].get(shop.id, [])
            shared = len(sale_mappings) > 1 or any(value.shared_stock for value in sale_mappings)
            # The ordinary merchandising editor has one desired price/EAN per
            # card and shop. Do not let the last pack variant silently win.
            mapping = sale_mappings[0] if len(sale_mappings) == 1 and not shared else None
            raw = observed.get(mapping.id, {}) if mapping else {}
            image_urls.append(raw.get("image_url"))
            descriptions.append(raw.get("description"))
            if not fallback_attributes and mapping and mapping.is_variant:
                fallback_attributes = variant_attributes({"parameters": raw.get("parameters")})
            shop_values.append({"shop_code": shop.code, "mapped": any(value.is_listed for value in sale_mappings),
                **({"shared_stock": True, "sale_mappings": [{"id": value.id, "code": value.external_code,
                    "external_product_id": value.external_product_id, "external_variant_id": value.external_variant_id,
                    "parent_code": value.parent_code, "is_variant": value.is_variant,
                    "shop_url": _navigation_url(observed.get(value.id, {}).get("shop_url")),
                    "shop_admin_url": _navigation_url(observed.get(value.id, {}).get("shop_admin_url")),
                    "sale_to_stock_factor": _decimal(value.sale_to_stock_factor), "is_listed": value.is_listed}
                    for value in sale_mappings]} if shared else {}),
                "mapping": {"id": mapping.id, "external_id": mapping.native_id, "code": mapping.external_code,
                    "external_product_id": mapping.external_product_id, "external_variant_id": mapping.external_variant_id,
                    "variant_code": mapping.external_code if mapping.is_variant else None, "parent_code": mapping.parent_code, "is_variant": mapping.is_variant} if mapping else None,
                "shop_url": _navigation_url(raw.get("shop_url")), "shop_admin_url": _navigation_url(raw.get("shop_admin_url")),
                "observed": {"name": raw.get("name"), "price": _decimal(mapping.shop_price) if mapping else None,
                             "price_basis": "unknown", "visible": raw.get("visible")}})
        if group:
            image_urls.append(group.main_image_url)
        image_urls.extend(source["image_url"] for source in sources[product.id])
        for source in sources[product.id]:
            attrs = source["attributes"]
            if not fallback_attributes and isinstance(attrs, list):
                fallback_attributes = variant_attributes({"parameters": attrs})
        # Prefer an active, explicitly bound supplier (primary, then priority).
        # The shop fallback is only the exact leaf/standalone, never its POS
        # parent or a sibling. A manual common.description always wins later.
        descriptions = [source["description"] for source in sources[product.id] if source["is_active"]] + descriptions
        balance, verified = balances.get(product.id, (None, False))
        minimum = (str(int(balance.min_quantity)) if balance.min_quantity == balance.min_quantity.to_integral_value()
                   else _decimal(balance.min_quantity)) if balance is not None else None
        facts = {"id": product.id, "sku": product.sku, "name": product.name, "brand": product.brand,
            "canonical_product_id": canonical_aliases.get(product.id, product.id),
            "retired": product.id in canonical_aliases,
            "item_type": product.item_type, "stock_unit": product.stock_unit,
            "item_definition_locked": product.id in locked_definitions,
            "is_active": product.is_active, "supplier_linked": product.supplier_linked,
            "group": {"id": group.id, "code": group.code, "name": group.name} if group else None,
            "attributes": attributes[product.id] or fallback_attributes, "eans": list(dict.fromkeys(
                identifier.value for identifier, _ in identifiers[product.id]
                if str(getattr(identifier.identifier_type, "value", identifier.identifier_type)) in ("ean", "upc", "unverified_barcode"))),
            "supplier_codes": [{"supplier_code": supplier, "code": sku} for supplier, sku in sorted(codes, key=lambda item: (item[0] or "", item[1]))],
            "suppliers": [{**{key: source[key] for key in ("supplier_id", "supplier_code", "supplier_name",
                "supplier_product_id", "supplier_sku", "is_primary", "is_active")},
                "product_url": _navigation_url(source["product_url"])} for source in sources[product.id]],
            "description": next((value for candidate in descriptions if (value := _description(candidate)) is not None), None),
            "shops": shop_values, "warehouse_min_quantity": minimum,
            "supplier_availability": supplier_availability.get(product.id),
            "image_url": next((url for value in image_urls if (url := _image(value))), None)}
        stock = {"known": False, "qty_on_hand": None, "qty_reserved": None, "qty_quarantined": None,
                 "qty_available": None, "avg_cost": None, "total_value": None, "valuation_complete": False,
                 "known_value": None, "provisional_value": None, "unknown_qty": None, "provisional_qty": None}
        if product.item_type == "stock" and balance is not None and verified:
            quarantine = getattr(balance, "qty_quarantined", Decimal("0"))
            layer = fifo_values.get(product.id)
            complete = balance.avg_cost is not None and balance.total_value is not None
            known_value, provisional_value, unknown_qty, provisional_qty = balance.total_value, Decimal("0"), Decimal("0"), Decimal("0")
            if product.id in fifo_states:
                known_value = layer.known_value if layer else Decimal("0")
                provisional_value = layer.provisional_value if layer else Decimal("0")
                unknown_qty = layer.unknown_qty if layer else Decimal("0")
                provisional_qty = layer.provisional_qty if layer else Decimal("0")
                complete = (complete and unknown_qty == 0 and provisional_qty == 0
                    and (layer.quantity if layer else 0) == balance.qty_on_hand
                    and (layer.quarantine if layer else 0) == quarantine)
            stock = {"known": True, "qty_on_hand": _decimal(balance.qty_on_hand), "qty_reserved": _decimal(balance.qty_reserved),
                     "qty_quarantined": _decimal(quarantine), "qty_available": _decimal(balance.qty_on_hand - balance.qty_reserved - quarantine),
                     "avg_cost": _decimal(balance.avg_cost) if complete else None,
                     "total_value": _decimal(balance.total_value) if complete else None, "valuation_complete": complete,
                     "known_value": _decimal(known_value), "provisional_value": _decimal(provisional_value),
                     "unknown_qty": _decimal(unknown_qty), "provisional_qty": _decimal(provisional_qty)}
        stock["tracking_status"] = "confirmed" if verified else "unconfirmed" if warehouse else "no_warehouse"
        stock["managed"] = product.item_type == "stock"
        if product.item_type == "service":
            stock["tracking_status"] = "not_applicable"
        stock["started_at"] = tracking[product.id].started_at.isoformat() if product.id in tracking else None
        override = overrides.get(product.id)
        result[product.id] = _make_row(facts, override.data if override else {}, override.revision if override else 0, warehouse, stock)
    return result


async def list_products(db, q="", brand=None, shop_code=None, warehouse_code=None, page=1, page_size=50, sort="group_sku", direction="asc", stock_scope="all", activity="all", supplier_link="all", availability_override="all"):
    if availability_override not in ("all", "manual", "automatic"):
        raise EditorError("product_editor_invalid_request", 422)
    if activity not in ("all", "active", "inactive") or supplier_link not in ("all", "linked", "unlinked"):
        raise EditorError("product_editor_invalid_request", 422)
    if stock_scope not in ("all", "confirmed", "unconfirmed", "in_stock"):
        raise EditorError("product_editor_invalid_request", 422)
    if page < 1 or page_size not in (25, 50, 100) or sort not in ("group_sku", "sku", "name") or direction not in ("asc", "desc"):
        raise EditorError("product_editor_invalid_request", 422)
    warehouse = await _warehouse(db, warehouse_code)
    name = func.coalesce(ProductEditorOverride.data["common"]["name"].astext, Product.name)
    effective_brand = func.coalesce(ProductEditorOverride.data["common"]["brand"].astext, Product.brand)
    statement = select(Product.id).outerjoin(ProductEditorOverride, ProductEditorOverride.product_id == Product.id)
    statement = statement.outerjoin(ProductGroup, ProductGroup.id == Product.group_id)
    statement = statement.where(current_product_condition())
    if availability_override != "all":
        manual = func.coalesce(ProductEditorOverride.data.has_key("availability"), False)
        statement = statement.where(manual if availability_override == "manual" else ~manual)
    if activity != "all":
        statement = statement.where(Product.is_active.is_(activity == "active"))
    if supplier_link != "all":
        linked = supplier_link_condition()
        statement = statement.where(linked if supplier_link == "linked" else ~linked)
    if q:
        pattern = "%" + _fold(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        # Keep supplier-code matching independent of the outer product row.
        # A correlated OR/EXISTS can rescan the entire supplier catalog for
        # every nonmatching product, for both COUNT and the requested page.
        supplier_code_match = _sql_fold(SupplierProduct.supplier_sku).like(pattern, escape="\\")
        matching_linked_products = select(ProductSupplySource.product_id).join(SupplierProduct,
            SupplierProduct.id == ProductSupplySource.supplier_product_id).where(supplier_code_match)
        supplier_match = Product.id.in_(matching_linked_products)
        matching_identifiers = select(func.coalesce(ProductCanonicalAlias.canonical_product_id,
            ProductIdentifier.product_id)).select_from(ProductIdentifier).outerjoin(ProductCanonicalAlias,
            ProductCanonicalAlias.retired_product_id == ProductIdentifier.product_id).where(
                _sql_fold(ProductIdentifier.value).like(pattern, escape="\\"))
        identifier_match = Product.id.in_(matching_identifiers)
        former_skus = select(Product.id).where(_sql_fold(Product.sku).like(pattern, escape="\\")).correlate(None)
        former_sku_match = Product.id.in_(select(ProductCanonicalAlias.canonical_product_id).where(
            ProductCanonicalAlias.retired_product_id.in_(former_skus)))
        statement = statement.where(or_(_sql_fold(Product.sku).like(pattern, escape="\\"), _sql_fold(name).like(pattern, escape="\\"),
                                       identifier_match, supplier_match, former_sku_match))
    if brand is not None:
        statement = statement.where(func.lower(func.trim(effective_brand)) == brand.strip().lower())
    if shop_code:
        statement = statement.where(exists(select(ShopProduct.id).join(Shop, ShopProduct.shop_id == Shop.id)
            .where(ShopProduct.product_id == Product.id, Shop.code == shop_code, ShopProduct.is_listed.is_(True))))
    if stock_scope != "all":
        tracked = select(StockBalance.product_id).where(confirmed_stock())
        if warehouse:
            tracked = tracked.where(StockBalance.warehouse_id == warehouse["id"])
        if stock_scope == "in_stock":
            tracked = tracked.where(StockBalance.qty_on_hand > 0)
        condition = Product.id.in_(tracked)
        statement = statement.where(~condition if stock_scope == "unconfirmed" else condition)
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    natural = func.product_editor_natural_key
    if sort == "group_sku":
        # Sort canonical variant axes before pagination. Shop parent membership,
        # including the POS umbrella, is never used as a product family.
        attribute_name = _sql_fold(func.trim(ProductVariantAttribute.attribute_name))
        axes = select(ProductVariantAttribute.product_id,
            func.min(case((attribute_name.in_(("farba", "barva", "color", "colour")), ProductVariantAttribute.attribute_value))).label("color"),
            func.min(case((attribute_name.in_(("velkost", "velikost", "size")), ProductVariantAttribute.attribute_value))).label("size"),
            func.string_agg(ProductVariantAttribute.attribute_value, aggregate_order_by(literal(" "),
                ProductVariantAttribute.display_order, ProductVariantAttribute.attribute_name)).label("attributes"))
        axes = axes.group_by(ProductVariantAttribute.product_id).subquery()
        statement = statement.outerjoin(axes, axes.c.product_id == Product.id)
        color, size = axes.c.color, axes.c.size
        normalized_size = func.upper(func.trim(size))
        size_rank = case(
            (normalized_size.in_(("XXXS", "3XS")), 0), (normalized_size.in_(("XXS", "2XS")), 1),
            (normalized_size == "XS", 2), (normalized_size == "S", 3), (normalized_size == "M", 4),
            (normalized_size == "L", 5), (normalized_size == "XL", 6),
            (normalized_size.in_(("XXL", "2XL")), 7), (normalized_size.in_(("XXXL", "3XL")), 8),
            (normalized_size.in_(("XXXXL", "4XL")), 9), (normalized_size.in_(("XXXXXL", "5XL")), 10), else_=100)
        keys = [natural(func.coalesce(ProductGroup.name, name)), func.coalesce(ProductGroup.id, -Product.id),
                natural(color), size_rank, natural(size), natural(axes.c.attributes), natural(Product.sku), Product.id]
    else:
        keys = [natural(Product.sku if sort == "sku" else name), Product.id]
    ids = (await db.scalars(statement.order_by(*(key.desc() if direction == "desc" else key.asc() for key in keys))
                            .offset((page - 1) * page_size).limit(page_size))).all()
    rows = await _rows(db, ids, warehouse)
    return {"items": [_public(rows[identifier]) for identifier in ids], "total": total, "page": page, "page_size": page_size,
            "warehouse": warehouse, "currency": "EUR", "price_basis": "incl_vat", "external_write_enabled": False}


async def detail(db, product_id, warehouse_code=None):
    """Exact-ID snapshot also used by writers; never redirect a retired owner."""
    warehouse = await _warehouse(db, warehouse_code)
    row = (await _rows(db, [product_id], warehouse)).get(product_id)
    if row is None:
        raise EditorError("product_editor_product_missing", 404)
    audit = (await db.scalars(select(ProductEditorAudit).where(ProductEditorAudit.product_id == product_id)
                            .order_by(ProductEditorAudit.id.desc()).limit(20))).all()
    return {**_public(row), "warehouse_context": warehouse,
        "audit": [{"id": item.id, "request_id": item.request_id, "revision": item.revision,
        "before": item.before_data, "after": item.after_data, "created_at": item.created_at.isoformat()} for item in audit]}


async def card_detail(db, product_id, warehouse_code=None):
    """Read-only card navigation; canonical aliases are one-hop by DB guard."""
    aliases = await aliases_for(db, [product_id])
    return await detail(db, aliases.get(product_id, product_id), warehouse_code)


async def detail_by_sku(db, sku, warehouse_code=None):
    """Resolve only exact current/historical Hub SKUs, not fuzzy catalog hits.

    Supplier SKUs, EANs and shop codes have their own scopes and must not be
    treated as global Hub aliases. Conflicting exact claims fail visibly.
    """
    try:
        safe_text(sku, maximum=100, blank=False)
        if not isinstance(sku, str) or sku != sku.strip():
            raise ValueError("Invalid SKU")
    except ValueError:
        raise EditorError("product_editor_invalid_request", 422) from None
    owners = set(await db.scalars(select(Product.id).where(Product.sku == sku).union(
        select(ProductIdentifier.product_id).where(ProductIdentifier.identifier_type == "internal_sku",
                                                   ProductIdentifier.value == sku))))
    aliases = await aliases_for(db, owners)
    current_ids = {aliases.get(owner, owner) for owner in owners}
    if not current_ids:
        raise EditorError("product_editor_product_missing", 404)
    if len(current_ids) != 1:
        raise EditorError("product_editor_product_ambiguous", 409, candidate_product_ids=sorted(current_ids))
    return await detail(db, current_ids.pop(), warehouse_code)


async def effective(db, product_ids, warehouse_code=None):
    """Bounded display integration: manual values override imported facts, never mutate them."""
    if len(product_ids) > 100:
        raise EditorError("product_editor_invalid_request", 422)
    rows = await _rows(db, list(product_ids), await _warehouse(db, warehouse_code))
    return {identifier: _public(row) for identifier, row in rows.items()}


async def effective_names(db, product_ids=None):
    """Lightweight display overrides, including legacy unpaged stock lists."""
    if product_ids is not None and not product_ids:
        return {}
    statement = select(ProductEditorOverride.product_id, ProductEditorOverride.data["common"]["name"].astext,
                       ProductEditorOverride.data["common"]["brand"].astext)
    if product_ids is not None:
        statement = statement.where(ProductEditorOverride.product_id.in_(product_ids))
    return {identifier: {key: value for key, value in (("name", name), ("brand", brand)) if value is not None}
            for identifier, name, brand in (await db.execute(statement)).all()}


def _apply_patch(data, patch, warehouse_code):
    result = deepcopy(data)
    def merge(container, changes):
        for key, value in changes.items():
            if value is None:
                container.pop(key, None)
            else:
                container[key] = value
    for scope in ("common", "variant"):
        value = getattr(patch, scope)
        if value is not None:
            merge(result.setdefault(scope, {}), value.model_dump(exclude_unset=True, exclude={"sku"} if scope == "variant" else set()))
    if patch.warehouse is not None:
        merge(result.setdefault("warehouses", {}).setdefault(warehouse_code, {}), patch.warehouse.model_dump(exclude_unset=True))
    for shop, changes in (patch.shops or {}).items():
        merge(result.setdefault("shops", {}).setdefault(shop, {}), changes.model_dump(exclude_unset=True))
    # Empty override scopes are inheritance, including after an explicit reset.
    for scope in ("warehouses", "shops"):
        if scope in result:
            result[scope] = {key: value for key, value in result[scope].items() if value}
    return {key: value for key, value in result.items() if value}


def _audit_values(row):
    return {key: deepcopy(row[key]) for key in ("is_active", "item_type", "stock_unit", "sku", "eans", "attributes", "image_url", "common", "variant", "warehouse", "shops", "overrides", "snapshot_hash")}


async def create_card(db, payload: ProductCardCreateRequest, *, actor="manual-card", commit=True):
    """Resolve a reviewed local identity without posting receipts or creating listings."""
    from inventory_hub.services.sku_policy import preview_sku, record_sku_identity, SkuPolicyError
    from inventory_hub.services.supplier_links import bind_explicit_supplier_source
    from inventory_hub.services.supplier_availability_source import AvailabilityError
    identifier = str(payload.request_id)
    serialized = payload.model_dump(mode="json")
    # Old pending requests did not send item metadata. Their original UUID and
    # body still recover the same saved result after this additive API change.
    for field in ("item_type", "stock_unit"):
        if field not in payload.model_fields_set:
            serialized.pop(field, None)
    digest = _digest({"operation": "create_card", **serialized})
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(_digest(["product-editor", identifier])[:15], 16)})
    old = await db.get(ProductEditorSave, identifier)
    if old:
        if old.input_hash != digest:
            raise EditorError("product_editor_request_reused")
        return old.result
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    if payload.sku_identity is not None:
        resolution = await preview_sku(db, payload.sku_identity, barcodes=payload.eans,
            supplier_id=payload.supplier_id, supplier_sku=payload.supplier_sku or "", item_type=payload.item_type)
        if resolution["status"] not in ("new", "existing"):
            raise EditorError("sku_identity_required" if resolution["status"] == "blocked" else "sku_identity_conflict",
                reasons=resolution["reasons"], candidate_product_ids=resolution["candidate_product_ids"])
        product_id, sku = resolution.get("product_id"), resolution.get("sku")
        if payload.sku is not None and payload.sku != sku:
            raise EditorError("sku_proposal_changed", reasons=["sku_proposal_changed"])
    else:
        identity = RemoteIdentity(0, payload.sku or "", barcodes=tuple(payload.eans),
            supplier_id=payload.supplier_id, supplier_sku=payload.supplier_sku or "")
        index = await load_identity_index(db, 0, [identity], local=True)
        resolution = index.resolve(identity)
        if resolution.status == "conflict":
            raise EditorError("product_editor_identity_conflict", reasons=resolution.reasons,
                candidate_product_ids=resolution.candidate_product_ids)
        product_id = resolution.product_id
        if product_id is None:
            raise EditorError("sku_identity_required", reasons=["sku_identity_required"])
        sku = index.products[product_id].sku
    created = product_id is None
    product = await db.get(Product, product_id) if product_id is not None else None
    before = (await _rows(db, [product_id], None))[product_id] if product_id is not None else None
    if not created and any(field in payload.model_fields_set and getattr(product, field) != getattr(payload, field)
            for field in ("item_type", "stock_unit")):
        raise EditorError("item_definition_mismatch", reasons=["item_definition_mismatch"])
    if created:
        if not payload.name:
            raise EditorError("product_editor_name_required", 422)
        product = Product(sku=sku, name=payload.name, brand=payload.sku_identity.brand if payload.sku_identity else None,
            item_type=payload.item_type, stock_unit=payload.stock_unit,
            is_active=True, created_from_source="manual:sku-policy")
        await add_new_cards(db, [product])
        db.add(ProductEditorOverride(product_id=product.id, revision=1, data={}))
    try:
        if payload.sku_identity is not None:
            await record_sku_identity(db, product, payload.sku_identity, actor=actor)
        identifier_service = ProductIdentifierService(db)
        primary_set = bool(await identifier_service.get_primary_barcode(product.id))
        for ean in payload.eans:
            kind = identifier_service.classify_barcode(ean)
            if not await db.scalar(select(ProductIdentifier.id).where(ProductIdentifier.product_id == product.id,
                    ProductIdentifier.value == ean, ProductIdentifier.identifier_type == kind)):
                await identifier_service.add_identifier(product.id, ean, kind, is_primary=not primary_set,
                    notes="Reviewed manual card identity")
                primary_set = True
        if payload.supplier_id is not None and payload.supplier_sku:
            await bind_explicit_supplier_source(db, product.id, payload.supplier_id, payload.supplier_sku,
                barcodes=payload.eans, brand=payload.sku_identity.brand if payload.sku_identity else None, actor=actor)
    except SkuPolicyError as error:
        raise EditorError(error.code, error.status, reasons=error.reasons,
            candidate_product_ids=error.candidate_product_ids) from None
    except AvailabilityError as error:
        raise EditorError(error.code, error.status, reasons=[error.code]) from None
    except IntegrityError:
        raise EditorError("product_editor_identity_conflict") from None
    if created:
        product.is_active = payload.is_active
    else:
        # A reused card can gain identifiers/source proof; invalidate open editor
        # revisions and retain a valid audit revision even for an imported card.
        override = await db.get(ProductEditorOverride, product.id)
        if override is None:
            db.add(ProductEditorOverride(product_id=product.id, revision=1, data={}))
        else:
            override.revision += 1
            override.updated_at = now()
    await db.flush()
    row = (await _rows(db, [product.id], None))[product.id]
    result = {"request_id": identifier, "status": "completed", "external_write_enabled": False,
              "created": created, "reused": not created,
              "results": [{"product_id": product.id, "status": "saved", "row": _public(row), "errors": []}]}
    db.add(ProductEditorSave(request_id=identifier, input_hash=digest, result=result))
    await db.flush()
    db.add(ProductEditorAudit(request_id=identifier, product_id=product.id, revision=row["revision"],
                             before_data=_audit_values(before) if before else {}, after_data=_audit_values(row)))
    if commit:
        await db.commit()
    return result


async def get_save(db, request_id):
    try:
        identifier = str(UUID(str(request_id)))
    except ValueError:
        raise EditorError("product_editor_save_missing", 404) from None
    row = await db.get(ProductEditorSave, identifier)
    if row is None:
        raise EditorError("product_editor_save_missing", 404)
    return row.result


async def save(db, payload: ProductEditorSaveRequest):
    identifier = str(payload.request_id)
    serialized = payload.model_dump(mode="json")
    if len(json.dumps(serialized, ensure_ascii=True)) > 1_000_000:
        raise EditorError("product_editor_invalid_request", 422)
    digest = _digest(serialized)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(_digest(["product-editor", identifier])[:15], 16)})
    old = await db.get(ProductEditorSave, identifier)
    if old:
        if old.input_hash != digest:
            raise EditorError("product_editor_request_reused")
        return old.result
    # Imported product and mapping writers already use this identity lock.
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    warehouse = await _warehouse(db, payload.warehouse_code, lock=True)
    ids = [item.get("product_id") for item in payload.changes if type(item.get("product_id")) is int and item["product_id"] > 0]
    duplicates = {key for key, count in Counter(ids).items() if count > 1}
    await db.scalars(select(Product.id).where(Product.id.in_(ids)).order_by(Product.id).with_for_update())
    from inventory_hub.services.canonical_products import aliases_for
    canonical_aliases = await aliases_for(db, ids)
    await db.scalars(select(ShopProduct).where(ShopProduct.product_id.in_(ids)).order_by(ShopProduct.id).with_for_update(read=True))
    await db.scalars(select(ShopProductContent.id).where(exists(select(ShopProduct.id).where(ShopProduct.product_id.in_(ids),
        ShopProduct.shop_id == ShopProductContent.shop_id,
        func.coalesce(ShopProduct.parent_code, ShopProduct.external_code) == ShopProductContent.external_code)))
        .order_by(ShopProductContent.id).with_for_update(read=True))
    rows = await _rows(db, ids, warehouse)
    shops = set(await db.scalars(select(Shop.code).where(Shop.is_active.is_(True), Shop.platform == "upgates")))
    request = ProductEditorSave(request_id=identifier, input_hash=digest, result={})
    db.add(request)
    await db.flush()
    results = []
    for raw in payload.changes:
        product_id = raw.get("product_id") if type(raw.get("product_id")) is int else None
        def error(status, code, row=None):
            return {"product_id": product_id, "status": status, "errors": [{"code": code}],
                    **({"row": _public(row)} if row else {})}
        try:
            patch = EditorRowPatch.model_validate(raw)
        except ValidationError as invalid:
            response = error("invalid", "product_editor_invalid_value")
            allowed = {"product_id", "expected_revision", "snapshot_hash", "is_active", "item_type", "stock_unit", "common", "variant", "warehouse", "shops",
                       "name", "brand", "internal_note", "description", "sale_price_gross", "vat_rate", "note", "location", "min_quantity", "visible", "image_url", "shop_url", "shop_admin_url", "eans", "attributes", "sku", "value"} | shops
            response["errors"] = [{"code": "product_editor_invalid_value", **({"field": ".".join(item["loc"])}
                if item["loc"] and all(isinstance(part, str) and part in allowed for part in item["loc"]) else {})}
                for item in invalid.errors(include_input=False)]
            results.append(response)
            continue
        if product_id in duplicates:
            results.append(error("invalid", "product_editor_duplicate_product"))
            continue
        if product_id in canonical_aliases:
            response = error('conflict', 'product_retired')
            response['canonical_product_id'] = canonical_aliases[product_id]
            results.append(response)
            continue
        row = rows.get(product_id)
        if row is None:
            results.append(error("missing", "product_editor_product_missing"))
            continue
        if patch.expected_revision != row["revision"] or patch.snapshot_hash != row["snapshot_hash"]:
            results.append(error("conflict", "product_editor_changed", row))
            continue
        if patch.warehouse is not None and warehouse is None:
            results.append(error("invalid", "product_editor_warehouse_required"))
            continue
        if set(patch.shops or {}) - shops:
            results.append(error("invalid", "product_editor_shop_missing"))
            continue
        changed = _apply_patch(row["overrides"], patch, payload.warehouse_code)
        activity_changed = patch.is_active is not None and patch.is_active != row["is_active"]
        definition_changes = {field: getattr(patch, field) for field in ("item_type", "stock_unit")
            if getattr(patch, field) is not None and getattr(patch, field) != row[field]}
        identity_fields = patch.variant.model_fields_set & {"eans", "sku"} if patch.variant else set()
        identity_changed = bool(identity_fields and any(getattr(patch.variant, field) is not None
            and getattr(patch.variant, field) != row[field] for field in identity_fields))
        if (identity_changed or definition_changes) and product_id in canonical_aliases.values():
            # Preserved historical identifiers are effective current evidence.
            # V1 does not offer an editor path that could silently remove them.
            results.append(error('conflict', 'canonical_identity_requires_review'))
            continue
        if changed == row["overrides"] and not identity_changed and not activity_changed and not definition_changes:
            results.append({"product_id": product_id, "status": "saved", "row": _public(row), "errors": []})
            continue
        try:
            async with db.begin_nested():
                if definition_changes:
                    if row["item_definition_locked"] or await definition_locked(db, product_id):
                        raise EditorError("item_definition_locked")
                    product = await db.get(Product, product_id)
                    for field, value in definition_changes.items():
                        setattr(product, field, value)
                if activity_changed:
                    product = await db.get(Product, product_id)
                    product.is_active = patch.is_active
                if identity_changed:
                    await _edit_identity(db, product_id, patch.variant, row)
                override = await db.get(ProductEditorOverride, product_id)
                revision = row["revision"] + 1
                if override is None:
                    override = ProductEditorOverride(product_id=product_id, revision=revision, data=changed, updated_at=now())
                    db.add(override)
                else:
                    override.revision, override.data, override.updated_at = revision, changed, now()
                facts = deepcopy(row["_facts"])
                facts.update(definition_changes)
                if activity_changed:
                    facts["is_active"] = patch.is_active
                if identity_changed:
                    for field in identity_fields:
                        if getattr(patch.variant, field) is not None:
                            facts[field] = getattr(patch.variant, field)
                saved_stock = deepcopy(row["stock"])
                if "item_type" in definition_changes:
                    saved_stock["managed"] = definition_changes["item_type"] == "stock"
                    saved_stock["tracking_status"] = ("unconfirmed" if warehouse else "no_warehouse") if saved_stock["managed"] else "not_applicable"
                saved = _make_row(facts, changed, revision, warehouse, saved_stock)
                db.add(ProductEditorAudit(request_id=identifier, product_id=product_id, revision=revision,
                    before_data=_audit_values(row), after_data=_audit_values(saved)))
                await db.flush()
            results.append({"product_id": product_id, "status": "saved", "row": _public(saved), "errors": []})
        except EditorError as invalid:
            results.append(error("invalid", invalid.code))
        except IntegrityError:
            results.append(error("invalid", "product_editor_identity_conflict" if identity_changed else "product_editor_save_failed"))
    request.result = {"request_id": identifier, "status": "completed", "results": results, "external_write_enabled": False}
    await db.flush()
    response = request.result
    await db.commit()
    return response


async def _edit_identity(db, product_id, patch, row):
    """Caller holds the shared identity lock and per-product lock; audit is atomic."""
    if patch.sku is not None and patch.sku != row["sku"]:
        if any(shop.get("mapping") or shop.get("shared_stock") for shop in row["shops"]):
            raise EditorError("product_editor_mapped_sku_rename")
        from inventory_hub.sku_policy_models import ProductSkuIdentity
        if await db.scalar(select(ProductSkuIdentity.id).where(ProductSkuIdentity.product_id == product_id)):
            raise EditorError("sku_registered_rename_blocked")
        if (await db.scalar(select(Product.id).where(Product.sku == patch.sku, Product.id != product_id))
                or await db.scalar(select(ProductIdentifier.id).where(ProductIdentifier.value == patch.sku, ProductIdentifier.product_id != product_id))):
            raise EditorError("product_editor_identity_conflict")
        product = await db.get(Product, product_id)
        product.sku = patch.sku
    if patch.eans is not None and patch.eans != row["eans"]:
        if await db.scalar(select(ProductIdentifier.id).where(ProductIdentifier.value.in_(patch.eans),
                ProductIdentifier.product_id != product_id)):
            raise EditorError("product_editor_identity_conflict")
        await db.execute(delete(ProductIdentifier).where(ProductIdentifier.product_id == product_id,
            ProductIdentifier.identifier_type.in_(ProductIdentifierService.BARCODE_TYPES)))
        for index, code in enumerate(patch.eans):
            db.add(ProductIdentifier(product_id=product_id, value=code,
                identifier_type=ProductIdentifierService.classify_barcode(code), is_primary=index == 0))
        await db.flush()


def publication_values(common, variant, effective):
    return {"name": effective["name"], "sale_price_gross": effective["sale_price_gross"],
        "visible": effective["visible"], "ean": list(variant["eans"]),
        "attributes": sorted(variant["attributes"], key=lambda item: item["name"]),
        "image_url": common["image_url"]}
