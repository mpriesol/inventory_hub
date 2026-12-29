# inventory_hub/routers/receiving_db.py
"""
Receiving Router - PostgreSQL-backed implementation for v12 FINAL.

Replaces JSON-based receiving.py with proper database operations.
"""
from __future__ import annotations
from fastapi import APIRouter, HTTPException, Body, Depends, Query, BackgroundTasks, Request
from typing import Any, Dict, Optional, List, Literal
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal
import csv, io, re
import hashlib
import json
from uuid import UUID
import logging

from sqlalchemy import select, func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from inventory_hub.database import get_session
from inventory_hub.settings import settings
from inventory_hub.db_models import (
    Product, ProductIdentifier, IdentifierType, Supplier, Warehouse,
    ReceivingStatus, MovementType, SupplierProduct
)
from inventory_hub.db_models_ext import (
    ReceivingSession, ReceivingLine, ScanEvent, ScanSessionType, ScanStatus,
    StockMovement, StockBalance
)
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.receiving_barcodes import line_barcode_display
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, RemoteIdentity, load_identity_index, verified_barcodes
from inventory_hub.receiving_scan_models import ReceivingScanRequest
from inventory_hub.services.stock_balances import lock_stock_balances
from inventory_hub.services import fifo
from inventory_hub.services import stock_tracking
from inventory_hub.services import receiving_source
from inventory_hub.services import receiving_operations
from inventory_hub.services.receiving_posting import write_stock_for_line as _write_stock_for_line
from inventory_hub.receiving_operation_types import ReceivingOperationPreview, ReceivingOperationApply
from inventory_hub.services.item_units import receipt_values, validate_stock_quantity, ItemUnitError
from inventory_hub.services.stock_publication_gate import StockPublicationHoldError
from inventory_hub.config_io import load_supplier as load_supplier_config
from inventory_hub.supplier_prefix import SupplierPrefixError, canonical_supplier_sku, get_supplier_prefix
from inventory_hub.routers.receiving import _update_invoice_status
from inventory_hub.access import admin_access, operator_access
from inventory_hub.services import supplier_packs as packs
from inventory_hub.routers.product_editor import NoStoreRoute
from inventory_hub.file_access import document_path, filename_component, code_component

router = APIRouter(tags=["Receiving"])
product_router = APIRouter(tags=["Receiving"], route_class=NoStoreRoute,
                           dependencies=[Depends(operator_access)])
logger = logging.getLogger(__name__)

# ============================================================================
# CSV Parsing Helpers (from original receiving.py)
# ============================================================================

_HDR_EAN = ["EAN", "[EAN]", "EAN13", "EAN_13", "Čiarový kód", "Ciarovy kod", "Barcode", "BARCODE", "Kód EAN"]
_HDR_SCM = ["SCM", "SČM", "[SCM]", "[SČM]", "SKU", "Supplier SKU", "Kat. číslo", "Katalógové číslo"]
_HDR_TITLE = ["TITLE", "Názov", "Nazov", "Product name", "Name"]
_HDR_QTY = ["QTY", "Mnozstvo", "Množstvo", "Počet", "Pocet", "Počet kusov", "Kusy"]
_HDR_PRICE = ["PRICE", "Cena", "Unit price", "Jednotková cena"]


def _decode_bytes_auto(b: bytes) -> str:
    try:
        return b.decode("utf-8-sig")
    except Exception:
        try:
            return b.decode("cp1250")
        except UnicodeDecodeError:
            raise receiving_source.ReceivingSourceError("receiving_csv_invalid", field="encoding") from None


def _detect_delimiter(line: str) -> str:
    counts = {';': line.count(';'), '\t': line.count('\t'), ',': line.count(',')}
    delim = max(counts, key=lambda k: counts[k])
    return delim if counts[delim] > 0 else ';'


def _norm_hdr_name(h: str) -> str:
    s = (h or "").strip().strip('"').strip("'")
    s = s.replace("„", '"').replace(""", '"').replace(""", '"')
    s = s.strip("[]").lower()
    s = re.sub(r"\s+", "", s)
    return s


def _build_index(headers: List[str]) -> Dict[str, int]:
    return {_norm_hdr_name(h): i for i, h in enumerate(headers)}


def _get_val(row: List[str], idx: Dict[str, int], candidates: List[str]) -> str:
    for c in candidates:
        k = _norm_hdr_name(c)
        j = idx.get(k)
        if j is not None and j < len(row):
            v = (row[j] or "").strip()
            if v:
                return v
    return ""


def _parse_invoice_csv(p: Path, mapping=None, *, content=None) -> List[Dict[str, Any]]:
    """Strict intermediate grammar; source provenance is checked separately."""
    headers = {"ean": _HDR_EAN, "sku": _HDR_SCM, "title": _HDR_TITLE,
               "quantity": _HDR_QTY, "price": _HDR_PRICE}
    for field, key in (("ean", "EAN"), ("sku", "SCM"), ("title", "TITLE"),
                       ("quantity", "QTY"), ("price", "UNIT_PRICE_EX")):
        if mapping and mapping.get(key):
            headers[field] = [mapping[key]]
    return receiving_source.parse_csv(p.read_bytes() if content is None else content, headers=headers, normalize=_norm_hdr_name,
        get_value=_get_val, delimiter=_detect_delimiter, decode=_decode_bytes_auto)


def _product_code_prefix(supplier_code: str) -> str:
    """Get product code prefix from supplier config."""
    try:
        return get_supplier_prefix(load_supplier_config(supplier_code, write_back_on_load=False))
    except SupplierPrefixError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": str(error)}) from None


def _invoice_csv_path(supplier_code: str, invoice_no: str) -> Path:
    supplier = code_component(supplier_code)
    invoice = filename_component(invoice_no)
    return document_path(Path(settings.INVENTORY_DATA_ROOT),
                         f"suppliers/{supplier}/invoices/csv/{invoice}.csv")


def _invoice_no_from_id(invoice_id: str, supplier_code: str) -> str:
    if ":" in invoice_id:
        supplier, invoice_id = invoice_id.split(":", 1)
        if supplier != supplier_code:
            raise HTTPException(400, detail="Invoice reference belongs to another supplier")
    return filename_component(invoice_id)


# ============================================================================
# Pydantic Models for API
# ============================================================================

from pydantic import BaseModel, Field, StrictStr, field_validator


class CreateSessionRequest(BaseModel):
    archive_invoice_id: Optional[int] = Field(default=None, gt=0)
    invoice_id: str
    warehouse_code: Optional[str] = None


class ScanRequest(BaseModel):
    code: str = Field(min_length=1, max_length=100, pattern=r"\S")
    request_id: Optional[UUID] = None
    line_id: Optional[int] = Field(default=None, gt=0)
    qty: Decimal = Field(default=Decimal("1"), gt=0, max_digits=12, decimal_places=3)
    scanned_by: str = Field(default="scanner", min_length=1, max_length=100)


class SetQtyRequest(BaseModel):
    line_index: int
    received_qty: Decimal = Field(ge=0, max_digits=12, decimal_places=3)
    note: Optional[str] = None


class SetUnitRequest(BaseModel):
    purchase_unit: Literal["pcs", "pair", "pack", "m"]
    purchase_to_stock_factor: StrictStr

    @field_validator("purchase_to_stock_factor")
    @classmethod
    def valid_factor(cls, value):
        if not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,3})?", value) or not 0 < Decimal(value) <= Decimal("999999.999"):
            raise ValueError("Use a positive exact conversion factor with at most three decimals")
        return value


