"""Small transactional batches, with live revalidation under the shared identity lock."""
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from inventory_hub.db_models import Product, ProductIdentifier, SupplierProduct, IdentifierType
from inventory_hub.db_models_ext import ProductSupplySource, ProductVariantAttribute, SyncLog
from inventory_hub.services import catalog, catalog_hub_identity, sku_policy, supplier_links
from inventory_hub.services.atomer_card_evidence import unclaimed
from inventory_hub.services.canonical_products import current_product_condition
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.manufacturer_references import supplier_references
from inventory_hub.services.new_card_tracking import add_new_cards, new_card_zero_configured
from inventory_hub.services.product_candidates import _load_cards
from inventory_hub.services.product_identity import IDENTITY_WRITE_LOCK, barcode_keys, prefix_collisions
from inventory_hub.services.supplier_availability_source import AvailabilityError
from . import availability, existing
from .evidence import gtin, invoice_evidence
from .plan import OFFERS, compatible, manufacturer, valid_offer


class Changed(Exception):
    pass


def check(ok):
    if not ok:
        raise Changed()


async def _create(db, item, offer, actor):
    # This pre-inventory workflow must never start tracking or create a balance.
    check(not new_card_zero_configured())
    sku, ean = item['sku'], item['ean']
    check(await unclaimed(db, [(sku, ean)]))
    proof = None
    if item.get('proof'):
        references = supplier_references(item['supplier'])
        if offer:
            proof = await manufacturer(db, offer, {}, references)
        else:
            check(item.get('stock_run'))
            proof = availability.reference(item['code'], item['brand'], ean, references)
        check(proof and proof.model_dump() == item['proof'])
        result = await sku_policy.preview_sku(db, proof, barcodes=[ean],
            supplier_id=item['supplier_id'], supplier_sku=item['code'])
        check(result['status'] == 'new' and result['sku'] == sku)
    else:
        check(item['source'] in ('xtrek', 'xtrek_upgates', 'biketrek') and item['native'])
        if item['source'] == 'xtrek_upgates':
            check(item['remote_parent_id'])
    product = Product(sku=sku, name=item['name'], brand=item['brand'],
                      created_from_source={'biketrek':'upgates', 'xtrek':'atomer',
                                           'xtrek_upgates':'upgates:xtrek'}.get(item['source'], 'catalog'),
                      source_supplier_product_id=item.get('offer_id'))
    await add_new_cards(db, [product])
    if ean:
        await ProductIdentifierService(db).add_identifier(product.id, ean, is_primary=True)
    if proof:
        await sku_policy.record_sku_identity(db, product, proof, actor=actor)
    if offer:
        for i, attr in enumerate(offer.variant_attributes):
            check(0 < len(attr.name) <= 100 and 0 < len(attr.value) <= 255)
            db.add(ProductVariantAttribute(product_id=product.id, attribute_name=attr.name,
                                          attribute_value=attr.value, display_order=i))
        await db.flush()
    return product.id


async def _save(db, item, offer, card, actor):
    pid = item['pid']
    if pid:
        check(card and card['is_active'] and card['sku'] == item['sku']
              and card['name'] == item['name'] and barcode_keys(card['eans']) == barcode_keys([item['ean']])
              and (card['manual_eans'] is None or barcode_keys(card['manual_eans']) == {gtin(item['ean'])}))
        if offer:
            check(existing.matches(card, offer) if offer.eans else
                  compatible(card['name'], card['brand'], card['sku'], offer, card['attributes']))
        else:
            check(item.get('stock_run'))
        check(await db.scalar(select(Product.id).where(Product.id == pid, Product.item_type == 'stock',
            Product.stock_unit == 'pcs', current_product_condition())))
    else:
        pid = await _create(db, item, offer, actor)
    if offer:
        check(not await db.scalar(select(ProductSupplySource.id).where(
            ProductSupplySource.supplier_product_id == offer.id)))
        check(not await db.scalar(select(Product.id).where(
            Product.source_supplier_product_id == offer.id, Product.id != pid)))
        owners = set(await db.scalars(select(ProductIdentifier.product_id).where(
            ProductIdentifier.identifier_type == IdentifierType.supplier_sku,
            ProductIdentifier.supplier_id == item['supplier_id'], ProductIdentifier.value == item['code'])))
        check(not owners or (item['pid'] and offer.eans and owners == {pid}))
    if offer or item.get('stock_run'):
        result = await supplier_links.bind_explicit_supplier_source(db, pid, item['supplier_id'], item['code'],
            barcodes=(item['ean'],), brand=item['brand'], actor=actor, availability_run_id=item.get('stock_run'))
        check(result['created_link'] and (not offer or result['supplier_product_id'] == offer.id))
        return pid, result['supplier_product_id']
    return pid, None


