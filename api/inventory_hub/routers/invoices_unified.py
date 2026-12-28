# inventory_hub/routers/invoices_unified.py
"""
Unified Invoice Management Router - uses uploaded_invoices table.

Upload → Save file + DB record → List in /invoices
receiving_sessions is created only when "Príjem" workflow starts.
"""
from __future__ import annotations
import asyncio
import re
from pathlib import Path
from datetime import datetime, date
from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Depends, Query, UploadFile, File, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from inventory_hub.access import admin_access, operator_access
from inventory_hub.file_access import stored_document_path, document_response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from inventory_hub.database import get_session
from inventory_hub.services.invoice_issuers import related_purchase_invoices
from inventory_hub.services import invoice_completeness, invoice_evidence, invoice_products, invoice_progress, total_outdoor_evidence
from inventory_hub.services import invoice_statement_fill
from inventory_hub.services import invoice_batch_payments as batch_payments
from inventory_hub.services import invoice_finance as finance
from inventory_hub.services import invoice_processing as processing
from inventory_hub.invoice_processing_types import InvoiceProcessingApply, InvoiceProcessingPreview

class InvoiceRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": {
                    "code": "invoice_invalid_request", "known_unapplied": True}})
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response
        return handler


router = APIRouter(prefix="/invoices", tags=["Invoice Management"], route_class=InvoiceRoute,
                   dependencies=[Depends(operator_access)])

# ============================================================================
# Constants
# ============================================================================

from inventory_hub.settings import settings

# ============================================================================
# Pydantic Models
# ============================================================================

class PaymentStatus(str, Enum):
    unpaid = "unpaid"
    partial = "partial"
    paid = "paid"


class InvoiceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: StrictInt = Field(ge=0)
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    due_date: Optional[date] = None
    currency: Optional[str] = None
    total_amount: Optional[Decimal] = None
    vat_rate: Optional[Decimal] = None
    vat_included: Optional[bool] = None
    items_count: Optional[int] = Field(default=None, ge=0)
    notes: Optional[str] = None
    payment_needs_review: Optional[bool] = None

    @field_validator("total_amount", "vat_rate")
    @classmethod
    def exact_amount(cls, value):
        return None if value is None else finance.amount_value(value)

    @field_validator("vat_rate")
    @classmethod
    def tax_rate(cls, value):
        if value is not None and not 0 <= value <= 100:
            raise ValueError("VAT rate must be between zero and 100")
        return value

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value):
        if value is not None:
            value = value.upper()
            if not re.fullmatch(r"[A-Z]{3}", value):
                raise ValueError("Use a three-letter currency code")
        return value


class PaymentUpdateRequest(BaseModel):
    payment_status: PaymentStatus
    paid_amount: Optional[Decimal] = None
    paid_at: Optional[datetime] = None


# ============================================================================
# Endpoints
# ============================================================================

async def _progress_configs():
    # Reuse the read-only, secret-free supplier card projection.
    from inventory_hub.routers.suppliers import list_suppliers
    return await asyncio.to_thread(list_suppliers)


@router.get("/progress")
async def invoice_progress_report(year: int = Query(ge=2000, le=2100), db: AsyncSession = Depends(get_session)):
    return await invoice_progress.report(db, await _progress_configs(), year)


async def _progress_write(operation, payload, request, db):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    try:
        result = await operation(db, await _progress_configs(), payload, _actor(request))
        await db.commit()
        return result
    except InvoiceArchiveError as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


@router.post("/progress/names", dependencies=[Depends(admin_access)])
async def add_progress_names(payload: invoice_progress.Roster, request: Request,
                             db: AsyncSession = Depends(get_session)):
    return await _progress_write(invoice_progress.add_names, payload, request, db)


