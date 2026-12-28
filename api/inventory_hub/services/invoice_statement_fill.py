"""Reviewed, additive header completion from an immutable B2B statement revision."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import text

from inventory_hub.invoice_processing_types import InvoiceProcessingApply, InvoiceProcessingPreview
from inventory_hub.services import invoice_archive as archive, invoice_completeness as lists
from inventory_hub.services import invoice_finance, invoice_processing as processing, invoice_progress
from inventory_hub.services.invoice_archive import InvoiceArchiveError


class FillRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    supplier_code: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,50}$')
    year: StrictInt = Field(ge=2000, le=2100)
    revision: StrictInt = Field(gt=0)
    confirmed: StrictBool = False
    preview_hash: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


def _changes(doc, entry):
    if (doc['document_type'] != entry.document_type or entry.issue or not entry.invoice_date
            or lists.header_issue(entry) or entry.due_date and entry.due_date < entry.invoice_date):
        return None
    if doc['archived_at'] and not (doc['has_lines'] and not doc['invoice_date']
                                   and (doc['original_filename'] or '').lower().endswith('.csv')):
        return None
    known = invoice_finance.gross_amount(doc)
    total = invoice_finance.amount_value(entry.amount) if entry.amount is not None else None
    if total is not None and entry.document_type == 'credit_note':
        total = -abs(total)
    candidate = dict(invoice_date=entry.invoice_date, due_date=entry.due_date,
                     currency=entry.currency, total_with_vat=total)
    for field, value in candidate.items():
        current = known if field == 'total_with_vat' else doc[field]
        if current is not None and value is not None and current != value:
            return None
    if doc['due_date'] and doc['due_date'] < entry.invoice_date:
        return None
    if total is not None and known is None and (doc['total_amount'] is not None
            or doc['paid_amount'] or doc['source_paid_amount']):
        return None
    return {k: v for k, v in candidate.items() if v is not None and doc[k] is None}


def _restore(item, revision):
    return InvoiceProcessingPreview(action='restore', expected_revision=item['processing_revision'],
        note=f"Obnovenie pôvodnej faktúry CSV po overení v zozname B2B č. {revision}.")


async def fill(db, request, actor):
    code = request.supplier_code
    if request.confirmed:
        await db.execute(text('SELECT pg_advisory_xact_lock(691432278)'))
    baseline = (await invoice_progress._latest(db, request.year)).get('goods:' + code)
    if (not baseline or baseline['id'] != request.revision or baseline['source'] != 'b2b'
            or code == 'vavrys' or request.confirmed != bool(request.preview_hash)):
        raise InvoiceArchiveError('invoice_progress_conflict')
    supplier_id = await db.scalar(text('SELECT id FROM suppliers WHERE code=:code'), {'code': code})
    if not supplier_id:
        raise InvoiceArchiveError('invoice_owner_missing', 422)
    if request.confirmed:
        await processing.lock_supplier(db, supplier_id)
        await archive.lock_archive_owner(db, 'purchase', supplier_id)
    docs = (await db.execute(text("""SELECT id, invoice_number, invoice_date, due_date, currency,
            total_amount, total_with_vat, vat_rate, vat_included, paid_amount, source_paid_amount,
            document_type, original_filename, archived_at, processing_revision,
            EXISTS(SELECT 1 FROM uploaded_invoice_lines WHERE invoice_id=uploaded_invoices.id) AS has_lines,
            payment_revision, source_hash
        FROM uploaded_invoices WHERE supplier_id=:supplier AND direction='purchase'
            AND NOT is_service_invoice ORDER BY id""" + (' FOR UPDATE' if request.confirmed else '')),
        {'supplier': supplier_id})).mappings()
    index = defaultdict(list)
    for doc in docs:
        index[lists.invoice_number_key(doc['invoice_number'] or '')].append(doc)
    entries = [lists.ChecklistRow.model_validate(e) for e in baseline['entries']]
    counts = Counter(lists.invoice_number_key(e.number) for e in entries)
    plan, skipped = [], []
    for entry in entries:
        number = lists.invoice_number_key(entry.number)
        if (counts[number] != 1 or len(index[number]) != 1 or entry.issuer != code
                or not entry.invoice_date or entry.invoice_date.year != request.year
                or entry.invoice_date > baseline['through']):
            skipped.append(entry.number)
            continue
        doc = index[number][0]
        changes = _changes(doc, entry)
        if changes is None:
            skipped.append(entry.number)
            continue
        if not changes:
            continue
        item = dict(id=doc['id'], number=doc['invoice_number'], restore=bool(doc['archived_at']),
                    processing_revision=doc['processing_revision'], payment_revision=doc['payment_revision'],
                    changes=changes, source_hash=doc['source_hash'])
        if item['restore']:
            review = await processing.preview(db, doc['id'], _restore(item, request.revision))
            item['restore_hash'] = review['preview_hash']
        plan.append(item)
    digest = processing._digest([code, request.year, request.revision, plan, skipped])
    if request.confirmed:
        if digest != request.preview_hash or not plan:
            raise InvoiceArchiveError('invoice_progress_conflict')
        for item in plan:
            if item['restore']:
                command = InvoiceProcessingApply(**_restore(item, request.revision).model_dump(),
                    preview_hash=item['restore_hash'], confirmed=True, request_id=uuid4())
                await processing.apply(db, item['id'], command, actor=actor)
            values = dict.fromkeys(('invoice_date', 'due_date', 'currency', 'total_with_vat'))
            values.update(item['changes'])
            audit = dict(revision=request.revision, actor=actor, at=datetime.now(timezone.utc),
                         changes=item['changes'], preview_hash=digest)
            await db.execute(text("""UPDATE uploaded_invoices SET
                invoice_date=COALESCE(invoice_date,:invoice_date), due_date=COALESCE(due_date,:due_date),
                currency=COALESCE(currency,:currency), total_with_vat=COALESCE(total_with_vat,:total_with_vat),
                source_data=jsonb_set(COALESCE(source_data,'{}'::jsonb),'{b2b_fills}',
                  COALESCE(source_data->'b2b_fills','[]'::jsonb) || CAST(:audit AS jsonb)),
                payment_revision=payment_revision+1, updated_at=now() WHERE id=:id"""),
                {**values, 'id': item['id'], 'audit': processing._json([audit])})
    return dict(preview_hash=digest, skipped=skipped, applied=request.confirmed,
                items=[dict(id=i['id'], number=i['number'], restore=i['restore'],
                            changes={k: str(v) for k, v in i['changes'].items()}) for i in plan])
