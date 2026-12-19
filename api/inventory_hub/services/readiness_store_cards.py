"""Additional shop evidence for an operator's review, never a source of generated SKUs."""
import asyncio
from collections import Counter, defaultdict
import re

from sqlalchemy import select, text

from inventory_hub.db_models import Product, Shop
from inventory_hub.services import supplier_shop_coverage as shops
from inventory_hub.services.atomer_card_evidence import Evidence
from inventory_hub.services.atomer_source_state import _admin_refs
from inventory_hub.services.identifiers import ProductIdentifierService as Identifiers
from inventory_hub.services.inventory_matching.evidence import goods, normalized
from inventory_hub.services.product_identity import barcode_keys
from inventory_hub.services.sku_policy import brand_key

BRANDS = {'vavrys': 'Primus', 'tilak': 'Tilak'}
SIZE = re.compile(r'(?:XS|S|M|L|XL|XXL|XXXL)(?:-LONG|-SHORT)?|S-M|L-XL')
TILAK_SKU = re.compile(r'TI-[A-Z][A-Z0-9]*(?:-[A-Z0-9]+){2,}')


def _references(data):
    """Supplementary xTrek variant references. Never treated as a full shop export."""
    result, native = {}, set()
    for line in data.splitlines():
        sku, ident, model, colour, size = line.split('\t')
        if (not TILAK_SKU.fullmatch(sku) or not re.fullmatch(r'[1-9][0-9]{0,17}', ident)
                or sku in result or ident in native or not all(0 < len(v) <= 100 and v.strip() == v
                    and v.isprintable() for v in (model, colour, size))):
            raise ValueError('Invalid variant reference')
        result[sku] = (ident, model, colour, size)
        native.add(ident)
    return result


def _words(title, brand):
    value = normalized(title, brand)
    if brand == 'Tilak':
        value = re.sub(r'\bs kapucnou\b', 'hood', value)
        value = re.sub(r'\bcierna\b', 'black', value)
        value = re.sub(r'\b3xl\b', 'xxxl', value)
        value = re.sub(r'\bsvalbard windstopper\b', 'svalbard ws', value)
        value = re.sub(r'\bt shirt\b', 'tshirt', value)
    return tuple(sorted(value.split()))


def _tilak(sku, name, bike, reference):
    if not name.startswith('Tilak | ') or not TILAK_SKU.fullmatch(sku):
        return False
    if len(bike) > 1 or _words(name, 'Tilak') != _words(sku[3:], ''):
        return False
    if reference:
        _, model, colour, size = reference
        suffix = normalized(size, '').upper().replace('3XL', 'XXXL').replace(' ', '-')
        if (not SIZE.fullmatch(suffix) or not sku.endswith('-' + suffix)
                or _words(name, 'Tilak') != _words(f'{model} {colour} {size}', 'Tilak')):
            return False
    elif not bike or not SIZE.fullmatch(sku.split('-')[-1]):
        return False
    if not bike:
        return True
    item, _, _, conflict, title = bike[0]
    # The parent can carry a marketing subtitle. Compare the model and all
    # actual variant parameters, including the size, independently of it.
    model, _, axes = title.partition(' · ')
    model = re.split(r' [–—] ', model, maxsplit=1)[0]
    local = set(_words(name, 'Tilak'))
    return (not conflict and item.code == sku and item.is_variant and item.parent_code
            and item.external_id and item.external_product_id and not any(item.barcodes)
            and (not title or set(_words(model, 'Tilak')) <= local)
            and (not axes or set(_words(axes, 'Tilak')) <= local))


