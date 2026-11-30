"""Read-only proposals for Northfinder's supplier-scoped identifiers."""
import re
from collections import defaultdict

from sqlalchemy import func, select, text

from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier, Supplier, SupplierProduct
from inventory_hub.db_models_ext import ProductSupplySource
from inventory_hub.product_editor_models import ProductEditorOverride
from inventory_hub.services.canonical_products import current_product_condition
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.product_identity import verified_barcodes
from inventory_hub.services.receiving_barcodes import source_barcodes
from inventory_hub.services.supplier_availability_source import AvailabilityError


_INVOICE_CODE = re.compile(r"[0-9]+-([0-9]{3})-[0-9]+")
_INVOICE_VARIANT = re.compile(
    r"^([A-Z]{2,5}-[0-9]{3,8}[A-Z]{1,8}) ([0-9]{3})[A-Za-z][A-Za-z0-9/-]* "
    r"(XXS|XS|S|M|L|XL|XXL|XXXL|[2-5]XL|[0-9]{2})(?: |$)"
)


def invoice_variant_sku(code, description):
    """Use the printed model, repeated colour number and explicit size."""
    article = _INVOICE_CODE.fullmatch(code or "")
    variant = _INVOICE_VARIANT.match(" ".join((description or "").split()))
    if not article or not variant or article[1] != variant[2]:
        return None
    return f"{variant[1]}-{variant[2]}{variant[3]}"


def _keys(barcodes):
    return {key for barcode in barcodes if (key := ProductIdentifierService.gtin_key(barcode))}


async def preview(db):
    supplier = await db.scalar(select(Supplier).where(Supplier.code == "northfinder", Supplier.is_active.is_(True)))
    if not supplier:
        raise AvailabilityError("supplier_source_inactive", 409)

    brand = func.coalesce(ProductEditorOverride.data["common"]["brand"].astext, Product.brand)
    products = {row.id: row for row in (await db.execute(
        select(Product.id, Product.sku, Product.is_active)
        .outerjoin(ProductEditorOverride, ProductEditorOverride.product_id == Product.id)
        .where(current_product_condition(), Product.item_type == "stock", func.upper(func.trim(brand)) == "NORTHFINDER")
    )).all()}
    by_sku = {row.sku: row.id for row in products.values()}

    barcode_owners, product_barcodes = defaultdict(set), defaultdict(dict)
    for product_id, barcode in (await db.execute(
        select(ProductIdentifier.product_id, ProductIdentifier.value).where(
            ProductIdentifier.identifier_type.in_((IdentifierType.ean, IdentifierType.upc)),
            current_product_condition(ProductIdentifier.product_id))
    )).all():
        key = ProductIdentifierService.gtin_key(barcode)
        if key:
            barcode_owners[key].add(product_id)
            if product_id in products:
                product_barcodes[product_id][key] = barcode

    existing = dict((await db.execute(select(ProductIdentifier.value, ProductIdentifier.product_id).where(
        ProductIdentifier.supplier_id == supplier.id,
        ProductIdentifier.identifier_type == IdentifierType.supplier_sku))).all())
    source_owners = defaultdict(set)
    for code, product_id in (await db.execute(
        select(SupplierProduct.supplier_sku, ProductSupplySource.product_id)
        .join(ProductSupplySource, ProductSupplySource.supplier_product_id == SupplierProduct.id)
        .where(SupplierProduct.supplier_id == supplier.id)
    )).all():
        source_owners[code].add(product_id)

    catalog_keys, catalog_claims, blocked_codes = {}, defaultdict(set), set()
    for source in await db.scalars(select(SupplierProduct).where(SupplierProduct.supplier_id == supplier.id)):
        code = source.supplier_sku
        catalog = (source.attributes or {}).get("catalog")
        if isinstance(catalog, dict) and catalog.get("import_blockers"):
            blocked_codes.add(code)
            continue
        keys = catalog_keys[code] = _keys(source_barcodes(source))
        if source.is_active and not source.is_discontinued and (source.brand or "").strip().upper() == "NORTHFINDER":
            catalog_claims[code].update(owner for key in keys for owner in barcode_owners[key])

    # Two current catalog codes with the same barcode cannot choose an alias.
    catalog_codes = defaultdict(set)
    for code, owners in catalog_claims.items():
        if len(owners) == 1:
            catalog_codes[next(iter(owners))].add(code)

    invoice_claims = defaultdict(set)
    for code, description, ean, printed_variant in (await db.execute(text("""
        SELECT DISTINCT il.supplier_sku, il.product_name, il.ean,
               ui.file_type = 'pdf' AND il.raw_data->'source_facts'->>'line_type' = 'goods'
        FROM uploaded_invoice_lines il JOIN uploaded_invoices ui ON ui.id = il.invoice_id
        WHERE ui.supplier_id = :supplier AND ui.direction = 'purchase' AND ui.document_type = 'invoice'
          AND ui.archived_at IS NULL AND ui.is_parsed AND il.quantity > 0
          AND il.supplier_sku IS NOT NULL AND il.supplier_sku <> ''
          AND coalesce(il.raw_data->'source_facts'->>'line_type', 'goods') = 'goods'
    """), {"supplier": supplier.id})).all():
        sku = invoice_variant_sku(code, description) if printed_variant else None
        if ean:
            keys = _keys(verified_barcodes((ean,)))
            owners = {owner for key in keys for owner in barcode_owners[key]}
            if not owners:
                if sku in by_sku:
                    blocked_codes.add(code)
                continue
            invoice_claims[code].update(owners)
        if sku in by_sku:
            invoice_claims[code].add(by_sku[sku])

    items, conflicts = [], 0
    for code in sorted(catalog_claims.keys() | invoice_claims.keys() | source_owners.keys()):
        owners = catalog_claims[code] | invoice_claims[code] | source_owners[code]
        if not (owners & products.keys()):
            continue
        if code in existing:
            conflicts += bool(owners - {existing[code]})
            continue
        if code in blocked_codes or len(owners) != 1:
            conflicts += 1
            continue
        product = products[next(iter(owners))]
        if not product.is_active:
            continue
        if not (invoice_claims[code] or source_owners[code]) and len(catalog_codes[product.id]) != 1:
            conflicts += 1
            continue
        known = product_barcodes[product.id]
        keys = (catalog_keys.get(code) or known.keys()) & known.keys()
        barcode = next((known[key] for key in sorted(keys) if barcode_owners[key] == {product.id}), None)
        if not barcode:
            conflicts += 1
            continue
        items.append({"product_id": product.id, "hub_sku": product.sku, "supplier_sku": code, "ean": barcode})

    linked = set(existing.values()) & products.keys()
    covered = linked | {item["product_id"] for item in items}
    return {"total": len(products), "linked": len(linked), "unresolved": len(products) - len(covered),
            "inactive_unlinked": sum(not product.is_active and product.id not in linked for product in products.values()),
            "conflicts": conflicts, "items": items}
