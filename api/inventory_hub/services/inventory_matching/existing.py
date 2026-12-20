"""Title and variant proof for an existing, uniquely GTIN-matched stock card."""
import re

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
    base, _, generation = stem.rpartition(' ')
    if base and generation in ('1', '2', '3', '4', '5'):
        roman = ('i', 'ii', 'iii', 'iv', 'v')[int(generation)-1]
        title = re.sub('^' + re.escape(base + ' ' + roman) + r'(?=\s)', stem, title)
    parts = re.split(r'\s+[-–—]\s+', title)
    if len(parts) in (2, 3) and parts[0] == stem and parts[-1] == folded(sku):
        return True
    if not title.startswith(stem + ' '):
        return False
    leaf_size, _, color = title[len(stem)+1:].partition(' ')

    def compact(value):
        return re.sub(r'[ /-]', '', value)
    return _size(leaf_size) == size and bool(color) and compact(color) == compact(remote['color'])


def matches(card, offer):
    try:
        local = axes(card['attributes'])
        remote = axes([p.model_dump() for p in offer.variant_attributes])
    except LinkError:
        return False
    if any(local[k] != remote[k] for k in local.keys() & remote.keys()):
        return False
    title = normalized(card['name'], card['brand'])
    parent = normalized(offer.group_name or offer.name, offer.brand)
    if not title or not parent:
        return False
    if not remote:
        return (not local and not offer.group_code and offer.variant_relationship != 'explicit'
                and title == normalized(offer.name, offer.brand))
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
