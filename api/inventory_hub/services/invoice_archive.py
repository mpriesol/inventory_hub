"""Idempotent archive ingestion of external invoices, without stock mutations."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text

from inventory_hub import config_io
from inventory_hub.adapters import invoice_pdf
from inventory_hub.adapters.sk_profi_bike_invoice import skp_service_kind
from inventory_hub.db_models import Product, Shop, Supplier, SupplierProduct
from inventory_hub.file_access import code_component, confined_path, stored_document_path
from inventory_hub.invoice_archive_types import ArchiveLine, ArchiveMetadata, InvoiceReconcileInput
from inventory_hub.settings import settings
from inventory_hub.services.invoice_issuers import indexed_invoice_key, issuer_key


class InvoiceArchiveError(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


MAX_FILE = 50 * 1024 * 1024
MAX_LINES = 10000


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def _digest(value):
    return hashlib.sha256(_json(value).encode('utf-8')).hexdigest()


def source_hash(metadata, lines):
    """Source payment observations and resolved local links are not invoice facts."""
    header = metadata.model_dump(mode='json', exclude={'source_payment_status', 'source_paid_amount', 'source_paid_at',
                                                       'source_paid_date', 'document_facts'})
    if metadata.document_facts:
        header['document_facts'] = metadata.document_facts
    # Keep already-deployed hashes for sources which never supplied these fields.
    rows = []
    for row in lines:
        values = row.model_dump(mode='json', exclude={'matched_product_id', 'matched_supplier_product_id', 'match_evidence'})
        for key in ('unit_price_before_discount', 'discount_percent', 'source_facts'):
            if values[key] is None or values[key] == {}:
                del values[key]
        rows.append(values)
    return _digest([header, rows])


def _bytes(path):
    if path.stat().st_size > MAX_FILE:
        raise InvoiceArchiveError('invoice_file_too_large', 422)
    with path.open('rb') as file:
        content = file.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise InvoiceArchiveError('invoice_file_too_large', 422)
    return content


def _file(root, owner_area, owner_code, value):
    """Keep a content-addressed original even if the external cache later changes."""
    role = value.get('role', 'original')
    if role not in ('original', 'parsed'):
        raise InvoiceArchiveError('invoice_file_invalid', 422)
    original_path = None
    if 'path' in value:
        original_path = stored_document_path(root, value['path'])
        content = _bytes(original_path)
        name = value.get('filename') or original_path.name
    else:
        content, name = value.get('content'), value.get('filename', '')
    if not isinstance(content, bytes) or not content or len(content) > MAX_FILE:
        raise InvoiceArchiveError('invoice_file_invalid', 422)
    if not isinstance(name, str) or not name or len(name) > 500:
        raise InvoiceArchiveError('invoice_file_invalid', 422)
    name = name.replace('\\', '/').rsplit('/', 1)[-1]
    suffix = Path(name).suffix.lower()
    if suffix not in {'.pdf', '.csv', '.tsv', '.xml', '.isdoc', '.json', '.xlsx', '.xls', '.doc', '.docx', '.txt', '.jpg', '.jpeg', '.png'}:
        raise InvoiceArchiveError('invoice_file_type_unsupported', 422)
    if suffix == '.pdf' and not content.startswith(b'%PDF-'):
        raise InvoiceArchiveError('invoice_file_invalid', 422)
    digest = hashlib.sha256(content).hexdigest()
    area = 'exports/invoices' if owner_area == 'shops' else 'invoices/raw/archive'
    target = confined_path(root, f'{owner_area}/{code_component(owner_code)}/{area}/{digest}/document{suffix}')
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if hashlib.sha256(_bytes(target)).hexdigest() != digest:
            raise InvoiceArchiveError('invoice_archive_file_conflict')
    else:
        # Atomic file-first persistence: an interrupted DB transaction leaves a
        # reusable blob; it never leaves a committed row pointing at half a file.
        fd, temporary = tempfile.mkstemp(prefix='invoice-', dir=target.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    return {'role': role, 'filename': name, 'file_path': str(target), 'file_type': suffix.lstrip('.'),
            'sha256': digest, 'size_bytes': len(content), 'original_path': str(original_path) if original_path else None}


def barcode_values(line):
    from inventory_hub.services.identifiers import ProductIdentifierService
    from inventory_hub.services.product_identity import verified_barcodes
    values = verified_barcodes((line.ean or '', *line.barcodes))
    return sorted(set((*values, *(ProductIdentifierService.gtin_key(value) for value in values))))


def _vertone_review(index, identity, resolved, catalogue):
    """The same barcode can appear on a different meal, pack size or version."""
    from inventory_hub.services.product_identity import barcode_keys
    code = identity.supplier_sku
    keys = barcode_keys(identity.barcodes)
    advertised = catalogue.get(code)
    if resolved.status == 'conflict' or (advertised and advertised != keys):
        return True
    if resolved.product_id is None:
        return False
    card = index.products.get(resolved.product_id)
    owners = index.by_supplier_sku.get((identity.supplier_id, code), set())
    return (not card or not card.is_active or card.item_type != 'stock'
            or (card.sku != code and owners != {card.id})
            or barcode_keys(index.product_barcodes.get(card.id)) != keys)


async def _resolved_lines(db, lines, supplier_id, *, vertone=False, supplier_code=None):
    """Only existing explicit identities can link a document line to a card."""
    from inventory_hub.services.product_identity import RemoteIdentity, load_identity_index, verified_barcodes
    catalogue = {}
    if vertone:
        from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, barcode_keys
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
        codes = {line.supplier_sku for line in lines if line.ean and line.supplier_sku}
        records = await db.execute(select(SupplierProduct.supplier_sku, SupplierProduct.ean).where(
            SupplierProduct.supplier_id == supplier_id, SupplierProduct.supplier_sku.in_(codes),
            SupplierProduct.is_active, ~SupplierProduct.is_discontinued))
        for code, ean in records:
            catalogue.setdefault(code, set()).update(barcode_keys([ean]))
    identities = [RemoteIdentity(0, '', supplier_id=supplier_id, supplier_sku=line.supplier_sku or '',
        barcodes=tuple(verified_barcodes((line.ean or '', *line.barcodes))), expected_product_id=line.matched_product_id)
        for line in lines]
    index = await load_identity_index(db, 0, identities, local=True) if identities else None
    result = []
    for line, identity in zip(lines, identities):
        values = line.model_dump()
        if line.matched_product_id is not None and await db.get(Product, line.matched_product_id) is None:
            raise InvoiceArchiveError('invoice_product_missing', 422)
        if line.matched_supplier_product_id is not None:
            source = await db.get(SupplierProduct, line.matched_supplier_product_id)
            if source is None or supplier_id is None or source.supplier_id != supplier_id:
                raise InvoiceArchiveError('invoice_supplier_product_invalid', 422)
        # Classify only after hashing the original archive facts so existing
        # invoice replays keep their identifiers and payment history.
        kind = skp_service_kind(supplier_code, line.supplier_sku, line.product_name)
        if kind:
            values.update(matched_product_id=None, matched_supplier_product_id=None, barcode_values=[],
                          source_facts={**(line.source_facts or {}), 'line_type': kind})
            result.append(values)
            continue
        resolved = index.resolve(identity)
        if resolved.status in ('identified', 'mapped'):
            values['matched_product_id'] = resolved.product_id
        elif resolved.status == 'conflict':
            # Source evidence remains searchable even when identity needs review.
            values['matched_product_id'] = None
        if vertone and line.ean and _vertone_review(index, identity, resolved, catalogue):
            values.update(matched_product_id=None, vertone_review=True)
        values['barcode_values'] = barcode_values(line)
        result.append(values)
    return result


async def _legacy_candidate(db, supplier_id, header, files, source_kind, issuer=None, *,
                            verified_document_hash=None, verified_original_types=('pdf',)):
    if supplier_id is None:
        return None
    paths = [path for item in files for path in (item['original_path'], item['file_path']) if path]
    hashes = [item['sha256'] for item in files]
    rows = (await db.execute(text('''SELECT * FROM uploaded_invoices
        WHERE supplier_id=:supplier AND (CAST(:issuer AS text) IS NULL OR issuer_key IS NULL OR issuer_key=:issuer)
          AND (source_key IS NULL OR source_kind='upload' OR :kind='upload')
          AND ((document_type=:doc AND lower(btrim(invoice_number))=lower(btrim(:number))) OR
            file_path=ANY(CAST(:paths AS text[]))
            OR id IN (SELECT invoice_id FROM invoice_files WHERE sha256=ANY(CAST(:hashes AS text[])))) FOR UPDATE'''),
        {'supplier': supplier_id, 'number': header.invoice_number, 'paths': paths,
         'hashes': hashes, 'kind': source_kind, 'issuer': issuer, 'doc': header.document_type})).mappings().all()
    if not rows:
        return None
    if len(rows) == 1 and (rows[0]['source_data'] or {}).get('register_only'):
        row = rows[0]
        # A supplier CSV can supply only positions. COALESCE below retains
        # the verified register fields when the source has no header.
        positions_only = source_kind == 'supplier' and len(files) == 1 and files[0]['file_type'] in ('csv', 'tsv')
        original_gross = header.total_with_vat
        if original_gross is not None and header.document_type == 'credit_note':
            original_gross = -abs(original_gross)
        if (row['archived_at'] or not any(f['role'] == 'original' for f in files)
                or row['invoice_number'].casefold() != (header.invoice_number or '').casefold()
                or row['document_type'] != header.document_type
                or (row['invoice_date'] is not None and row['invoice_date'] != header.invoice_date
                    and (not positions_only or header.invoice_date is not None))
                or (row['currency'] is not None and row['currency'] != header.currency
                    and (not positions_only or header.currency is not None))
                or (row['total_with_vat'] is not None and row['total_with_vat'] != original_gross
                    and (not positions_only or original_gross is not None or header.total_amount is not None))
                or (header.due_date and row['due_date'] and row['due_date'] != header.due_date)):
            raise InvoiceArchiveError('invoice_source_changed')
        return row
    incoming = {item['sha256'] for item in files}
    proven = []
    for row in rows:
        try:
            path = stored_document_path(settings.INVENTORY_DATA_ROOT, row['file_path'])
            original_hash = hashlib.sha256(_bytes(path)).hexdigest()
            same_facts = (verified_document_hash and verified_document_hash == row['source_hash']
                          and row['file_type'] in verified_original_types
                          and row['invoice_number'] == header.invoice_number and row['document_type'] == header.document_type)
            if original_hash in incoming or same_facts and await db.scalar(text('''SELECT EXISTS(
                SELECT 1 FROM invoice_files WHERE invoice_id=:id AND role='original' AND sha256=:hash)'''),
                {'id': row['id'], 'hash': original_hash}):
                proven.append(row)
        except (HTTPException, OSError, InvoiceArchiveError):
            continue
    if len(rows) != 1 or len(proven) != 1:
        raise InvoiceArchiveError('invoice_archive_existing_ambiguous')
    row = proven[0]
    for key in ('currency', 'total_amount', 'total_without_vat', 'vat_amount', 'total_with_vat'):
        incoming_value = getattr(header, key)
        if row[key] is not None and incoming_value is not None and row[key] != incoming_value:
            raise InvoiceArchiveError('invoice_source_changed')
    return row


async def source_is_archived(db, supplier_id, source_key):
    if not source_key:
        return False
    action = await db.scalar(text('''SELECT action FROM invoice_source_archive_events
        WHERE supplier_id=:supplier AND source_key=:key ORDER BY created_at DESC,id DESC LIMIT 1'''),
        {'supplier': supplier_id, 'key': source_key})
    return action == 'archive'


async def _vertone_identifiers(db, row, header, lines, stored, fingerprint, actor):
    """Enrich only the exact old, no-identifiers projection of the same PDF."""
    legacy = [line.model_copy(update={'supplier_sku': None, 'ean': None}) for line in lines]
    if (row['document_facts'] or row['file_type'] != 'pdf' or row['archived_at']
            or row['direction'] != 'purchase' or row['document_type'] != 'invoice'
            or row['processing_status'] != 'unprocessed' or row['receiving_session_id'] is not None
            or row['source_hash'] != source_hash(header.model_copy(update={'document_facts': {}}), legacy)
            or any(row[k] != getattr(header, k) for k in ('invoice_number', 'invoice_date', 'due_date',
                   'currency', 'total_without_vat', 'total_with_vat', 'vat_amount'))
            or len(stored) != 1 or stored[0]['role'] != 'original' or stored[0]['file_type'] != 'pdf'
            or hashlib.sha256(_bytes(stored_document_path(settings.INVENTORY_DATA_ROOT, row['file_path']))).hexdigest()
                != stored[0]['sha256']):
        raise InvoiceArchiveError('invoice_reparse_conflict')
    params = dict(id=row['id'], supplier=row['supplier_id'], number=header.invoice_number, sha=stored[0]['sha256'])
    conflict = await db.scalar(text("""
        SELECT EXISTS(SELECT 1 FROM receiving_sessions WHERE supplier_id=:supplier AND invoice_number=:number)
            OR NOT EXISTS(SELECT 1 FROM invoice_files WHERE invoice_id=:id AND role='original' AND sha256=:sha)
            OR EXISTS(SELECT 1 FROM uploaded_invoices WHERE supplier_id=:supplier AND direction='purchase'
                      AND id<>:id AND invoice_number=:number)
    """), params)
    records = (await db.execute(text("""
        SELECT * FROM uploaded_invoice_lines WHERE invoice_id=:id ORDER BY line_number FOR UPDATE
    """), params)).mappings().all()
    if conflict or len(records) != len(lines):
        raise InvoiceArchiveError('invoice_reparse_conflict')
    resolved = await _resolved_lines(db, lines, row['supplier_id'], vertone=True)
    for old, new in zip(records, resolved, strict=True):
        if (old['ean'] or old['supplier_sku'] or old['barcode_values'] or old['matched_product_id']
                or old['matched_supplier_product_id'] or any(old[k] != new[k] for k in
                ('line_number', 'product_name', 'unit', 'quantity', 'unit_price', 'total_price', 'total_price_with_vat'))):
            raise InvoiceArchiveError('invoice_reparse_conflict')
        if new['ean']:
            await db.execute(text("""
                UPDATE uploaded_invoice_lines SET ean=:ean, supplier_sku=:supplier_sku,
                    barcode_values=CAST(:barcode_values AS text[]), matched_product_id=:matched_product_id,
                    raw_data=raw_data || CAST(:extra AS jsonb) WHERE id=:line
            """), {**new, 'line': old['id'], 'extra': _json({k: new[k] for k in
                ('ean', 'supplier_sku', 'vertone_review') if k in new})})
    audit = {'isdoc_verification': {'actor': actor, 'previous_hash': row['source_hash'], 'original': params['sha']}}
    await db.execute(text("""
        UPDATE uploaded_invoices SET document_facts=CAST(:details AS jsonb),source_hash=:hash,
            source_data=source_data || CAST(:audit AS jsonb),updated_at=NOW() WHERE id=:id
    """), {'details': _json(header.document_facts), 'hash': fingerprint, 'id': row['id'], 'audit': _json(audit)})


async def _enrich_parsed_pdf(db, row, header, lines, stored, fingerprint):
    # Before the parser retained source details its PDF-to-archive projection
    # had no printed unit, price before discount, or line/document details.
    # Match that *entire* historical projection and the canonical original.
    legacy = [line.model_copy(update={'unit': None, 'unit_price_before_discount': None, 'discount_percent': None,
                                      'source_facts': {}}) for line in lines]
    if (not header.document_facts or row['document_facts'] or row['file_type'] != 'pdf'
            or row['source_hash'] != source_hash(header.model_copy(update={'document_facts': {}}), legacy)):
        raise InvoiceArchiveError('invoice_source_changed')
    path = stored_document_path(settings.INVENTORY_DATA_ROOT, row['file_path'])
    primary_hash = hashlib.sha256(_bytes(path)).hexdigest()
    if not any(item['role'] == 'original' and item['sha256'] == primary_hash for item in stored):
        raise InvoiceArchiveError('invoice_source_changed')
    count = await db.scalar(text('SELECT count(*) FROM uploaded_invoice_lines WHERE invoice_id=:id'), {'id': row['id']})
    if count != len(lines):
        raise InvoiceArchiveError('invoice_archive_existing_lines')
    for line in lines:
        enriched = await db.scalar(text('''UPDATE uploaded_invoice_lines SET unit=:unit,
            discount_percent=:discount_percent,unit_price_before_discount=:unit_price_before_discount,
            raw_data=COALESCE(raw_data,'{}'::jsonb) || CAST(:details AS jsonb)
            WHERE invoice_id=:id AND line_number=:line_number AND (unit IS NULL OR unit=:unit)
              AND (discount_percent IS NULL OR discount_percent=:discount_percent)
              AND (unit_price_before_discount IS NULL OR unit_price_before_discount=:unit_price_before_discount)
            RETURNING id'''), {**line.model_dump(), 'id': row['id'],
                'details': _json(line.model_dump(include={'unit','unit_price_before_discount','discount_percent','source_facts'}))})
        if enriched is None:
            raise InvoiceArchiveError('invoice_archive_existing_lines')
    await db.execute(text('''UPDATE uploaded_invoices SET document_facts=CAST(:details AS jsonb),source_hash=:hash
        WHERE id=:id'''), {'details': _json(header.document_facts), 'hash': fingerprint, 'id': row['id']})


async def _complete_unparsed_pdf(db, row, header, stored, fingerprint, source_key, actor):
    """Fill missing facts only on the same original, before any receiving."""
    old_number = row['invoice_number']
    old_key = row['source_key']
    filename_stem = Path(row['original_filename']).stem
    supplier_original = row['source_kind'] == 'supplier'
    allowed_keys = (None, header.invoice_number, filename_stem) if supplier_original else (None, source_key)
    classifying_credit = row['document_type'] == 'invoice' and header.document_type == 'credit_note'
    if (row['archived_at'] is not None or row['processing_status'] != 'unprocessed'
            or row['receiving_session_id'] is not None or row['source_kind'] not in ('upload', 'supplier')
            or (row['document_type'] != header.document_type and not classifying_credit) or row['file_type'] != 'pdf'
            or old_key not in allowed_keys or old_number not in (None, header.invoice_number, filename_stem)):
        raise InvoiceArchiveError('invoice_reparse_conflict')
    if supplier_original and await source_is_archived(db, row['supplier_id'], old_key):
        raise InvoiceArchiveError('invoice_source_archived')
    for field in ('invoice_date', 'due_date', 'currency', 'total_amount', 'total_without_vat', 'vat_amount', 'total_with_vat'):
        if row[field] is not None and row[field] != getattr(header, field):
            raise InvoiceArchiveError('invoice_reparse_conflict')
    root = Path(settings.INVENTORY_DATA_ROOT)
    original = stored_document_path(root, row['file_path'])
    if hashlib.sha256(_bytes(original)).hexdigest() != stored[0]['sha256']:
        raise InvoiceArchiveError('invoice_reparse_conflict')
    conflicts = await db.scalar(text('''SELECT
        EXISTS(SELECT 1 FROM uploaded_invoice_lines WHERE invoice_id=:id)
        OR (CAST(:credit AS boolean) AND (EXISTS(SELECT 1 FROM invoice_payments WHERE invoice_id=:id)
            OR CAST(:revision AS bigint) <> 0))
        OR (EXISTS(SELECT 1 FROM invoice_files WHERE invoice_id=:id AND role='original')
            AND NOT EXISTS(SELECT 1 FROM invoice_files WHERE invoice_id=:id AND role='original' AND sha256=:sha256))
        OR EXISTS(SELECT 1 FROM receiving_sessions WHERE supplier_id=:supplier
            AND invoice_number IN (:number,:old_number,:old_key))
        OR EXISTS(SELECT 1 FROM uploaded_invoices WHERE supplier_id=:supplier AND direction='purchase'
            AND id<>:id AND (invoice_number=:number OR source_key=:number))'''),
        {'id': row['id'], 'supplier': row['supplier_id'], 'number': header.invoice_number,
         'old_number': old_number, 'old_key': old_key, 'sha256': stored[0]['sha256'],
         'credit': classifying_credit, 'revision': row['payment_revision']})
    if conflicts:
        raise InvoiceArchiveError('invoice_reparse_conflict')
    # Supplier reconciliation uses the printed number as its canonical key.
    archive_key = header.invoice_number if supplier_original else source_key
    audit = {'actor': actor, 'previous_hash': row['source_hash'], 'previous_number': old_number,
             'previous_source_key': old_key,
             'sha256': stored[0]['sha256'], 'at': datetime.now(timezone.utc).isoformat()}
    await db.execute(text('''UPDATE uploaded_invoices SET source_key=:key,source_hash=:hash,
        source_data=source_data || CAST(:audit AS jsonb), invoice_number=:invoice_number,invoice_date=:invoice_date,
        due_date=:due_date,currency=:currency,total_amount=:total_amount,total_without_vat=:total_without_vat,
        vat_amount=:vat_amount,total_with_vat=:total_with_vat,vat_included=false,is_parsed=true,
        document_facts=CAST(:details AS jsonb),document_type=:document_type,
        processing_status=CASE WHEN CAST(:document_type AS varchar)='credit_note' THEN 'processed_without_stock' ELSE processing_status END,
        parse_error=NULL,payment_revision=payment_revision+1,source_seen_at=NOW(),updated_at=NOW() WHERE id=:id'''),
        {**header.model_dump(), 'id': row['id'], 'key': archive_key, 'hash': fingerprint,
         'audit': _json({'pdf_parse_completion': audit}), 'details': _json(header.document_facts)})
    return archive_key


async def lock_archive_owner(db, direction, owner_id):
    await db.execute(text('SELECT pg_advisory_xact_lock(:key)'),
        {'key': int(_digest(['invoice-archive', direction, owner_id])[:15], 16)})


async def ingest_invoice(db, *, direction, source_kind, source_key, metadata, lines=(), files=(),
                         supplier_id=None, shop_id=None, source_data=None, source_fingerprint=None, actor='operator',
                         complete_unparsed_pdf=False, expected_id=None, issuer_name=None, service_invoice=False,
                         assume_unpaid=False):
    """Caller commits. Replays never replace commercial facts or manual payments."""
    try:
        header = metadata if isinstance(metadata, ArchiveMetadata) else ArchiveMetadata.model_validate(metadata)
        parsed = [line if isinstance(line, ArchiveLine) else ArchiveLine.model_validate(line) for line in lines]
    except (ValidationError, ValueError):
        raise InvoiceArchiveError('invoice_source_invalid', 422) from None
    if (len(parsed) > MAX_LINES or len({line.line_number for line in parsed}) != len(parsed)
            or direction not in ('purchase', 'sale') or source_kind not in ('upload', 'supplier', 'shop')
            or not isinstance(source_key, str) or not source_key.strip() or len(source_key) > 500
            or any(ord(char) < 32 for char in source_key)):
        raise InvoiceArchiveError('invoice_source_invalid', 422)
    issuer = issuer_key(issuer_name) if issuer_name else None
    if service_invoice and (not issuer or direction != 'purchase' or source_kind != 'upload'
                            or supplier_id is not None or shop_id is not None or parsed):
        raise InvoiceArchiveError('invoice_owner_invalid', 422)
    if service_invoice:
        owner, area, column, owner_id = None, 'service-invoices', 'issuer_key', issuer
    elif direction == 'purchase' and supplier_id and shop_id is None:
        owner = await db.get(Supplier, supplier_id)
        area, column, owner_id = 'suppliers', 'supplier_id', supplier_id
    elif direction == 'sale' and shop_id and supplier_id is None:
        owner = await db.get(Shop, shop_id)
        area, column, owner_id = 'shops', 'shop_id', shop_id
    else:
        raise InvoiceArchiveError('invoice_owner_invalid', 422)
    if owner is None and not service_invoice:
        raise InvoiceArchiveError('invoice_owner_missing', 404)
    complete_unparsed_pdf = (complete_unparsed_pdf and direction == 'purchase' and source_kind == 'upload'
                             and owner is not None and owner.code in invoice_pdf.COMPLETABLE_PDFS)
    fingerprint = source_fingerprint or source_hash(header, parsed)
    if not isinstance(fingerprint, str) or not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
        raise InvoiceArchiveError('invoice_source_invalid', 422)
    await lock_archive_owner(db, direction, owner_id)
    existing = (await db.execute(text(f'''SELECT * FROM uploaded_invoices WHERE direction=:direction
        AND source_kind=:kind AND {column}=:owner AND source_key=:key FOR UPDATE'''),
        {'direction': direction, 'kind': source_kind, 'owner': owner_id, 'key': source_key})).mappings().first()
    if service_invoice and existing is None and header.invoice_number:
        duplicate = await db.scalar(text('''SELECT id FROM uploaded_invoices
            WHERE is_service_invoice AND issuer_key=:issuer AND invoice_number=:number'''),
            {'issuer': issuer, 'number': header.invoice_number})
        if duplicate:
            raise InvoiceArchiveError('invoice_service_already_exists')
    if source_kind == 'supplier' and existing is None and header.invoice_number:
        # A second index key must not reassign the established supplier source.
        # The worker reports the conflict for review instead of choosing a suffix.
        conflict = await db.scalar(text("""SELECT 1 FROM uploaded_invoices
            WHERE supplier_id=:owner AND source_kind='supplier' AND source_key IS NOT NULL
              AND document_type=:doc AND lower(btrim(invoice_number))=lower(btrim(:number))
              AND (CAST(:issuer AS text) IS NULL OR issuer_key IS NULL OR issuer_key=:issuer)
            LIMIT 1"""), dict(owner=owner_id, doc=header.document_type, number=header.invoice_number, issuer=issuer))
        if conflict:
            raise InvoiceArchiveError('invoice_archive_existing_ambiguous')
    owner_code = 'documents' if service_invoice else owner.code
    stored = [_file(Path(settings.INVENTORY_DATA_ROOT), area, owner_code, value) for value in files]
    stored.sort(key=lambda row: (row['role'] != 'original', row['file_type'] != 'pdf'))
    # A shop may regenerate the PDF after a payment stamp. The commercial hash
    # must still match; keep both observed originals and retain the first primary.
    lasting = owner is not None and owner.code == 'lasting'
    verified_original_types = ('pdf', 'isdoc') if lasting else ('pdf',)
    verified_facts = bool(direction == 'purchase' and (header.document_facts or lasting) and parsed and
                          any(item['role'] == 'original' and item['file_type'] in verified_original_types for item in stored))
    adopted = await _legacy_candidate(db, supplier_id, header, stored, source_kind, issuer,
                                      verified_document_hash=fingerprint if verified_facts else None,
                                      verified_original_types=verified_original_types) if existing is None else None
    # A regenerated attachment with the same validated document belongs to the
    # first upload even before the supplier-index worker adopts its source key.
    from_register = bool(adopted and (adopted['source_data'] or {}).get('register_only'))
    preserve_source = bool(adopted and not from_register and source_kind == 'upload' and adopted['source_key'] is not None
                           and (adopted['source_kind'] != 'upload' or verified_facts and adopted['is_parsed']))
    identity = existing or adopted
    if expected_id is not None and (identity is None or identity['id'] != expected_id):
        raise InvoiceArchiveError('invoice_reparse_conflict')
    completing = bool(identity and not from_register and not identity['is_parsed'] and complete_unparsed_pdf)
    enriched = False
    if identity and identity['source_hash'] != fingerprint and not completing:
        if identity['is_parsed'] and verified_facts:
            if owner_code == 'vertone' and header.document_facts.get('vertone_isdoc'):
                await _vertone_identifiers(db, identity, header, parsed, stored, fingerprint, actor)
                preserve_source = True
            else:
                await _enrich_parsed_pdf(db, identity, header, parsed, stored, fingerprint)
            enriched = True
        elif existing or preserve_source and verified_facts:
            raise InvoiceArchiveError('invoice_source_changed')
    result_key = identity['source_key'] if preserve_source else source_key
    if completing:
        if not parsed or len(stored) != 1 or stored[0]['file_type'] != 'pdf':
            raise InvoiceArchiveError('invoice_reparse_conflict')
        result_key = await _complete_unparsed_pdf(db, identity, header, stored, fingerprint, source_key, actor)
    if identity is None:
        primary = stored[0] if stored else {}
        values = {**header.model_dump(exclude={'parse_error'}), 'supplier': supplier_id, 'shop': shop_id,
            'direction': direction, 'kind': source_kind, 'key': source_key, 'hash': fingerprint,
            'issuer_name': issuer_name, 'issuer_key': issuer, 'service_invoice': service_invoice,
            'assume_unpaid': assume_unpaid,
            'processing_status': 'processed_without_stock' if service_invoice or
                direction == 'purchase' and header.document_type == 'credit_note' else 'unprocessed',
            'details': _json(header.document_facts),
            'data': _json(source_data or {}), 'filename': primary.get('filename', ''),
            'stored_name': _digest([source_kind, source_key]) + '-' + (Path(primary.get('file_path', '')).name or 'metadata'),
            'path': primary.get('file_path', ''),
            'file_type': primary.get('file_type'), 'size': primary.get('size_bytes'), 'actor': actor,
            'parsed': bool(parsed), 'parse_error': header.parse_error, 'count': len(parsed)}
        identifier = await db.scalar(text('''INSERT INTO uploaded_invoices
          (supplier_id,shop_id,direction,source_kind,source_key,source_hash,source_data,source_seen_at,document_facts,
           document_type,invoice_number,invoice_date,due_date,currency,total_amount,total_without_vat,vat_amount,total_with_vat,
           issuer_name,issuer_key,is_service_invoice,payment_assumed_unpaid,processing_status,source_payment_status,source_paid_amount,source_paid_at,source_paid_date,original_filename,stored_filename,file_path,
           file_type,file_size_bytes,uploaded_by,is_parsed,parse_error,items_count,vat_rate,vat_included)
          VALUES (:supplier,:shop,:direction,:kind,:key,:hash,CAST(:data AS jsonb),NOW(),CAST(:details AS jsonb),
           :document_type,:invoice_number,:invoice_date,:due_date,:currency,:total_amount,:total_without_vat,:vat_amount,:total_with_vat,
           :issuer_name,:issuer_key,:service_invoice,:assume_unpaid,:processing_status,:source_payment_status,:source_paid_amount,:source_paid_at,:source_paid_date,:filename,:stored_name,:path,
           :file_type,:size,:actor,:parsed,:parse_error,:count,NULL,NULL) RETURNING id'''), values)
    else:
        identifier = identity['id']
        if adopted and not preserve_source and not completing:
            if not from_register and adopted['payment_revision'] and any(adopted[key] != getattr(header, key) for key in
                    ('currency', 'total_amount', 'total_without_vat', 'vat_amount', 'total_with_vat')):
                raise InvoiceArchiveError('invoice_source_changed')
            data = dict(source_data or {})
            if (adopted['source_data'] or {}).get('register_evidence'):
                data['register_evidence'] = adopted['source_data']['register_evidence']
            if from_register:
                data['register_evidence'] = {key: adopted[key] for key in ('source_data','source_paid_amount','source_payment_status','source_key')}
                primary = stored[0]
                # The first original may complete an otherwise empty checklist header.
                # Never turn a replay, reviewed balance or prior settlement into an opening zero.
                if (assume_unpaid and header.document_type == 'invoice' and header.source_paid_amount is None
                        and not header.source_payment_status and not header.source_paid_at and not header.source_paid_date):
                    await db.execute(text("""UPDATE uploaded_invoices SET payment_assumed_unpaid=TRUE,
                        payment_revision=payment_revision+1 WHERE id=:id AND NOT payment_assumed_unpaid
                        AND NOT payment_needs_review AND payment_status='unpaid' AND paid_at IS NULL
                        AND paid_amount IS NULL AND source_paid_amount IS NULL AND source_payment_status IS NULL
                        AND source_paid_at IS NULL AND source_paid_date IS NULL
                        AND NOT EXISTS (SELECT 1 FROM invoice_payments WHERE invoice_id=:id)"""), {'id':identifier})
                await db.execute(text("""UPDATE uploaded_invoices SET original_filename=:filename,
                    file_path=:file_path,file_type=:file_type,file_size_bytes=:size_bytes,issuer_name=:issuer_name,
                    issuer_key=:issuer_key,updated_at=NOW()
                    WHERE id=:id"""), {**primary, 'id':identifier, 'issuer_name':issuer_name, 'issuer_key':issuer})
            completion = (adopted['source_data'] or {}).get('pdf_parse_completion')
            if completion:
                data['pdf_parse_completion'] = completion
            selections = (adopted['source_data'] or {}).get('due_date_selections')
            if selections:
                data['due_date_selections'] = selections
            await db.execute(text('''UPDATE uploaded_invoices SET source_kind=:kind,source_key=:key,
                source_hash=:hash,source_data=CAST(:data AS jsonb),document_facts=CAST(:details AS jsonb),document_type=:document_type,
                invoice_number=:invoice_number,invoice_date=COALESCE(:invoice_date,invoice_date),
                due_date=COALESCE(:due_date,due_date),currency=COALESCE(:currency,currency),
                total_amount=COALESCE(:total_amount,total_amount),total_without_vat=COALESCE(:total_without_vat,total_without_vat),
                vat_amount=COALESCE(:vat_amount,vat_amount),total_with_vat=COALESCE(:total_with_vat,total_with_vat),
                is_parsed=:parsed,parse_error=:parse_error,items_count=:count WHERE id=:id'''),
                {**header.model_dump(), 'id': identifier, 'kind': source_kind, 'key': source_key,
                 'hash': fingerprint, 'data': _json(data), 'details': _json(header.document_facts),
                 'due_date': adopted['due_date'] if selections else header.due_date,
                 'parsed': bool(parsed), 'count': len(parsed)})
    # Refresh observations independently of document facts and the manual ledger.
    if not preserve_source and not completing and not (expected_id is not None and owner_code == 'vertone'):
        paid_observation = header.source_paid_amount
        status_observation = header.source_payment_status
        evidence = (identity['source_data'] or {}).get('register_evidence') if identity else None
        paid_at, paid_date = header.source_paid_at, header.source_paid_date
        if (from_register or evidence) and source_kind == 'upload':
            status_observation = identity['source_payment_status'] or status_observation
            paid_at = identity['source_paid_at'] or paid_at
            paid_date = identity['source_paid_date'] or paid_date
        if (from_register or evidence) and identity['source_paid_amount'] is not None and (
                source_kind == 'upload' or paid_observation is None):
            paid_observation = identity['source_paid_amount']
            status_observation = status_observation or identity['source_payment_status']
        await db.execute(text('''UPDATE uploaded_invoices SET source_seen_at=NOW(),
        payment_revision=payment_revision + CASE WHEN
          (source_payment_status IS DISTINCT FROM :status OR source_paid_amount IS DISTINCT FROM :amount
             OR source_paid_at IS DISTINCT FROM :paid_at OR source_paid_date IS DISTINCT FROM :paid_date)
          AND NOT EXISTS(SELECT 1 FROM invoice_payments WHERE invoice_id=uploaded_invoices.id)
          THEN 1 ELSE 0 END,
        source_payment_status=:status,source_paid_amount=:amount,source_paid_at=:paid_at,source_paid_date=:paid_date WHERE id=:id'''),
        {'id': identifier, 'status': status_observation, 'amount': paid_observation,
         'paid_at': paid_at, 'paid_date': paid_date})
    for file in stored:
        await db.execute(text('''INSERT INTO invoice_files(invoice_id,role,filename,file_path,file_type,sha256,size_bytes)
            VALUES(:invoice,:role,:filename,:file_path,:file_type,:sha256,:size_bytes)
            ON CONFLICT(invoice_id,sha256) DO NOTHING'''), {**file, 'invoice': identifier})
    adopted_lines = (await db.scalar(text('SELECT count(*) FROM uploaded_invoice_lines WHERE invoice_id=:id'),
        {'id': identifier})) if adopted else 0
    # Promote a parsed upload to its supplier source key only with the same
    # original bytes (proved above), source facts and exact number of rows.
    retain_adopted_lines = bool(adopted_lines and (enriched or adopted['source_hash'] == fingerprint)
                               and adopted_lines == len(parsed))
    if completing or existing is None and not preserve_source:
        if adopted_lines and not retain_adopted_lines:
            raise InvoiceArchiveError('invoice_archive_existing_lines')
        vertone = owner_code == 'vertone' and bool(header.document_facts.get('vertone_isdoc'))
        resolved = [] if retain_adopted_lines else await _resolved_lines(
            db, parsed, supplier_id, vertone=vertone, supplier_code=owner_code if direction == 'purchase' else None)
        for line in resolved:
            await db.execute(text('''INSERT INTO uploaded_invoice_lines
                (invoice_id,line_number,source_line_key,ean,barcode_values,supplier_sku,product_name,quantity,unit,
                 unit_price,unit_price_before_discount,discount_percent,total_price,vat_rate,unit_price_with_vat,total_price_with_vat,matched_product_id,matched_supplier_product_id,raw_data)
                VALUES(:invoice,:line_number,:source_line_key,:ean,CAST(:barcode_values AS text[]),:supplier_sku,:product_name,:quantity,:unit,
                 :unit_price,:unit_price_before_discount,:discount_percent,:total_price,:vat_rate,:unit_price_with_vat,:total_price_with_vat,:matched_product_id,:matched_supplier_product_id,CAST(:raw_data AS jsonb))'''),
                {**line, 'invoice': identifier, 'raw_data': _json({key: value for key, value in line.items() if key not in
                    ('matched_product_id', 'matched_supplier_product_id', 'barcode_values')})})
    if completing:
        await db.execute(text('UPDATE uploaded_invoices SET items_count=:count WHERE id=:id'),
                         {'count': len(parsed), 'id': identifier})
    await db.flush()
    return {'id': identifier, 'replayed': existing is not None or adopted is not None, 'source_key': result_key,
        'files_count': await db.scalar(text('SELECT count(*) FROM invoice_files WHERE invoice_id=:id'), {'id': identifier}),
        'lines_count': await db.scalar(text('SELECT count(*) FROM uploaded_invoice_lines WHERE invoice_id=:id'), {'id': identifier})}


def _source_path(root, supplier, value):
    if not isinstance(value, str) or not value:
        return None
    if value.startswith('data/'):
        value = value[5:]
    if not value.startswith('suppliers/') and not Path(value).is_absolute():
        value = f'suppliers/{supplier}/{value}'
    path = stored_document_path(root, value)
    expected = (Path(root).resolve() / 'suppliers' / supplier / 'invoices')
    if not path.is_relative_to(expected):
        raise InvoiceArchiveError('invoice_file_scope_invalid', 422)
    return path


def _number_text(value):
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise InvoiceArchiveError('invoice_source_invalid', 422)
    value = str(value).strip().replace('\u00a0', '').replace('\u202f', '').replace(' ', '')
    value = re.sub(r'(?:EUR|CZK|€|Kč)$', '', value, flags=re.I)
    if ',' in value:
        value = value.replace('.', '').replace(',', '.')
    if not re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', value):
        raise InvoiceArchiveError('invoice_source_invalid', 422)
    return value


def _source_date(value):
    if value in (None, ''):
        return None
    if isinstance(value, date):
        return value.date() if isinstance(value, datetime) else value
    value = str(value).strip()
    for format_string in ('%Y-%m-%d', '%d.%m.%Y', '%d. %m. %Y'):
        try:
            return datetime.strptime(value, format_string).date()
        except ValueError:
            pass
    raise InvoiceArchiveError('invoice_source_date_invalid', 422)


def _csv_lines(path, mapping=None):
    """Strict normalized receiving CSV reader; missing money/tax stays unknown."""
    return _csv_content(_bytes(path), mapping)


def _csv_content(raw, mapping=None):
    from inventory_hub.routers import receiving_db as receiving
    try:
        content = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        content = raw.decode('cp1250')
    first_line = next((line for line in content.splitlines() if line.strip()), '')
    reader = csv.reader(io.StringIO(content), delimiter=receiving._detect_delimiter(first_line))
    headers = next((row for row in reader if any(value.strip() for value in row)), [])
    index = receiving._build_index(headers)
    result = []
    for row in reader:
        if not any(value.strip() for value in row):
            continue
        get = lambda names: receiving._get_val(row, index, names)
        source = lambda canonical, names: get([mapping[canonical]]) if mapping and mapping.get(canonical) else get(names)
        quantity = _number_text(source('QTY', receiving._HDR_QTY + ['Quantity']))
        price = _number_text(source('UNIT_PRICE_EX', ['UNIT_PRICE_EX', *receiving._HDR_PRICE]))
        if not quantity:
            raise InvoiceArchiveError('invoice_lines_invalid', 422)
        result.append(ArchiveLine(line_number=len(result) + 1, supplier_sku=source('SCM', receiving._HDR_SCM) or None,
            ean=source('EAN', receiving._HDR_EAN) or None, product_name=source('TITLE', receiving._HDR_TITLE) or None,
            quantity=quantity, unit_price=price or None,
            total_price=_number_text(get(['TOTAL_EUR', 'TOTAL_NET'])),
            total_price_with_vat=_number_text(get(['TOTAL_EUR_VAT', 'TOTAL_GROSS']))))
        if len(result) > MAX_LINES:
            raise InvoiceArchiveError('invoice_lines_invalid', 422)
    if not result:
        raise InvoiceArchiveError('invoice_lines_invalid', 422)
    return result


def _parsed_pdf(supplier, content):
    return _archive_parsed_document(supplier, invoice_pdf.parse_invoice_pdf(supplier, content))


def _parsed_document(supplier, suffix, content):
    if suffix == '.pdf':
        return _parsed_pdf(supplier, content)
    return _archive_parsed_document(supplier, invoice_pdf.parse_document(supplier, suffix, content))


def _archive_parsed_document(supplier, parsed):
    metadata = {'invoice_number': parsed.number, 'invoice_date': parsed.issue_date, 'due_date': parsed.due_date,
        'currency': 'EUR', 'total_amount': parsed.gross, 'total_without_vat': parsed.net,
        'vat_amount': parsed.vat, 'total_with_vat': parsed.gross}
    lines = [{'line_number': row.number, 'supplier_sku': row.sku or None, 'product_name': row.title,
        'quantity': row.qty, 'unit_price': row.price, 'ean': row.ean or None, 'vat_rate': row.vat,
        'total_price': row.net, 'total_price_with_vat': row.gross} for row in parsed.lines]
    if getattr(parsed, 'source_facts', None):
        metadata['document_facts'] = parsed.source_facts
    if getattr(parsed, 'document_type', 'invoice') != 'invoice':
        metadata['document_type'] = parsed.document_type
    for values, row in zip(lines, parsed.lines):
        for key in ('unit', 'unit_price_before_discount', 'discount_percent', 'source_facts'):
            if (value := getattr(row, key, None)) is not None:
                values[key] = value
        if (line_type := getattr(row, 'line_type', None)) is not None:
            values['source_facts'] = {**values.get('source_facts', {}), 'line_type': line_type}
    if supplier == 'vavrys':
        metadata.update(issuer_name=parsed.issuer, issuer_document_key=parsed.key)
    if supplier == 'lasting':
        metadata['issuer_document_key'] = parsed.key
        if parsed.paid_deposits:
            metadata['source_paid_amount'] = parsed.paid_deposits
    return metadata, lines


def parse_uploaded_document(supplier, filename, content):
    """Reuse validated supplier/CSV parsers; unsupported originals stay unparsed."""
    suffix = Path(filename).suffix.lower()
    try:
        if invoice_pdf.supports_document(supplier, suffix):
            metadata, lines = _parsed_document(supplier, suffix, content)
        elif suffix in ('.csv', '.tsv'):
            config_path = confined_path(settings.INVENTORY_DATA_ROOT,
                f'suppliers/{code_component(supplier)}/config.json')
            cfg = json.loads(config_path.read_text()) if config_path.is_file() else {}
            mapping = ((cfg.get('adapter_settings') or {}).get('mapping') or
                (cfg.get('invoices') or {}).get('mapping') or {}).get('invoice_to_canon') or {}
            metadata, lines = {}, _csv_content(content, mapping)
        else:
            return {}, []
        # Failed parsing must still allow retention of the original document.
        ArchiveMetadata.model_validate({k: v for k, v in metadata.items() if k not in ('issuer_name', 'issuer_document_key')})
        lines = [line if isinstance(line, ArchiveLine) else ArchiveLine.model_validate(line) for line in lines]
        return metadata, lines
    except (InvoiceArchiveError, HTTPException, ValidationError, ValueError, OSError):
        return {'parse_error': 'invoice_parse_failed'}, []


def _index_entries(root, supplier):
    path = confined_path(root, f'suppliers/{code_component(supplier)}/invoices/index.latest.json')
    if not path.is_file():
        return []
    try:
        if path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError()
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('invoices'), list):
            data = data['invoices']
        rows = list(data.values()) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError()
    except (ValueError, OSError):
        raise InvoiceArchiveError('invoice_index_invalid', 422) from None
    entries = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = indexed_invoice_key(supplier, row)
        if not key:
            continue
        # Mutable processing/download fields do not define a document. Validate
        # each candidate only after filtering and pagination by this source key.
        entries.setdefault(key, []).append(row)
    return sorted(entries.items())


def _indexed_document(root, supplier, key, entry):
    files, paths = [], {}
    for field, role in (('pdf_path', 'original'), ('raw_path', 'original'), ('csv_path', 'parsed')):
        if entry.get(field):
            path = _source_path(root, supplier, entry[field])
            paths[field] = path
            if str(path) not in {str(file['path']) for file in files}:
                files.append({'path': path, 'role': role})
    if not files:
        raise InvoiceArchiveError('invoice_document_missing', 404)
    # Validated PDF parsers carry source tax amounts; normalized CSV intentionally
    # carries acquisition values only and must not be used to invent invoice VAT.
    original = next((file['path'] for file in files
                     if file['role'] == 'original' and invoice_pdf.supports_document(supplier, file['path'].suffix.lower())), None)
    # Older Northfinder B2B entries used spreadsheet rows for the archive and
    # carry PDF as an additional original. Keep that document's existing facts.
    nf_spreadsheet = supplier == 'northfinder' and 'raw_path' in paths and paths['raw_path'].suffix.lower() in ('.xls', '.xlsx')
    if original and not nf_spreadsheet:
        metadata, lines = _parsed_document(supplier, original.suffix.lower(), _bytes(original))
        if supplier in ('vavrys', 'lasting'):
            if metadata.pop('issuer_document_key') != key:
                raise InvoiceArchiveError('invoice_source_changed')
            metadata.pop('issuer_name', None)
        if supplier == 'northfinder' and metadata['invoice_number'] != key:
            raise InvoiceArchiveError('invoice_source_changed')
        return metadata, lines, files
    # Only source-proven dates are accepted. Generic uploads historically put
    # today's date in their index, which is an upload date, not an invoice date.
    dated_source = supplier == 'northfinder' or entry.get('source_fingerprint') or entry.get('issue_date_source') == 'document'
    metadata = {'invoice_number': key, 'invoice_date': _source_date(entry.get('issue_date')) if dated_source else None,
        'due_date': _source_date(entry.get('due_date')), 'currency': entry.get('currency') or None,
        'total_amount': _number_text(entry.get('total_with_vat', entry.get('total'))),
        'total_without_vat': _number_text(entry.get('total_without_vat')), 'vat_amount': _number_text(entry.get('vat_amount')),
        'total_with_vat': _number_text(entry.get('total_with_vat', entry.get('total')))}
    config_path = confined_path(root, f'suppliers/{supplier}/config.json')
    cfg = json.loads(config_path.read_text()) if config_path.is_file() else {}
    mapping = ((cfg.get('adapter_settings') or {}).get('mapping') or (cfg.get('invoices') or {}).get('mapping') or {}).get('invoice_to_canon') or {}
    if metadata['currency'] is None:
        metadata['currency'] = (cfg.get('invoices') or {}).get('currency') or None
    lines = _csv_lines(paths['csv_path'], mapping) if 'csv_path' in paths else []
    # A lone CSV is the primary stored source for export, never proof of a PDF.
    if len(files) == 1:
        files[0]['role'] = 'original'
    return metadata, lines, files


def _indexed_candidates(root, supplier, key, entries):
    """Merge index aliases only when facts and original bytes prove agreement."""
    if len(entries) == 1:
        return (*_indexed_document(root, supplier, key, entries[0]), entries[0])
    expected = None
    merged, evidence = {}, []
    for entry in entries:
        metadata, lines, files = _indexed_document(root, supplier, key, entry)
        header = ArchiveMetadata.model_validate(metadata)
        rows = [ArchiveLine.model_validate(line) for line in lines]
        originals, observed = set(), []
        for file in files:
            # Freeze the proven bytes for ingestion, so a subsequent cache
            # replacement cannot substitute an unverified original.
            content = _bytes(file['path'])
            digest = hashlib.sha256(content).hexdigest()
            observed.append({'path': str(file['path']), 'role': file['role'], 'sha256': digest})
            if file['role'] == 'original':
                originals.add(digest)
            if digest not in merged or file['role'] == 'original':
                merged[digest] = {'filename': file['path'].name, 'content': content, 'role': file['role']}
        proof = (source_hash(header, rows), frozenset(originals))
        if not originals or expected is not None and proof != expected:
            raise InvoiceArchiveError('invoice_index_ambiguous')
        if expected is None:
            expected, agreed_header, agreed_rows = proof, header, rows
        evidence.append({'entry': entry, 'files': observed})
    return agreed_header, agreed_rows, list(merged.values()), {'index_candidates': evidence}


async def reconcile_supplier(db, payload, *, source_keys=None):
    """Bounded, explicit index import; individual bad documents remain visible."""
    if not isinstance(payload, InvoiceReconcileInput):
        payload = InvoiceReconcileInput.model_validate(payload)
    supplier = await resolve_supplier(db, payload.supplier_code)
    from inventory_hub.services.receiving_source import lock_supplier
    await lock_supplier(db, supplier.id)
    entries = _index_entries(Path(settings.INVENTORY_DATA_ROOT), supplier.code)
    if source_keys is not None:
        entries = [(key, entry) for key, entry in entries if key in source_keys]
    excluded = set((await db.execute(text('''SELECT source_key FROM (
        SELECT DISTINCT ON (source_key) source_key,action FROM invoice_source_archive_events
        WHERE supplier_id=:supplier ORDER BY source_key,created_at DESC,id DESC
        ) latest WHERE action='archive' '''), {'supplier': supplier.id})).scalars().all())
    archived_skipped = sum(key in excluded for key, _entry in entries)
    entries = [(key, entry) for key, entry in entries if key not in excluded]
    selected = [(key, entry) for key, entry in entries if payload.after_key is None or key > payload.after_key]
    batch = selected[:payload.limit]
    report = {'supplier_code': supplier.code, 'scanned': len(batch), 'created': 0, 'existing': 0,
              'conflicts': [], 'archived_skipped': archived_skipped,
              'next_after_key': batch[-1][0] if len(selected) > len(batch) else None}
    for key, candidates in batch:
        try:
            metadata, lines, files, evidence = _indexed_candidates(
                Path(settings.INVENTORY_DATA_ROOT), supplier.code, key, candidates)
            async with db.begin_nested():
                # All aliases must agree on a single existing receipt as well.
                session_keys = sorted({str(entry.get('number') or key) for entry in candidates})
                session_ids = (await db.execute(text('''SELECT id FROM receiving_sessions
                    WHERE supplier_id=:supplier AND invoice_number=ANY(CAST(:numbers AS text[]))'''),
                    {'supplier': supplier.id, 'numbers': session_keys})).scalars().all()
                if len(session_ids) > 1:
                    raise InvoiceArchiveError('invoice_receiving_ambiguous')
                result = await ingest_invoice(db, direction='purchase', source_kind='supplier', source_key=key,
                    supplier_id=supplier.id, metadata=metadata, lines=lines, files=files, source_data=evidence,
                    actor='supplier-reconcile',
                    issuer_name=f'VAVRYS {key[:2].upper()} s.r.o.'
                    if supplier.code == 'vavrys' and re.fullmatch(r'(?:cz|sk)-\d+', key) else None)
                # A receiving session is a separate workflow; link only an exact
                # existing supplier+invoice key, never create or finalize one.
                if session_ids:
                    await db.execute(text('UPDATE uploaded_invoices SET receiving_session_id=:session WHERE id=:id'),
                        {'id': result['id'], 'session': session_ids[0]})
                report['existing' if result['replayed'] else 'created'] += 1
        except (InvoiceArchiveError, HTTPException, ValidationError, ValueError, OSError) as error:
            report['conflicts'].append({'source_key': key, 'code': getattr(error, 'code', 'invoice_source_invalid')})
    return report


async def resolve_supplier(db, supplier_code):
    """Resolve a shared archive owner, creating only a configured supplier row."""
    supplier = await db.scalar(select(Supplier).where(Supplier.code == supplier_code))
    if supplier is None:
        # Configuration-only suppliers can archive invoices before their first
        # catalog import or receipt. This creates the supplier row, never cards.
        config_path = confined_path(settings.INVENTORY_DATA_ROOT, f'suppliers/{code_component(supplier_code)}/config.json')
        if not config_path.is_file():
            raise InvoiceArchiveError('invoice_owner_missing', 404)
        cfg = config_io.load_supplier(supplier_code, write_back_on_load=False)
        name = str(cfg.get('name') or supplier_code)[:255]
        await db.execute(text('''INSERT INTO suppliers(code,name,config_path)
            VALUES(:code,:name,:path) ON CONFLICT(code) DO NOTHING'''),
            {'code': supplier_code, 'name': name, 'path': str(config_path)})
        supplier = await db.scalar(select(Supplier).where(Supplier.code == supplier_code))
    return supplier


async def archive_after_upload(supplier_code, result, invoice_number=None, *, queued=False):
    from inventory_hub.services.invoice_archive_worker import enqueue_upload
    queue_path = None if queued or not settings.USE_POSTGRES else enqueue_upload(supplier_code, result, invoice_number)
    report = await _archive_upload(supplier_code, result, invoice_number)
    if queue_path is not None and report['status'] == 'completed':
        queue_path.unlink(missing_ok=True)
    return report


async def _archive_upload(supplier_code, result, invoice_number=None):
    """Finish file-first uploads; a DB outage leaves an explicit recoverable state."""
    if not settings.USE_POSTGRES:
        return {'status': 'disabled'}
    from inventory_hub.database import get_session_context
    from inventory_hub.services.receiving_source import lock_supplier
    from sqlalchemy.exc import SQLAlchemyError
    try:
        async with get_session_context() as db:
            supplier = await resolve_supplier(db, supplier_code)
            key = (result.get('invoice_number') or invoice_number or Path(result['csv_path']).stem
                   if result.get('csv_path') else invoice_number or Path(result['filename']).stem)
            if supplier_code == 'vavrys' and result.get('csv_path'):
                key = Path(result['csv_path']).stem
            # All supplier upload paths share the retirement/reconciliation fence.
            # A source archived while this job waited must not be recreated by
            # the original-only path, or endlessly retried as a missing CSV.
            await lock_supplier(db, supplier.id)
            if await source_is_archived(db, supplier.id, key):
                return {'status': 'completed', 'source_key': key, 'created': 0, 'archived_skipped': 1,
                        'code': 'invoice_source_archived'}
            if result.get('csv_path'):
                report = await reconcile_supplier(db, InvoiceReconcileInput(supplier_code=supplier_code), source_keys={key})
                if not report['scanned']:
                    raise InvoiceArchiveError('invoice_index_entry_missing', 404)
                return {'status': 'completed' if not report['conflicts'] else 'attention', **report}
            path = _source_path(Path(settings.INVENTORY_DATA_ROOT), supplier_code, result['path'])
            if supplier_code == 'northfinder' and path is not None and path.suffix.lower() == '.pdf':
                # An original-only retry queued before completion can still
                # carry the historical filename as its key.
                completed = (await db.execute(text('''SELECT id,source_key,
                    source_data->'pdf_parse_completion'->>'sha256' AS sha256 FROM uploaded_invoices
                    WHERE supplier_id=:supplier AND direction='purchase' AND source_kind='supplier'
                    AND is_parsed AND source_data->'pdf_parse_completion'->>'previous_source_key'=:key'''),
                    {'supplier': supplier.id, 'key': key})).mappings().all()
                if completed:
                    if len(completed) != 1 or hashlib.sha256(_bytes(path)).hexdigest() != completed[0]['sha256']:
                        raise InvoiceArchiveError('invoice_source_changed')
                    return {'status': 'completed', 'id': completed[0]['id'], 'replayed': True,
                            'source_key': completed[0]['source_key']}
            saved = await ingest_invoice(db, direction='purchase', source_kind='supplier', source_key=key,
                supplier_id=supplier.id, metadata={'invoice_number': key}, files=[{'path': path, 'role': 'original'}],
                actor='supplier-upload')
            return {'status': 'completed', **saved}
    except (InvoiceArchiveError, HTTPException, SQLAlchemyError, OSError, ValueError) as error:
        return {'status': 'pending', 'code': getattr(error, 'code', 'invoice_archive_unavailable')}


async def archive_after_refresh(supplier_code):
    if not settings.USE_POSTGRES:
        return {'status': 'disabled'}
    from inventory_hub.database import get_session_context
    from sqlalchemy.exc import SQLAlchemyError
    try:
        async with get_session_context() as db:
            report = await reconcile_supplier(db, InvoiceReconcileInput(supplier_code=supplier_code, limit=200))
            return {'status': 'pending' if report['next_after_key'] else 'attention' if report['conflicts'] else 'completed', **report}
    except (InvoiceArchiveError, HTTPException, SQLAlchemyError, OSError, ValueError) as error:
        return {'status': 'pending', 'code': getattr(error, 'code', 'invoice_archive_unavailable')}