class AcceptAllRequest(BaseModel):
    only_pending: bool = True


class FinalizeRequest(BaseModel):
    # Explicit, reviewed outstanding quantities delivered straight to orders.
    direct_to_orders: dict[int, Decimal] = Field(default_factory=dict)
    open_remainder: dict[int, Decimal] = Field(default_factory=dict)
    force: bool = False
    expected_posting_revision: Optional[int] = Field(default=None, ge=0)


class PrepareProductsRequest(BaseModel):
    line_ids: List[int] = Field(min_length=1, max_length=500)


# ============================================================================
# Shared helpers
# ============================================================================

def _status_for(received: Decimal, ordered: Decimal) -> str:
    if received <= 0:
        return "pending"
    if received < ordered:
        return "partial"
    if received == ordered:
        return "matched"
    return "overage"


def _line_dict(line: ReceivingLine, prefix: str) -> Dict[str, Any]:
    """
    Serialize ReceivingLine.

    Canonical names: supplier_sku, description, line_number.
    Backward-compatible aliases for the frontend contract: scm, title.
    """
    product = line.__dict__.get("product")  # Never trigger async lazy loading during serialization.
    product_code = product.sku if product is not None else (f"{prefix}{line.supplier_sku}" if line.supplier_sku else None)
    factor = line.purchase_to_stock_factor if line.purchase_to_stock_factor is not None else Decimal("1")
    quantity = cost = conversion_error = None
    if product is not None and product.item_type == "stock":
        try:
            quantity, cost = receipt_values(line.received_qty, line.unit_price, factor)
            validate_stock_quantity(quantity, product.stock_unit)
            if line.conversion_stock_unit is not None and line.conversion_stock_unit != product.stock_unit:
                conversion_error = "receiving_unit_changed"
        except ItemUnitError as error:
            conversion_error = error.code
    return {
        "id": line.id,
        "line_number": line.line_number,
        "ean": line.ean or "",
        "supplier_sku": line.supplier_sku or "",
        "scm": line.supplier_sku or "",              # alias (frontend)
        "product_code": product_code,
        "description": line.description or "",
        "title": line.description or "",             # alias (frontend)
        "ordered_qty": float(line.ordered_qty),
        "received_qty": float(line.received_qty),
        "item_type": product.item_type if product is not None else None,
        "stock_managed": product.item_type == "stock" if product is not None else None,
        "purchase_unit": line.purchase_unit,
        "conversion_stock_unit": line.conversion_stock_unit,
        "purchase_to_stock_factor": str(factor),
        "stock_unit": product.stock_unit if product is not None and product.item_type == "stock" else None,
        "stock_quantity": str(quantity) if quantity is not None else None,
        "stock_unit_cost": str(cost) if cost is not None else None,
        "unit_conversion_error": conversion_error,
        "unit_price": float(line.unit_price) if line.unit_price is not None else None,
        "received_value": str(line.unit_price * line.received_qty) if line.unit_price is not None else None,
        "status": line.status,
        "product_id": line.product_id,
        "match_method": line.match_method,
    }


def _lines_sorted(session: ReceivingSession) -> List[ReceivingLine]:
    return sorted(session.lines, key=lambda x: x.line_number)


async def _line_dicts(db: AsyncSession, supplier_id: int, lines: List[ReceivingLine], prefix: str) -> List[Dict[str, Any]]:
    display = await line_barcode_display(db, supplier_id, lines, prefix)
    rules = await packs.active(db, supplier_id)
    results = []
    for line in lines:
        item = {**_line_dict(line, prefix), **display[line.id]}
        matched = packs.for_line(rules, line)
        if len(matched) == 1 and line.product_id == matched[0].product_id:
            item["pack_pieces"] = matched[0].pieces
            if line.conversion_stock_unit is None:
                item["unit_conversion_error"] = "pack_unit_required"
        results.append(item)
    return results


def _summary_counts(session: ReceivingSession, unexpected: int = 0) -> Dict[str, int]:
    return {
        "matched": sum(1 for ln in session.lines if ln.status == "matched"),
        "partial": sum(1 for ln in session.lines if ln.status == "partial"),
        "pending": sum(1 for ln in session.lines if ln.status == "pending"),
        "overage": sum(1 for ln in session.lines if ln.status == "overage"),
        "unexpected": unexpected,
    }


async def _count_unexpected(db: AsyncSession, session_id: int) -> int:
    # flush first so scan events added in this transaction are visible
    await db.flush()
    stmt = select(func.count()).where(
        ScanEvent.receiving_session_id == session_id,
        ScanEvent.receiving_line_id == None,  # noqa: E711
        ScanEvent.status == ScanStatus.active,
        ScanEvent.match_method.is_distinct_from("manual"),
    )
    result = await db.execute(stmt)
    return result.scalar() or 0


async def _count_scans(db: AsyncSession, session_id: int) -> int:
    await db.flush()
    stmt = select(func.count()).where(
        ScanEvent.receiving_session_id == session_id,
        ScanEvent.status == ScanStatus.active,
    )
    result = await db.execute(stmt)
    return result.scalar() or 0


async def _get_supplier(db: AsyncSession, supplier_code: str) -> Supplier:
    stmt = select(Supplier).where(Supplier.code == supplier_code)
    result = await db.execute(stmt)
    supplier = result.scalar_one_or_none()
    if not supplier:
        raise HTTPException(404, detail=f"Supplier not found: {supplier_code}")
    return supplier


async def _get_session_for_supplier(
    db: AsyncSession, supplier_code: str, session_id: int, *, lock: bool = False
) -> ReceivingSession:
    if lock:
        # Invoice processing takes the same supplier lock before receipt rows.
        # Keep this order for scanning, finalization and recovery alike.
        supplier = await _get_supplier(db, supplier_code)
        await receiving_source.lock_supplier(db, supplier.id)
    stmt = (
        select(ReceivingSession)
        .options(selectinload(ReceivingSession.lines).selectinload(ReceivingLine.product))
        .options(selectinload(ReceivingSession.supplier), selectinload(ReceivingSession.warehouse))
        .where(ReceivingSession.id == session_id)
    )
    if lock:
        # All receiving mutations take this lock before reading line quantities.
        # Refresh cached ORM objects as another transaction may have committed
        # while this request was waiting for the lock.
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(stmt)
    session = result.scalar_one_or_none()
    if not session or session.supplier.code != supplier_code:
        raise HTTPException(404, detail="Session not found")
    return session


ACTIVE_STATUSES = (ReceivingStatus.new, ReceivingStatus.in_progress, ReceivingStatus.paused)


def _require_mutable_session(session: ReceivingSession) -> None:
    if any((getattr(session, "session_data", None) or {}).get(key) for key in ("mixed_receiving", "mixed_receiving_pending")):
        raise HTTPException(409, detail={"code": "mixed_receiving_required"})
    if receiving_operations.archived(session):
        raise HTTPException(409, detail={"code": "receiving_archived"})
    if session.status == ReceivingStatus.paused:
        raise HTTPException(400, detail="Session is paused — resume it first")
    if session.status not in (ReceivingStatus.new, ReceivingStatus.in_progress):
        raise HTTPException(400, detail="Session already finalized or cancelled")


def _request_actor(request: Optional[Request], fallback: str) -> str:
    """Attribute HTTP writes to the server-authenticated identity, not payload text."""
    user = getattr(request.state, "hub_user", None) if request is not None else None
    if user is not None:
        return f"user:{user['id']}" if user.get("id") is not None else "operator-token"
    return fallback  # Internal service calls preserve their existing attribution.


