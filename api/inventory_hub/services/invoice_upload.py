"""Shared supplier upload: retain the original, index facts, prepare receiving.

Preparation creates no receiving session, physical movement or shop write.
"""
from __future__ import annotations
import asyncio
import fcntl
import hashlib
import json
import logging
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from pydantic import ValidationError
from inventory_hub.invoice_archive_types import ArchiveMetadata
from inventory_hub.adapters import invoice_pdf
from inventory_hub.adapters.sk_profi_bike_invoice import (
    InvoiceConflictError, InvoiceParseError, _write_atomic, save_receiving_invoice,
)
from inventory_hub.services import invoice_archive as archive
from inventory_hub.services.receiving_source import lock_supplier
from inventory_hub.settings import settings

logger = logging.getLogger(__name__)
ALLOWED_EXTENSIONS = {'.pdf', '.csv', '.tsv', '.xlsx', '.xls', '.doc', '.docx', '.xml', '.isdoc', '.txt', '.jpg', '.jpeg', '.png'}


def _number_from_filename(filename):
    for pattern in (r'F?(\d{10})', r'(\d{7,})', r'FA[-_]?(\d+)', r'INV[-_]?(\d+)', r'[Ff]akt[uú]ra[-_]?(\d+)'):
        match = re.search(pattern, Path(filename).stem)
        if match:
            return match.group(1)
    return None


def _spreadsheet(supplier, filename, content):
    from inventory_hub.adapters.northfinder_xlsx_parser import parse_xlsx_to_csv
    with tempfile.TemporaryDirectory(prefix='hub-invoice-') as directory:
        source = Path(directory) / ('original' + Path(filename).suffix.lower())
        target = Path(directory) / 'parsed.csv'
        source.write_bytes(content)
        report = parse_xlsx_to_csv(source, target)
        if not report['success']:
            return {'parse_error': report.get('code', 'invoice_parse_failed')}, [], None
        parsed = target.read_bytes()
        try:
            return {'currency': 'EUR'}, archive._csv_content(parsed), parsed
        except (archive.InvoiceArchiveError, ValidationError, ValueError):
            return {'parse_error': 'invoice_parse_failed'}, [], None