async def page(db, items, run, actor):
    check(0 < len(items) <= 25)
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), dict(k=IDENTITY_WRITE_LOCK))
    held = await prefix_collisions(db, {i['sku'].casefold() for i in items if not i['pid']})
    ids = [i['offer_id'] for i in items if i.get('offer_id')]
    sources = {r.id:r for r in await db.scalars(select(SupplierProduct).where(
        SupplierProduct.id.in_(ids)).with_for_update(read=True))}
    rows = {r.id:r for r in await db.execute(text(
        OFFERS.replace('ORDER BY o.id', 'AND o.id=ANY(CAST(:ids AS bigint[]))')), {'ids':ids})}
    offers = {oid:catalog.public_product(row, detail=True, display=True) for oid, row in sources.items()}
    await catalog_hub_identity.attach(db, list(offers.values()), sources)
    cards = await _load_cards(db, {i['pid'] for i in items if i['pid']})
    facts = await availability.observations(db, items)
    bills = {}
    if any(i['source'] == 'invoice' and (i.get('stock_run') or
           i.get('offer_id') in rows and rows[i['offer_id']].stock_only) for i in items):
        _, bills = await invoice_evidence(db)
    results, delta = [], Counter()
    for item in items:
        pid, oid = item['pid'], item.get('offer_id')
        offer = offers.get(oid)
        row = rows.get(oid)
        fact = facts.get((item['supplier'], item.get('code')))
        receipt = {k:v for k,v in item.items() if k in (
            'supplier','sku','offer_id','source','native','parent','remote_parent_id','run','source_hash','pid',
            'stock_run','stock_hash')}
        try:
            async with db.begin_nested():
                check(pid or item['sku'].casefold() not in held)
                check(gtin(item['ean']) or (oid and item['supplier'] == 'ariga' and item.get('native')
                      and item.get('remote_parent_id') and not item['ean']))
                if oid:
                    check(row and offer and valid_offer(row, offer) and row.supplier_id == item['supplier_id']
                          and row.supplier == item['supplier'] and row.run == item['run']
                          and row.code == item['code'] and offer.source_hash == item['source_hash']
                          and offer.hub_identity_status != 'conflict'
                          and (row.ean == item['ean'] and offer.hub_product_id == pid
                               or not row.ean and row.supplier == 'ariga' and item.get('native')
                               and offer.hub_product_id is None))
                if item.get('stock_run'):
                    check(fact and fact.supplier_id == item['supplier_id'] and fact.offer_id == oid
                          and availability.same_pack(fact, gtin(item['ean']))
                          and all(item.get(k) == v for k, v in availability.evidence(fact).items()))
                if item.get('stock_run') or row and row.stock_only:
                    check(not oid or row.stock_only)
                    if item['source'] == 'invoice':
                        check(any(key == gtin(item['ean']) for key, _, _ in
                                  bills.get((item['supplier'], item['code']), ())))
                    elif not pid and not item.get('native'):
                        check(item['source'] == 'stock' and fact and fact.positive)
                saved, linked = await _save(db, item, offer, cards.get(pid), actor)
        except (Changed, ValueError, sku_policy.SkuPolicyError, AvailabilityError, IntegrityError) as error:
            receipt['skipped'] = getattr(error, 'code', None) or type(error).__name__
            delta['skipped'] += 1
        else:
            receipt['pid'] = saved
            if linked:
                receipt['offer_id'] = linked
            delta['linked'] += int(bool(linked))
            delta['created'] += int(not pid)
        results.append(receipt)
    db.add(SyncLog(sync_type='inventory_match_batch', direction='inbound', target_type='supplier',
                   target_code=str(run), status='completed', finished_at=datetime.now(timezone.utc),
                   items_total=len(items), items_success=len(items)-delta['skipped'], items_skipped=delta['skipped'],
                   metadata_={'actor':actor, 'items':results}))
    await db.flush()
    return delta, results