async def _require_invoice_receiving(db, supplier_id, invoice_number, session_id=None):
    from inventory_hub.services.invoice_processing import assert_receiving_allowed, InvoiceProcessingError
    try:
        await assert_receiving_allowed(db, supplier_id, invoice_number, session_id)
    except InvoiceProcessingError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None


def _receiving_identity(supplier: Supplier, line: ReceivingLine, prefix: str) -> RemoteIdentity:
    from inventory_hub.services.receiving_products import raw_identity
    return raw_identity(supplier.id, line, prefix)


def _identity_error(line: ReceivingLine, resolution) -> HTTPException:
    return HTTPException(409, detail={
        "code": "receiving_identity_conflict",
        "message": f"Riadok {line.line_number}: kód, EAN alebo uložené priradenie označujú odlišné produkty. Skontroluj identifikáciu produktu.",
        "line_number": line.line_number, "reasons": resolution.reasons,
        "candidate_product_ids": resolution.candidate_product_ids,
    })


async def _resolve_line(
    db: AsyncSession, supplier: Supplier, line: ReceivingLine, prefix: str, *, pack_rows=None,
) -> tuple[Optional[Product], Optional[str]]:
    identity = _receiving_identity(supplier, line, prefix)
    if pack_rows is None:
        pack_rows = await packs.active(db, supplier.id)
    piece = await packs.resolve(db, supplier.id, identity, line, pack_rows)
    if piece is not None:
        return piece, "supplier_pack"
    index = await load_identity_index(db, 0, [identity], local=True)
    resolution = index.resolve(identity)
    if resolution.status == "conflict":
        raise _identity_error(line, resolution)
    return index.products.get(resolution.product_id), resolution.matched_by


async def _ensure_product_for_line(
    db: AsyncSession,
    supplier: Supplier,
    line: ReceivingLine,
    prefix: str,
    invoice_no: str,
    identifier_service: ProductIdentifierService,
) -> tuple[Optional[Product], bool, Optional[str]]:
    """Revalidate every evidence source before linking or creating a receipt leaf.

    The caller holds IDENTITY_WRITE_LOCK, shared with catalog imports and shop
    pulls. An existing product_id is evidence to verify, never a bypass.
    """
    ean = (line.ean or "").strip()
    sku_raw = (line.supplier_sku or "").strip()
    pack_rows = await packs.active(db, supplier.id)
    product, matched_by = await _resolve_line(db, supplier, line, prefix, pack_rows=pack_rows)
    if matched_by == "supplier_pack":
        pack = packs.for_line(pack_rows, line)[0]
        packs.check_unit(line, pack)
        # Neither the carton GTIN nor its B2B reference is a piece alias or a unit price.
        line.match_method = matched_by
        return product, False, None
    created = False
    if product is None:
        raise HTTPException(409, detail={
            "code": "receiving_product_preparation_required",
            "message": (f"Riadok {line.line_number}: najprv použite Založiť skladové karty "
                        "a overte kód konkrétneho výrobku alebo variantu. "
                        "Potom sa vráťte do tejto príjemky; prijaté množstvá zostávajú zachované."),
            "line_id": line.id, "line_number": line.line_number, "action": "prepare_products",
        })
    line.match_method = "auto_created" if created else matched_by or "shared_sku"

    # Split compound EANs, preserving leading zeros and per-type uniqueness.
    # We deliberately never turn an unverified short barcode into global identity.
    identifiers = list(dict.fromkeys(identifier_service.split_compound_ean(ean)))
    identifiers = [item for item in identifiers if item[0].strip("0")]
    identifiers.sort(key=lambda item: item[0] not in verified_barcodes((ean,)))
    if sku_raw:
        identifiers.append((sku_raw, IdentifierType.supplier_sku))
    primary_set = bool(await identifier_service.get_primary_barcode(product.id))
    for value, kind in identifiers:
        conditions = [ProductIdentifier.product_id == product.id,
                      ProductIdentifier.value == value, ProductIdentifier.identifier_type == kind]
        if kind == IdentifierType.supplier_sku:
            conditions.append(ProductIdentifier.supplier_id == supplier.id)
        existing = await db.scalar(select(ProductIdentifier.id).where(*conditions))
        if existing is not None:
            continue
        primary = not primary_set and kind in identifier_service.BARCODE_TYPES
        try:
            async with db.begin_nested():
                await identifier_service.add_identifier(product.id, value, kind,
                    supplier_id=supplier.id if kind == IdentifierType.supplier_sku else None,
                    is_primary=primary)
        except IntegrityError:
            raise HTTPException(409, detail={"code": "receiving_identity_conflict",
                "message": f"Riadok {line.line_number}: identifikátor medzitým prevzal iný produkt. Príjem nebol dokončený.",
                "line_number": line.line_number}) from None
        primary_set = primary_set or primary

    if sku_raw:
        existing_sp = await db.scalar(select(SupplierProduct).where(
            SupplierProduct.supplier_id == supplier.id, SupplierProduct.supplier_sku == sku_raw))
        # The feed may use another supplier code for the same verified EAN.
        # Keep the original invoice code as an alias, without manufacturing a
        # second supplier offer when this receipt already matched the real one.
        matched_source = None
        if line.matched_supplier_product_id:
            matched_source = await db.scalar(select(SupplierProduct).where(
                    SupplierProduct.id == line.matched_supplier_product_id,
                    SupplierProduct.supplier_id == supplier.id))
            if matched_source is not None:
                source_identity = RemoteIdentity(0, canonical_supplier_sku(prefix, matched_source.supplier_sku),
                    barcodes=(matched_source.ean or "",), supplier_id=supplier.id,
                    supplier_sku=matched_source.supplier_sku)
                source_index = await load_identity_index(db, 0, [source_identity], local=True)
                source_resolution = source_index.resolve(source_identity)
                if source_resolution.status == "conflict" or source_resolution.product_id != product.id:
                    raise _identity_error(line, source_resolution)
                if not await db.scalar(select(ProductIdentifier.id).where(
                        ProductIdentifier.product_id == product.id,
                        ProductIdentifier.identifier_type == IdentifierType.supplier_sku,
                        ProductIdentifier.supplier_id == supplier.id,
                        ProductIdentifier.value == matched_source.supplier_sku)):
                    await identifier_service.add_identifier(product.id, matched_source.supplier_sku,
                        IdentifierType.supplier_sku, supplier_id=supplier.id)
        if existing_sp is None and matched_source is None:
            db.add(SupplierProduct(supplier_id=supplier.id, supplier_sku=sku_raw,
                ean=ean or None, name=(line.description or product.sku)[:500], purchase_price=line.unit_price))
            await db.flush()
        from inventory_hub.services.supplier_links import bind_explicit_supplier_source
        from inventory_hub.services.supplier_availability_source import AvailabilityError
        try:
            await bind_explicit_supplier_source(db, product.id, supplier.id,
                matched_source.supplier_sku if matched_source is not None else sku_raw,
                barcodes=verified_barcodes((ean,)), actor="receiving")
        except AvailabilityError as error:
            raise HTTPException(409, detail={"code": "receiving_identity_conflict",
                "message": f"Riadok {line.line_number}: skontrolujte dodávateľské prepojenie.",
                "line_number": line.line_number, "reason": error.code}) from None
    return product, created, None




async def _lock_stock_balances(
    db: AsyncSession, warehouse_id: int, product_ids: set[int]
) -> Dict[int, StockBalance]:
    """Keep the receiving interface while sharing locks with other stock writers."""
    try:
        balances, _created_product_ids = await lock_stock_balances(db, product_ids, warehouse_id)
    except StockPublicationHoldError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.code}) from None
    return balances


