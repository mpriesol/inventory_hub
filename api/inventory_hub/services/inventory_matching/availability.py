"""Independent supplier evidence. No downloads, inventory quantities or shop writes."""
import asyncio

from sqlalchemy import text

from inventory_hub.services.manufacturer_references import verified_manufacturer_item
from inventory_hub.services.product_identity import barcode_keys
from inventory_hub.services.product_links import digest
from inventory_hub.services.supplier_availability_source import AvailabilityError, configuration
from inventory_hub.sku_policy_types import SkuIdentityInput
from .evidence import goods, gtin, normalized


# The availability worker deliberately does not move the listing run pointer.
# An omitted/rejected row can still have an unexpired observation from an older
# run. Only accept this exact supplier, selected feed, settings and completed run.
OBSERVATIONS = """
 SELECT s.code AS supplier, a.supplier_id, a.supplier_sku AS code, a.run_id,
        f.code AS feed, r.error_details->>'configuration_hash' AS fingerprint,
        a.raw->'identity' AS identity, p.id AS offer_id,
        (a.available IS TRUE AND a.quantity_kind IN ('exact','minimum')
         AND a.quantity >= 1) AS positive
 FROM supplier_availability_observations a
 JOIN suppliers s ON s.id=a.supplier_id AND s.is_active
 JOIN supplier_availability_settings v ON v.supplier_id=s.id
 JOIN supplier_feeds f ON f.id=a.feed_id AND f.supplier_id=s.id AND f.code=v.feed_key
 JOIN supplier_feed_runs r ON r.id=a.run_id AND r.feed_id=f.id
 LEFT JOIN supplier_products p ON p.supplier_id=s.id AND p.supplier_sku=a.supplier_sku
 WHERE f.feed_type='stock' AND f.is_active AND s.code <> 'husky'
   AND v.last_error IS NULL AND v.running_run_id IS NULL
   AND v.last_success_at=a.observed_at AND v.last_started_at=a.observed_at
   AND a.observed_at<=statement_timestamp() AND a.expires_at>statement_timestamp()
   AND r.status='completed' AND r.started_at=a.observed_at
   AND r.error_details->>'workflow'='supplier_availability'
   AND r.error_details->>'revision'=v.revision::text
   AND ((p.id IS NULL AND a.raw ? 'identity')
        OR p.attributes->'catalog'->'warnings' @> '["stock_feed_only"]'::jsonb)
"""


def _fingerprint(supplier, feed):
    try:
        cfg, source, _, fingerprint = configuration(supplier, feed)
    except (AvailabilityError, ValueError, OSError):
        return None
    if cfg.get('is_active', True) and (feed == 'stock' or source.get('type') == 'stock'):
        return fingerprint
    return None


async def observations(db, items=None):
    query, params = OBSERVATIONS, {}
    if items is not None:
        selected = [(i['supplier_id'], i['code']) for i in items if i.get('stock_run')]
        if not selected:
            return {}
        query += """ AND (a.supplier_id, a.supplier_sku) IN
          (SELECT * FROM unnest(CAST(:ids AS bigint[]),CAST(:codes AS varchar[])))"""
        params = dict(ids=[sid for sid, _ in selected], codes=[code for _, code in selected])
    rows = (await db.execute(text(query), params)).all()
    configs = {(s, f): await asyncio.to_thread(_fingerprint, s, f)
               for s, f in {(row.supplier, row.feed) for row in rows}}
    return {(r.supplier, r.code): r for r in rows
            if r.fingerprint and configs[r.supplier, r.feed] == r.fingerprint}


def same_pack(row, key):
    # Old observations held only quantity. An indexed, independently verified
    # supplier SKU can still use those. Never ignore a newer conflicting GTIN.
    return row.identity is None or bool(key and not row.identity.get('ambiguous')
                                        and gtin(row.identity.get('ean')) == key)


def evidence(row):
    return dict(stock_run=row.run_id, stock_hash=digest([row.feed, row.code, row.identity, row.positive]))


def invoiced(index, supplier, code, key):
    return any(barcode == key for barcode, _, _ in index.by_invoice_code.get((supplier, code), ()))