def _prepare_spreadsheet(root, supplier, filename, content, parsed, metadata):
    """Atomically publish the validated intermediate without inventing dates."""
    number = metadata['invoice_number']
    key = re.sub(r'[^a-zA-Z0-9_-]', '_', number)
    if not key or len(key) > 100:
        raise InvoiceConflictError('invoice_source_invalid')
    area = root / 'suppliers' / supplier / 'invoices'
    area.mkdir(parents=True, exist_ok=True)
    raw = area / 'raw' / (key + Path(filename).suffix.lower())
    csv = area / 'csv' / (key + '.csv')
    index_path = area / 'index.latest.json'
    identifier = f'{supplier}:{key}'
    digest = hashlib.sha256(content).hexdigest()
    with (area / '.upload.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            index = json.loads(index_path.read_text()) if index_path.exists() else {}
        except (ValueError, OSError):
            raise InvoiceConflictError('invoice_index_invalid') from None
        if isinstance(index, dict) and isinstance(index.get('invoices'), list):
            index = index['invoices']
        if isinstance(index, list):
            if any(not isinstance(row, dict) or not (row.get('invoice_id') or row.get('number')) for row in index):
                raise InvoiceConflictError('invoice_index_invalid')
            index = {row.get('invoice_id') or f"{supplier}:{row['number']}": row for row in index}
        if not isinstance(index, dict):
            raise InvoiceConflictError('invoice_index_invalid')
        aliases = [item for item, value in index.items() if isinstance(value, dict) and
                   (item == identifier or value.get('number') == key or value.get('original_number') == number)]
        if len(aliases) > 1:
            raise InvoiceConflictError('invoice_index_ambiguous')
        index_key = aliases[0] if aliases else identifier
        existing = index.get(index_key)
        for path, expected in ((raw, content), (csv, parsed)):
            if path.exists() and path.read_bytes() != expected:
                raise InvoiceConflictError('invoice_source_changed')
        if existing and existing.get('source_fingerprint') not in (None, digest):
            raise InvoiceConflictError('invoice_source_changed')
        if existing and (existing.get('raw_path') != raw.relative_to(root).as_posix() or
                         existing.get('csv_path') != csv.relative_to(root).as_posix()):
            raise InvoiceConflictError('invoice_source_changed')
        _write_atomic(raw, content)
        _write_atomic(csv, parsed)
        if not existing:
            index[index_key] = {'supplier': supplier, 'invoice_id': identifier, 'number': key,
                'original_number': number, 'issue_date': str(metadata.get('invoice_date') or '') or None,
                'due_date': str(metadata.get('due_date') or '') or None,
                'issue_date_source': 'operator' if metadata.get('invoice_date') else None,
                'currency': 'EUR', 'vat_included': False, 'source_fingerprint': digest,
                'raw_path': raw.relative_to(root).as_posix(), 'csv_path': csv.relative_to(root).as_posix(),
                'status': 'new', 'downloaded_at': datetime.now(timezone.utc).isoformat()}
            _write_atomic(index_path, json.dumps(index, ensure_ascii=False, indent=2).encode())
    return {'filename': raw.name, 'path': raw.relative_to(root).as_posix(),
            'csv_path': csv.relative_to(root).as_posix(), 'invoice_id': identifier}


def _detect_pdf_supplier(filename, content):
    """Accept a supplier only when its existing parser validates the original."""
    match = None
    for code in invoice_pdf.PARSERS:
        metadata, lines = archive.parse_uploaded_document(code, filename, content)
        if lines:
            if match is not None:
                raise archive.InvoiceArchiveError('invoice_supplier_ambiguous', 422)
            match = (code, metadata, lines)
    if match is None:
        raise archive.InvoiceArchiveError('invoice_supplier_required', 422)
    return match


async def upload(db, *, supplier_code, filename, content, invoice_number=None,
                 invoice_date=None, due_date=None, vat_included=True, expected_id=None, actor='operator',
                 service_issuer=None, service_total=None, service_currency=None, historical_import=False,
                 gross_total=None, gross_currency=None, duplicate_approval=None):
    if not filename or Path(filename).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise archive.InvoiceArchiveError('invoice_file_type_unsupported', 422)
    if not content or len(content) > archive.MAX_FILE:
        raise archive.InvoiceArchiveError('invoice_file_invalid', 422)
    from inventory_hub.services import invoice_extra_upload

    suffix = Path(filename).suffix.lower()
    if service_issuer is not None:
        return await invoice_extra_upload.save_service_invoice(db, filename=filename, content=content,
            issuer=service_issuer, invoice_number=invoice_number, invoice_date=invoice_date, due_date=due_date,
            total=service_total, currency=service_currency, actor=actor, duplicate_approval=duplicate_approval)
    automatic = not supplier_code
    if suffix == '.isdoc':
        if automatic or supplier_code == 'lasting':
            metadata, lines = await asyncio.to_thread(archive.parse_uploaded_document, 'lasting', filename, content)
            if lines or supplier_code == 'lasting':
                supplier_code = 'lasting'
            else:
                return await invoice_extra_upload.attach_vavrys_isdoc(db, filename=filename, content=content)
        elif supplier_code == 'vavrys':
            return await invoice_extra_upload.attach_vavrys_isdoc(db, filename=filename, content=content)
        else:
            raise archive.InvoiceArchiveError('invoice_vavrys_isdoc_invalid', 422)
    elif automatic:
        if suffix != '.pdf':
            raise archive.InvoiceArchiveError('invoice_supplier_required', 422)
        if not content.startswith(b'%PDF-'):
            raise archive.InvoiceArchiveError('invoice_file_invalid', 422)
        supplier_code, metadata, lines = await asyncio.to_thread(_detect_pdf_supplier, filename, content)
    if supplier_code == 'vavrys' and automatic:
        await asyncio.to_thread(invoice_extra_upload.ensure_vavrys_config)
    supplier = await archive.resolve_supplier(db, supplier_code)
    supplier_id, code = supplier.id, supplier.code
    try:
        supplied = {'invoice_number': invoice_number or None,
                    'invoice_date': date.fromisoformat(invoice_date) if invoice_date else None,
                    'due_date': date.fromisoformat(due_date) if due_date else None}
    except ValueError:
        raise archive.InvoiceArchiveError('invoice_date_invalid', 422) from None
    parsed_csv = None
    if code == 'northfinder' and suffix in ('.xlsx', '.xls'):
        metadata, lines, parsed_csv = await asyncio.to_thread(_spreadsheet, code, filename, content)
    elif not automatic and suffix != '.isdoc':
        metadata, lines = await asyncio.to_thread(archive.parse_uploaded_document, code, filename, content)
    issuer = metadata.pop('issuer_name', None)
    issuer_document_key = metadata.pop('issuer_document_key', None)
    verified_original = bool(lines and invoice_pdf.supports_document(code, suffix))
    verified_pdf = verified_original and suffix == '.pdf'
    if code == 'lasting' and not verified_original:
        raise archive.InvoiceArchiveError('invoice_lasting_original_invalid', 422)
    if code == 'vavrys' and suffix == '.pdf' and not verified_pdf:
        raise archive.InvoiceArchiveError('invoice_vavrys_pdf_unrecognized', 422)
    if expected_id is not None and not verified_pdf:
        raise archive.InvoiceArchiveError('invoice_parse_failed', 422)
    if gross_total is not None or gross_currency is not None:
        if suffix not in ('.pdf', '.jpg', '.jpeg', '.png') or not gross_total or not gross_currency:
            raise archive.InvoiceArchiveError('invoice_manual_gross_invalid', 422)
        try:
            gross = ArchiveMetadata(total_with_vat=gross_total.strip().replace(',', '.'),
                                    currency=gross_currency.strip().upper())
        except ValueError:
            raise archive.InvoiceArchiveError('invoice_manual_gross_invalid', 422) from None
        if gross.total_with_vat < 0 and metadata.get('document_type') != 'credit_note':
            raise archive.InvoiceArchiveError('invoice_manual_gross_invalid', 422)
        supplied.update(total_with_vat=gross.total_with_vat, currency=gross.currency)
    for key, value in supplied.items():
        if value is not None and metadata.get(key) is not None and value != metadata[key]:
            raise archive.InvoiceArchiveError('invoice_source_metadata_conflict', 422)
        if value is not None:
            metadata[key] = value
    # A filename can help identify a spreadsheet, but is not a printed scan number.
    if not (metadata.get('invoice_date') and metadata.get('total_with_vat') is not None
            and suffix in ('.pdf', '.jpg', '.jpeg', '.png')):
        metadata.setdefault('invoice_number', _number_from_filename(filename))
    if parsed_csv is not None and not metadata.get('invoice_number'):
        raise archive.InvoiceArchiveError('invoice_number_required_for_receiving', 422)
    await lock_supplier(db, supplier_id)
    if await archive.source_is_archived(db, supplier_id, issuer_document_key or metadata.get('invoice_number')):
        raise archive.InvoiceArchiveError('invoice_source_archived')
    alternate, printed = None, None
    evidence = {'kind': 'manual-upload'}
    if expected_id is None:
        from inventory_hub.services.invoice_duplicates import preflight
        try:
            number, printed = await preflight(db, supplier=supplier_id, issuer=issuer, metadata=metadata,
                                              content=content, approval=duplicate_approval)
        except ValidationError:
            raise archive.InvoiceArchiveError('invoice_source_invalid', 422) from None
        except archive.InvoiceArchiveError as conflict:
            review = getattr(conflict, 'comparison', {})
            # A proven second print is a file of the same invoice, never a new invoice.
            if not (review.get('exact') and verified_original and len(review['existing']) == 1
                    and review['existing'][0]['number'] == metadata.get('invoice_number')
                    and review['existing'][0]['original']):
                raise
            if verified_pdf and code != 'lasting' and metadata.get('document_facts'):
                from inventory_hub.services.invoice_print_versions import attach_print
                try:
                    alternate = await attach_print(db, supplier_id, code, filename, content, metadata, lines, actor=actor)
                except archive.InvoiceArchiveError as error:
                    if error.code == 'invoice_source_changed':
                        raise conflict from None
                    raise
            if not alternate and code != 'lasting':
                raise
            # Lasting's PDF and ISDOC pass the archive's full cross-format fingerprint check.
        else:
            if printed:
                metadata['invoice_number'] = number
                evidence['printed_number'] = printed
                issuer_document_key = None
    else:
        printed = await db.scalar(text("SELECT source_data->>'printed_number' FROM uploaded_invoices WHERE id=:id"),
                                  {'id': expected_id})
        if printed:
            raise archive.InvoiceArchiveError('invoice_reparse_conflict')
    result = alternate or await archive.ingest_invoice(db, direction='purchase', source_kind='upload',
        source_key=issuer_document_key or 'sha256:' + hashlib.sha256(content).hexdigest(), supplier_id=supplier_id, issuer_name=issuer,
        metadata=metadata, lines=lines, files=[{'filename': filename, 'content': content}],
        source_data=evidence, actor=actor, expected_id=expected_id,
        complete_unparsed_pdf=verified_pdf and code in invoice_pdf.COMPLETABLE_PDFS,
        assume_unpaid=not historical_import and expected_id is None)
    if not result['replayed']:
        proven_net = verified_original or parsed_csv is not None
        await db.execute(text('UPDATE uploaded_invoices SET vat_included=:included WHERE id=:id'),
                         {'id': result['id'], 'included': False if proven_net else vat_included})
    identity_review = code == 'vertone' and await db.scalar(text("""
        SELECT EXISTS(SELECT FROM uploaded_invoice_lines WHERE invoice_id=:id
                      AND raw_data->>'vertone_review'='true')
    """), {'id': result['id']})
    # Preserve original/source facts regardless of preparation. Exact original
    # identity makes a retry safe; preparation failure is a partial result.
    await db.commit()
    issues, prepared = [], None
    if metadata.get('parse_error'):
        issues.append(metadata['parse_error'])
    elif not lines:
        issues.append('invoice_parser_unavailable')
    elif printed:
        issues.append('invoice_number_review')
    elif (not alternate and not identity_review and metadata.get('document_type') != 'credit_note'
          and (code != 'vertone' or any(line.ean for line in lines))):
        try:
            await lock_supplier(db, supplier_id)
            state = (await db.execute(text('SELECT archived_at,processing_status FROM uploaded_invoices WHERE id=:id'),
                                      {'id': result['id']})).mappings().first()
            # Archiving a source does not necessarily archive its document.
            # The first commit released the supplier fence, so recheck before
            # publishing any receiving file, while retaining the saved original.
            if await archive.source_is_archived(db, supplier_id, issuer_document_key or metadata.get('invoice_number')):
                issues.append('invoice_source_archived')
            elif state and (state['archived_at'] is not None or state['processing_status'] != 'unprocessed'):
                issues.append('invoice_not_available_for_receiving')
            elif verified_original:
                def parse_original(extension, data):
                    return invoice_pdf.parse_document(code, extension, data)

                prepared = await asyncio.to_thread(save_receiving_invoice, content,
                    Path(settings.INVENTORY_DATA_ROOT), code, metadata.get('invoice_number'),
                    parser=lambda data: parse_original(suffix, data), source_suffix=suffix,
                    parse_original=parse_original if code in invoice_pdf.ISDOC_PARSERS else None)
            elif parsed_csv is not None:
                prepared = await asyncio.to_thread(_prepare_spreadsheet, Path(settings.INVENTORY_DATA_ROOT),
                    code, filename, content, parsed_csv, metadata)
            else:
                issues.append('receiving_source_unverified')
            await db.commit()
        except (InvoiceConflictError, InvoiceParseError, OSError, ValueError, TypeError, KeyError, SQLAlchemyError) as error:
            await db.rollback()
            issues.append('invoice_receiving_preparation_conflict' if isinstance(error, InvoiceConflictError)
                          else 'invoice_receiving_preparation_failed')
            logger.warning('Invoice receiving preparation incomplete: invoice_id=%s code=%s', result['id'], issues[-1])
    missing = [key for key in ('invoice_number', 'invoice_date', 'due_date', 'currency', 'total_with_vat')
               if metadata.get(key) is None]
    return {**result, **(prepared or {}), 'success': True, 'supplier_code': code,
            'document_type': metadata.get('document_type', 'invoice'),
            'original_filename': filename, 'filename': (prepared or {}).get('filename', filename),
            'csv_path': (prepared or {}).get('csv_path'), 'invoice_number': metadata.get('invoice_number'),
            'size_bytes': len(content), 'items_count': len(lines), 'message': 'Invoice archived',
            'archive': {'status': 'completed', 'id': result['id'], 'replayed': result['replayed']},
            'processing': {**({'alternate_print': True, 'comparison': alternate['comparison']} if alternate else {}),
                **({'identity_review': True} if identity_review else {}),
                'status': 'partial' if issues or missing else 'complete',
                'parsed_lines': len(lines), 'stored_lines': result.get('lines_count', len(lines)),
                'receiving_ready': prepared is not None, 'issues': issues, 'missing_fields': missing}}


async def reparse_supplier_pdf(db, identifier, *, actor, northfinder_only=False):
    row = (await db.execute(text('''SELECT s.code,ui.original_filename,ui.file_path,ui.file_type,ui.source_kind
        FROM uploaded_invoices ui JOIN suppliers s ON s.id=ui.supplier_id
        WHERE ui.id=:id AND ui.direction='purchase' '''),
        {'id': identifier})).mappings().first()
    allowed = ('northfinder',) if northfinder_only else invoice_pdf.COMPLETABLE_PDFS
    if row is None or row['code'] not in allowed:
        raise archive.InvoiceArchiveError('invoice_not_found', 404)
    if row['file_type'] != 'pdf' or row['source_kind'] not in ('upload', 'supplier'):
        raise archive.InvoiceArchiveError('invoice_reparse_conflict')
    try:
        path = archive._source_path(Path(settings.INVENTORY_DATA_ROOT), row['code'], row['file_path'])
        content = await asyncio.to_thread(archive._bytes, path)
    except (OSError, TypeError):
        raise archive.InvoiceArchiveError('invoice_document_missing', 404) from None
    return await upload(db, supplier_code=row['code'], filename=row['original_filename'],
                        content=content, expected_id=identifier, actor=actor)