async def _finalize_result(
    db: AsyncSession, session: ReceivingSession, movements_created: int,
    products_created: Optional[int], skipped_lines: List[Dict[str, Any]],
) -> Dict[str, Any]:
    lines = _lines_sorted(session)
    stats = {
        "total_lines": len(lines),
        "received_complete": sum(1 for ln in lines if ln.status == "matched"),
        "received_partial": sum(1 for ln in lines if ln.status == "partial"),
        "received_overage": sum(1 for ln in lines if ln.status == "overage"),
        "not_received": sum(1 for ln in lines if ln.status == "pending"),
        "total_scans": await _count_scans(db, session.id),
        "unexpected_scans": await _count_unexpected(db, session.id),
    }
    return {
        "success": True,
        "invoice_number": session.invoice_number,
        "invoice_no": session.invoice_number,
        "session_id": session.id,
        "posting_revision": receiving_operations.posting_revision(session),
        "completed_at": session.finished_at.isoformat() if session.finished_at else None,
        "stats": stats,
        "total_ordered": float(sum((ln.ordered_qty for ln in lines), Decimal("0"))),
        "total_received": float(sum((ln.received_qty for ln in lines), Decimal("0"))),
        "received_items_count": sum(1 for ln in lines if ln.received_qty > 0),
        "stock_movements_created": movements_created > 0,
        "movements_created": movements_created,
        # Older sessions did not persist this count; do not invent it on replay.
        "products_created": products_created,
        "skipped_lines": skipped_lines,
        "message": f"Príjem faktúry {session.invoice_number} dokončený",
    }


def _sync_finalized_invoice(supplier_code: str, result: Dict[str, Any]) -> None:
    """Best-effort UI index refresh, only after the ledger transaction commits."""
    try:
        updated = _update_invoice_status(supplier_code, result["invoice_number"], "processed", {
            "processed_at": result["completed_at"],
            "receiving_session_id": str(result["session_id"]),
            "receiving_stats": {
                key: result["stats"][key] for key in (
                    "total_lines", "received_complete", "received_partial", "not_received"
                )
            },
            "current_session_id": None,
            "paused_at": None,
            "pause_stats": None,
        })
        if not updated:
            logger.warning("Receiving session %s committed, but invoice index entry was not found; retry finalize to refresh it", result["session_id"])
    except Exception:
        # A retried finalize repairs the filesystem projection from the saved
        # successful result without receiving the goods a second time.
        logger.warning("Receiving session %s committed, but invoice index refresh failed; retry finalize to refresh it", result["session_id"], exc_info=True)


# ============================================================================
# Endpoints — canonical contract: /suppliers/{supplier_code}/receiving/...
# ============================================================================

async def _product_operation(operation):
    from inventory_hub.services.catalog import CatalogError
    try:
        return await operation
    except CatalogError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": str(error)}) from None


@product_router.get("/suppliers/{supplier_code}/purchase-packs")
async def list_packs(supplier_code: str, db: AsyncSession = Depends(get_session)):
    supplier = await _get_supplier(db, supplier_code)
    return [dict(row) for row in await packs.active(db, supplier.id)]


@product_router.post("/suppliers/{supplier_code}/purchase-packs", dependencies=[Depends(admin_access)])
async def register_pack(supplier_code: str, payload: packs.PackInput, request: Request,
                        db: AsyncSession = Depends(get_session)):
    supplier = await _get_supplier(db, supplier_code)
    return await packs.register(db, supplier.id, payload, _request_actor(request, "admin"))


@product_router.post("/suppliers/{supplier_code}/purchase-packs/{pack_id}/disable",
                     dependencies=[Depends(admin_access)])
async def disable_pack(supplier_code: str, pack_id: int, request: Request,
                       db: AsyncSession = Depends(get_session)):
    supplier = await _get_supplier(db, supplier_code)
    rows = await packs.disable(db, supplier.id, pack_id, _request_actor(request, "admin"))
    return [dict(row) for row in rows]


