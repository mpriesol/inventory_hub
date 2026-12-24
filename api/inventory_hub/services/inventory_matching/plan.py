"""One plan for reviewed and scheduled matching. Never use a supplier code as a new Hub SKU."""
from collections import Counter, defaultdict
import asyncio
import re

from sqlalchemy import select, text

from inventory_hub.adapters import ticket_to_the_moon_catalog as moon
from inventory_hub.db_models import SupplierProduct
from inventory_hub.services import catalog, catalog_hub_identity, product_import, product_links
from inventory_hub.services.manufacturer_references import PAUL_LANGE_SHIMANO_REFERENCES, lasting_originals, supplier_references
from inventory_hub.services.product_candidates import _load_cards
from inventory_hub.services.product_identity import barcode_keys
from inventory_hub.sku_policy_types import SkuIdentityInput
from . import availability, existing
from .evidence import Index, goods, gtin, normalized

# Listing membership and a stock-only identity are separate. Never revive
# retained/inactive offers or accept rows from a failed catalogue run.
OFFERS = """
 SELECT o.id, o.supplier_id, s.code AS supplier, o.supplier_sku AS code, o.brand, o.name, o.ean,
        coalesce(o.attributes->'catalog'->'warnings' @> '["stock_feed_only"]'::jsonb,false) AS stock_only,
        CASE WHEN o.manufacturer_sku IS NOT NULL THEN
          o.attributes #>> '{catalog,mapping_provenance,fields,manufacturer_code,manufacturer_code_confirmed}'
        END AS confirmed, f.code AS feed, f.last_run_id AS run
 FROM supplier_products o JOIN suppliers s ON s.id=o.supplier_id
 JOIN supplier_feeds f ON f.id=o.source_feed_id AND f.supplier_id=s.id
 JOIN supplier_feed_runs r ON r.id=f.last_run_id AND r.feed_id=f.id
 WHERE s.is_active AND f.is_active AND f.feed_type='products' AND f.code<>'stock'
   AND r.status='completed' AND f.last_run_at IS NOT NULL AND o.last_seen_run_id=r.id
   AND (f.last_run_status IS NULL OR f.last_run_status='completed')
   AND o.is_active AND NOT o.is_discontinued
 ORDER BY o.id
"""


def models(value):
    return {token for token in value.split() if len(token) >= 3 and re.search('[a-z]', token)
            and re.search('[0-9]', token)}


def compatible(name, brand, sku, offer, attrs=()):
    """One exact model/title or product code with corresponding model, plus no variant contradiction."""
    try:
        local = product_links.axes(attrs)
        remote = product_links.axes(product_links.offer_attributes(offer))
    except product_links.LinkError:
        return False
    if any(local[k] != remote[k] for k in local.keys() & remote.keys()):
        return False
    if offer.supplier == 'total-outdoor' and remote.keys() - local.keys():
        # A shop title or even a matching SKU cannot stand in for a missing leaf option.
        return False
    left, right = normalized(name, brand), normalized(offer.name, offer.brand)
    if not left or not right:
        return False
    same_code = (sku == offer.code or (len(offer.code) >= 4 and sku.endswith('-' + offer.code)))
    if same_code and offer.supplier == moon.SUPPLIER:
        meta = moon.confirmed_variant(offer.model_dump())
        if meta:
            # Both callers have already checked a unique matching GTIN.
            return left.removeprefix('tttm ') in {right, normalized(meta['model'], '')}
    if left == right:
        return same_code or not (remote.keys() - local.keys()) or all(
            x in left.split() for k, x in remote.items() if k not in local)
    a, b = models(left), models(right)
    if a and b and a != b:
        return False
    # In particular, "Interval 6" and "Interval 6 Steel" must not match by their common words.
    if not same_code or (remote.keys() - local.keys() and not all(
            x in left.split() for k, x in remote.items() if k not in local)):
        return False
    return bool(a and a == b) or (set(left.split()) == set(right.split()))


def valid_offer(row, offer):
    return (offer.supplier == row.supplier and offer.code == row.code and offer.name == row.name
            and offer.brand == row.brand and offer.feed_key == row.feed and offer.run_id == row.run
            and offer.source_hash and not offer.import_blockers
            and row.stock_only == ('stock_feed_only' in offer.warnings)
            and (offer.eans == [row.ean] if row.ean else not offer.eans))


