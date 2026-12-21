"""Non-posting supplier evidence. No receiving, settlement or stock side effects."""
import asyncio
from hashlib import sha256
from pathlib import Path

from sqlalchemy import text

from inventory_hub.file_access import stored_document_path, document_response
from inventory_hub.services import invoice_archive as archive
from inventory_hub.services.invoice_archive import InvoiceArchiveError
from inventory_hub.settings import settings


# A reference is the explicitly supplied FINAL number, never a guess from an
# attachment's name or its own number. Re-evaluate uniqueness on every read.
RESOLVED = """
    SELECT a.id, a.supplier_id, s.code AS supplier_code, s.name AS supplier_name,
           a.kind, a.reference_number, a.filename, a.invoice_id AS explicit_id,
           COALESCE(a.invoice_id, (SELECT CASE WHEN count(*)=1 THEN min(u.id) END
              FROM uploaded_invoices u WHERE a.reference_number IS NOT NULL
              AND u.direction='purchase' AND u.document_type='invoice' AND u.supplier_id=a.supplier_id
              AND u.archived_at IS NULL AND (lower(btrim(u.invoice_number))=lower(a.reference_number)
                   OR lower(u.source_data->>'printed_number')=lower(a.reference_number)))) AS invoice_id
    FROM invoice_related_files a LEFT JOIN suppliers s ON s.id=a.supplier_id
"""


async def listing(db, invoice_id=None, code=None):
    rows = (await db.execute(text(f"""
        SELECT id,kind,filename,supplier_code,supplier_name,reference_number,invoice_id
        FROM ({RESOLVED}) AS files WHERE
        (CAST(:invoice AS bigint) IS NULL AND invoice_id IS NULL
          AND (CAST(:code AS text) IS NULL OR supplier_code=:code))
        OR (:invoice IS NOT NULL AND (invoice_id=:invoice OR (invoice_id IS NULL AND supplier_id IN
          (SELECT supplier_id FROM uploaded_invoices WHERE id=:invoice AND direction='purchase'
           AND archived_at IS NULL AND document_type='invoice'))))
        ORDER BY id DESC
    """), dict(invoice=invoice_id, code=code))).mappings()
    return [dict(row) for row in rows]


async def target(db, invoice_id):
    row = (await db.execute(text("""SELECT u.id,u.supplier_id,s.code FROM uploaded_invoices u
        LEFT JOIN suppliers s ON s.id=u.supplier_id WHERE u.id=:id AND u.direction='purchase'
        AND u.archived_at IS NULL AND u.document_type='invoice' FOR UPDATE OF u"""),
        dict(id=invoice_id))).mappings().first()
    if not row:
        raise InvoiceArchiveError('invoice_not_found', 404)
    return row


async def link(db, identifier, invoice_id, actor):
    parent = await target(db, invoice_id)
    row = (await db.execute(text(f"SELECT * FROM ({RESOLVED}) files WHERE id=:id"),
                            dict(id=identifier))).mappings().first()
    if not row or not parent['supplier_id'] or row['supplier_id'] != parent['supplier_id']:
        raise InvoiceArchiveError('invoice_owner_invalid')
    if row['invoice_id'] == invoice_id:
        return {'id': identifier}
    if row['invoice_id'] or not await db.scalar(text("""UPDATE invoice_related_files
            SET invoice_id=:invoice,linked_by=:actor,linked_at=now()
            WHERE id=:id AND invoice_id IS NULL RETURNING id"""),
            dict(id=identifier, invoice=invoice_id, actor=actor)):
        raise InvoiceArchiveError('invoice_source_changed')
    return {'id': identifier}


async def add(db, *, filename, content, kind, code, invoice_id, reference, actor):
    ext = Path(filename or '').suffix.lower()
    if (kind not in ('delivery', 'proforma', 'packing', 'attachment', 'pdf', 'isdoc')
            or kind in ('pdf', 'isdoc') and (not invoice_id or ext != '.' + kind)):
        raise InvoiceArchiveError('invoice_file_invalid', 422)
    if invoice_id:
        parent = await target(db, invoice_id)
        code, supplier_id = parent['code'], parent['supplier_id']
        reference = None
    else:
        if not code:
            raise InvoiceArchiveError('invoice_supplier_required', 422)
        supplier = await archive.resolve_supplier(db, code)
        supplier_id = supplier.id
    digest = sha256(content).hexdigest()
    await archive.lock_archive_owner(db, 'invoice-file', digest)
    if await db.scalar(text("SELECT 1 FROM invoice_files WHERE sha256=:hash"), dict(hash=digest)):
        raise InvoiceArchiveError('invoice_related_exists')
    existing = (await db.execute(text("SELECT * FROM invoice_related_files WHERE sha256=:hash"),
                                 dict(hash=digest))).mappings().first()
    if existing:
        if (existing['invoice_id'], existing['supplier_id'], existing['kind'], existing['reference_number']) == (
                invoice_id, supplier_id, kind, (reference or '').strip() or None):
            return {'id': existing['id'], 'replayed': True}
        raise InvoiceArchiveError('invoice_related_exists')
    data = await asyncio.to_thread(archive._file, Path(settings.INVENTORY_DATA_ROOT),
        'suppliers' if code else 'service-invoices', code or 'documents', dict(filename=filename, content=content))
    identifier = await db.scalar(text("""INSERT INTO invoice_related_files
        (supplier_id,invoice_id,kind,reference_number,filename,file_path,sha256,created_by)
        VALUES(:supplier,:invoice,:kind,:reference,:filename,:file_path,:sha256,:actor) RETURNING id"""),
        {**data, 'invoice': invoice_id, 'supplier': supplier_id, 'actor': actor,
         'kind': kind, 'reference': (reference or '').strip() or None})
    return {'id': identifier}


async def download(db, identifier):
    row = (await db.execute(text("SELECT * FROM invoice_related_files WHERE id=:id"),
                            dict(id=identifier))).mappings().first()
    if not row:
        raise InvoiceArchiveError('invoice_document_missing', 404)
    path = stored_document_path(settings.INVENTORY_DATA_ROOT, row['file_path'])
    if sha256(await asyncio.to_thread(archive._bytes, path)).hexdigest() != row['sha256']:
        raise InvoiceArchiveError('invoice_archive_file_conflict')
    return document_response(path, filename=row['filename'])