@product_router.get("/suppliers/{supplier_code}/receiving/sessions/{session_id}/products")
async def get_receiving_products(supplier_code: str, session_id: int, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.receiving_products import inspect_products
    session = await _get_session_for_supplier(db, supplier_code, session_id)
    report, _ = await _product_operation(inspect_products(db, session, _product_code_prefix(supplier_code)))
    return report


@product_router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/products/reconcile")
async def reconcile_receiving_products(supplier_code: str, session_id: int, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.receiving_products import reconcile_products
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)
    return await _product_operation(reconcile_products(db, session, _product_code_prefix(supplier_code)))


@product_router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/products/prepare")
async def prepare_receiving_products(supplier_code: str, session_id: int, request: PrepareProductsRequest,
                                     background: BackgroundTasks, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.receiving_products import prepare_products
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)
    result = await _product_operation(prepare_products(db, session, _product_code_prefix(supplier_code), request.line_ids))
    await db.commit()
    if result["created"] and (result.get("source_lookup") or {}).get("state") == "queued":
        from inventory_hub.services.product_import_source import process
        background.add_task(process, result["draft_id"])
    return {"draft_id": result["draft_id"], "created": result["created"]}


@product_router.get("/receiving/lookup")
async def lookup_receiving_invoice(code: str = Query(min_length=1, max_length=100), db: AsyncSession = Depends(get_session)):
    if not code.strip() or any(ord(c) < 32 for c in code):
        raise HTTPException(422, detail="Invalid scan code")
    from inventory_hub.services.receiving_lookup import lookup
    return await lookup(db, code.strip())


@router.post("/suppliers/{supplier_code}/receiving/sessions")
async def create_session(
    supplier_code: str,
    request: CreateSessionRequest,
    db: AsyncSession = Depends(get_session),
):
    """Create a new receiving session from invoice CSV (lines stored in DB)."""
    invoice_no = _invoice_no_from_id(request.invoice_id, supplier_code)
    invoice_csv = _invoice_csv_path(supplier_code, invoice_no)

    supplier = await _get_supplier(db, supplier_code)

    try:
        source = receiving_source.load_source(settings.INVENTORY_DATA_ROOT, supplier_code,
            invoice_no, invoice_csv, _parse_invoice_csv)
        await receiving_source.lock_supplier(db, supplier.id)
    except receiving_source.ReceivingSourceError as error:
        raise HTTPException(409, detail=error.detail) from None
    await _require_invoice_receiving(db, supplier.id, invoice_no)

    if request.archive_invoice_id is not None:
        matched = await db.scalar(text("""SELECT id FROM uploaded_invoices
            WHERE id=:id AND supplier_id=:supplier AND source_kind='supplier' AND source_key=:key
            AND direction='purchase' AND document_type='invoice' AND is_parsed
            AND NOT is_service_invoice AND archived_at IS NULL AND receiving_session_id IS NULL
            FOR UPDATE"""), {"id": request.archive_invoice_id, "supplier": supplier.id, "key": invoice_no})
        if matched is None:
            raise HTTPException(409, detail={"code": "receiving_source_changed"})

    # Warehouse
    if request.warehouse_code:
        stmt = select(Warehouse).where(Warehouse.code == request.warehouse_code)
    else:
        stmt = select(Warehouse).where(Warehouse.is_default == True)  # noqa: E712
    stmt = stmt.where(Warehouse.is_active.is_(True)).with_for_update(read=True)
    result = await db.execute(stmt)
    warehouse = result.scalar_one_or_none()
    if not warehouse:
        raise HTTPException(404, detail="Warehouse not found")

    # Schema enforces ONE session per (supplier, invoice) via uq_receiving_invoice.
    # Active session -> resume it; completed session -> use the reopen endpoint.
    stmt = select(ReceivingSession).options(selectinload(ReceivingSession.lines)).where(
        ReceivingSession.supplier_id == supplier.id,
        ReceivingSession.invoice_number == invoice_no,
    )
    result = await db.execute(stmt)
    existing = result.scalar_one_or_none()
    if existing:
        if existing.source_hash and existing.source_hash != source.source_hash:
            raise HTTPException(409, detail={"code": "receiving_source_changed", "session_id": existing.id})
        if receiving_source.rows_hash(source.rows) != receiving_source.rows_hash([
                {"supplier_sku": row.supplier_sku, "ean": row.ean, "description": row.description,
                 "ordered_qty": row.ordered_qty, "unit_price": row.unit_price}
                for row in sorted(existing.lines, key=lambda row: row.line_number)]):
            raise HTTPException(409, detail={"code": "receiving_source_changed", "session_id": existing.id})
        if existing.status in ACTIVE_STATUSES:
            raise HTTPException(
                409,
                detail=f"Active session already exists for invoice {invoice_no} (session_id={existing.id}) — resume it",
            )
        raise HTTPException(
            409,
            detail=f"Invoice {invoice_no} already has a finished session (session_id={existing.id}) — use reopen",
        )

    try:
        await receiving_source.ensure_unique(db, supplier.id, source, settings.INVENTORY_DATA_ROOT)
    except receiving_source.ReceivingSourceError as error:
        raise HTTPException(409, detail=error.detail) from None
    rows = source.rows

    session = ReceivingSession(
        supplier_id=supplier.id,
        warehouse_id=warehouse.id,
        invoice_number=invoice_no,
        invoice_file_path=str(invoice_csv),
        total_lines=len(rows),
        status=ReceivingStatus.new,
        invoice_currency="EUR", fx_rate_to_eur=Decimal("1"), vat_included=False,
        source_hash=source.source_hash, import_source=source.adapter,
        session_data={"receiving_source": source.snapshot()},
    )
    db.add(session)
    await db.flush()

    prefix = _product_code_prefix(supplier_code)

    if request.archive_invoice_id is not None:
        await db.execute(text("UPDATE uploaded_invoices SET receiving_session_id=:session WHERE id=:id"),
                         {"id": request.archive_invoice_id, "session": session.id})

    pack_rows = await packs.active(db, supplier.id)
    created_lines: List[ReceivingLine] = []
    for line_number, row in enumerate(rows, start=1):
        line = ReceivingLine(
            session_id=session.id, line_number=line_number,
            supplier_sku=row["supplier_sku"], ean=row["ean"], description=row["description"],
            ordered_qty=row["ordered_qty"], received_qty=Decimal("0"),
            unit_price=row["unit_price"], status="pending",
        )
        product, match_method = await _resolve_line(db, supplier, line, prefix, pack_rows=pack_rows)
        line.product_id = product.id if product else None
        line.product = product
        line.match_method = match_method
        db.add(line)
        await db.flush()
        created_lines.append(line)

    await db.flush()

    return {
        "session_id": session.id,
        "invoice_number": invoice_no,   # canonical
        "invoice_no": invoice_no,       # alias (frontend)
        "total_lines": len(rows),
        "lines": await _line_dicts(db, supplier.id, created_lines, prefix),
    }


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/scan")
async def scan_code(
    supplier_code: str,
    session_id: int,
    request: ScanRequest,
    db: AsyncSession = Depends(get_session),
    http_request: Request = None,
):
    """One physical scan per request UUID; never deduplicate by EAN or time."""
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)
    code = request.code.strip()
    qty = request.qty
    fingerprint = hashlib.sha256(json.dumps({
        "session_id": session_id, "code": code, "qty": format(qty.quantize(Decimal(".001")), "f"),
        "scanned_by": request.scanned_by, "line_id": request.line_id,
    }, sort_keys=True).encode()).hexdigest()
    if request.request_id is not None:
        # Session locking serializes quantities; the UUID lock also catches
        # accidental reuse between two different receiving sessions.
        lock_key = int.from_bytes(hashlib.sha256(request.request_id.bytes).digest()[:8], "big", signed=True)
        await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
        previous = await db.get(ReceivingScanRequest, request.request_id)
        if previous is not None:
            if previous.session_id != session_id or previous.request_hash != fingerprint:
                raise HTTPException(409, detail={"code": "scan_request_conflict",
                    "message": "Identifikátor skenu už bol použitý s inými údajmi. Nový fyzický sken musí mať nové ID."})
            return {**previous.response, "replayed": True}

    _require_mutable_session(session)

    prefix = _product_code_prefix(supplier_code)
    identifier_service = ProductIdentifierService(db)
    from inventory_hub.services.receiving_scan_identity import match_scan
    pack = await packs.lookup_scan(db, session.supplier_id, code)
    matched_line, product = await match_scan(db, session, pack.piece_gtin if pack else code, prefix,
        line_id=request.line_id, resolve_line=_resolve_line, box=pack is not None)
    qty = packs.increment(pack, matched_line, product, qty)
    if matched_line is not None:
        if matched_line.received_qty + qty > fifo.MAX_QUANTITY:
            raise HTTPException(409, detail={"code": "scan_quantity_out_of_range", "message": "Prijaté množstvo je príliš veľké."})
        matched_line.received_qty += qty
        matched_line.status = _status_for(matched_line.received_qty, matched_line.ordered_qty)

    if session.status == ReceivingStatus.new:
        session.status = ReceivingStatus.in_progress
        session.started_at = datetime.now(timezone.utc)
    scan_event = ScanEvent(
        session_type=ScanSessionType.receiving, receiving_session_id=session.id,
        receiving_line_id=matched_line.id if matched_line else None, scanned_code=code,
        scanned_code_type=identifier_service.classify_barcode(code),
        product_id=product.id if product else None,
        match_method="box_scan" if pack else (matched_line.match_method or "invoice_code") if matched_line else None,
        quantity=qty, status=ScanStatus.active,
        scanned_by=_request_actor(http_request, request.scanned_by),
    )
    db.add(scan_event)
    unexpected = await _count_unexpected(db, session.id)
    result = {
        "status": matched_line.status if matched_line else "unexpected",
        "line": (await _line_dicts(db, session.supplier_id, [matched_line], prefix))[0] if matched_line else None,
        "summary": _summary_counts(session, unexpected),
        "request_id": str(request.request_id) if request.request_id is not None else None,
        "replayed": False,
    }
    if pack:
        result["pack"] = {"id": pack.id, "boxes": int(request.qty), "pieces": pack.pieces,
                          "stock_qty": int(request.qty) * pack.pieces, "piece_gtin": pack.piece_gtin}
    if request.request_id is not None:
        db.add(ReceivingScanRequest(request_id=request.request_id, session_id=session.id,
            scan_event_id=scan_event.id, request_hash=fingerprint, response=result))
        await db.flush()
    return result


