"""Supplier purchasing units. A carton is never a global unit barcode."""
from dataclasses import replace
from decimal import Decimal
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator
from sqlalchemy import or_, select, text

from inventory_hub.db_models import SupplierProduct
from inventory_hub.db_models_ext import ProductSupplySource
from inventory_hub.services.identifiers import ProductIdentifierService as Identifiers
from inventory_hub.services.product_identity import (
    IDENTITY_WRITE_LOCK, RemoteIdentity, barcode_keys, load_identity_index,
)
from inventory_hub.services.receiving_source import lock_supplier


def box_key(code):
    if not code:
        return None
    if len(code) == 14 and code.isascii() and code.isdigit() and code.strip("0"):
        if sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(code)) % 10 == 0:
            return code
    return Identifiers.gtin_key(code)


class PackInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    box_gtin: str | None = None
    box_code: Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")] | None = None
    piece_gtin: str
    pieces: Annotated[StrictInt, Field(ge=2, le=999999)]
    # Absence means preview only. A save rechecks the exact displayed card.
    confirmed_product_id: Annotated[StrictInt, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def check_codes(self):
        piece = Identifiers.gtin_key(self.piece_gtin)
        if not piece or (not self.box_gtin and not self.box_code):
            raise ValueError("A valid piece barcode and a box identifier are required")
        if self.box_gtin is not None and (not box_key(self.box_gtin) or box_key(self.box_gtin) == piece):
            raise ValueError("Use a different, valid carton GTIN")
        if self.box_code and box_key(self.box_code):
            raise ValueError("Enter the carton barcode as GTIN")
        return self


def reject(code="pack_conflict"):
    raise HTTPException(409, detail={"code": code})


async def active(db, supplier_id):
    return (await db.execute(text("""
        SELECT b.id, b.product_id, b.box_gtin, b.box_key, b.box_code, b.piece_gtin,
               b.pieces, p.sku, p.name FROM supplier_packs b JOIN products p ON p.id=b.product_id
        WHERE b.supplier_id=:sid AND b.disabled_at IS NULL ORDER BY b.id DESC
    """), {"sid": supplier_id})).mappings().all()


def carton_identity(sid, barcode):
    return RemoteIdentity(0, barcode, barcodes=(barcode,), supplier_id=sid, supplier_sku=barcode)


async def verify(db, sid, data):
    unit = RemoteIdentity(0, barcodes=(data.piece_gtin,))
    cartons = []
    if data.box_gtin:
        key = box_key(data.box_gtin)
        equivalents = Identifiers.gtin_equivalents(key[-13:]) if key.startswith("0") else ()
        cartons = [carton_identity(sid, v) for v in {key, data.box_gtin, *equivalents}]
    index = await load_identity_index(db, 0, [unit, *cartons], local=True)
    product = index.products.get(index.resolve(unit).product_id)
    if not product or product.item_type != "stock" or product.stock_unit != "pcs" or not product.is_active:
        reject("pack_piece_unknown")
    if any(index.resolve(item).status != "unresolved" for item in cartons):
        reject()
    if data.box_code:
        source = RemoteIdentity(0, supplier_id=sid, supplier_sku=data.box_code, expected_product_id=product.id)
        source_index = await load_identity_index(db, 0, [source], local=True)
        if source_index.resolve(source).product_id != product.id:
            reject()
    return product


async def register(db, sid, data, actor):
    if data.confirmed_product_id is not None:
        await lock_supplier(db, sid)
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    product = await verify(db, sid, data)
    if data.confirmed_product_id not in (None, product.id):
        reject()
    key = box_key(data.box_gtin)
    result = dict(product_id=product.id, sku=product.sku, name=product.name, box_gtin=data.box_gtin,
                  box_code=data.box_code, pieces=data.pieces, piece_gtin=data.piece_gtin)
    for row in await active(db, sid):
        if (key and row.box_key == key) or (data.box_code and row.box_code == data.box_code):
            if all(row[k] == value for k, value in result.items()):
                return dict(row)
            reject()
    if data.confirmed_product_id is None:
        return {**result, "id": None}
    identifier = await db.scalar(text("""
        INSERT INTO supplier_packs(supplier_id,product_id,box_gtin,box_key,box_code,piece_gtin,pieces,created_by)
        VALUES (:sid,:product_id,:box_gtin,:key,:box_code,:piece_gtin,:pieces,:actor) RETURNING id
    """), dict(result, sid=sid, key=key, actor=actor))
    return {**result, "id": identifier}


async def disable(db, sid, identifier, actor):
    await lock_supplier(db, sid)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    await db.execute(text("""
        UPDATE supplier_packs SET disabled_at=now(), disabled_by=:actor
        WHERE supplier_id=:sid AND id=:id AND disabled_at IS NULL
    """), dict(sid=sid, id=identifier, actor=actor))
    return await active(db, sid)


def keys(raw):
    return {key for token, _ in Identifiers.split_compound_ean(raw or "") if (key := box_key(token))}


def for_line(rows, line):
    if not rows:
        return []
    printed = keys(line.ean)
    sku = (line.supplier_sku or "").strip()
    return [r for r in rows if r.box_key in printed or (sku and r.box_code == sku)]


def adapt(identity, pack):
    # Keep raw data intact. Replace only this supplier's confirmed box evidence
    # while resolving the target, preserving all other conflicting identifiers.
    values = tuple(token for raw in identity.barcodes
                   for token, _ in Identifiers.split_compound_ean(raw or "")
                   if not pack.box_key or box_key(token) != pack.box_key)
    return replace(identity, barcodes=(*values, pack.piece_gtin))


def consistent(index, pack, identity):
    unit = RemoteIdentity(0, barcodes=(pack.piece_gtin,))
    other = set().union(*(keys(value) for value in identity.barcodes)) - {pack.box_key}
    owned = barcode_keys(index.product_barcodes.get(pack.product_id, ()))
    product = index.products.get(pack.product_id)
    return (product is not None and product.item_type == "stock" and product.stock_unit == "pcs"
            and product.is_active and index.resolve(unit).product_id == pack.product_id
            and not (other - owned) and identity.expected_product_id in (None, pack.product_id)
            and (not pack.box_gtin or index.resolve(
                carton_identity(identity.supplier_id, pack.box_gtin)).status == "unresolved"))


async def resolve(db, sid, identity, line, rows):
    matched = for_line(rows, line)
    if not matched:
        if line.match_method == "supplier_pack":
            reject()
        return None
    if len(matched) != 1:
        reject()
    pack = matched[0]
    # A previous receipt reconciliation may already know a catalog row.
    # Preserve the supplier-ownership check even though no piece aliases will be written.
    source_id = line.matched_supplier_product_id
    if source_id or identity.supplier_sku:
        filters = []
        if source_id:
            filters.append(SupplierProduct.id == source_id)
        if identity.supplier_sku:
            filters.append(SupplierProduct.supplier_sku == identity.supplier_sku)
        offers = (await db.execute(select(SupplierProduct.id, SupplierProduct.ean,
            ProductSupplySource.product_id).outerjoin(ProductSupplySource,
                (SupplierProduct.id == ProductSupplySource.supplier_product_id)
                & ProductSupplySource.is_active.is_(True)).where(
                SupplierProduct.supplier_id == sid, or_(*filters)))).all()
        if source_id and not any(r.id == source_id for r in offers):
            reject()
        if any(r.product_id not in (None, pack.product_id) for r in offers):
            reject()
        identity = replace(identity, barcodes=(*identity.barcodes, *(r.ean or "" for r in offers)))
    adapted = adapt(identity, pack)
    probes = [identity, adapted, carton_identity(sid, pack.box_gtin or "")]
    index = await load_identity_index(db, 0, probes, local=True)
    if not consistent(index, pack, identity) or index.resolve(adapted).product_id != pack.product_id:
        reject()
    return index.products[pack.product_id]


def check_unit(line, pack):
    # An article number alone cannot tell whether an invoice priced pieces or cartons.
    if line.conversion_stock_unit != "pcs" or (line.purchase_unit, line.purchase_to_stock_factor) not in (
            ("pcs", Decimal(1)), ("pack", Decimal(pack.pieces))):
        reject("pack_unit_required")


async def lookup_scan(db, supplier_id, code):
    key = box_key(code)
    if not key:
        return None
    pack = await db.scalar(text("""
        SELECT id FROM supplier_packs WHERE supplier_id=:sid AND box_key=:key AND disabled_at IS NULL
    """), {"sid": supplier_id, "key": key})
    if not pack:
        return None
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    row = next((p for p in await active(db, supplier_id) if p.id == pack), None)
    if row is None or (await verify(db, supplier_id, row)).id != row.product_id:
        reject()
    return row


def increment(pack, line, product, qty):
    if pack is None:
        return qty
    if not product or product.id != pack.product_id or not line or qty != qty.to_integral_value():
        reject("pack_line_mismatch")
    factor = line.purchase_to_stock_factor
    if factor == 1 and line.purchase_unit in (None, "pcs") and line.conversion_stock_unit in (None, "pcs"):
        return qty * pack.pieces
    if line.purchase_unit == "pack" and factor == pack.pieces and line.conversion_stock_unit == "pcs":
        return qty
    reject("pack_unit_required")


async def validate_line_unit(db, sid, line, product_id):
    rows = for_line(await active(db, sid), line)
    if rows:
        if len(rows) != 1 or rows[0].product_id != product_id:
            reject()
        check_unit(line, rows[0])


async def guard_scan(db, sid, code, line, product, *, box=False):
    if not product:
        return
    rows = await active(db, sid)
    if not rows:
        return
    if not box and any(r.box_code == code or (r.box_key and r.box_key == box_key(code)) for r in rows):
        # Mixed batches reserve invoice units before assigning a supplier.
        reject("pack_single_receipt")
    for pack in for_line(rows, line):
        check_unit(line, pack)
    if (not box and line.purchase_to_stock_factor != 1 and
            any(r.product_id == product.id for r in rows)):
        # A piece or ambiguous SKU must never count as a whole box.
        reject("pack_scan_box_required")
