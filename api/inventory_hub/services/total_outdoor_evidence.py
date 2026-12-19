"""Reconcile B2B detail rows against already archived Total Outdoor PDF goods."""
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from inventory_hub.db_models_ext import SyncLog
from inventory_hub.services.invoice_archive import InvoiceArchiveError, _digest
from inventory_hub.services.product_candidates import _load_cards
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, RemoteIdentity, barcode_keys, load_identity_index

# Serialise confirmations before taking invoice locks, then acquire the shared identity lock.
LOG = 'total_outdoor_detail'


class Statement(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    year: int = Field(ge=2000, le=2100)
    detail: str = Field(min_length=1, max_length=300000)
    confirmed: bool = False
    preview_hash: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    codes: list[str] = Field(default_factory=list, max_length=500)


def require(ok):
    if not ok:
        raise InvoiceArchiveError('invoice_b2b_review_required', 409)


def _fold(value):
    return re.sub('[^a-z0-9]', '', unicodedata.normalize('NFKD', value.casefold()))


def _read(data):
    rows = []
    for line in data.lstrip('\ufeff').splitlines():
        if not line.strip():
            continue
        fields = [v.strip() for v in line.split('\t')]
        require(len(fields) == 7)
        number, ean, code, name, brand, qty, amount = fields
        require(re.fullmatch('[0-9]{9}', number) and 0 < len(code) <= 100 and not re.search(r'[\x00-\x1f]', code)
                and 0 < len(name) <= 500 and _fold(name) and 0 < len(brand) <= 100 and _fold(brand)
                and re.fullmatch('[0-9]{12,13}', ean) and barcode_keys([ean])
                and re.fullmatch(r'[1-9][0-9]{0,6}', qty) and re.fullmatch(r'[0-9]{1,9}[.,][0-9]{2}', amount))
        rows.append((number, code, Decimal(qty), Decimal(amount.replace(',', '.')), ean, name, brand))
    require(0 < len(rows) <= 1000 and len({r[0] for r in rows}) <= 100)
    return rows


async def _checked(db, year, rows):
    numbers = sorted({row[0] for row in rows})
    headers = (await db.execute(text("""
        SELECT i.id,i.invoice_number,i.source_hash,i.supplier_id
        FROM uploaded_invoices i JOIN suppliers s ON s.id=i.supplier_id
        WHERE s.code='total-outdoor' AND s.is_active AND i.direction='purchase' AND i.is_parsed
          AND i.document_type='invoice' AND i.file_type='pdf' AND i.currency='EUR' AND i.archived_at IS NULL
          AND i.invoice_date>=:start AND i.invoice_date<:end AND i.invoice_number=ANY(CAST(:numbers AS text[]))
          AND i.receiving_session_id IS NULL AND i.processing_status='unprocessed'
          AND NOT EXISTS (SELECT FROM receiving_sessions r WHERE r.supplier_id=i.supplier_id
                          AND r.invoice_number=i.invoice_number)
          AND NOT EXISTS (SELECT FROM product_import_drafts d WHERE d.supplier=s.code
              AND d.document->'receiving_origin' @> jsonb_build_object('kind','invoice','invoice_id',i.id))
        ORDER BY i.id FOR UPDATE OF i
    """), dict(start=date(year,1,1), end=date(year+1,1,1), numbers=numbers))).all()
    require(sorted(h.invoice_number for h in headers) == numbers)
    docs = {h.id:h for h in headers}
    lines = (await db.execute(text("""
        SELECT id,invoice_id,supplier_sku,product_name,quantity,total_price,raw_data,matched_product_id
        FROM uploaded_invoice_lines WHERE invoice_id=ANY(CAST(:ids AS bigint[]))
        AND raw_data->'source_facts'->>'line_type'='goods' AND ean IS NULL
        AND matched_supplier_product_id IS NULL ORDER BY id FOR UPDATE
    """), {'ids':list(docs)})).all()
    lookup = defaultdict(list)
    for line in lines:
        lookup[docs[line.invoice_id].invoice_number,line.supplier_sku,line.quantity,line.total_price].append(line)
    count = Counter(r[:4] for r in rows)
    # A complete one-to-one pairing excludes sibling variants, duplicated rows and reused codes.
    eans, codes = defaultdict(set), defaultdict(set)
    for _, code, _, _, ean, _, brand in rows:
        key = next(iter(barcode_keys([ean])))
        eans[code].add((key, _fold(brand)))
        codes[key].add(code)
    matches = []
    for row in rows:
        _, code, _, _, ean, name, brand = row
        candidates = lookup[row[:4]]
        if (len(candidates) != 1 or count[row[:4]] != 1 or len(eans[code]) != 1
                or len(codes[next(iter(barcode_keys([ean])))]) != 1):
            continue
        line = candidates[0]
        label, sep, title = line.product_name.partition(' | ')
        if not sep or _fold(label) != _fold(brand) or not _fold(title).startswith(_fold(name)):
            continue
        prior = (line.raw_data or {}).get('total_b2b')
        require(not prior or prior.get('ean') == ean)
        matches.append(dict(line=line.id, source=docs[line.invoice_id].source_hash, code=code, ean=ean,
                            name=title, brand=label, owner=line.matched_product_id))
    return headers[0].supplier_id, matches


async def _candidates(db, supplier_id, matches):
    groups = defaultdict(list)
    for item in matches:
        groups[item['code']].append(item)
    identities = [RemoteIdentity(0, supplier_id=supplier_id, supplier_sku=code, barcodes=(items[0]['ean'],))
                  for code, items in groups.items()]
    index = await load_identity_index(db, 0, identities, local=True)
    resolved = [index.resolve(identity) for identity in identities]
    cards = await _load_cards(db, {r.product_id for r in resolved if r.product_id})
    result = []
    for items, resolution in zip(groups.values(), resolved, strict=True):
        row = items[0]
        card = cards.get(resolution.product_id)
        keys = barcode_keys([row['ean']])
        if (resolution.status not in ('identified', 'mapped') or not card or not card['is_active']
                or index.products[resolution.product_id].item_type != 'stock'
                or any(x['owner'] and x['owner'] != card['product_id'] for x in items)
                or not card['brand'] or _fold(card['brand']) != _fold(row['brand'])
                or keys != barcode_keys(card['eans'])
                or (card['manual_eans'] is not None and keys != barcode_keys(card['manual_eans']))):
            continue
        result.append(dict(product_id=card['product_id'], hub_sku=card['sku'], hub_name=card['name'],
                           code=row['code'], name=row['name'], brand=row['brand'], ean=row['ean'], count=len(items)))
    return result


async def reconcile(db, payload, actor):
    require(payload.confirmed == bool(payload.preview_hash) and (payload.confirmed or not payload.codes))
    rows = _read(payload.detail)
    source = _digest([payload.year, rows])
    if payload.confirmed:
        await db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:job))'), {'job':LOG})
        prior = await db.scalar(select(SyncLog).where(SyncLog.sync_type == LOG,
            SyncLog.metadata_['preview'].astext == payload.preview_hash))
        if prior:
            require(prior.metadata_['input'] == source and prior.metadata_['codes'] == payload.codes)
            return dict(prior.metadata_['result'], replayed=True)
    supplier_id, matches = await _checked(db, payload.year, rows)
    if payload.confirmed:
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
    options = await _candidates(db, supplier_id, matches) if matches else []
    digest = _digest([source, matches, options])
    if not payload.confirmed:
        return dict(total=len(rows), matched=len(matches), preview_hash=digest, items=options)
    chosen = [o for o in options if o['code'] in payload.codes]
    require(matches and payload.preview_hash == digest and len(chosen) == len(set(payload.codes)) == len(payload.codes))
    # Supplier catalogue codes can collide across brands. Bind only the checked
    # line, never create an alias that would affect a different invoice.
    selected = {row['code']: row['product_id'] for row in chosen}
    linked = 0
    for item in matches:
        product = selected.get(item['code'])
        linked += int(product is not None)
        proof = dict(ean=item['ean'], actor=actor, preview=digest, source=source, product_id=product or item['owner'])
        await db.execute(text("""
            UPDATE uploaded_invoice_lines SET raw_data=raw_data || CAST(:extra AS jsonb),
                matched_product_id=coalesce(:card,matched_product_id) WHERE id=:line
        """), {'line':item['line'], 'card':product, 'extra':json.dumps({'total_b2b':proof})})
    receipt = dict(matched=len(matches), linked=linked, codes=len(selected), skipped=len(rows)-len(matches))
    db.add(SyncLog(sync_type=LOG, direction='inbound', target_type='supplier', target_code='total-outdoor',
                   status='completed', finished_at=datetime.now(timezone.utc), items_total=len(rows),
                   items_success=len(matches), items_skipped=len(rows)-len(matches),
                   metadata_={'actor':actor,'input':source,'preview':digest,'codes':payload.codes,'result':receipt}))
    return dict(receipt, replayed=False)