@router.get("/suppliers/{supplier_code}/receiving/sessions/{session_id}/summary")
async def get_session_summary(
    supplier_code: str,
    session_id: int,
    db: AsyncSession = Depends(get_session),
):
    """Get receiving session summary with all lines."""
    session = await _get_session_for_supplier(db, supplier_code, session_id)
    prefix = _product_code_prefix(supplier_code)
    unexpected = await _count_unexpected(db, session.id)

    return {
        "session_id": session.id,
        "invoice_number": session.invoice_number,  # canonical
        "invoice_no": session.invoice_number,      # alias (frontend)
        "currency": session.invoice_currency,
        "warehouse": {"id": session.warehouse_id, "code": session.warehouse.code, "name": session.warehouse.name},
        "status": session.status.value,
        "posting_revision": receiving_operations.posting_revision(session),
        "archived": receiving_operations.archived(session),
        "reversed": bool((session.session_data or {}).get("receiving_reversed")),
        "direct_to_orders": receiving_operations.direct_quantities(session),
        "mixed_continuation": bool((session.session_data or {}).get("mixed_receiving")) and session.status != ReceivingStatus.completed,
        "last_operation": (session.session_data or {}).get("receiving_last_operation"),
        "lines": await _line_dicts(db, session.supplier_id, _lines_sorted(session), prefix),
        "summary": _summary_counts(session, unexpected),
    }


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/set-qty")
async def set_line_quantity(
    supplier_code: str,
    session_id: int,
    request: SetQtyRequest,
    db: AsyncSession = Depends(get_session),
    http_request: Request = None,
):
    """Manually set received quantity for a line. line_index is 0-based index in the sorted lines array."""
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)
    _require_mutable_session(session)

    lines = _lines_sorted(session)
    if request.line_index < 0 or request.line_index >= len(lines):
        raise HTTPException(400, detail="Invalid line_index")

    line = lines[request.line_index]
    old_qty = line.received_qty
    new_qty = Decimal(str(request.received_qty))
    line.received_qty = new_qty
    line.status = _status_for(new_qty, line.ordered_qty)

    if session.status == ReceivingStatus.new:
        session.status = ReceivingStatus.in_progress
        session.started_at = datetime.utcnow()

    # This is a manual quantity event, not a scan of the complete invoice EAN
    # source. Keep that source on the line and use one real bounded identifier
    # here; never truncate a barcode into a different invented identifier.
    product = line.__dict__.get("product")
    event_codes = (*verified_barcodes((line.ean or "",)), line.supplier_sku or "",
                   product.sku if product is not None else "")
    event_code = next((value for value in event_codes if value and len(value) <= 100), "")
    db.add(ScanEvent(
        session_type=ScanSessionType.receiving,
        receiving_session_id=session.id,
        receiving_line_id=line.id,
        scanned_code=event_code,
        quantity=new_qty - old_qty,
        match_method="manual",
        status=ScanStatus.active,
        scanned_by=_request_actor(http_request, "manual_edit"),
    ))

    unexpected = await _count_unexpected(db, session.id)
    prefix = _product_code_prefix(supplier_code)
    return {
        "success": True,
        "line": (await _line_dicts(db, session.supplier_id, [line], prefix))[0],
        "summary": _summary_counts(session, unexpected),
    }


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/lines/{line_index}/unit")
async def set_line_unit(supplier_code: str, session_id: int, line_index: int, request: SetUnitRequest,
                        db: AsyncSession = Depends(get_session)):
    """Set purchase conversion without rewriting invoice quantities or prices."""
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)
    _require_mutable_session(session)
    lines = _lines_sorted(session)
    if not 0 <= line_index < len(lines):
        raise HTTPException(400, detail="Invalid line_index")
    line = lines[line_index]
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    product = await db.get(Product, line.product_id) if line.product_id is not None else None
    if product is None:
        raise HTTPException(409, detail={"code": "receiving_product_preparation_required"})
    if product.item_type == "service":
        raise HTTPException(409, detail={"code": "stock_item_required"})
    factor = Decimal(request.purchase_to_stock_factor)
    try:
        for quantity in (line.ordered_qty, line.received_qty):
            amount, _ = receipt_values(quantity, line.unit_price, factor)
            validate_stock_quantity(amount, product.stock_unit)
    except ItemUnitError as error:
        raise HTTPException(422, detail={"code": error.code}) from None
    if line.received_qty and factor != line.purchase_to_stock_factor and await db.scalar(text(
            "SELECT 1 FROM scan_events WHERE receiving_line_id=:line AND match_method='box_scan' LIMIT 1"),
            {"line": line.id}):
        packs.reject("pack_reset_before_unit_change")
    line.purchase_unit, line.purchase_to_stock_factor = request.purchase_unit, factor
    line.conversion_stock_unit = product.stock_unit
    await packs.validate_line_unit(db, session.supplier_id, line, product.id)
    await db.flush()
    prefix = _product_code_prefix(supplier_code)
    return {"success": True, "line": (await _line_dicts(db, session.supplier_id, [line], prefix))[0],
            "summary": _summary_counts(session, await _count_unexpected(db, session.id))}


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/accept-all")
async def accept_all_items(
    supplier_code: str,
    session_id: int,
    request: AcceptAllRequest = Body(default=AcceptAllRequest()),
    db: AsyncSession = Depends(get_session),
):
    """Mark items as fully received (received_qty = ordered_qty)."""
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)
    _require_mutable_session(session)

    updated = 0
    for line in _lines_sorted(session):
        if request.only_pending and line.status != "pending":
            continue
        if line.received_qty != line.ordered_qty and line.ordered_qty > 0:
            line.received_qty = line.ordered_qty
            line.status = "matched"
            updated += 1

    if updated and session.status == ReceivingStatus.new:
        session.status = ReceivingStatus.in_progress
        session.started_at = datetime.utcnow()

    unexpected = await _count_unexpected(db, session.id)
    prefix = _product_code_prefix(supplier_code)
    return {
        "success": True,
        "updated_count": updated,
        "lines": await _line_dicts(db, session.supplier_id, _lines_sorted(session), prefix),
        "summary": _summary_counts(session, unexpected),
        "message": f"Accepted {updated} items",
    }


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/reset-all")
async def reset_all_items(
    supplier_code: str,
    session_id: int,
    db: AsyncSession = Depends(get_session),
):
    """Reset all received quantities to 0."""
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)
    _require_mutable_session(session)

    updated = 0
    for line in session.lines:
        if line.received_qty != 0:
            line.received_qty = Decimal("0")
            updated += 1
        line.status = "pending"

    unexpected = await _count_unexpected(db, session.id)
    prefix = _product_code_prefix(supplier_code)
    return {
        "success": True,
        "updated_count": updated,
        "lines": await _line_dicts(db, session.supplier_id, _lines_sorted(session), prefix),
        "summary": _summary_counts(session, unexpected),
        "message": f"Reset {updated} items",
    }


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/finalize")
async def finalize_session(
    supplier_code: str,
    session_id: int,
    request: FinalizeRequest = Body(default=FinalizeRequest()),
    db: AsyncSession = Depends(get_session),
    http_request: Request = None,
):
    """Finalize once; retries return the original committed result.

    Session mutations serialize on the session row. Balance creation and
    weighted-average updates use ordered row locks across receiving sessions.
    """
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)

    revision = receiving_operations.posting_revision(session)
    if (request.expected_posting_revision is not None and request.expected_posting_revision != revision
            or revision > 0 and request.expected_posting_revision is None):
        raise HTTPException(409, detail={"code": "receiving_posting_revision_changed"})
    if receiving_operations.archived(session):
        raise HTTPException(409, detail={"code": "receiving_archived"})
    split = (getattr(session, "session_data", None) or {}).get("receipt_split")
    if split and (request.open_remainder or request.direct_to_orders):
        for name in ("open_remainder", "direct_to_orders"):
            if getattr(request, name) != {int(k): Decimal(v) for k, v in split[name].items()}:
                raise HTTPException(409, detail={"code": "receiving_direct_changed"})
        return split["result"]
    if session.status == ReceivingStatus.completed:
        if request.open_remainder:
            raise HTTPException(409, detail={"code": "receiving_direct_changed"})
        result = (session.session_data or {}).get("finalize_result")
        if request.direct_to_orders and request.direct_to_orders != {
                int(key): Decimal(value) for key, value in (result or {}).get("direct_to_orders", {}).items()}:
            raise HTTPException(409, detail={"code": "receiving_direct_changed"})
        if not result:
            # Backward compatibility for sessions finalized before result
            # snapshots existed. Never append movements on this path.
            movements = (await db.execute(select(StockMovement).where(
                StockMovement.reference_type == "receiving_session",
                StockMovement.reference_id == str(session.id),
            ))).scalars().all()
            keys = {movement.idempotency_key for movement in movements}
            skipped = [
                {"line_number": line.line_number, "reason": "Historical completed line has no receiving movement"}
                for line in session.lines
                if line.received_qty > 0 and receiving_operations.movement_key(session, line.id) not in keys
            ]
            result = await _finalize_result(db, session, len(movements), None, skipped)
            session.session_data = {**(session.session_data or {}), "finalize_result": result}
        await db.commit()
        _sync_finalized_invoice(supplier_code, result)
        return result

    _require_mutable_session(session)
    lines = _lines_sorted(session)
    if request.direct_to_orders or request.open_remainder:
        expected = {line.id: line.ordered_qty - line.received_qty for line in lines
                    if line.ordered_qty > line.received_qty and
                    not (line.__dict__.get('product') and line.product.item_type == 'service')}
        quantities = list(request.direct_to_orders.values()) + list(request.open_remainder.values())
        if (any(not q.is_finite() or q <= 0 or q >= Decimal("1e12") or q != q.quantize(Decimal("0.001")) for q in quantities)
                or set(expected) != request.direct_to_orders.keys() | request.open_remainder.keys()
                or any(total != request.direct_to_orders.get(key, 0) + request.open_remainder.get(key, 0)
                       for key, total in expected.items())):
            raise HTTPException(409, detail={"code": "receiving_direct_changed"})
    incomplete = sum(1 for ln in lines if ln.status in ("pending", "partial"))
    if incomplete and not request.force:
        raise HTTPException(
            400,
            detail=f"{incomplete} lines not fully received. Use force=true to finalize anyway.",
        )
    await _require_invoice_receiving(db, session.supplier_id, session.invoice_number, session.id)

    # Validate the entire receipt before resolving products or writing stock.
    # force only allows quantities not received; it never overrides identity
    # or cost validation. Unknown acquisition cost needs explicit support in
    # the future valuation model, not a guessed zero or old average.
    for line in lines:
        if not line.received_qty.is_finite() or line.received_qty < 0:
            raise HTTPException(409, detail=f"Riadok {line.line_number}: oprav neplatné prijaté množstvo.")
        if line.received_qty == 0:
            continue
        if not line.product_id and not (line.ean or "").strip() and not (line.supplier_sku or "").strip():
            raise HTTPException(409, detail=(
                f"Riadok {line.line_number}: produkt nemá priradenie, EAN ani kód dodávateľa. "
                "Oprav identifikáciu produktu pred dokončením príjmu."
            ))

    supplier = await _get_supplier(db, supplier_code)
    prefix = _product_code_prefix(supplier_code)
    identifier_service = ProductIdentifierService(db)
    products_created = 0
    resolved = []
    skipped = []

    try:
        await receiving_source.lock_supplier(db, supplier.id)
        await receiving_source.validate_session(db, session, supplier_code,
            settings.INVENTORY_DATA_ROOT, _parse_invoice_csv)
    except receiving_source.ReceivingSourceError as error:
        raise HTTPException(409, detail=error.detail) from None

    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": IDENTITY_WRITE_LOCK})
    warehouse = await db.scalar(select(Warehouse).where(Warehouse.id == session.warehouse_id,
        Warehouse.is_active.is_(True)).with_for_update(read=True).execution_options(populate_existing=True))
    if warehouse is None:
        raise HTTPException(409, detail={"code": "receiving_warehouse_inactive"})
    for line in lines:
        if line.received_qty <= 0:
            continue
        product, created, reason = await _ensure_product_for_line(
            db, supplier, line, prefix, session.invoice_number, identifier_service
        )
        if product is None:
            raise HTTPException(409, detail=(
                f"Riadok {line.line_number}: produkt nemožno priradiť ({reason}). "
                "Oprav identifikáciu produktu pred dokončením príjmu."
            ))
        products_created += int(created)
        line.product_id = product.id
        if product.item_type == "service":
            skipped.append({"line_number": line.line_number, "product_id": product.id,
                            "reason": "service_outside_stock"})
        else:
            resolved.append((line, product))

    for line, product in resolved:
        if line.unit_price is None or not line.unit_price.is_finite() or line.unit_price < 0:
            raise HTTPException(409, detail=(
                f"Riadok {line.line_number}: chýba platná nákupná cena. "
                "Správca musí opraviť cenu v uloženom riadku nedokončeného príjmu; "
                "samotná výmena CSV ho neaktualizuje. Príjem bez známej nákupnej ceny zatiaľ nie je podporovaný."
            ))

    balances = await _lock_stock_balances(db, session.warehouse_id, {product.id for _, product in resolved})
    for line, product in resolved:
        await _write_stock_for_line(db, session, line, product, supplier_code, balances[product.id],
                                    operator_name=_request_actor(http_request, "receiving"))

    session.status = ReceivingStatus.in_progress if request.open_remainder else ReceivingStatus.completed
    session.finished_at = None if request.open_remainder else datetime.now(timezone.utc)
    result = await _finalize_result(db, session, len(resolved), products_created, skipped)
    if request.direct_to_orders:
        result["direct_to_orders"] = {str(key): str(value) for key, value in request.direct_to_orders.items()}
        result["direct_confirmed_by"] = _request_actor(http_request, "receiving")
    data = {key: value for key, value in (session.session_data or {}).items() if key != "receiving_reversed"}
    if request.open_remainder:
        result["open_remainder"] = {str(key): str(value) for key, value in request.open_remainder.items()}
        data["receipt_split"] = {"open_remainder": result["open_remainder"],
                                 "direct_to_orders": result.get("direct_to_orders", {}), "result": result}
        data["mixed_receiving"] = True
    else:
        data["finalize_result"] = result
    session.session_data = data

    # The index is outside the DB transaction. Commit first, so a failed
    # ledger write never marks the invoice processed in the filesystem.
    await db.commit()
    if not request.open_remainder:
        _sync_finalized_invoice(supplier_code, result)
    return result


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/pause")
async def pause_session(
    supplier_code: str,
    session_id: int,
    db: AsyncSession = Depends(get_session),
):
    """Pause receiving session."""
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)

    if session.status not in (ReceivingStatus.new, ReceivingStatus.in_progress):
        raise HTTPException(400, detail=f"Cannot pause session in status {session.status.value}")

    session.status = ReceivingStatus.paused
    session.paused_at = datetime.utcnow()

    total_scans = await _count_scans(db, session.id)
    lines = list(session.lines)
    stats = {
        "total_lines": len(lines),
        "received_complete": sum(1 for ln in lines if ln.status == "matched"),
        "received_partial": sum(1 for ln in lines if ln.status == "partial"),
        "not_received": sum(1 for ln in lines if ln.status == "pending"),
        "total_scans": total_scans,
    }

    # Sync filesystem invoice index (UI tabs Nové/Prebieha/Dokončené read it)
    try:
        _update_invoice_status(supplier_code, session.invoice_number, "in_progress", {
            "current_session_id": str(session.id),
            "paused_at": session.paused_at.isoformat(),
            "pause_stats": stats,
        })
    except Exception:
        pass

    return {
        "success": True,
        "invoice_number": session.invoice_number,
        "invoice_no": session.invoice_number,
        "session_id": session.id,
        "paused_at": session.paused_at.isoformat(),
        "stats": stats,
        "message": "Session paused",
    }


