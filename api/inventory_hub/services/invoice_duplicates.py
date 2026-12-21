"""Preflight under the same owner fence as the archive. No file writes on a warning."""
from hashlib import sha256
from string import ascii_uppercase

from sqlalchemy import text

from inventory_hub.invoice_archive_types import ArchiveMetadata
from inventory_hub.services import invoice_archive as archive
from inventory_hub.services.invoice_finance import gross_amount, money
from inventory_hub.services.invoice_issuers import issuer_key


def key(value):
    return (value or '').strip().casefold()


def facts(row):
    return dict(id=row.get('id'), number=row.get('invoice_number'),
                issued=str(row.get('invoice_date') or ''), due=str(row.get('due_date') or ''),
                total=money(gross_amount(row)), currency=row.get('currency'),
                original=bool(row.get('file_path')))


def comparison(rows, incoming, digest, scope):
    new = facts(incoming)
    number = key(new['number'])
    same, close, used = [], [], set()
    for row in rows:
        printed = (row.get('source_data') or {}).get('printed_number')
        old = facts(row)
        used.add(key(old['number']))
        if row['document_type'] != incoming['document_type']:
            continue
        amount = (new['total'] is not None and new['total'] == old['total']
                  and new['currency'] and new['currency'] == old['currency'])
        if number and number in (key(old['number']), key(printed)):
            (same if amount else close).append(old)
        elif not number and amount and new['issued'] and new['issued'] == old['issued']:
            close.append(old)
    if not same and not close:
        return None
    proposal = None
    if number:
        proposal = next((new['number'] + letter for letter in ascii_uppercase[1:]
                         if number + letter.lower() not in used and len(new['number']) < 100), None)
    review = dict(incoming=new, existing=same or close, exact=bool(same), proposal=None if same else proposal)
    if not same and (not number or proposal):
        review['token'] = archive._digest([scope, digest, incoming['document_type'], review])
    return review


async def preflight(db, *, supplier, issuer, content, metadata, approval, service=False):
    header = ArchiveMetadata.model_validate(metadata)
    owner = issuer_key(issuer) if service else supplier
    scope = issuer_key(issuer) if issuer else None
    await archive.lock_archive_owner(db, 'purchase', owner)
    digest = sha256(content).hexdigest()
    await archive.lock_archive_owner(db, 'invoice-file', digest)
    if await db.scalar(text("SELECT 1 FROM invoice_related_files WHERE sha256=:digest"), dict(digest=digest)):
        raise archive.InvoiceArchiveError('invoice_related_exists')
    rows = (await db.execute(text("""
        SELECT u.id,u.invoice_number,u.invoice_date,u.due_date,u.document_type,u.file_path,
            u.total_with_vat,u.total_amount,u.vat_rate,u.vat_included,u.currency,
            u.source_data->>'printed_number' AS printed,u.source_data->>'register_only' AS registered,
            EXISTS (SELECT 1 FROM invoice_files f WHERE f.invoice_id=u.id AND f.sha256=:digest
                    AND f.role='original' AND f.file_path=u.file_path) AS identical
        FROM uploaded_invoices u WHERE u.direction='purchase' AND u.archived_at IS NULL
          AND ((u.supplier_id=:supplier AND (CAST(:issuer AS text) IS NULL OR u.issuer_key IS NULL OR u.issuer_key=:issuer))
               OR (:service AND u.is_service_invoice AND u.issuer_key=:issuer))
        ORDER BY u.id
    """), dict(supplier=supplier, issuer=scope, digest=digest, service=service))).mappings().all()
    # Primary bytes follow legacy replay checks. Secondary PDFs must pass print verification again.
    for row in rows:
        if row['identical']:
            if row['printed'] and key(row['printed']) == key(header.invoice_number):
                return row['invoice_number'], row['printed']
            return header.invoice_number, None
    review = comparison([{**row, 'source_data': {'printed_number': row['printed']}} for row in rows],
                        header.model_dump(), digest, [supplier, scope, service])
    if not review:
        if approval:
            raise archive.InvoiceArchiveError('invoice_source_changed')
        return header.invoice_number, None
    if len(review['existing']) == 1:
        row = next(r for r in rows if r['id'] == review['existing'][0]['id'])
        if (row['registered'] == 'true' and header.invoice_number and row['invoice_date'] == header.invoice_date
                and (not row['due_date'] or not header.due_date or row['due_date'] == header.due_date)
                and (not row['currency'] or row['currency'] == header.currency)
                and (row['total_with_vat'] is None or row['total_with_vat'] == gross_amount(header.model_dump()))):
            return header.invoice_number, None  # The archive verifies the original before adoption.
    if approval and approval == review.get('token'):
        return review['proposal'], header.invoice_number
    error = archive.InvoiceArchiveError('invoice_service_already_exists' if service else 'invoice_source_changed')
    error.comparison = review
    raise error
