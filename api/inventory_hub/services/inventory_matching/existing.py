"""Title and variant proof for an existing, uniquely GTIN-matched stock card."""
import re

from inventory_hub.adapters import ticket_to_the_moon_catalog as moon
from inventory_hub.services.product_links import axes, folded, LinkError
from .evidence import normalized


def _size(label):
    match = re.fullmatch(r'(x{2,5})l', label)
    return f'{len(match[1])}xl' if match else label


def _northfinder(name, sku, offer, remote):
    # Older cards use either "model size colour" or "model – ... – article".
    # Never infer the model from a shared substring, or size just from the GTIN.
    if set(remote) != {'size', 'color'}:
        return False
    model = re.search(r'(?:^|\s)([A-Z][A-Z0-9]{2,}(?: [0-9]+)?)$', offer.name.strip())
    article = re.fullmatch(r'\d+-(\d{3,4})-\d+', offer.code)
    if not model or not article:
        return False
    actual = re.fullmatch(r'(?:(?:nf|nor)-)?[a-z]{2,5}-\d{3,8}[a-z]{1,8}-'
                          + article[1] + r'-?([a-z0-9]+)', folded(sku))
    size = _size(remote['size'])
    # Some cards carry the complete supplier variant reference, including its
    # size ID, instead of a manufacturer article followed by a printed size.
    encoded = folded(sku) == 'nf-' + folded(offer.code)
    if not encoded and (not actual or _size(actual[1]) != size):
        return False
    title = re.sub(r'^northfinder(?:\s*\|)?\s+', '', folded(name))
    stem = folded(model[1])
    # The generation is part of the name even if the shop uses Roman numerals.
    generation = re.fullmatch(r'([a-z]{3,}) ?([1-5])', stem)
    if generation:
        base, digit = generation.groups()
        roman = ('i', 'ii', 'iii', 'iv', 'v')[int(digit)-1]
        title = re.sub(rf'^{base} (?:{roman}|{digit})(?=\s)', stem, title)
    parts = re.split(r'\s+[-–—]\s+', title)
    if len(parts) in (2, 3) and parts[0] == stem and parts[-1] == folded(sku):
        return True
    if not title.startswith(stem + ' '):
        return False
    leaf_size, _, color = title[len(stem)+1:].partition(' ')

    def compact(value):
        return re.sub(r'[ /-]', '', value)
    return _size(leaf_size) == size and bool(color) and compact(color) == compact(remote['color'])


def _listed_model(card, offer, title, local):
    """Match a labelled model, never a partial name or just a supplier code."""
    code = offer.code
    sku = card['sku']
    if not code or (sku != code and not sku.endswith('-' + code)):
        return False
    if offer.supplier == 'spokey' and folded(offer.brand) == 'spokey' and not local:
        # The B2B title has an uppercase model followed by a Czech product type.
        # Keep every number and qualifier, e.g. AIR BED BIG is not AIR BED.
        label = re.match(r'^Spokey ([A-Z0-9][A-Z0-9-]*(?: [A-Z0-9-]+)*)(?: [*])? [A-ZÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ][a-záčďéěíňóřšťúůýž]+\b',
                         offer.name)
        return bool(label and re.fullmatch(r'K[0-9]{5,7}', code)
                    and title == normalized(label[1], ''))
    if offer.supplier == 'vertone' and folded(offer.brand) == 'petzl':
        # Vertone includes the type before the brand and may print axes inline.
        text = folded(offer.name)
        if text.count(' petzl ') != 1:
            return False
        model, *parts = re.split(r' (farba|velkost) ', text.split(' petzl ')[1])
        if title != normalized(model, ''):
            return False
        printed = axes([dict(name=k, value=v) for k, v in zip(parts[::2], parts[1::2])])
        return printed == local
    return False


def matches(card, offer):
    try:
        local = axes(card['attributes'])
        remote = axes([p.model_dump() for p in offer.variant_attributes])
    except LinkError:
        return False
    if any(local[k] != remote[k] for k in local.keys() & remote.keys()):
        return False
    name = folded(card['name'])
    # Some existing cards repeat their own full SKU after a typographical dash.
    # Only remove it when it also equals this exact variant's reference.
    if card['sku'] == offer.code or card['sku'].endswith('-' + offer.code):
        name = name.removesuffix(' – ' + folded(card['sku']))
    title = normalized(name, card['brand'])
    parent = normalized(offer.group_name or offer.name, offer.brand)
    if not title or not parent:
        return False
    if offer.supplier == moon.SUPPLIER:
        meta = moon.confirmed_variant(offer.model_dump())
        if meta and card['sku'] in (offer.code, 'TM-' + offer.code) and not local.keys() - remote.keys():
            if title.removeprefix('tttm ') in {parent, normalized(meta['model'], '')}:
                return True
    if not remote:
        if offer.group_code or offer.variant_relationship == 'explicit':
            return False
        if not local and title == normalized(offer.name, offer.brand):
            return True
        try:
            return _listed_model(card, offer, title, local)
        except LinkError:
            return False
    if local.keys() - remote.keys():
        return False
    if local == remote and title in {parent, normalized(offer.name, offer.brand)}:
        return True
    # A legacy shop may store the axes only in the full title. Check whole
    # values in both customary orders. Never use a partial word as an axis.
    if remote.keys() <= {'size', 'color'}:
        for keys in (('size', 'color'), ('color', 'size')):
            suffix = ' '.join(normalized(remote[k], '') for k in keys if k in remote)
            if suffix and title == f'{parent} {suffix}':
                return True
    return (offer.supplier == 'northfinder' and folded(offer.brand) == 'northfinder'
            and _northfinder(card['name'], card['sku'], offer, remote))