async def manufacturer(db, offer, mappings, references):
    source = offer.model_dump(mode='json')
    # The native ZOOKEE stock reader historically mirrors the order code
    # into this field. It neither proves nor overrides a verified pack MPN.
    if (offer.supplier == 'zookee' and 'stock_feed_only' in offer.warnings
            and offer.manufacturer_code == offer.code and not offer.mapping_provenance):
        source['manufacturer_code'] = None
    values = dict(source, supplier_code=offer.code)
    row = dict(values=values, source=source, provenance={}, manual_fields=[])
    proof, _ = await product_import.automatic_manufacturer_identity(
        db, row, offer.supplier, mappings, references)
    return SkuIdentityInput.model_validate(proof) if proof else None


def _shop_item(leaf, supplier):
    return dict(supplier=supplier, source=leaf.shop, sku=leaf.sku, name=leaf.name, brand=leaf.brand,
                ean=leaf.ean, native=leaf.native, parent=leaf.parent, remote_parent_id=leaf.product_id, pid=None)


def _line_ok(records, key, pid):
    return all((not barcode or barcode == key) and (not owner or owner == pid) for barcode, owner, _ in records)


def _existing(index, row, offer, card, key, brand):
    if (card['product_id'] not in index.existing or not card['is_active']
            or (card['product_id'], row.supplier_id) in index.occupied
            or index.registry.brand(card['brand']) != brand or barcode_keys(card['eans']) != {key}
            or card['manual_eans'] is not None and barcode_keys(card['manual_eans']) != {key}
            or offer.hub_identity_status != 'assigned' or offer.hub_product_id != card['product_id']
            or not existing.matches(card, offer)):
        return None
    return dict(supplier=row.supplier, source='link', pid=card['product_id'], sku=card['sku'],
                name=card['name'], brand=brand, ean=row.ean)


async def _candidate(db, index, row, offer, cards, references, mappings):
    key, brand = gtin(row.ean), index.registry.brand(row.brand)
    if not valid_offer(row, offer) or offer.hub_identity_status == 'conflict':
        return None, 'conflict'
    owners = index.owners.get(key, set())
    pid = next(iter(owners), None)
    invoices = index.invoices.get((row.supplier, key), set())
    billed = index.by_invoice_code.get((row.supplier, row.code), set())
    if (len(owners) > 1 or any(owner and owner != pid for _, owner in invoices)
            or not _line_ok(billed, key, pid)):
        return None, 'conflict'
    shops = index.by_gtin.get(key)
    if shops and any(leaf.brand and leaf.brand != brand for leaf in shops):
        return None, 'conflict'
    if pid:
        if shops and any(index.card_skus.get(leaf.sku, pid) != pid for leaf in shops):
            return None, 'conflict'
        item = _existing(index, row, offer, cards[pid], key, brand) if pid in cards else None
        return item, 'variant'
    if offer.hub_product_id:
        return None, 'conflict'
    if shops:
        leaf = index.shop(key)
        if (not leaf or leaf.supplier not in ('', row.supplier) or not compatible(leaf.name, brand, leaf.sku, offer)
                or not index.free(key, leaf.sku, leaf.name, brand)):
            return None, 'variant'
        return _shop_item(leaf, row.supplier), ''
    proof = await manufacturer(db, offer, mappings.setdefault(row.supplier, {}), references[row.supplier])
    prefix = index.prefix.get(brand)
    if (not proof or not prefix or proof.source_code == offer.group_code
            or row.supplier == 'lasting' and prefix != 'LA'):
        return None, 'proof'
    sku = prefix + '-' + proof.source_code
    if (not index.free(key, sku, row.name, brand) or row.code.casefold() in index.by_sku
            or row.code.casefold() in index.taken or row.code == offer.group_code):
        return None, 'conflict'
    name = row.name
    if row.supplier == 'lasting' and offer.variant_attributes:
        name += ' · ' + ' / '.join(a.value for a in offer.variant_attributes)
        if len(name) > 500 or not index.free(key, sku, name, brand):
            return None, 'conflict'
    return dict(supplier=row.supplier, source='invoice' if invoices or billed else 'catalog',
                sku=sku, name=name, brand=brand, ean=row.ean, pid=None,
                proof=proof.model_dump()), ''


def same_model(leaf, offer):
    tokens = models(normalized(leaf.name, leaf.brand))
    return (bool(tokens) and tokens == models(normalized(offer.name, leaf.brand))
            and any(offer.code.casefold().startswith(piece) for piece in tokens))