def blocked(index, row, key, observations):
    fact = observations.get((row.supplier, row.code))
    identity = (fact.identity or {}) if fact else {}
    if fact and not same_pack(fact, key):
        return 'conflict'
    if identity.get('brand') and index.registry.brand(identity['brand']) != index.registry.brand(row.brand):
        return 'conflict'
    if identity.get('title') and normalized(identity['title'], row.brand) != normalized(row.name, row.brand):
        return 'conflict'
    if (fact and fact.positive or key in index.owners or key in index.by_gtin
            or invoiced(index, row.supplier, row.code, key)):
        return None
    return 'unavailable'


def reference(code, brand, ean, references):
    proof = verified_manufacturer_item(dict(code=code, brand=brand, eans=[ean], feed_key='products'), references)
    return SkuIdentityInput.model_validate(proof) if proof else None


def independent(index, row, references, cards):
    """A stock SKU absent even from the indexed supplier offers.

    Require corroboration beyond a barcode. A minimal file can identify a
    known native SKU, or use a reviewed manufacturer reference and a real
    title from the export or a purchase document. Never derive an MPN.
    """
    supplier, code = row.supplier, row.code
    identity = row.identity or {}
    ean = identity.get('ean')
    key = gtin(ean)
    owners = index.owners.get(key, set())
    pid = next(iter(owners), None)
    billed = index.by_invoice_code.get((supplier, code), ())
    if (len(owners) > 1 or index.aliases.get((row.supplier_id, code), set()) - owners
            or any((barcode and barcode != key) or (owner and owner != pid) for barcode, owner, _ in billed)
            or any(owner and owner != pid for _, owner in index.invoices.get((supplier, key), ()))):
        return None, 'conflict'
    brand = index.registry.brand(identity.get('brand'))
    title = identity.get('title')
    item = dict(supplier=supplier, supplier_id=row.supplier_id, code=code, pid=pid, ean=ean, **evidence(row))
    card = cards.get(pid)
    if pid or index.by_gtin.get(key):
        if pid:
            if (not card or pid not in index.existing or (pid, row.supplier_id) in index.occupied
                    or any(index.card_skus.get(shop.sku, pid) != pid
                           or shop.brand and shop.brand != index.registry.brand(card['brand'])
                           for shop in index.by_gtin.get(key, ()))
                    or not valid_card(card, key)):
                return None, 'held'
            sku, name, actual = card['sku'], card['name'], index.registry.brand(card['brand'])
            item.update(source='link')
        else:
            leaf = index.shop(key)
            if (not leaf or leaf.supplier != supplier or not index.free(key, leaf.sku, leaf.name, leaf.brand)):
                return None, 'variant'
            sku, name, actual = leaf.sku, leaf.name, leaf.brand
            item.update(source=leaf.shop, native=leaf.native, parent=leaf.parent, remote_parent_id=leaf.product_id)
        if (not actual or not goods(name) or brand and actual != brand
                or title and normalized(title, actual) != normalized(name, actual)
                or not (sku == code or len(code) >= 4 and sku.endswith('-' + code)
                        or (brand and title and not (card and card['attributes']))
                        or pid and index.aliases.get((row.supplier_id, code)) == {pid})):
            return None, 'variant'
        return dict(item, sku=sku, name=name, brand=actual), ''

    names = {name for barcode, _, name in billed if barcode == key}
    if not row.positive and not names:
        return None, 'unavailable'
    if not title and len(names) == 1:
        title = next(iter(names))
    if not goods(title):
        return None, 'identity'
    ref = references.get('products', {}).get(code)
    if not brand and isinstance(ref, dict):
        brand = index.registry.brand(ref.get('brand'))
    prefix = index.prefix.get(brand)
    proof = reference(code, brand, ean, references) if prefix else None
    if not proof:
        return None, 'proof'
    sku = prefix + '-' + proof.source_code
    if (code.casefold() in index.taken or code.casefold() in index.by_sku
            or not index.free(key, sku, title, brand)):
        return None, 'conflict'
    return dict(item, sku=sku, name=title, brand=brand, proof=proof.model_dump(),
                source='invoice' if names else 'stock'), ''


def valid_card(card, key):
    return (card['is_active'] and barcode_keys(card['eans']) == {key}
            and (card['manual_eans'] is None or barcode_keys(card['manual_eans']) == {key}))