@router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/resume")
async def resume_session(
    supplier_code: str,
    session_id: int,
    db: AsyncSession = Depends(get_session),
):
    """Resume paused receiving session; returns lines + scan history."""
    session = await _get_session_for_supplier(db, supplier_code, session_id, lock=True)

    if session.status != ReceivingStatus.paused:
        raise HTTPException(400, detail=f"Cannot resume session in status {session.status.value}")
    await _require_invoice_receiving(db, session.supplier_id, session.invoice_number, session.id)

    session.status = ReceivingStatus.in_progress
    resumed_at = datetime.utcnow()

    stmt = (
        select(ScanEvent)
        .where(ScanEvent.receiving_session_id == session.id, ScanEvent.status == ScanStatus.active)
        .order_by(ScanEvent.scanned_at.asc())
    )
    result = await db.execute(stmt)
    scans = [
        {
            "ts": ev.scanned_at.isoformat() if ev.scanned_at else None,
            "code": ev.scanned_code,
            "qty": float(ev.quantity),
            "status": ev.match_method or "scan",
        }
        for ev in result.scalars().all()
    ]

    prefix = _product_code_prefix(supplier_code)
    return {
        "session_id": session.id,
        "invoice_number": session.invoice_number,
        "invoice_no": session.invoice_number,
        "lines": await _line_dicts(db, session.supplier_id, _lines_sorted(session), prefix),
        "scans": scans,
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "resumed_at": resumed_at.isoformat(),
    }


