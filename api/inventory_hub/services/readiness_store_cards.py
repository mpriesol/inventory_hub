"""Additional shop evidence for an operator's review, never a source of generated SKUs."""
import asyncio
from collections import Counter, defaultdict
import re

from sqlalchemy import select

from inventory_hub.db_models import Product, Shop
from inventory_hub.db_models_ext import ShopProduct
from inventory_hub.services import product_links, supplier_shop_coverage as shops
from inventory_hub.services.canonical_products import aliases_for
from inventory_hub.services.atomer_card_evidence import Evidence
from inventory_hub.services.atomer_source_state import _admin_refs
from inventory_hub.services.identifiers import ProductIdentifierService as Identifiers
from inventory_hub.services.inventory_matching.evidence import goods, normalized
from inventory_hub.services.product_identity import barcode_keys
from inventory_hub.services.sku_policy import brand_key

BRANDS = {'vavrys': 'Primus', 'tilak': 'Tilak'}
SIZE = re.compile(r'(?:XS|S|M|L|XL|XXL|XXXL)(?:-LONG|-SHORT)?|S-M|L-XL')
TILAK_SKU = re.compile(r'TI-[A-Z][A-Z0-9]*(?:-[A-Z0-9]+){2,}')


def _references(data, targets=None):
    """Supplementary xTrek variant references. Never treated as a full shop export."""
    result, native, bike_codes, bike_ids = {}, set(), set(), set()
    for line in data.splitlines():
        sku, ident, model, colour, size, *target = line.split('\t')
        if target:
            parent, code, variant_id = target
            if (targets is None or not re.fullmatch(r'[1-9][0-9]{0,17}', variant_id)
                    or variant_id in bike_ids or code.casefold() in bike_codes
                    or any(not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', key) for key in (parent, code))):
                raise ValueError('Invalid BIKETREK reference')
            bike_codes.add(code.casefold())
            bike_ids.add(variant_id)
            targets[sku] = (parent, code, variant_id)
        if (not (TILAK_SKU.fullmatch(sku) or sku == ident) or not re.fullmatch(r'[1-9][0-9]{0,17}', ident)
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
        value = re.sub(r'\bodin (xs|s|m|l|xl|xxl|xxxl) natur$', r'odin \1 nature', value)
    return tuple(sorted(value.split()))


def _variant_title(title):
    """The Upgates subtitle is marketing copy. Only use this key to block a possible duplicate."""
    model, sep, axes = title.partition(' · ')
    model = re.split(r' [–—] ', model, maxsplit=1)[0]
    return (model + ' ' + axes).strip() if sep else title


def _variant_key(title):
    # A spelling difference on the source cannot by itself authorize a new identity.
    return _words(re.sub(r'\bvailant\b', 'valiant', _variant_title(title), flags=re.I), 'Tilak')


def _tilak(sku, name, bike, reference):
    if not name.startswith('Tilak | ') or not TILAK_SKU.fullmatch(sku):
        return False
    if len(bike) > 1 or _words(name, 'Tilak') != _words(sku[3:], ''):
        return False
    if reference:
        _, model, colour, size = reference
        suffix = normalized(size, '').upper().replace('3XL', 'XXXL').replace(' ', '-')
        if (not SIZE.fullmatch(suffix) or not sku.endswith('-' + suffix)
                or _words(name, 'Tilak') != _words(f'{model} {size} {colour}', 'Tilak')):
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


def _tilak_remote(row, ref, target=None):
    """Match the actual family model and both variant axes. Keep colour order and length."""
    item, _, _, conflict, title = row
    if (conflict or not ref or not item.is_variant or not item.parent_code or not item.external_id
            or not item.external_product_id or any(item.barcodes)):
        return False
    _, model, colour, size = ref
    name, sep, axes = title.partition(' · ')
    label = re.split(r' [–—] ', name, maxsplit=1)[0]
    if target and target != (item.parent_code, item.code, item.external_id):
        return False
    # Short shop listings can omit all parameters. The separate variant export
    # must identify the exact native leaf. Never replace a contradictory value.
    axes_ok = (normalized(axes, '') in (normalized(colour + ' ' + size, ''), normalized(size + ' ' + colour, ''))
               if sep else bool(target))
    return (axes_ok and normalized(label, 'Tilak') == normalized(model, '')
            and SIZE.fullmatch(normalized(size, '').upper().replace('3XL', 'XXXL').replace(' ', '-')) is not None)


def _other_code(sku, name, shop, ref, choices, bt, xt, blocked, parents, quarantine, evidence=None):
    if (not ref or bt[sku.casefold()] or any(shop.barcodes) or len(choices) != 1
            or not name.startswith('Tilak | ')):
        return None
    other = next(iter(choices))
    if other in blocked or other in parents or other in quarantine or xt[other] or len(bt[other]) != 1:
        return None
    remote = bt[other][0]
    target = remote[0]
    native, model, colour, size = ref
    # A numerical xTrek SKU alone can never create a new Tilak card.
    if (not _tilak_remote(remote, ref, evidence) or shop.parent_code != target.parent_code
            or not re.fullmatch(r'T-[A-Za-z0-9]+-[0-9]+-[A-Za-z0-9-]+', target.code)
            or not target.code.casefold().endswith('-' + normalized(size, '').replace(' ', '-'))
            or _variant_key(name) != _variant_key(f'{model} {colour} {size}')
            or ' · ' in remote[4] and _variant_key(name) != _variant_key(remote[4])
            or not (sku == native and sku.isdigit() or TILAK_SKU.fullmatch(sku)
                    and _variant_key(name) == _words(sku[3:], ''))):
        return None
    return dict(hub_sku=target.code, bike_parent=target.parent_code, bike_product_id=target.external_product_id,
                bike_variant_id=target.external_id, offer_name=remote[4], colour=colour, size=size,
                require_hub_axes=' · ' not in remote[4])


def _primus_pair(sku, name, ean, parent, bt, xt, blocked, parents, quarantine, proof, claimed):
    """One exact EAN per shop, plus an observed PR- code and the same family. No generated SKU."""
    key = ('PR-' + sku).casefold()
    if (key in parents or key in blocked or key in quarantine or proof.codes[key]
            or xt[key] or len(bt[key]) != 1):
        return None
    remote, _, _, conflict, title = bt[key][0]
    if (conflict or remote.code != 'PR-' + sku or tuple(filter(None, remote.barcodes)) != (ean,)
            or not remote.external_id or not remote.external_product_id
            or (remote.is_variant, remote.external_id) in claimed
            or bool(parent) != remote.is_variant or parent and remote.parent_code != 'PR-' + parent
            or (remote.parent_code or '').casefold() in quarantine):
        return None
    model, _, axes = title.partition(' · ')
    model = re.split(r' [–—] ', model, maxsplit=1)[0]
    local = normalized(name, 'Primus')
    if (model and not local.startswith(normalized(model, 'Primus') + ' ')
            and local != normalized(model, 'Primus') or axes and not local.endswith(normalized(axes, ''))):
        return None
    return dict(bike_code=remote.code, bike_parent=remote.parent_code, bike_product_id=remote.external_product_id,
                bike_variant_id=remote.external_id if remote.is_variant else None, offer_name=title)


def _verified(content, page, supplier, detail, trek, bike, taken_names, claimed, references, excluded, targets=None):
    proof = Evidence(content)
    refs = _admin_refs(proof.admin)
    brand = BRANDS[supplier]
    codes = {sku.casefold() for sku, *_ in page}
    if supplier == 'vavrys':
        codes.update({'pr-' + key for key in codes})
    parents, blocked, owners = set(proof.parents), set(), Counter()
    xt, bt = defaultdict(list), defaultdict(list)
    names = defaultdict(set)
    incomplete = defaultdict(set)
    for data, index in ((trek, xt), (bike, bt)):
        for row in data[2]:
            item, maker, labels, conflict, title = row
            key = item.code.casefold()
            owners.update(barcode_keys(item.barcodes))
            if item.parent_code and item.parent_code != item.code:
                parents.add(item.parent_code.casefold())
            if title and detail.brand(maker) == brand:
                names[_words(title, brand)].add(key)
                if supplier == 'tilak':
                    names[_variant_key(title)].add(key)
            if (supplier == 'tilak' and index is bt and item.code.startswith('T-')
                    and item.parent_code and ' · ' not in title):
                incomplete[item.parent_code.casefold()].add(key)
            if key in codes or supplier == 'tilak' and (item.code.startswith('T-') or detail.brand(maker) == brand):
                index[key].append(row)
                if (conflict or detail.brand(maker) != brand
                        or any(detail.shop_supplier(s, brand) != supplier for s in labels)):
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
        shop, _, _, _, title = xt[key][0]
        other_code = None
        same_title = names[_words(name, brand)] - {key}
        if supplier == 'vavrys' and bt['pr-' + key]:
            same_title.discard('pr-' + key)
        target = (targets or {}).get(sku)
        choices = names[_variant_key(name)] - {key} if supplier == 'tilak' else set()
        if target:
            choices.add(target[1].casefold())
        if same_title or choices:
            if supplier == 'tilak':
                other_code = _other_code(sku, name, shop, references.get(sku), choices | same_title,
                                         bt, xt, blocked, parents, quarantine, target)
            if not other_code:
                excluded[sku] = 'bikeProof' if target else 'shopTitle'
                continue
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
            if owners[gtin] != 1 or bt['pr-' + key]:
                pair = _primus_pair(sku, name, ean, parent, bt, xt, blocked, parents, quarantine, proof, claimed)
                if owners[gtin] != 2 or not pair:
                    excluded[sku] = 'shopEan'
                    continue
                item.update(pair)
            if proof.owners[gtin] != int(bool(old)):
                excluded[sku] = 'adminEan'
                continue
        else:
            ref = references.get(sku)
            if not other_code and not bt[key] and incomplete.get((parent or '').casefold()):
                excluded[sku] = 'bikeIncomplete'
                continue
            if (ean or not other_code and not _tilak(sku, name, bt[key], ref) or references and not ref):
                excluded[sku] = 'tilak' if TILAK_SKU.fullmatch(sku) else 'tilakCode'
                continue
            if ref:
                native = ref[0]
                if (old and old['internal_id'] != native or proof.ids[native] != int(bool(old))
                        or native in proof.admin.quarantined or native in quarantine
                        or proof.codes[native] and not (other_code and sku == native and old)):
                    excluded[sku] = 'native'
                    continue
                item['native_id'] = native
            if other_code:
                item.update(other_code)
            if not bt[key]:
                result.append(item)
                continue
            remote = bt[key][0][0]
            if (True, remote.external_id) in claimed:
                excluded[sku] = 'bikeId'
                continue
            item.update(bike_variant_id=remote.external_id, bike_product_id=remote.external_product_id,
                        bike_parent=remote.parent_code, offer_name=bt[key][0][4])
        result.append(item)
    return result


async def _owner(db, item, shop_id):
    """Only add a previously unused code to an existing, exactly mapped BIKE variant."""
    cards = (await db.execute(select(Product, ShopProduct).join(ShopProduct, ShopProduct.product_id == Product.id)
        .where(ShopProduct.shop_id == shop_id, ShopProduct.external_variant_id == item['bike_variant_id'],
               ShopProduct.retired_at.is_(None)))).all()
    if len(cards) != 1:
        return None
    card, remote = cards[0]
    if (not card.is_active or card.item_type != 'stock' or card.stock_unit != 'pcs' or card.brand != 'Tilak'
            or card.sku != item['hub_sku'] or remote.external_code != card.sku or remote.shared_stock
            or remote.parent_code != item['bike_parent'] or remote.external_product_id != item['bike_product_id']
            or not remote.is_variant or remote.push_pending or remote.sale_to_stock_factor != 1
            or await aliases_for(db, [card.id])):
        return None
    facts = (await product_links._facts(db, [card.id]))[card.id]
    if facts['eans'] or facts['manual_eans']:
        return None
    expected = product_links.axes([dict(name='Veľkosť', value=item['size']), dict(name='Farba', value=item['colour'])])
    try:
        actual = product_links.axes(facts['attributes'])
    except product_links.LinkError:
        return None
    if item.get('require_hub_axes') and actual.keys() != expected.keys():
        return None
    if any(normalized(expected.get(k, ''), '') != normalized(v, '') for k, v in actual.items()):
        return None
    return card.id


def _bike_only(content, page, detail, trek, bike, taken_names, claimed, references, excluded, targets=None):
    """Review a BIKETREK-only variant against a dated, independently checked variant export."""
    admin = Evidence(content)
    taken = admin.parents | {s.casefold() for s in admin.admin.quarantined_identifiers}
    titles, codes = defaultdict(set), defaultdict(list)
    for data in (trek, bike):
        for row in data[2]:
            record, brand, _, _, label = row
            codes[record.code.casefold()].append(row)
            if record.parent_code and record.parent_code != record.code:
                taken.add(record.parent_code.casefold())
            if label and detail.brand(brand) == 'Tilak':
                titles[_variant_key(label)].add(record.code.casefold())
    items = []
    for sku, title, ean, _ in page:
        key, ref = sku.casefold(), references.get(sku)
        if not ref or ean or not TILAK_SKU.fullmatch(sku):
            excluded[sku] = 'bikeProof'
            continue
        if key in taken or admin.codes[key] or len(codes[key]) != 1:
            excluded[sku] = 'bikeDuplicate'
            continue
        row = codes[key][0]
        record, maker, labels, conflict, name = row
        ident, model, colour, size = ref
        display = f'Tilak | {model} {size} {colour}'
        target = (targets or {}).get(sku)
        if conflict or detail.brand(maker) != 'Tilak' or any(detail.names.get(brand_key(s)) != 'tilak' for s in labels):
            excluded[sku] = 'bikeConflict'
            continue
        if (record.code != sku or record.external_id != ident
                or target and target != (record.parent_code, sku, ident)):
            excluded[sku] = 'bikeMismatch'
            continue
        if (True, record.external_id) in claimed:
            excluded[sku] = 'bikeId'
            continue
        if (not _tilak_remote(row, ref, target)
                or ' · ' not in name and normalized(sku[3:], '') != normalized(f'{model} {colour} {size}', '')
                or name.partition(' · ')[0] != title or not goods(display)
                or _words(display, 'Tilak') != _words(sku[3:], '') or not sku.endswith('-' + size.upper())):
            excluded[sku] = 'bikeProof'
            continue
        if _words(display, 'Tilak') in taken_names or titles[_variant_key(display)] - {key}:
            excluded[sku] = 'shopTitle'
            continue
        items.append(dict(code=sku, name=display, ean='', brand='Tilak', native_id=ident, offer_name=name,
                          bike_parent=record.parent_code, bike_product_id=record.external_product_id,
                          bike_variant_id=ident))
    return items


async def store_cards(db, source, page, supplier, detail, evidence, *, bike_only=False):
    targets = {}
    references = _references(evidence, targets)
    shop_id = await db.scalar(select(Shop.id).where(Shop.code == 'biketrek', Shop.is_active))
    if not shop_id:
        raise ValueError('Missing BIKETREK')
    reviewed = frozenset(targets[sku] for sku, _, ean, _ in page
                         if bike_only and supplier == 'tilak' and not ean and sku in targets
                         and targets[sku][1:] == (sku, references[sku][0]))
    bike = await asyncio.to_thread(shops._biketrek, shop_id, strict=True, reviewed_variants=reviewed)
    trek = await shops._xtrek(db)
    if not bike or not trek or trek[0] not in ('atomer_admin', 'atomer_combined'):
        raise ValueError('Incomplete shop evidence')
    claimed = {(variant, str(ident)) for variant, ident in await db.execute(
        select(ShopProduct.is_variant, ShopProduct.native_id).where(
            ShopProduct.shop_id == shop_id, ShopProduct.native_id.is_not(None)))}
    brand = BRANDS[supplier]
    existing = await db.execute(select(Product.brand, Product.name))
    names = {_words(title, brand) for maker, title in existing if not maker or detail.brand(maker) == brand}
    excluded = {}
    if bike_only:
        items = await asyncio.to_thread(_bike_only, source.content, page, detail, trek, bike, names, claimed,
                                        references, excluded, targets)
    else:
        items = await asyncio.to_thread(_verified, source.content, page, supplier, detail, trek, bike, names, claimed,
                                        references, excluded, targets)
    available = []
    for item in items:
        if 'hub_sku' in item:
            owner = await _owner(db, item, shop_id)
            if not owner:
                excluded[item['code']] = 'bikeOwner'
                continue
            item['product_id'] = owner
        available.append(item)
    return available, dict(admin=source.source_sha256, xtrek=trek[:2], biketrek=bike[:2]), excluded
