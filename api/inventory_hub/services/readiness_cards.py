"""Explicit admin review of existing xTrek variants or existing Hub cards. No remote writes."""
import asyncio
import hashlib
import json
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from inventory_hub.db_models import IdentifierType, Product, Supplier, SupplierProduct
from inventory_hub.db_models_ext import SyncLog
from inventory_hub.services import catalog, catalog_hub_identity, supplier_links
from inventory_hub.services.atomer_card_evidence import Evidence, complete_export, unclaimed
from inventory_hub.services.atomer_source_cards import insert_source_card
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.new_card_tracking import add_new_cards, new_card_zero_configured
from inventory_hub.services.readiness_store_cards import BRANDS, store_cards
from inventory_hub.services.product_candidates import _load_cards
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, barcode_keys
from inventory_hub.services.supplier_readiness import Breakdown, connections
from inventory_hub.supplier_availability_types import VerifiedSupplierLinksInput

LOG_TYPE = 'readiness_cards'


class Review(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    snapshot: str = Field(pattern=r'^[a-f0-9]{32}$')
    supplier: Literal['vertone', 'total-outdoor', 'vavrys', 'tilak']
    source: Literal['xtrek', 'biketrek', 'feed']
    brand: str | None = Field(default=None, min_length=1, max_length=255)
    offset: int = Field(default=0, ge=0, multiple_of=50)
    variant_evidence: str = Field(default='', max_length=96000)
    confirmed: bool = False
    preview_hash: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    codes: list[str] = Field(default_factory=list, max_length=50)


class Changed(Exception):
    pass


def require(ok):
    if not ok:
        raise Changed()


def _variants(content, rows, brand, detail):
    proof = Evidence(content)
    result = []
    for sku, name, ean, _ in rows:
        if not proof.leaf(sku, ean) or len(sku) > 100 or sku.strip() != sku:
            continue
        row = proof.admin[sku]
        if detail.brand(row['brand']) != brand or name != row['name']:
            continue
        parent = row['parent']
        if parent and (not proof.unique(parent) or proof.admin[parent]['parent']
                       or detail.brand(proof.admin[parent]['brand']) != brand):
            continue
        result.append(dict(code=sku, name=name, ean=ean, brand=brand, parent=parent, native_id=row['internal_id']))
    return result


async def _verified_leaves(db, items, detail):
    # For shared brands the shop alone cannot determine a supplier. Require
    # an independent, live Vertone offer for this exact code, brand and GTIN.
    records = await db.scalars(select(SupplierProduct).join(Supplier).where(
        Supplier.code == 'vertone', Supplier.is_active, SupplierProduct.is_active,
        ~SupplierProduct.is_discontinued, SupplierProduct.supplier_sku.in_([r['code'] for r in items]))
        .with_for_update(read=True))
    sources = {row.supplier_sku: row for row in records}
    result = []
    for item in items:
        source = sources.get(item['code'])
        if not source or not (source.attributes or {}).get('catalog') or source.ean != item['ean']:
            continue
        offer = catalog.public_product(source)
        if (offer.supplier == 'vertone' and offer.code == item['code'] and not offer.import_blockers
                and detail.brand(offer.brand) == detail.brand(source.brand) == item['brand']
                and barcode_keys(offer.eans) == barcode_keys([item['ean']])):
            result.append(dict(item, supplier_id=source.supplier_id, offer_name=offer.name, source_hash=offer.source_hash))
    return result


async def _offers(db, rows, detail):
    codes = {entry[0]: entry for entry in rows}
    require(len(codes) == len(rows))
    records = await db.scalars(select(SupplierProduct).join(Supplier).where(
        Supplier.code == 'vertone', Supplier.is_active, SupplierProduct.is_active,
        ~SupplierProduct.is_discontinued, SupplierProduct.supplier_sku.in_(codes)).with_for_update(read=True))
    sources = {row.id: row for row in records}
    offers = [catalog.public_product(row, display=True) for row in sources.values() if (row.attributes or {}).get('catalog')]
    await catalog_hub_identity.attach(db, offers, sources)
    cards = await _load_cards(db, {o.hub_product_id for o in offers if o.hub_product_id})
    result = []
    for offer in sorted(offers, key=lambda x: x.code):
        card = cards.get(offer.hub_product_id)
        if not card or not card['is_active'] or offer.import_blockers or offer.hub_identity_status != 'assigned':
            continue
        code, name, ean, _, sku = codes[offer.code]
        keys = barcode_keys([ean])
        if (not keys or offer.supplier != 'vertone' or not offer.brand or not card['brand']
                or detail.brand(offer.brand) != detail.brand(card['brand'])
                or (offer.name, offer.hub_sku, sources[offer.id].ean) != (name, sku, ean)
                or keys != barcode_keys(offer.eans) or keys != barcode_keys(card['eans'])
                or (card['manual_eans'] is not None and keys != barcode_keys(card['manual_eans']))):
            continue
        result.append(dict(code=code, name=name, brand=offer.brand, ean=ean, hub_sku=sku,
                           hub_name=card['name'], product_id=card['product_id'], source_hash=offer.source_hash))
    return result


async def prepare(db, entry, payload, list_codes, actor):
    """The client selects codes only. Rebuild the preview under locks and retain a receipt."""
    supplier = payload.supplier
    scope = payload.model_dump(exclude={'preview_hash', 'confirmed', 'codes', 'variant_evidence'})
    if payload.variant_evidence:
        require(supplier == 'tilak' and payload.source in ('xtrek', 'biketrek') and payload.brand == 'Tilak')
        scope['references'] = hashlib.sha256(payload.variant_evidence.encode()).hexdigest()
    if payload.confirmed:
        await db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': IDENTITY_WRITE_LOCK})
        previous = await db.scalar(select(SyncLog).where(SyncLog.sync_type == LOG_TYPE,
            SyncLog.target_code == supplier, SyncLog.metadata_['preview'].astext == payload.preview_hash))
        if previous:
            require(previous.metadata_['scope'] == scope and previous.metadata_['codes'] == payload.codes)
            return dict(saved=previous.items_success, skipped=previous.items_skipped, replayed=True)
    require(entry is not None)
    bike_only = payload.source == 'biketrek'
    shop = payload.source in ('xtrek', 'biketrek')
    require(not bike_only or payload.variant_evidence)
    require((shop and payload.brand) or (not shop and supplier == 'vertone' and not payload.brand))
    rows = [item for (code, brand, source), items in entry[1].items()
            if code == supplier and (not payload.brand or payload.brand == brand)
            and source == payload.source for item in items
            if isinstance(item, tuple) and item[3] == ('unresolved' if shop else 'candidate')]
    page = rows[payload.offset:payload.offset + 50]
    require(page)
    configs = await asyncio.to_thread(lambda: connections(list_codes()))
    cfg = configs.get(supplier)
    require(cfg and cfg.is_active and not cfg.config_error)
    detail = Breakdown()
    await detail.register(db, set(configs), configs.values())
    origin = None
    excluded = {}
    if shop:
        require(payload.brand not in detail.links_only)
        if supplier == 'total-outdoor' or supplier in BRANDS:
            require(detail.owners.get(payload.brand) == supplier)
        else:
            require(detail.owners.get(payload.brand, supplier) == supplier)
        source = await complete_export(db)
        require(source)
        if supplier in BRANDS:
            require(payload.brand == BRANDS[supplier] and not new_card_zero_configured())
            items, origin, excluded = await store_cards(
                db, source, page, supplier, detail, payload.variant_evidence, bike_only=bike_only)
        else:
            origin = source.source_sha256
            items = await asyncio.to_thread(_variants, source.content, page, payload.brand, detail)
        if supplier == 'vertone':
            items = await _verified_leaves(db, items, detail)
        def keys(row):
            return [(row[key], row['ean']) for key in ('code', 'bike_code') if row.get(key)]

        if items and not await unclaimed(db, [key for item in items for key in keys(item)]):
            require(supplier in BRANDS)
            available = []
            for item in items:
                if await unclaimed(db, keys(item)):
                    available.append(item)
                else:
                    excluded[item['code']] = 'occupied'
            items = available
    else:
        items = await _offers(db, page, detail)
    digest = hashlib.sha256(json.dumps([scope, origin, items], sort_keys=True).encode()).hexdigest()
    if not payload.confirmed:
        result = dict(items=items, preview_hash=digest, total=len(rows), checked=len(page))
        if excluded:
            result['excluded'] = [dict(code=sku, reason=excluded[sku]) for sku, *_ in page if sku in excluded]
        return result
    chosen = [item for item in items if item['code'] in payload.codes]
    require(payload.preview_hash == digest and len(chosen) == len(set(payload.codes)) == len(payload.codes) > 0)
    if shop:
        results = []
        for item in chosen:
            if supplier == 'tilak' and 'hub_sku' in item:
                await ProductIdentifierService(db).add_identifier(
                    item['product_id'], item['code'], IdentifierType.internal_sku, notes='xTrek · Tilak')
                results.append({k: item[k] for k in ('product_id', 'native_id', 'code', 'hub_sku',
                                                       'bike_product_id', 'bike_variant_id', 'bike_parent')})
                continue
            if bike_only:
                card = Product(sku=item['code'], name=item['name'], brand=item['brand'], created_from_source='upgates')
                await add_new_cards(db, [card])
            else:
                card = await insert_source_card(db, item['code'], item['name'], item['brand'], item['ean'])
            if supplier == 'vavrys' and item.get('bike_code'):
                await ProductIdentifierService(db).add_identifier(
                    card.id, item['bike_code'], IdentifierType.internal_sku, notes='BIKETREK · Primus')
            if supplier == 'vertone':
                await supplier_links.bind_explicit_supplier_source(db, card.id, item['supplier_id'], item['code'],
                    barcodes=(item['ean'],), brand=item['brand'], actor=actor)
            results.append(dict(product_id=card.id, native_id=item['native_id'], sku=item['code'],
                                **{k: item[k] for k in ('bike_code', 'bike_product_id', 'bike_variant_id', 'bike_parent') if k in item}))
    else:
        data = VerifiedSupplierLinksInput(confirmed=True, items=[
            dict(product_id=i['product_id'], supplier_sku=i['code'], hub_sku=i['hub_sku'], ean=i['ean']) for i in chosen])
        results = (await supplier_links.link_verified_codes(db, supplier, data, actor=actor))['items']
    skipped = sum('error' in row for row in results)
    saved = len(results) - skipped
    db.add(SyncLog(sync_type=LOG_TYPE, direction='inbound', target_type='supplier', target_code=supplier,
                   status='completed', finished_at=datetime.now(timezone.utc), items_total=len(chosen),
                   items_success=saved, items_skipped=skipped, metadata_={
                       'actor': actor, 'preview': digest, 'source': origin, 'scope': scope,
                       'codes': payload.codes, 'results': results}))
    return dict(saved=saved, skipped=skipped, replayed=False)