@router.post("/progress/compare")
async def compare_progress_list(payload: invoice_progress.Statement, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    try:
        return await invoice_progress.compare(db, await _progress_configs(), payload)
    except InvoiceArchiveError as error:
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


@router.post("/progress/lists")
async def save_progress_list(payload: invoice_progress.Statement, request: Request,
                             db: AsyncSession = Depends(get_session)):
    return await _progress_write(invoice_progress.save_list, payload, request, db)


@router.post("/progress/fill/{mode}", dependencies=[Depends(admin_access)])
async def fill_invoice_headers(mode: Literal["preview", "apply"], payload: invoice_statement_fill.FillRequest,
                               request: Request, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    if (mode == "apply") != payload.confirmed:
        raise HTTPException(422, detail={"code": "invoice_invalid_request", "known_unapplied": True})
    try:
        result = await invoice_statement_fill.fill(db, payload, _actor(request))
        if payload.confirmed:
            await db.commit()
        return result
    except (InvoiceArchiveError, processing.InvoiceProcessingError) as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


@router.post("/progress/total-outdoor/{mode}", dependencies=[Depends(admin_access)])
async def total_outdoor_details(mode: Literal["preview", "apply"], payload: total_outdoor_evidence.Statement,
                                request: Request, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    if (mode == "apply") != payload.confirmed:
        raise HTTPException(422, detail={"code": "invoice_invalid_request", "known_unapplied": True})
    try:
        result = await total_outdoor_evidence.reconcile(db, payload, _actor(request))
        if payload.confirmed:
            await db.commit()
        return result
    except InvoiceArchiveError as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


@router.get("/supplier-options")
async def supplier_filter_options(db: AsyncSession = Depends(get_session)):
    """Names only; historic invoice owners remain filterable after deactivation."""
    rows = await db.execute(text("""SELECT s.code,s.name FROM suppliers s
        WHERE s.is_active=true OR EXISTS (
            SELECT 1 FROM uploaded_invoices ui WHERE ui.supplier_id=s.id AND ui.direction='purchase')
        ORDER BY s.name,s.code"""))
    return [{"code": row.code, "name": row.name} for row in rows.fetchall()]


@router.get("/suppliers")
async def list_all_suppliers(db: AsyncSession = Depends(get_session), include_archived: bool = Query(False)):
    """
    List ALL suppliers (not just those with invoices).
    Uses LEFT OUTER JOIN to include suppliers with 0 invoices.
    """
    sql = text("""
        SELECT 
            s.id,
            s.code,
            s.name,
            COALESCE(COUNT(ui.id), 0) as invoice_count
        FROM suppliers s
        LEFT OUTER JOIN uploaded_invoices ui ON s.id = ui.supplier_id
          AND (CAST(:include_archived AS boolean) OR ui.archived_at IS NULL)
        WHERE s.is_active = true
        GROUP BY s.id, s.code, s.name
        ORDER BY s.name
    """)
    
    result = await db.execute(sql, {"include_archived": include_archived is True})
    financial = await finance.financial_rows(db, conditions="ui.direction='purchase'" +
        ("" if include_archived is True else " AND ui.archived_at IS NULL"))
    suppliers = [
        {
            "id": row.id,
            "code": row.code,
            "name": row.name,
            "invoice_count": row.invoice_count,
            **finance.summarize([item for item in financial if item['supplier_id'] == row.id]),
        }
        for row in result.fetchall()
    ]
    
    return {"suppliers": suppliers}


@router.get("/documents/overview")
async def document_overview(invoice_id: int | None = None, supplier_code: str | None = None,
                            ids: Annotated[list[int] | None, Query(max_length=100)] = None,
                            db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import invoice_related
    return {"files": await invoice_related.listing(db, invoice_id, supplier_code),
            "payments": await invoice_progress.b2b_balances(db, [invoice_id] if invoice_id else ids)}


async def _document_call(db, operation, *, commit=False):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    try:
        result = await operation
        if commit:
            await db.commit()
        return result
    except InvoiceArchiveError as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


@router.post("/documents/related")
async def upload_related(request: Request, file: UploadFile = File(...), kind: str = Form(...),
                         supplier_code: str | None = Form(None), invoice_id: int | None = Form(None),
                         reference: str | None = Form(None, max_length=100), db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import invoice_related, invoice_archive
    return await _document_call(db, invoice_related.add(db, filename=file.filename,
        content=await file.read(invoice_archive.MAX_FILE + 1), kind=kind, code=supplier_code, invoice_id=invoice_id,
        reference=reference, actor=_actor(request)), commit=True)


@router.post("/documents/related/{identifier}/link/{invoice_id}")
async def link_related(identifier: int, invoice_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import invoice_related
    return await _document_call(db, invoice_related.link(db, identifier, invoice_id, _actor(request)), commit=True)


@router.get("/documents/related/{identifier}")
async def download_related(identifier: int, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services import invoice_related
    return await _document_call(db, invoice_related.download(db, identifier))


@router.post("/upload")
async def upload_invoice(
    supplier_code: Optional[str] = Form(None),
    file: UploadFile = File(...),
    invoice_number: Optional[str] = Form(None),
    invoice_date: Optional[str] = Form(None),
    due_date: Optional[str] = Form(None),
    vat_included: bool = Form(True),
    gross_total: Annotated[str | None, Form(max_length=32)] = None,
    gross_currency: Annotated[str | None, Form(max_length=3)] = None,
    duplicate_approval: Annotated[str | None, Form(max_length=64)] = None,
    service_issuer: Annotated[str | None, Form()] = None,
    service_total: Annotated[str | None, Form()] = None,
    service_currency: Annotated[str | None, Form()] = None,
    historical_import: Annotated[bool, Form()] = False,
    db: AsyncSession = Depends(get_session),
):
    """Canonical supplier upload, shared by every frontend entry point."""
    from inventory_hub.services import invoice_upload
    from inventory_hub.services.invoice_archive import InvoiceArchiveError, MAX_FILE
    content = await file.read(MAX_FILE + 1)
    try:
        return await invoice_upload.upload(db, supplier_code=supplier_code,
            filename=file.filename, content=content, invoice_number=invoice_number,
            invoice_date=invoice_date, due_date=due_date, vat_included=vat_included,
            service_issuer=service_issuer, service_total=service_total, service_currency=service_currency,
            historical_import=historical_import, duplicate_approval=duplicate_approval, gross_total=gross_total, gross_currency=gross_currency)
    except InvoiceArchiveError as error:
        await db.rollback()
        detail = {"code": error.code, "known_unapplied": True}
        if hasattr(error, "comparison"):
            detail["comparison"] = error.comparison
        raise HTTPException(error.status, detail=detail) from None


@router.post("/completeness/preview")
async def preview_checklist(file: UploadFile = File(...), supplier_code: str = Form("", max_length=50)):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    content = await file.read(invoice_completeness.MAX_CHECKLIST_BYTES + 1)
    try:
        return await asyncio.to_thread(invoice_completeness.parse, file.filename or "", content, supplier_code)
    except InvoiceArchiveError as error:
        raise HTTPException(error.status, detail={"code": error.code}) from None


@router.post("/completeness/compare")
async def compare_checklist(payload: invoice_completeness.ChecklistRequest, db: AsyncSession = Depends(get_session)):
    return await invoice_completeness.compare(db, payload)


@router.post("/completeness/register")
async def register_checklist(payload: invoice_completeness.ChecklistRequest, request: Request,
                             db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    try:
        result = await invoice_completeness.register_missing(db, payload, _actor(request))
        await db.commit()
        return result
    except InvoiceArchiveError as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


class AtomerInvoiceCards(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_ids: list[StrictInt] = Field(min_length=1, max_length=100)
    preview_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    confirmed: bool = False


@router.post("/{invoice_id}/warmpeace-cards/{mode}", dependencies=[Depends(admin_access)])
async def warmpeace_cards(invoice_id: int, mode: Literal["preview", "apply"], payload: AtomerInvoiceCards,
                          request: Request, db: AsyncSession = Depends(get_session)):
    from sqlalchemy.exc import IntegrityError
    from inventory_hub.services import warmpeace_cards as service
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    if (mode == 'apply') != payload.confirmed or payload.confirmed != bool(payload.preview_hash):
        raise HTTPException(422, detail={"code": "invoice_invalid_request", "known_unapplied": True})
    try:
        result = await service.prepare(db, invoice_id, payload.line_ids, actor=_actor(request),
                                       preview_hash=payload.preview_hash)
        if mode == 'apply':
            await db.commit()
        return result
    except (InvoiceArchiveError, IntegrityError) as error:
        await db.rollback()
        raise HTTPException(409, detail={"code": "invoice_atomer_identity_changed", "known_unapplied": True}) from error


@router.post("/{invoice_id}/reparse-northfinder-pdf")
async def reparse_northfinder_pdf(invoice_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    return await _reparse_pdf(invoice_id, request, db, northfinder_only=True)


@router.post("/{invoice_id}/reparse-supplier-pdf")
async def reparse_supplier_pdf(invoice_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    return await _reparse_pdf(invoice_id, request, db, northfinder_only=False)


async def _reparse_pdf(invoice_id, request, db, *, northfinder_only):
    from inventory_hub.services import invoice_upload
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    try:
        return await invoice_upload.reparse_supplier_pdf(db, invoice_id, actor=_actor(request),
                                                         northfinder_only=northfinder_only)
    except InvoiceArchiveError as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


@router.get("")
async def list_invoices(
    direction: Literal["purchase", "sale"] = Query("purchase"),
    include_archived: bool = Query(False),
    # Filter row parameters
    f_invoice_number: Optional[str] = Query(None, description="Invoice number (partial match)"),
    f_supplier: Optional[str] = Query(None, description="Supplier/shop name or code (partial match)"),
    supplier_code: Optional[str] = Query(None, min_length=1, max_length=100),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    due_from: Optional[date] = Query(None),
    due_to: Optional[date] = Query(None),
    f_amount_min: Optional[Decimal] = Query(None),
    f_amount_max: Optional[Decimal] = Query(None),
    f_items_min: Optional[int] = Query(None),
    f_items_max: Optional[int] = Query(None),
    f_currency: Optional[str] = Query(None),
    payment_status: Optional[Literal["unpaid", "partial", "paid", "unknown"]] = Query(None),
    receiving_status: Optional[str] = Query(None),
    is_overdue: Optional[bool] = Query(None),
    # Sorting
    sort_by: str = Query("created_at"),
    sort_order: str = Query("desc"),
    # Pagination
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_session),
):
    """List all invoices with server-side filtering."""
    # Build WHERE conditions
    conditions = ["ui.direction = :direction"]
    if include_archived is not True:
        conditions.append("ui.archived_at IS NULL")
    params = {"direction": direction}
    
    if f_invoice_number:
        conditions.append("(ui.invoice_number ILIKE :inv_num OR ui.original_filename ILIKE :inv_num)")
        params["inv_num"] = f"%{f_invoice_number}%"
    
    if supplier_code:
        conditions.append("s.code = :supplier_code")
        params["supplier_code"] = supplier_code

    if f_supplier:
        owner = "s" if direction == "purchase" else "sh"
        conditions.append(f"({owner}.name ILIKE :supplier OR {owner}.code ILIKE :supplier OR ui.issuer_name ILIKE :supplier)")
        params["supplier"] = f"%{f_supplier}%"
    
    if date_from:
        conditions.append("ui.invoice_date >= :date_from")
        params["date_from"] = date_from
    
    if date_to:
        conditions.append("ui.invoice_date <= :date_to")
        params["date_to"] = date_to
    
    if due_from:
        conditions.append("ui.due_date >= :due_from")
        params["due_from"] = due_from
    
    if due_to:
        conditions.append("ui.due_date <= :due_to")
        params["due_to"] = due_to
    
    if f_amount_min is not None:
        conditions.append("ui.total_amount >= :amount_min")
        params["amount_min"] = f_amount_min
    
    if f_amount_max is not None:
        conditions.append("ui.total_amount <= :amount_max")
        params["amount_max"] = f_amount_max
    
    if f_items_min is not None:
        conditions.append("COALESCE(ui.items_count, 0) >= :items_min")
        params["items_min"] = f_items_min
    
    if f_items_max is not None:
        conditions.append("COALESCE(ui.items_count, 0) <= :items_max")
        params["items_max"] = f_items_max
    
    if f_currency:
        conditions.append("ui.currency = :currency")
        params["currency"] = f_currency.upper()
    
    if receiving_status:
        if receiving_status == "processed_without_stock":
            conditions.append("ui.processing_status = 'processed_without_stock'")
        elif receiving_status == "not_started":
            conditions.append("ui.receiving_session_id IS NULL AND ui.processing_status = 'unprocessed'")
        else:
            conditions.append("rs.status = :receiving_status")
            params["receiving_status"] = receiving_status
    
    where_clause = " AND ".join(conditions) if conditions else "1=1"
    financial_rows = await finance.financial_rows(db, conditions=where_clause, params=params)
    finances = {row["id"]: finance.snapshot(row) for row in financial_rows}
    financial_rows = [row for row in financial_rows
        if (payment_status is None or finances[row["id"]]["status"] == payment_status)
        and (is_overdue is None or finances[row["id"]]["is_overdue"] == is_overdue)]
    if payment_status is not None or is_overdue is not None:
        conditions.append("ui.id = ANY(:financial_ids)")
        params["financial_ids"] = [row["id"] for row in financial_rows]
        where_clause = " AND ".join(conditions)
    
    # Sorting
    sort_columns = {
        "invoice_number": "ui.invoice_number",
        "invoice_date": "ui.invoice_date",
        "due_date": "ui.due_date",
        "total_amount": "ui.total_amount",
        "supplier_name": "COALESCE(ui.issuer_name,s.name,sh.name,sh.code)",
        "created_at": "ui.created_at",
        "original_filename": "ui.original_filename",
        "receiving_status": "COALESCE(rs.status,'not_started')",
    }
    sort_col = sort_columns.get(sort_by, "ui.created_at")
    sort_dir = "DESC" if sort_order.lower() == "desc" else "ASC"
    if sort_by in ("total_amount", "outstanding_amount", "payment_status"):
        # Sort the exact displayed financial snapshot before SQL pagination.
        # Do not rebuild payment/VAT rules in an ORDER BY expression.
        params["sort_ids"] = finance.sorted_invoice_ids(financial_rows, finances,
            sort_by=sort_by, descending=sort_dir == "DESC")
        sort_col = "array_position(CAST(:sort_ids AS bigint[]),ui.id)"
        sort_dir = "ASC"
    
    # Count query
    count_sql = text(f"""
        SELECT COUNT(*) 
        FROM uploaded_invoices ui
        LEFT JOIN suppliers s ON ui.supplier_id = s.id
        LEFT JOIN shops sh ON ui.shop_id = sh.id
        LEFT JOIN receiving_sessions rs ON ui.receiving_session_id = rs.id AND rs.supplier_id = ui.supplier_id
        WHERE {where_clause}
    """)
    
    count_result = await db.execute(count_sql, params)
    total = count_result.scalar() or 0
    
    # Data query
    offset = (page - 1) * page_size
    params["limit"] = page_size
    params["offset"] = offset
    
    data_sql = text(f"""
        SELECT 
            ui.id,
            ui.supplier_id,
            s.code as supplier_code,
            COALESCE(ui.issuer_name,s.name) as supplier_name,
            ui.direction, ui.document_type, ui.source_kind, ui.payment_revision,ui.is_service_invoice,
            ui.processing_status, ui.processing_revision, ui.archived_at,
            sh.code as shop_code, sh.name as shop_name,
            ui.original_filename,
            ui.stored_filename,
            ui.file_path,
            ui.file_size_bytes,
            ui.file_type,
            ui.invoice_number,
            ui.invoice_date,
            ui.due_date,
            ui.currency,
            ui.total_amount,
            ui.total_without_vat,
            ui.vat_amount,
            ui.total_with_vat,
            ui.vat_rate,
            ui.vat_included,
            ui.items_count,
            ui.payment_status,
            ui.paid_at,
            ui.paid_amount,
            ui.is_parsed,
            ui.parse_error,
            ui.receiving_session_id,
            ui.notes,
            ui.created_at,
            ui.updated_at,
            CASE 
                WHEN ui.due_date IS NOT NULL AND ui.due_date < CURRENT_DATE AND ui.payment_status != 'paid'
                THEN true ELSE false 
            END as is_overdue,
            CASE 
                WHEN ui.due_date IS NOT NULL THEN ui.due_date - CURRENT_DATE 
                ELSE NULL 
            END as days_until_due,
            CASE 
                WHEN ui.receiving_session_id IS NOT NULL THEN rs.status
                ELSE 'not_started'
            END as receiving_status
        FROM uploaded_invoices ui
        LEFT JOIN suppliers s ON ui.supplier_id = s.id
        LEFT JOIN shops sh ON ui.shop_id = sh.id
        LEFT JOIN receiving_sessions rs ON ui.receiving_session_id = rs.id AND rs.supplier_id = ui.supplier_id
        WHERE {where_clause}
        ORDER BY {sort_col} {sort_dir} NULLS LAST, ui.id ASC
        LIMIT :limit OFFSET :offset
    """)
    
    result = await db.execute(data_sql, params)
    rows = result.fetchall()
    
    evidence = await invoice_evidence.project(db, [row._mapping for row in rows if row.direction == 'purchase'])
    items = []
    for row in rows:
        items.append({
            **evidence.get(row.id, {}),
            "id": row.id,
            "supplier_id": row.supplier_id,
            "supplier_code": row.supplier_code,
            "supplier_name": row.supplier_name,
            "shop_code": row.shop_code,
            "shop_name": row.shop_name,
            "direction": row.direction,
            "document_type": row.document_type,
            "source_kind": row.source_kind,
            "is_service_invoice": row.is_service_invoice,
            "payment_revision": row.payment_revision,
            "processing_status": row.processing_status,
            "processing_revision": row.processing_revision,
            "archived_at": row.archived_at.isoformat() if row.archived_at else None,
            "finance": finances[row.id],
            "original_filename": row.original_filename,
            "stored_filename": row.stored_filename,
            "file_path": row.file_path,
            "file_size_bytes": row.file_size_bytes,
            "file_type": row.file_type,
            "invoice_number": row.invoice_number,
            "invoice_date": row.invoice_date.isoformat() if row.invoice_date else None,
            "due_date": row.due_date.isoformat() if row.due_date else None,
            "currency": row.currency,
            "total_amount": float(row.total_amount) if row.total_amount is not None else None,
            "total_without_vat": float(row.total_without_vat) if row.total_without_vat is not None else None,
            "vat_amount": float(row.vat_amount) if row.vat_amount is not None else None,
            "total_with_vat": float(row.total_with_vat) if row.total_with_vat is not None else None,
            "vat_rate": float(row.vat_rate) if row.vat_rate is not None else None,
            "vat_included": row.vat_included,
            "items_count": row.items_count or 0,
            "payment_status": finances[row.id]["status"],
            "paid_at": row.paid_at.isoformat() if row.paid_at else None,
            "paid_amount": float(finances[row.id]["paid_amount"]) if finances[row.id]["paid_amount"] is not None else None,
            "is_parsed": row.is_parsed,
            "parse_error": row.parse_error,
            "receiving_session_id": row.receiving_session_id,
            "receiving_status": row.receiving_status,
            "notes": row.notes,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "is_overdue": finances[row.id]["is_overdue"],
            "days_until_due": row.days_until_due,
        })
    
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size if total > 0 else 1,
        "direction": direction,
        "summary": finance.summarize(financial_rows),
    }


@router.get("/stats")
async def get_invoice_stats(direction: Literal["purchase", "sale"] = Query("purchase"),
                            include_archived: bool = Query(False), db: AsyncSession = Depends(get_session)):
    """Get overall invoice statistics."""
    conditions = "ui.direction=:direction" + ("" if include_archived is True else " AND ui.archived_at IS NULL")
    rows = await finance.financial_rows(db, conditions=conditions, params={"direction": direction})
    return {"direction": direction, "include_archived": include_archived is True, **finance.summarize(rows)}


@router.get("/{invoice_id}")
async def get_invoice_detail(invoice_id: int, db: AsyncSession = Depends(get_session)):
    """Get invoice detail with line items."""
    invoice_sql = text("""
        SELECT 
            ui.*,
            s.code as supplier_code,
            COALESCE(ui.issuer_name,s.name) as supplier_name,
            sh.code as shop_code,
            sh.name as shop_name,
            COALESCE(rs.status::text, 'not_started') as receiving_status,
            rs.invoice_number as receiving_invoice_number,
            CASE 
                WHEN ui.due_date IS NOT NULL AND ui.due_date < CURRENT_DATE AND ui.payment_status != 'paid'
                THEN true ELSE false 
            END as is_overdue,
            CASE 
                WHEN ui.due_date IS NOT NULL THEN ui.due_date - CURRENT_DATE 
                ELSE NULL 
            END as days_until_due
        FROM uploaded_invoices ui
        LEFT JOIN suppliers s ON ui.supplier_id = s.id
        LEFT JOIN shops sh ON ui.shop_id = sh.id
        LEFT JOIN receiving_sessions rs ON rs.id = ui.receiving_session_id AND rs.supplier_id = ui.supplier_id
        WHERE ui.id = :id
    """)
    
    result = await db.execute(invoice_sql, {"id": invoice_id})
    row = result.fetchone()
    
    if not row:
        raise HTTPException(404, "Invoice not found")
    
    # Get line items
    lines_sql = text("""
        SELECT 
            il.*,
            p.sku as product_sku,
            p.name as matched_product_name,
            sp.name as supplier_product_name,
            sp.images as supplier_product_images
        FROM uploaded_invoice_lines il
        LEFT JOIN products p ON il.matched_product_id = p.id
        LEFT JOIN supplier_products sp ON il.matched_supplier_product_id = sp.id
        WHERE il.invoice_id = :invoice_id
        ORDER BY il.line_number
    """)
    
    lines_result = await db.execute(lines_sql, {"invoice_id": invoice_id})
    lines = []
    line_rows = lines_result.fetchall()
    card_links = await invoice_products.project(db, row, line_rows)
    for line in line_rows:
        facts = line.raw_data.get('source_facts') if isinstance(line.raw_data, dict) else None
        facts = facts if isinstance(facts, dict) else {}
        lines.append({
            "id": line.id,
            "line_number": line.line_number,
            "ean": line.ean,
            "supplier_sku": line.supplier_sku,
            "product_name": line.product_name,
            "quantity": float(line.quantity) if line.quantity is not None else None,
            "unit": line.unit,
            "unit_price": float(line.unit_price) if line.unit_price is not None else None,
            "unit_price_before_discount": float(line.unit_price_before_discount) if line.unit_price_before_discount is not None else None,
            "source_facts": facts,
            "b2b_ean": ((line.raw_data or {}).get("total_b2b") or {}).get("ean"),
            "line_type": facts.get('line_type'),
            "discount_percent": float(line.discount_percent) if line.discount_percent is not None else None,
            "total_price": float(line.total_price) if line.total_price is not None else None,
            "vat_rate": float(line.vat_rate) if line.vat_rate is not None else None,
            "unit_price_with_vat": float(line.unit_price_with_vat) if line.unit_price_with_vat is not None else None,
            "total_price_with_vat": float(line.total_price_with_vat) if line.total_price_with_vat is not None else None,
            "matched_product_id": line.matched_product_id,
            "matched_supplier_product_id": line.matched_supplier_product_id,
            "is_new_product": line.is_new_product,
            "product_sku": line.product_sku,
            "matched_product_name": line.matched_product_name,
            "supplier_product_name": line.supplier_product_name,
            "supplier_product_images": line.supplier_product_images,
            **card_links.get(line.id, {}),
        })
    
    evidence = await invoice_evidence.project(db, [row._mapping]) if row.direction == 'purchase' else {}
    financial = await finance.detail(db, row._mapping)
    originals = (await db.execute(text("""SELECT id,filename,file_type,sha256,size_bytes,parsed_document,
        parsed_document->'comparison' AS comparison,file_path=:primary AS is_primary
        FROM invoice_files WHERE invoice_id=:id AND role='original' ORDER BY id"""),
        {"id": invoice_id, "primary": row.file_path})).mappings().all()
    related = await related_purchase_invoices(db, row._mapping, row.document_facts.get('referenced_invoice_numbers', []))
    return {
        "id": row.id,
        "supplier_id": row.supplier_id,
        "supplier_code": row.supplier_code,
        "supplier_name": row.supplier_name,
        "shop_code": row.shop_code,
        "shop_name": row.shop_name,
        "direction": row.direction,
        "source_kind": row.source_kind,
        "is_service_invoice": row.is_service_invoice,
        "files": [{key: item[key] for key in ('id','filename','file_type')} for item in originals if not item['is_primary']],
        **evidence.get(row.id, {}),
        "original_files": [dict(item) for item in originals],
        "document_facts": row.document_facts,
        "related_invoices": related,
        "document_type": row.document_type,
        "payment_revision": row.payment_revision,
        "finance": financial,
        "processing_revision": row.processing_revision,
        "processing_status": row.processing_status,
        "archived_at": row.archived_at.isoformat() if row.archived_at else None,
        "processing": await processing.detail(db, row._mapping),
        "original_filename": row.original_filename,
        "stored_filename": row.stored_filename,
        "file_path": row.file_path,
        "file_size_bytes": row.file_size_bytes,
        "file_type": row.file_type,
        "invoice_number": row.invoice_number,
        "invoice_date": row.invoice_date.isoformat() if row.invoice_date else None,
        "due_date": row.due_date.isoformat() if row.due_date else None,
        "currency": row.currency,
        "total_amount": float(row.total_amount) if row.total_amount is not None else None,
        "total_without_vat": float(row.total_without_vat) if row.total_without_vat is not None else None,
        "vat_amount": float(row.vat_amount) if row.vat_amount is not None else None,
        "total_with_vat": float(row.total_with_vat) if row.total_with_vat is not None else None,
        "vat_rate": float(row.vat_rate) if row.vat_rate is not None else None,
        "vat_included": row.vat_included,
        "items_count": row.items_count if row.items_count is not None else len(lines),
        "payment_status": financial["status"],
        "paid_at": row.paid_at.isoformat() if row.paid_at else None,
        "paid_amount": float(financial["paid_amount"]) if financial["paid_amount"] is not None else None,
        "is_parsed": row.is_parsed,
        "parse_error": row.parse_error,
        "receiving_session_id": row.receiving_session_id,
        "receiving_status": row.receiving_status,
        "receiving_invoice_number": row.receiving_invoice_number,
        "receiving_source_key": row.source_key if row.source_kind == "supplier" and row.is_parsed
            and row.direction == "purchase" and not row.is_service_invoice and row.document_type == "invoice" else None,
        "notes": row.notes,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "is_overdue": financial["is_overdue"],
        "days_until_due": row.days_until_due,
        "lines": lines,
    }


class InvoiceProductSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_ids: list[Annotated[StrictInt, Field(gt=0)]] = Field(min_length=1, max_length=500)


@router.post("/{invoice_id}/products/prepare")
async def prepare_invoice_products(invoice_id: int, request: InvoiceProductSelection,
                                   background: BackgroundTasks, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.catalog import CatalogError
    from inventory_hub.supplier_prefix import SupplierPrefixError
    try:
        result = await invoice_products.prepare(db, invoice_id, request.line_ids)
        await db.commit()
    except (CatalogError, SupplierPrefixError) as error:
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None
    if result['created'] and (result.get('source_lookup') or {}).get('state') == 'queued':
        from inventory_hub.services.product_import_source import process
        background.add_task(process, result['draft_id'])
    return {'draft_id': result['draft_id'], 'created': result['created']}


@router.get("/{invoice_id}/download")
async def download_invoice(invoice_id: int, db: AsyncSession = Depends(get_session)):
    """Download original invoice file."""
    sql = text("SELECT file_path, original_filename FROM uploaded_invoices WHERE id = :id")
    result = await db.execute(sql, {"id": invoice_id})
    row = result.fetchone()
    
    if not row:
        raise HTTPException(404, "Invoice not found")
    
    file_path = stored_document_path(settings.INVENTORY_DATA_ROOT, row.file_path)
    return document_response(file_path, filename=row.original_filename)



class PrintedDueDateSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_due_date: date | None


@router.post("/{invoice_id}/files/{file_id}/use-due-date")
async def select_printed_due_date(invoice_id: int, file_id: int, selection: PrintedDueDateSelection,
                                  request: Request, db: AsyncSession = Depends(get_session)):
    from inventory_hub.services.invoice_archive import InvoiceArchiveError
    from inventory_hub.services.invoice_print_versions import use_due_date
    try:
        return await use_due_date(db, invoice_id, file_id, selection.expected_due_date, actor=_actor(request))
    except InvoiceArchiveError as error:
        raise HTTPException(error.status, detail={"code": error.code, "known_unapplied": True}) from None


@router.get("/{invoice_id}/files/{file_id}")
async def download_invoice_file(invoice_id: int, file_id: int, db: AsyncSession = Depends(get_session)):
    row = (await db.execute(text("""SELECT filename,file_path FROM invoice_files
        WHERE invoice_id=:invoice AND id=:file AND role='original'"""),
        {"invoice": invoice_id, "file": file_id})).mappings().first()
    if row is None:
        raise HTTPException(404, "Invoice file not found")
    target = stored_document_path(settings.INVENTORY_DATA_ROOT, row["file_path"])
    return document_response(target, filename=row["filename"])


async def _finance_call(db, operation, *, commit=False):
    try:
        response = await operation
        if commit:
            await db.commit()
        return response
    except finance.FinanceError as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code,
                            "known_unapplied": error.code != "invoice_payment_request_conflict"},
                            headers={"Cache-Control": "no-store"}) from None


def _actor(request):
    user = getattr(request.state, "hub_user", None)
    return f"user:{user['id']}" if user and user.get("id") is not None else "operator-token"


@router.patch("/{invoice_id}")
async def update_invoice(invoice_id: int, request: InvoiceUpdateRequest, db: AsyncSession = Depends(get_session)):
    """Correct archive metadata under the same revision as manual settlements."""
    changes = request.model_dump(exclude_unset=True, exclude={"expected_revision"})
    return await _finance_call(db, finance.update_metadata(db, invoice_id, changes, request.expected_revision), commit=True)


@router.patch("/{invoice_id}/payment")
async def update_payment_status(invoice_id: int, request: PaymentUpdateRequest, db: AsyncSession = Depends(get_session)):
    """A status flag cannot replace a recorded settlement or its reversal."""
    raise HTTPException(409, detail={"code": "invoice_payment_ledger_required", "known_unapplied": True})


@router.post("/payments/batch")
async def record_invoice_payments(payload: batch_payments.BatchPaymentRequest, request: Request,
                                  db: AsyncSession = Depends(get_session)):
    return await _finance_call(db, batch_payments.apply(db, payload, actor=_actor(request)), commit=True)


@router.get("/payments/batch/{request_id}")
async def batch_payment_result(request_id: UUID, db: AsyncSession = Depends(get_session)):
    return await _finance_call(db, batch_payments.result(db, request_id))


@router.get("/{invoice_id}/offset-candidates")
async def offset_candidates(invoice_id: int, include_unverified: bool = False, db: AsyncSession = Depends(get_session)):
    return await finance.offset_candidates(db, invoice_id, include_unverified=include_unverified)


@router.post("/{invoice_id}/payments")
async def record_invoice_payment(invoice_id: int, payload: finance.OffsetRequest | finance.PaymentRequest, request: Request,
                                 db: AsyncSession = Depends(get_session)):
    return await _finance_call(db, finance.apply_payment(db, invoice_id, payload, actor=_actor(request)), commit=True)


@router.post("/{invoice_id}/payments/{payment_id}/reverse")
async def reverse_invoice_payment(invoice_id: int, payment_id: int, payload: finance.ReversalRequest,
                                  request: Request, db: AsyncSession = Depends(get_session)):
    return await _finance_call(db, finance.apply_payment(db, invoice_id, payload,
        actor=_actor(request), reverses_payment_id=payment_id), commit=True)


@router.get("/{invoice_id}/payment-operations/{request_id}")
async def invoice_payment_result(invoice_id: int, request_id: UUID, db: AsyncSession = Depends(get_session)):
    return await _finance_call(db, finance.operation_result(db, invoice_id, request_id))


async def _processing_call(db, operation, *, commit=False):
    try:
        result = await operation
        if commit:
            await db.commit()
        return result
    except processing.InvoiceProcessingError as error:
        await db.rollback()
        raise HTTPException(error.status, detail={"code": error.code,
            "known_unapplied": error.code != 'invoice_processing_request_conflict'},
            headers={"Cache-Control": "no-store"}) from None


@router.post("/{invoice_id}/processing/preview")
async def preview_invoice_processing(invoice_id: int, payload: InvoiceProcessingPreview,
                                     db: AsyncSession = Depends(get_session)):
    return await _processing_call(db, processing.preview(db, invoice_id, payload))


@router.post("/{invoice_id}/processing/apply")
async def apply_invoice_processing(invoice_id: int, payload: InvoiceProcessingApply, request: Request,
                                   db: AsyncSession = Depends(get_session)):
    return await _processing_call(db, processing.apply(db, invoice_id, payload, actor=_actor(request)), commit=True)


@router.get("/{invoice_id}/processing-operations/{request_id}")
async def invoice_processing_result(invoice_id: int, request_id: UUID, db: AsyncSession = Depends(get_session)):
    return await _processing_call(db, processing.operation_result(db, invoice_id, request_id))


@router.delete("/{invoice_id}")
async def delete_invoice(invoice_id: int, delete_file: bool = Query(False), db: AsyncSession = Depends(get_session)):
    """Delete invoice record (optionally with file)."""
    sql = text("SELECT file_path FROM uploaded_invoices WHERE id = :id FOR UPDATE")
    result = await db.execute(sql, {"id": invoice_id})
    row = result.fetchone()
    
    if not row:
        raise HTTPException(404, "Invoice not found")
    if await db.scalar(text("SELECT request_id FROM invoice_processing_operations WHERE invoice_id=:id LIMIT 1"), {"id": invoice_id}):
        raise HTTPException(409, detail={"code": "invoice_has_processing_history", "known_unapplied": True})
    if await db.scalar(text("SELECT id FROM invoice_payments WHERE invoice_id=:id LIMIT 1"), {"id": invoice_id}):
        raise HTTPException(409, detail={"code": "invoice_has_payment_history", "known_unapplied": True})
    if await db.scalar(text("SELECT id FROM invoice_files WHERE invoice_id=:id LIMIT 1"), {"id": invoice_id}):
        raise HTTPException(409, detail={"code": "invoice_has_archive_history", "known_unapplied": True})
    file_path = stored_document_path(settings.INVENTORY_DATA_ROOT, row.file_path) if delete_file and row.file_path else None
    
    # Delete lines first
    await db.execute(text("DELETE FROM uploaded_invoice_lines WHERE invoice_id = :id"), {"id": invoice_id})
    
    # Delete invoice
    delete_sql = text("DELETE FROM uploaded_invoices WHERE id = :id")
    await db.execute(delete_sql, {"id": invoice_id})
    await db.commit()
    
    # Delete file if requested
    if file_path is not None:
        file_path.unlink(missing_ok=True)
    
    return {"id": invoice_id, "deleted": True, "file_deleted": delete_file}
