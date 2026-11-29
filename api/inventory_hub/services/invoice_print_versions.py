"""Archive a second verified print while retaining the receipt and financial identity."""
import asyncio
from datetime import date, datetime, timezone
import hashlib
from pathlib import Path

from sqlalchemy import text

from inventory_hub.file_access import stored_document_path
from inventory_hub.services import invoice_archive as archive
from inventory_hub.settings import settings


def _same_transaction(primary, incoming):
    first, first_lines = primary
    other, other_lines = incoming
    header_keys = ('invoice_number', 'invoice_date', 'document_type', 'currency',
                   'total_without_vat', 'vat_amount', 'total_with_vat')
    if any(first.get(key) != other.get(key) for key in header_keys) or len(first_lines) != len(other_lines):
        return False
    for role in ('buyer', 'supplier'):
        left = first['document_facts'].get('parties', {}).get(role, {})
        right = other['document_facts'].get('parties', {}).get(role, {})
        if not left.get('company_id') or any(left.get(key) != right.get(key) for key in ('company_id', 'vat_id', 'tax_id')):
            return False
    if first['document_facts'].get('referenced_invoice_numbers') != other['document_facts'].get('referenced_invoice_numbers'):
        return False
    for primary_line, incoming_line in zip(first_lines, other_lines):
        left = primary_line.model_dump()
        right = incoming_line.model_dump()
        # Printed descriptions may end at a column boundary in one layout.
        # A missing printed unit can be supplied in another edition.
        a, b = left.get('product_name'), right.get('product_name')
        if not a or not b or not (a.startswith(b) or b.startswith(a)):
            return False
        if left.get('unit') and right.get('unit') and left['unit'] != right['unit']:
            return False
        keys = (left.keys() | right.keys()) - {'product_name', 'unit'}
        if not left.get('supplier_sku') or any(left.get(key) != right.get(key) for key in keys):
            return False
    return True


async def attach_print(db, supplier_id, supplier, filename, content, metadata, lines, *, actor):
    """Called under the upload supplier lock, only for parsed PDFs with document facts."""
    rows = (await db.execute(text("""SELECT ui.*, f.sha256 AS original_sha
        FROM uploaded_invoices ui LEFT JOIN invoice_files f
          ON f.invoice_id=ui.id AND f.role='original' AND f.file_path=ui.file_path
        WHERE ui.supplier_id=:supplier AND ui.direction='purchase' AND ui.invoice_number=:number
        FOR UPDATE OF ui"""), {'supplier': supplier_id, 'number': metadata['invoice_number']})).mappings().all()
    if len(rows) != 1:
        return None  # Ordinary upload handles new and ambiguous identities.
    row = rows[0]
    sha = hashlib.sha256(content).hexdigest()
    if (row['original_sha'] in (None, sha) or not row['is_parsed'] or row['file_type'] != 'pdf'
            or row['archived_at'] is not None):
        return None
    path = stored_document_path(settings.INVENTORY_DATA_ROOT, row['file_path'])
    original = await asyncio.to_thread(archive._bytes, path)
    if hashlib.sha256(original).hexdigest() != row['original_sha']:
        raise archive.InvoiceArchiveError('invoice_archive_file_conflict')
    first, first_lines = await asyncio.to_thread(archive.parse_uploaded_document, supplier, row['original_filename'], original)
    if not first.get('document_facts') or not _same_transaction((first, first_lines), (metadata, lines)):
        raise archive.InvoiceArchiveError('invoice_source_changed')
    # Upgrade older canonical rows using their *own* original and all of the
    # normal replay checks. Never regenerate receiving files from an alternate.
    checked = await archive.ingest_invoice(db, direction='purchase', source_kind='upload',
        source_key='sha256:' + row['original_sha'], supplier_id=supplier_id, metadata=first, lines=first_lines,
        files=[{'filename': row['original_filename'], 'content': original}], expected_id=row['id'],
        complete_unparsed_pdf=True, actor=actor)
    same_due = first['due_date'] == metadata['due_date']
    comparison = {'status': 'alternate_print' if same_due else 'due_date_conflict',
                  'original_due_date': first['due_date'].isoformat(), 'incoming_due_date': metadata['due_date'].isoformat()}
    version = {'header': metadata, 'lines': [line.model_dump(mode='json') for line in lines], 'comparison': comparison}
    file = await asyncio.to_thread(archive._file, Path(settings.INVENTORY_DATA_ROOT), 'suppliers', supplier,
                                   {'filename': filename, 'content': content})
    stored = await db.execute(text("""INSERT INTO invoice_files
          (invoice_id,role,filename,file_path,file_type,sha256,size_bytes,parsed_document)
        VALUES (:id,:role,:filename,:file_path,:file_type,:sha256,:size_bytes,CAST(:facts AS jsonb))
        ON CONFLICT(invoice_id,sha256) DO UPDATE SET parsed_document=EXCLUDED.parsed_document
          WHERE invoice_files.parsed_document IS NULL OR invoice_files.parsed_document=EXCLUDED.parsed_document
        RETURNING id"""), {**file, 'id': row['id'], 'facts': archive._json(version)})
    if stored.scalar_one_or_none() is None:
        raise archive.InvoiceArchiveError('invoice_source_changed')
    checked['files_count'] = await db.scalar(text('SELECT count(*) FROM invoice_files WHERE invoice_id=:id'), {'id': row['id']})
    return {**checked, 'comparison': comparison}


async def use_due_date(db, invoice_id, file_id, expected_due_date, *, actor):
    row = (await db.execute(text("""SELECT ui.due_date, ui.archived_at, f.parsed_document
        FROM uploaded_invoices ui JOIN invoice_files f ON f.invoice_id=ui.id
        WHERE ui.id=:id AND f.id=:file AND f.role='original' AND ui.direction='purchase' FOR UPDATE OF ui"""),
        {'id': invoice_id, 'file': file_id})).mappings().one_or_none()
    if not row:
        raise archive.InvoiceArchiveError('invoice_document_missing', 404)
    facts = row['parsed_document'] or {}
    if row['archived_at'] or facts.get('comparison', {}).get('status') != 'due_date_conflict':
        raise archive.InvoiceArchiveError('invoice_source_changed')
    selected = date.fromisoformat(facts['header']['due_date'])
    if selected != row['due_date']:
        if row['due_date'] != expected_due_date:
            raise archive.InvoiceArchiveError('invoice_payment_revision_changed')
        event = {'file_id': file_id, 'actor': actor, 'at': datetime.now(timezone.utc).isoformat(),
                 'previous': row['due_date'], 'selected': selected}
        await db.execute(text("""UPDATE uploaded_invoices SET due_date=:due, payment_revision=payment_revision+1,
            source_data=jsonb_set(COALESCE(source_data,'{}'), '{due_date_selections}',
                COALESCE(source_data->'due_date_selections','[]') || CAST(:event AS jsonb)), updated_at=NOW()
            WHERE id=:id"""), {'id': invoice_id, 'due': selected, 'event': archive._json([event])})
    await db.commit()
    return {'due_date': selected}
