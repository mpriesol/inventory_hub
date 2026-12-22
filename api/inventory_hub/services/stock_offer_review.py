"""Admin review of specific existing cards against the latest supplier catalogues."""
import asyncio
from collections import defaultdict, Counter
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text

from inventory_hub.db_models import Product, SupplierProduct
from inventory_hub.db_models_ext import ProductSupplySource, SyncLog
from inventory_hub.product_editor_models import ProductEditorAudit, ProductEditorOverride, ProductEditorSave
from inventory_hub.services import atomer_card_evidence, atomer_source_state, product_links, sku_policy, supplier_card_links as links
from inventory_hub.services.canonical_products import current_product_condition
from inventory_hub.services.inventory_matching.evidence import configurations
from inventory_hub.services.inventory_matching.plan import OFFERS
from inventory_hub.services.product_candidates import _load_cards
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, RemoteIdentity, barcode_keys, load_identity_index


class Lookup(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)
    sku: str = Field(min_length=1, max_length=100)
    supplier: str = Field(pattern=r'^[a-z0-9][a-z0-9_-]{0,49}$')
    code: str = Field(default='', max_length=100)
    model: str = Field(default='', max_length=100)


class Review(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    rows: list[Lookup] = Field(min_length=1, max_length=100)
    fill_brand: bool = False
    brands_only: bool = False
    confirmed: bool = False
    selected: dict[str, str] = Field(default_factory=dict, max_length=100)

    @model_validator(mode='after')
    def validate_selection(self):
        keys = {r.sku for r in self.rows}
        if self.brands_only:
            if self.fill_brand or any(r.supplier != 'atomer' or r.code or r.model for r in self.rows):
                raise ValueError('Brand-only mode requires just Atomer SKUs')
        elif len(self.selected) > 50:
            raise ValueError('Select up to 50 offers')
        if (len(keys) != len(self.rows) or self.confirmed != bool(self.selected)
                or not self.selected.keys() <= keys or any(len(v) != 64 for v in self.selected.values())
                or any(ord(c) < 32 for row in self.rows for c in row.sku + row.code + row.model)):
            raise ValueError('Check the SKU list and the explicit selection')
        return self


def require(ok):
    if not ok:
        raise links.LinkError('supplier_card_links_preview_changed')


async def _catalogue(db, suppliers):
    # Reuse the scheduler's completed run, active feed and current leaf requirements.
    sql = OFFERS.replace('SELECT o.id,', 'SELECT o.manufacturer_sku, o.id,').replace(
        'ORDER BY o.id', 'AND s.code=ANY(CAST(:codes AS text[])) ORDER BY o.id')
    offers = defaultdict(list)
    by_ean, by_code = defaultdict(list), defaultdict(list)
    for row in await db.execute(text(sql), {'codes': sorted(suppliers)}):
        offers[row.supplier].append((row, product_links.folded(row.name or '')))
        by_code[row.supplier, row.code].append(row)
        for key in barcode_keys([row.ean]):
            by_ean[row.supplier, key].append(row)
    return offers, by_ean, by_code


def _find(query, card, index):
    offers, by_ean, by_code = index
    keys = barcode_keys(card['eans'])
    hits = {o.id: o for k in keys for o in by_ean[query.supplier, k]}
    for o in by_code[query.supplier, query.code or query.sku]:
        hits[o.id] = o
    if len(hits) == 1:
        row = next(iter(hits.values()))
        if not query.code or query.code == row.code:
            return row, []
    # Name matches aid inspection only. They are never turned into a selection.
    if not hits:
        term = product_links.folded(query.model)
        for row, title in offers[query.supplier]:
            if (row.manufacturer_sku == (query.code or query.sku)
                    or (len(term) >= 3 and term in title)):
                hits[row.id] = row
                if len(hits) >= 31:
                    break
    return None, [dict(code=o.code, name=o.name, brand=o.brand, ean=o.ean) for o in hits.values()]


async def _inspect(db, row, card, result, fill_brand, lock):
    pid = card['product_id']
    info = await links.inspect_link(db, pid, row.id, lock=lock)
    source = info['source']
    raw = await db.get(SupplierProduct, row.id)
    result.update(product=info['product'], source=source, warnings=info['warnings'])
    attrs = product_links.matching_attributes(row.supplier, source['attributes'],
        ((raw.attributes or {}).get('catalog') or {}).get('parameters'))
    result['source']['attributes'] = attrs
    a, b = barcode_keys(card['eans']), barcode_keys(source['eans'])
    if (len(a | b) > 1 or (card['manual_eans'] is not None and barcode_keys(card['manual_eans']) != a)
            or 'unverified_barcode' in info['warnings']):
        return 'barcode'
    if (info['link_status'] != 'ready' or info['errors'] or 'supplier_source' not in info['planned_changes']
            or not source['active'] or not source['brand'] or 'stock_feed_only' in source['warnings']
            or raw.last_seen_run_id != row.run or source['supplier_code'] != row.supplier
            or source['supplier_sku'] != row.code):
        result['errors'] = info['errors']
        return 'conflict'
    try:
        local, remote = product_links.axes(info['product']['attributes']), product_links.axes(attrs)
    except product_links.LinkError:
        return 'variant'
    if any(local[k] != remote[k] for k in local.keys() & remote.keys()):
        return 'variant'
    if await db.scalar(select(Product.id).where(Product.source_supplier_product_id == row.id,
            Product.id != pid, current_product_condition()).limit(1)):
        return 'conflict'
    manual = await db.get(ProductEditorOverride, pid)
    product = await db.get(Product, pid)
    if (not card['brand'] and (product.brand or (manual and 'brand' in manual.data.get('common', {})))):
        return 'conflict'
    if row.brand and sku_policy.brand_key(row.brand) != sku_policy.brand_key(source['brand']):
        return 'conflict'
    if fill_brand and not card['brand']:
        registered = await sku_policy._brand(db, source['brand'])
        if registered and registered.archived:
            return 'conflict'
        brand = registered.name if registered else source['brand'].strip()
        if not brand or len(brand) > 100 or any(ord(c) < 32 for c in brand):
            return 'conflict'
        result['new_brand'] = brand
    result['reason'] = 'ean' if a and a == b else 'code'
    result['hash'] = links.digest([result, row.run, info['preview_hash'], manual.revision if manual else 0])
    return info


async def _brand(db, pid, brand, actor, source_id=None, *, atomer=None):
    """Fill an empty imported fact. Preserve all overrides and advance the editor revision."""
    product = await db.get(Product, pid, with_for_update=True, populate_existing=True)
    manual = await db.get(ProductEditorOverride, pid, with_for_update=True, populate_existing=True)
    data = manual.data if manual else {}
    require(not product.brand and 'brand' not in data.get('common', {}))
    revision = manual.revision + 1 if manual else 1
    request = str(uuid4())
    record = dict(operation='supplier_brand_fill', product_id=pid, supplier_product_id=source_id,
                  brand=brand, actor=actor)
    if atomer:
        record.update(operation='atomer_brand_fill', atomer=atomer)
    db.add(ProductEditorSave(request_id=request, input_hash=links.digest(record), result={
        **record, 'request_id': request, 'status': 'completed', 'external_write_enabled': False,
        'results': [{'product_id': pid, 'status': 'saved', 'errors': []}]}))
    await db.flush()
    db.add(ProductEditorAudit(request_id=request, product_id=pid, revision=revision,
        before_data={'common': {'brand': product.brand}, 'overrides': data},
        after_data={'common': {'brand': brand}, 'overrides': data, 'source': record}))
    if manual:
        manual.revision, manual.updated_at = revision, links.now()
    else:
        db.add(ProductEditorOverride(product_id=pid, revision=revision, data={}, updated_at=links.now()))
    product.brand = brand
    await db.flush()


def _atomer_candidates(content, skus):
    proof = atomer_card_evidence.Evidence(content)
    refs = atomer_source_state._admin_refs(proof.admin)
    parents = {refs.get(row['parent']) for row in proof.admin.values() if row.get('parent')}
    candidates = {}
    for sku in skus:
        row = proof.admin.get(sku)
        if not row or sku in parents or not proof.leaf(sku, row.get('ean')):
            continue
        brand = (row.get('brand') or '').strip()
        if row.get('parent'):
            parent = refs.get(row['parent'])
            if not parent or not proof.unique(parent) or proof.admin[parent].get('parent'):
                continue
            parent_brand = (proof.admin[parent].get('brand') or '').strip()
            if brand and parent_brand and sku_policy.brand_key(brand) != sku_policy.brand_key(parent_brand):
                continue
            brand = brand or parent_brand
        if (not brand or len(brand) > 100 or not brand.isprintable()
                or sku_policy.brand_key(brand) in {'iné', 'ine', 'other', 'unknown', 'nezadané', '—', '-'}):
            continue
        candidates[sku] = dict(brand=brand, name=row['name'], ean=row['ean'], id=row['internal_id'])
    return candidates


async def _atomer_brands(db, queries, ids, cards, linked, payload, actor):
    # The complete legacy file is independent of every Upgates channel.
    source = await atomer_card_evidence.complete_export(db)
    candidates = await asyncio.to_thread(_atomer_candidates, source.content, list(ids)) if source else {}
    identities = {sku: RemoteIdentity(0, sku, barcodes=(r['ean'],), expected_product_id=ids[sku])
                  for sku, r in candidates.items()}
    index = await load_identity_index(db, 0, list(identities.values()), local=True) if identities else None
    results, ready = [], []
    for q in queries:
        pid = ids.get(q.sku)
        card, row = cards.get(pid), candidates.get(q.sku)
        item = dict(sku=q.sku, supplier='atomer', reason='conflict')
        results.append(item)
        if not card:
            item['reason'] = 'missing'
            continue
        item.update(brand=card['brand'], product=links._public_product(card))
        if pid in linked or card['brand']:
            item['reason'] = 'linked' if pid in linked else 'hasBrand'
            continue
        if not row:
            item['reason'] = 'noProof'
            continue
        item['atomer'] = row
        key = barcode_keys([row['ean']])
        if (not key or key != barcode_keys(card['eans']) or
                (card['manual_eans'] is not None and barcode_keys(card['manual_eans']) != key)):
            item['reason'] = 'barcode'
            continue
        match = index.resolve(identities[q.sku])
        if match.status == 'conflict' or match.product_id != pid:
            continue
        manual = await db.get(ProductEditorOverride, pid)
        product = await db.get(Product, pid)
        if (product.brand or product.source_supplier_product_id is not None
                or (manual and 'brand' in manual.data.get('common', {}))):
            continue
        registered = await sku_policy._brand(db, row['brand'])
        if registered and registered.archived:
            continue
        name = registered.name if registered else row['brand']
        if not name or len(name) > 100 or not name.isprintable():
            continue
        item.update(reason='sameItem', new_brand=name)
        item['hash'] = links.digest([item, pid, source.source_sha256, manual.revision if manual else 0])
        ready.append((pid, item))
    if not payload.confirmed:
        return dict(rows=results)
    require(len(ready) == len(queries) and all(payload.selected[item['sku']] == item['hash'] for _, item in ready))
    saved = []
    for pid, item in ready:
        proof = dict(**item['atomer'], sku=item['sku'], sha=source.source_sha256)
        await _brand(db, pid, item['new_brand'], actor, atomer=proof)
        saved.append(dict(sku=item['sku'], supplier='atomer', code=proof['ean'], brand=item['new_brand']))
    return saved


LOG_TYPE = 'stock_offer_review'


async def review(db, payload, actor):
    saving = payload.confirmed
    queries = [r for r in payload.rows if not saving or r.sku in payload.selected]
    if saving:
        batch = links.digest([actor, payload.model_dump(exclude=set() if payload.brands_only else {'brands_only'})])
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
        prior = await db.scalar(select(SyncLog).where(SyncLog.sync_type == LOG_TYPE,
            SyncLog.metadata_['batch'].astext == batch))
        if prior:
            return dict(saved=prior.metadata_['saved'], replayed=True)
    products = select(Product.sku, Product.id).where(Product.sku.in_([q.sku for q in queries]),
        current_product_condition(), Product.item_type == 'stock', Product.is_active).order_by(Product.id)
    ids = dict((await db.execute(products.with_for_update() if saving else products)).all())
    cards = await _load_cards(db, set(ids.values()))
    linked = set(await db.scalars(select(ProductSupplySource.product_id).where(
        ProductSupplySource.product_id.in_(ids.values()))))
    if payload.brands_only:
        result = await _atomer_brands(db, queries, ids, cards, linked, payload, actor)
        return await _finish(db, actor, batch, result, True) if saving else result
    enabled = await asyncio.to_thread(configurations)
    index = await _catalogue(db, {q.supplier for q in queries if q.supplier in enabled})
    results, ready = [], []
    for q in queries:
        item = dict(sku=q.sku, supplier=q.supplier)
        results.append(item)
        card = cards.get(ids.get(q.sku))
        if not card or card['product_id'] in linked or q.supplier not in enabled or not index[0][q.supplier]:
            item['reason'] = 'missing' if not card else 'linked' if card['product_id'] in linked else 'inactive'
            continue
        item.update(brand=card['brand'], product=links._public_product(card))
        hit, choices = _find(q, card, index)
        if not hit:
            item.update(reason='check' if choices else 'none', choices=choices)
            continue
        try:
            checked = await _inspect(db, hit, card, item, payload.fill_brand, saving)
        except links.LinkError as err:
            if saving:
                raise
            checked = 'conflict'
            item['errors'] = [err.code]
        if isinstance(checked, str):
            item['reason'] = checked
        else:
            ready.append((item, checked))
    counts = Counter(check['source']['id'] for _, check in ready)
    for item, check in ready:
        if counts[check['source']['id']] > 1:
            item.pop('hash')
            item['reason'] = 'conflict'
    if not saving:
        return dict(rows=results)
    require(len(ready) == len(queries) and all(item.get('hash') == payload.selected[item['sku']] for item, _ in ready))
    # A catalogue refresh must not replace the reviewed offer between lookup and commit.
    locked = OFFERS.replace('ORDER BY o.id', 'AND o.id=ANY(CAST(:ids AS bigint[])) ORDER BY o.id FOR SHARE OF o, s, f, r')
    wanted = {info['source']['id'] for _, info in ready}
    current = {row.id: row.run for row in await db.execute(text(locked), {'ids':sorted(wanted)})}
    require(current == {row.id: row.run for values in index[0].values() for row, _ in values if row.id in wanted})
    saved = []
    for item, info in ready:
        pid, oid = info['product']['id'], info['source']['id']
        result = await links.apply_link(db, pid, oid, expected_hash=info['preview_hash'], actor=actor)
        if item.get('new_brand'):
            await _brand(db, pid, item['new_brand'], actor, oid)
        saved.append(dict(sku=item['sku'], supplier=item['supplier'], code=info['source']['supplier_sku'],
                          brand=item.get('new_brand'), **result))
    return await _finish(db, actor, batch, saved, False)


async def _finish(db, actor, batch, saved, brands_only):
    db.add(SyncLog(sync_type=LOG_TYPE, direction='inbound', target_type='supplier', status='completed',
        finished_at=links.now(), items_total=len(saved), items_success=len(saved),
        metadata_={'actor': actor, 'batch': batch, 'saved': saved, 'brands_only': brands_only}))
    await db.commit()
    return dict(saved=saved, replayed=False)