@router.get("/suppliers/{supplier_code}/invoices/{invoice_no}/active-session")
async def get_active_session(
    supplier_code: str,
    invoice_no: str,
    db: AsyncSession = Depends(get_session),
    include_closed: bool = False,
):
    """Return the active (new/in_progress/paused) session for an invoice, if any."""
    supplier = await _get_supplier(db, supplier_code)

    stmt = (
        select(ReceivingSession)
        .options(selectinload(ReceivingSession.lines))
        .where(
            ReceivingSession.supplier_id == supplier.id,
            ReceivingSession.invoice_number == invoice_no,
        )
        .order_by(ReceivingSession.created_at.desc())
        .limit(1)
    )
    if not include_closed:
        stmt = stmt.where(ReceivingSession.status.in_(ACTIVE_STATUSES),
            ReceivingSession.session_data["receiving_archive"].astext.is_(None))
    result = await db.execute(stmt)
    session = result.scalar_one_or_none()

    if not session:
        return {"has_session": False, "session": None}

    scans_count = await _count_scans(db, session.id)
    return {
        "has_session": True,
        "session": {
            "session_id": session.id,
            "status": session.status.value,
            "archived": receiving_operations.archived(session),
            "created_at": session.created_at.isoformat() if session.created_at else None,
            "is_paused": session.status == ReceivingStatus.paused,
            "paused_at": session.paused_at.isoformat() if session.paused_at else None,
            "lines_count": len(session.lines),
            "scans_count": scans_count,
            "stats": {
                "matched": sum(1 for ln in session.lines if ln.status == "matched"),
                "partial": sum(1 for ln in session.lines if ln.status == "partial"),
                "pending": sum(1 for ln in session.lines if ln.status == "pending"),
            },
        },
    }


@router.post("/suppliers/{supplier_code}/invoices/{invoice_no}/reopen")
async def reopen_invoice(supplier_code: str, invoice_no: str, db: AsyncSession = Depends(get_session)):
    """Old status-only toggles must use the reviewed recovery workflow."""
    supplier = await _get_supplier(db, supplier_code)
    session_id = await db.scalar(select(ReceivingSession.id).where(
        ReceivingSession.supplier_id == supplier.id, ReceivingSession.invoice_number == invoice_no))
    raise HTTPException(409, detail={"code": "receiving_recovery_required", "session_id": session_id})


async def _operation_call(operation):
    try:
        return await operation
    except (receiving_operations.ReceivingOperationError, fifo.FifoError, StockPublicationHoldError) as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None


@product_router.get("/suppliers/{supplier_code}/receiving/sessions/{session_id}/operations")
async def receiving_operation_history(supplier_code: str, session_id: int, db: AsyncSession = Depends(get_session)):
    return await _operation_call(receiving_operations.history(db, supplier_code, session_id))


@product_router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/operations/preview")
async def preview_receiving_operation(supplier_code: str, session_id: int,
    payload: ReceivingOperationPreview, http_request: Request, db: AsyncSession = Depends(get_session)):
    return await _operation_call(receiving_operations.preview(db, supplier_code, session_id, payload,
        _request_actor(http_request, "operator")))


@product_router.get("/suppliers/{supplier_code}/receiving/sessions/{session_id}/operations/{operation_id}")
async def get_receiving_operation(supplier_code: str, session_id: int, operation_id: UUID,
                                  db: AsyncSession = Depends(get_session)):
    return await _operation_call(receiving_operations.get(db, supplier_code, session_id, operation_id))


@product_router.post("/suppliers/{supplier_code}/receiving/sessions/{session_id}/operations/{operation_id}/apply")
async def apply_receiving_operation(supplier_code: str, session_id: int, operation_id: UUID,
    payload: ReceivingOperationApply, http_request: Request, db: AsyncSession = Depends(get_session)):
    result = await _operation_call(receiving_operations.apply(db, supplier_code, session_id, operation_id, payload,
        _request_actor(http_request, "operator")))
    # The supplier invoice index overlays the current database state at read time.
    # Replaying an old operation must not write an older status into source files.
    return result


@router.get("/suppliers/{supplier_code}/receiving/sessions")
async def list_sessions(
    supplier_code: str,
    status: Optional[str] = None,
    limit: int = Query(default=50, le=100),
    db: AsyncSession = Depends(get_session),
    include_archived: bool = False,
):
    """List receiving sessions for supplier."""
    supplier = await _get_supplier(db, supplier_code)

    stmt = (
        select(ReceivingSession)
        .where(ReceivingSession.supplier_id == supplier.id)
        .order_by(ReceivingSession.created_at.desc())
        .limit(limit)
    )
    if status:
        try:
            stmt = stmt.where(ReceivingSession.status == ReceivingStatus(status))
        except ValueError:
            pass
    if not include_archived:
        stmt = stmt.where(ReceivingSession.session_data["receiving_archive"].astext.is_(None))

    result = await db.execute(stmt)
    sessions = result.scalars().all()

    return [
        {
            "session_id": s.id,
            "invoice_number": s.invoice_number,
            "invoice_no": s.invoice_number,
            "status": s.status.value,
            "archived": receiving_operations.archived(s),
            "posting_revision": receiving_operations.posting_revision(s),
            "total_lines": s.total_lines,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "finished_at": s.finished_at.isoformat() if s.finished_at else None,
        }
        for s in sessions
    ]


# Include only after every protected receiving route has been registered.
router.include_router(product_router)