def _ariga_keys(index, row):
    # ARIGA has no barcode in B2B. Only use an actual native shop SKU and its
    # exact supplier code after independent brand and model confirmation.
    brand = index.registry.brand(row.brand)
    prefix = index.prefix.get(brand)
    if row.supplier == 'ariga' and not row.ean and prefix and len(row.code or '') >= 4:
        sku = prefix + '-' + row.code
        keys = index.by_sku.get(sku.casefold(), set())
        if keys == {None}:
            leaves = index.unmarked[sku.casefold()]
            if len(leaves) == 1:
                leaf = leaves[0]
                if (leaf.shop == 'biketrek' and leaf.valid and leaf.sku == sku and leaf.brand == brand
                        and leaf.supplier == 'ariga' and row.code.casefold() not in index.taken
                        and row.code.casefold() not in index.by_sku):
                    return leaf
        if len(keys) == 1 and None not in keys and 'claimed' not in keys:
            leaf = index.shop(next(iter(keys)))
            if leaf and leaf.sku == sku and leaf.brand == brand and leaf.supplier in ('', row.supplier):
                return leaf
    return None


async def build(db):
    index = Index()
    await index.load(db)
    # Config reads take the shared file lock. Wait in a thread, not in the
    # event loop where temporary contention is reported as a prefix error.
    references = await asyncio.to_thread(lambda: {s: supplier_references(s) for s in index.configs})
    mapped = set((await db.execute(text("""
        SELECT supplier_id,feed_key FROM product_feed_mappings
        WHERE shop_code='' AND definition::text LIKE '%"manufacturer_code_confirmed": true%'
    """))).all())
    rows, counts, brands, pending = [], Counter(), defaultdict(set), {}
    observations = await availability.observations(db)
    supplemental, extra_keys = [], Counter()
    for stock in observations.values():
        if stock.supplier not in index.configs or stock.offer_id is not None:
            continue
        key = gtin((stock.identity or {}).get('ean'))
        if key:
            extra_keys[stock.supplier, key] += 1
        supplemental.append((key, stock))
    ariga = {}
    for row in await db.execute(text(OFFERS)):
        if row.supplier not in index.configs:
            continue
        key = gtin(row.ean)
        if not key and row.supplier == 'ariga' and (leaf := _ariga_keys(index, row)):
            ariga[row.id] = leaf
            key = gtin(leaf.ean) or ('ariga', leaf.sku)
        if key:
            counts[row.supplier, key] += 1
            brands[key].add(index.registry.brand(row.brand))
        if row.id not in index.linked:
            rows.append((key, row))
    # Determine the whole collision domain before proposing the first page.
    for key, row in rows:
        stats = index.stats[row.supplier]
        if (not key or not row.brand or not row.code or not goods(row.name)
                or len(row.brand)>100 or len(row.code)>100 or not row.code.isprintable() or row.code.strip() != row.code):
            stats['identity'] += 1
        elif counts[row.supplier, key] != 1 or len(brands[key]) != 1:
            stats['conflict'] += 1
        elif index.reserved(row, key):
            stats['held'] += 1
        elif row.stock_only and extra_keys[row.supplier, key]:
            stats['conflict'] += 1
        elif row.stock_only and (reason := availability.blocked(index, row, key, observations)):
            stats[reason] += 1
        elif (row.id in ariga or key in index.owners or key in index.by_gtin or row.confirmed == 'true'
              or row.supplier == moon.SUPPLIER
              or row.supplier == 'lasting' and row.feed == 'products'
              or row.supplier == 'paul-lange' and row.code in PAUL_LANGE_SHIMANO_REFERENCES
              or row.code in references[row.supplier].get(row.feed, {})
              or (row.supplier_id, row.feed) in mapped):
            pending[row.id] = row
        else:
            stats['proof'] += 1
    items, used, mappings = [], set(), {}
    ids = list(pending)
    for start in range(0, len(ids), 300):
        sources = {r.id:r for r in await db.scalars(select(SupplierProduct).where(
            SupplierProduct.id.in_(ids[start:start+300])).order_by(SupplierProduct.id))}
        offers = []
        for source in sources.values():
            try:
                offers.append(catalog.public_product(source, detail=True, display=True))
            except ValueError:
                index.stats[pending[source.id].supplier]['identity'] += 1
        mappings.setdefault('lasting', {})['lasting_originals'] = await lasting_originals(db, [
            dict(id=o.id, run_id=o.run_id, source_hash=o.source_hash, supplier=o.supplier, feed_key=o.feed_key)
            for o in offers if o.supplier == 'lasting'])
        await catalog_hub_identity.attach(db, offers, sources)
        pids = {o.hub_product_id for o in offers if o.hub_product_id}
        for source_id in sources.keys() & ariga.keys():
            leaf = ariga[source_id]
            pids.update(index.owners.get(gtin(leaf.ean), ()))
            if not leaf.ean and leaf.sku in index.card_skus:
                pids.add(index.card_skus[leaf.sku])
        cards = await _load_cards(db, pids)
        for offer in offers:
            row = pending[offer.id]
            if offer.id in ariga:
                leaf = ariga[offer.id]
                key = gtin(leaf.ean)
                pid = next(iter(index.owners.get(key, ())), None) if key else index.card_skus.get(leaf.sku)
                card = cards.get(pid)
                item, reason = None, 'variant'
                if (valid_offer(row, offer) and offer.hub_identity_status == 'unassigned'
                        and row.code != offer.group_code
                        and (key or same_model(leaf, offer))
                        and compatible(leaf.name, leaf.brand, leaf.sku, offer)
                        and _line_ok(index.by_invoice_code.get((row.supplier, row.code), ()), key, pid)):
                    if card and card['sku'] == leaf.sku and pid in index.existing and (not key or index.owners[key] == {pid}) and (
                            index.registry.brand(card['brand']) == leaf.brand and (pid, row.supplier_id) not in index.occupied
                            and barcode_keys(card['eans']) == ({key} if key else set()) and card['manual_eans'] is None
                            and compatible(card['name'], leaf.brand, leaf.sku, offer, card['attributes'])):
                        item = dict(_shop_item(leaf, row.supplier), pid=pid, source='link', name=card['name'])
                    elif index.free(key, leaf.sku, leaf.name, leaf.brand):
                        item = _shop_item(leaf, row.supplier)
            else:
                try:
                    item, reason = await _candidate(db, index, row, offer, cards, references, mappings)
                except (ValueError, product_links.LinkError):
                    item, reason = None, 'conflict'
            if not item:
                index.stats[row.supplier][reason] += 1
                continue
            if row.stock_only:
                # Owners, verified native shop leaves and the exact invoiced
                # pack are independent evidence even when out of stock.
                fact = observations.get((row.supplier, row.code))
                if fact:
                    item.update(availability.evidence(fact))
                if item['source'] in ('catalog', 'invoice') and not availability.invoiced(
                        index, row.supplier, row.code, gtin(row.ean)):
                    if not fact or not fact.positive:
                        index.stats[row.supplier]['unavailable'] += 1
                        continue
                    item['source'] = 'stock'
            if item['ean']:
                used.add(gtin(item['ean']))
            items.append(dict(item, offer_id=row.id, supplier_id=row.supplier_id, code=row.code,
                              run=row.run, source_hash=offer.source_hash))
        await asyncio.sleep(0)
    owner_ids = sorted({pid for key, _ in supplemental for pid in index.owners.get(key, ())})
    cards = {}
    for start in range(0, len(owner_ids), 300):
        cards.update(await _load_cards(db, owner_ids[start:start+300]))
    for key, row in supplemental:
        stats = index.stats[row.supplier]
        if not row.positive and key not in index.owners and key not in index.by_gtin and not (
                key and availability.invoiced(index, row.supplier, row.code, key)):
            stats['unavailable'] += 1
            continue
        if not key or not row.code.isprintable():
            stats['identity'] += 1
            continue
        if not availability.same_pack(row, key) or counts[row.supplier, key] or extra_keys[row.supplier, key] != 1:
            stats['conflict'] += 1
            continue
        item, reason = availability.independent(index, row, references[row.supplier], cards)
        if item and brands.get(key) and brands[key] != {item['brand']}:
            item, reason = None, 'conflict'
        if not item:
            stats[reason] += 1
            continue
        used.add(key)
        items.append(item)
    # A verified, store-native SKU may exist even before the first supplier listing.
    for key in sorted(index.by_gtin.keys() - used - index.owners.keys() - brands.keys()):
        leaf = index.shop(key)
        if not leaf or leaf.supplier not in index.configs or not index.free(key, leaf.sku, leaf.name, leaf.brand):
            continue
        if any(pid for _, pid in index.invoices.get((leaf.supplier, key), ())):
            continue
        items.append(_shop_item(leaf, leaf.supplier))
    # Do not let ordering resolve two new cards for one GTIN or SKU.
    new_codes = Counter(item['sku'].casefold() for item in items if not item['pid'])
    new_gtins = Counter(gtin(item['ean']) for item in items if not item['pid'] and item['ean'])
    clean = []
    for item in items:
        if not item['pid'] and item['brand'] in index.registry.links_only:
            index.stats[item['supplier']]['held'] += 1
            continue
        if not item['pid'] and (new_codes[item['sku'].casefold()] != 1 or
                                item['ean'] and new_gtins[gtin(item['ean'])] != 1):
            index.stats[item['supplier']]['conflict'] += 1
        else:
            clean.append(item)
            index.stats[item['supplier']][item['source']] += 1
    priority = {'link':0, 'xtrek':1, 'xtrek_upgates':1, 'biketrek':1, 'invoice':1, 'catalog':2, 'stock':3}
    clean.sort(key=lambda i: (priority[i['source']], i['supplier'], i['sku']))
    return clean, {code:dict(index.stats[code]) for code in sorted(index.configs)}