def _verified(content, page, supplier, detail, trek, bike, taken_names, claimed, references, excluded):
    proof = Evidence(content)
    refs = _admin_refs(proof.admin)
    brand = BRANDS[supplier]
    codes = {sku.casefold() for sku, *_ in page}
    parents, blocked, owners = set(proof.parents), set(), Counter()
    xt, bt = defaultdict(list), defaultdict(list)
    names = defaultdict(set)
    for data, index in ((trek, xt), (bike, bt)):
        for row in data[2]:
            item, maker, labels, conflict, title = row
            key = item.code.casefold()
            owners.update(barcode_keys(item.barcodes))
            if item.parent_code and item.parent_code != item.code:
                parents.add(item.parent_code.casefold())
            if title and detail.brand(maker) == brand:
                names[_words(title, brand)].add(key)
            if key in codes:
                index[key].append(row)
                if (conflict or detail.brand(maker) != brand
                        or any(detail.names.get(brand_key(s)) != supplier for s in labels)):
                    blocked.add(key)
    quarantine = {v.casefold() for v in proof.admin.quarantined_identifiers | proof.admin.quarantined_parents}
    result = []
    for sku, name, ean, _ in page:
        key = sku.casefold()
        if len(sku) > 100 or not goods(name) or key in quarantine:
            excluded[sku] = 'invalid'
            continue
        if key in blocked or len(xt[key]) != 1:
            excluded[sku] = 'shop'
            continue
        if key in parents:
            excluded[sku] = 'root'
            continue
        if _words(name, brand) in taken_names:
            excluded[sku] = 'hubTitle'
            continue
        if names[_words(name, brand)] != {key}:
            excluded[sku] = 'shopTitle'
            continue
        shop, _, _, _, title = xt[key][0]
        if (shop.code != sku or title != name or tuple(filter(None, shop.barcodes)) != ((ean,) if ean else ())
                or (shop.parent_code or '').casefold() in quarantine):
            excluded[sku] = 'changed'
            continue
        old = proof.admin.get(sku)
        raw_parent = shop.parent_code if shop.parent_code != sku else ''
        parent = refs.get(raw_parent, raw_parent)
        old_parent = (old or {}).get('parent') or ''
        if parent is None or old_parent and parent and refs.get(old_parent, old_parent) != parent:
            excluded[sku] = 'family'
            continue
        if proof.codes[key] and not proof.unique(sku):
            excluded[sku] = 'adminCode'
            continue
        if old and ((old['ean'] or '') != ean or old['brand'] and detail.brand(old['brand']) != brand):
            excluded[sku] = 'adminData'
            continue
        parent = parent or refs.get(old_parent, old_parent)
        if parent and proof.codes[parent.casefold()] and (not proof.unique(parent)
                or proof.admin[parent]['parent'] or detail.brand(proof.admin[parent]['brand']) != brand):
            excluded[sku] = 'adminParent'
            continue
        item = dict(code=sku, name=name, ean=ean, brand=brand, parent=parent,
                    native_id=old['internal_id'] if old else None)
        if supplier == 'vavrys':
            gtin = Identifiers.gtin_key(ean)
            if (not re.fullmatch(r'P[0-9]{6}', sku) or not name.startswith('Primus | ')
                    or len(ean) != 13 or not gtin or set(Identifiers.gtin_equivalents(ean)) & quarantine):
                excluded[sku] = 'primus'
                continue
            if bt[key]:
                excluded[sku] = 'bikeCode'
                continue
            if owners[gtin] != 1:
                excluded[sku] = 'shopEan'
                continue
            if proof.owners[gtin] != int(bool(old)):
                excluded[sku] = 'adminEan'
                continue
        else:
            ref = references.get(sku)
            if (ean or not _tilak(sku, name, bt[key], ref) or references and not ref):
                excluded[sku] = 'tilak' if TILAK_SKU.fullmatch(sku) else 'tilakCode'
                continue
            if ref:
                native = ref[0]
                if (old and old['internal_id'] != native or proof.ids[native] != int(bool(old))
                        or native in proof.admin.quarantined or native in quarantine or proof.codes[native]):
                    excluded[sku] = 'native'
                    continue
                item['native_id'] = native
            if not bt[key]:
                result.append(item)
                continue
            remote = bt[key][0][0]
            if remote.external_id in claimed:
                excluded[sku] = 'bikeId'
                continue
            item.update(bike_variant_id=remote.external_id, bike_product_id=remote.external_product_id,
                        bike_parent=remote.parent_code, offer_name=bt[key][0][4])
        result.append(item)
    return result


async def store_cards(db, source, page, supplier, detail, evidence):
    references = _references(evidence)
    shop_id = await db.scalar(select(Shop.id).where(Shop.code == 'biketrek', Shop.is_active))
    if not shop_id:
        raise ValueError('Missing BIKETREK')
    bike = await asyncio.to_thread(shops._biketrek, shop_id, strict=True)
    trek = await shops._xtrek(db)
    if not bike or not trek or trek[0] not in ('atomer_admin', 'atomer_combined'):
        raise ValueError('Incomplete shop evidence')
    claimed = {str(v) for v in await db.scalars(text("""
        SELECT external_variant_id FROM shop_products WHERE shop_id=:sid AND external_variant_id IS NOT NULL
    """), {'sid': shop_id})}
    brand = BRANDS[supplier]
    existing = await db.execute(select(Product.brand, Product.name))
    names = {_words(title, brand) for maker, title in existing if not maker or detail.brand(maker) == brand}
    excluded = {}
    items = await asyncio.to_thread(_verified, source.content, page, supplier, detail, trek, bike, names, claimed,
                                    references, excluded)
    return items, dict(admin=source.source_sha256, xtrek=trek[:2], biketrek=bike[:2]), excluded
