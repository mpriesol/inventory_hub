"""Review Warmpeace invoice variants against the complete, stored Atomer catalog."""
import asyncio
import hashlib
import json
import re

from sqlalchemy import text

from inventory_hub.services.atomer_card_evidence import Evidence, complete_export, unclaimed
from inventory_hub.services.atomer_review_targets import ReviewError
from inventory_hub.services.atomer_source_cards import insert_source_card
from inventory_hub.services.invoice_archive import InvoiceArchiveError
from inventory_hub.services.invoice_products import load_for_draft
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, barcode_keys


def require(condition):
    if not condition:
        raise InvoiceArchiveError('invoice_atomer_identity_changed')


def _review(content, evidence):
    # EAN-as-SKU is allowed only when it is the actual, unique Atomer catalog
    # number of a specific variant. The invoice reference alone is a model.
    try:
        catalog = Evidence(content)
        admin = catalog.admin
    except ReviewError:
        raise InvoiceArchiveError('invoice_atomer_identity_changed') from None
    result = []
    for line_id, ean, reference in evidence:
        item, parent = admin.get(ean), admin.get('W' + reference)
        require(item and parent and item['parent'] == 'W' + reference and not parent['parent'])
        require(catalog.leaf(ean, ean) and catalog.unique(item['parent'])
                and all(row['brand'].casefold() == 'warmpeace' for row in (item, parent)))
        result.append(dict(line_id=line_id, sku=ean, name=item['name'], parent=item['parent'],
                           native_id=item['internal_id']))
    return result


async def prepare(db, invoice_id, line_ids, *, actor, preview_hash=None):
    """Lock the original and revalidate the evidence on apply. No shop or receipt calls."""
    require(0 < len(line_ids) <= 100 and len(set(line_ids)) == len(line_ids))
    header = (await db.execute(text("""
        SELECT i.id, i.source_hash FROM uploaded_invoices i JOIN suppliers s ON s.id=i.supplier_id
        WHERE i.id=:id AND s.code='warmpeace' AND i.is_parsed AND i.direction='purchase'
          AND i.document_type='invoice' AND i.file_type='pdf' AND i.archived_at IS NULL
          AND i.processing_status='unprocessed' AND i.receiving_session_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM receiving_sessions r WHERE r.supplier_id=i.supplier_id
                          AND r.invoice_number=i.invoice_number)
        FOR UPDATE OF i
    """), {'id': invoice_id})).first()
    require(header)
    lines = (await db.execute(text("""
        SELECT id,ean,matched_product_id,raw_data,matched_supplier_product_id FROM uploaded_invoice_lines
        WHERE invoice_id=:id AND id=ANY(CAST(:ids AS bigint[])) ORDER BY id FOR UPDATE
    """), {'id': invoice_id, 'ids': line_ids})).all()
    require(len(lines) == len(line_ids) and len({line.ean for line in lines}) == len(lines))
    if preview_hash and all(((line.raw_data or {}).get('atomer_card') or {}).get('preview') == preview_hash
                            and line.matched_product_id for line in lines):
        require(all(line.raw_data['atomer_card']['lines'] == sorted(line_ids)
                    and line.raw_data['atomer_card']['card_id'] == line.matched_product_id for line in lines))
        return dict(created=0, replayed=True)
    invoice = await load_for_draft(db, invoice_id)
    require(invoice and invoice.can_prepare and not any(
        str(line_id) in invoice.session_data['product_drafts'] for line_id in line_ids))
    evidence = []
    for line in lines:
        facts = (line.raw_data or {}).get('source_facts') or {}
        ref = facts.get('reference') or ''
        require(facts.get('line_type') == 'goods' and not line.matched_product_id and not line.matched_supplier_product_id
                and re.fullmatch(r'[0-9]{4}', ref) and re.fullmatch(r'[0-9]{13}', line.ean or '') and barcode_keys([line.ean]))
        evidence.append((line.id, line.ean, ref))
    source = await complete_export(db)
    require(source)
    items = await asyncio.to_thread(_review, source.content, evidence)
    digest = hashlib.sha256(json.dumps([invoice_id, header.source_hash, source.source_sha256, items],
                                      sort_keys=True).encode()).hexdigest()
    require(preview_hash is None or preview_hash == digest)
    if preview_hash:
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
    require(await unclaimed(db, [(line.ean, line.ean) for line in lines]))
    if preview_hash is None:
        return dict(items=items, preview_hash=digest, imported_at=source.imported_at)
    for item in items:
        product = await insert_source_card(db, item['sku'], item['name'], 'Warmpeace', item['sku'])
        audit = dict(preview=digest, lines=sorted(line_ids), actor=actor, source_sha256=source.source_sha256,
                     native_id=item['native_id'], parent=item['parent'], card_id=product.id)
        await db.execute(text("""
            UPDATE uploaded_invoice_lines SET matched_product_id=:card,
                raw_data=raw_data || CAST(:audit AS jsonb) WHERE id=:line AND invoice_id=:invoice
        """), {'card': product.id, 'line': item['line_id'], 'invoice': invoice_id,
               'audit': json.dumps({'atomer_card': audit})})
    return dict(created=len(items), replayed=False)
