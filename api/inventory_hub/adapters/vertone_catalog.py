"""Vertone SK product and stock exports. Keep supplier codes and GTINs separate."""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import re

from lxml import etree

from inventory_hub.adapters.paul_lange_catalog import http_url
from inventory_hub.adapters.pl_feed_convert import _get_text
from inventory_hub.catalog_types import CatalogParameter, CatalogPrices, CatalogProduct
from inventory_hub.services.feed_mapping_source import MAX_RECORDS, xml_fields
from inventory_hub.services.product_identity import barcode_keys
from inventory_hub.supplier_prefix import canonical_supplier_sku, get_supplier_prefix


class Entries(list):
    def __init__(self):
        super().__init__()
        self.excluded = Counter()


def _rows(path, *, stock):
    tree = etree.parse(str(path), etree.XMLParser(resolve_entities=False, no_network=True,
                                                  load_dtd=False, remove_comments=True, remove_pis=True))
    root = tree.getroot()
    if tree.docinfo.doctype or root.tag != 'stock' or not 0 < len(root) <= MAX_RECORDS:
        raise ValueError('Invalid Vertone export')
    required = {'code', 'onStock', 'onStockSuppliers'}
    if not stock:
        required.update(('name', 'brand', 'NC', 'MOC_bez_DPH', 'vatRate'))
    rows, codes, gtins = [], Counter(), Counter()
    for item in root:
        tags = {node.tag for node in item}
        if (item.tag != 'stockitem' or len(tags) != len(item) or not required <= tags
                or any(len(node) for node in item if node.tag in required | {'EAN'})
                or stock and tags - required - {'EAN'}):
            raise ValueError('Unexpected Vertone record')
        code, ean = _get_text(item, 'code'), _get_text(item, 'EAN')
        key = next(iter(barcode_keys([ean])), None) if re.fullmatch(r'[0-9]{8}|[0-9]{12,14}', ean) else None
        codes[code.casefold()] += 1
        if key:
            gtins[key] += 1
        rows.append((item, code, ean, key))
    for item, code, ean, key in rows:
        reason = None
        if not code or not ean:
            reason = 'missing'
        elif not key or len(code) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in code):
            reason = 'invalid'
        elif codes[code.casefold()] != 1 or gtins[key] != 1:
            reason = 'duplicate'
        elif not stock and not (_get_text(item, 'name') and _get_text(item, 'brand')):
            reason = 'incomplete'
        yield item, code, ean, reason


def read_stock(path):
    for item, code, ean, reason in _rows(path, stock=True):
        raw = _get_text(item, 'onStock')
        error = None
        if reason:
            error = ('supplier_availability_duplicate_identity' if reason == 'duplicate'
                     else 'supplier_availability_invalid_identity')
        elif raw and not re.fullmatch(r'[0-9]{1,9}', raw):
            error = 'supplier_availability_invalid_quantity'
        # onStockSuppliers is upstream stock. It must not make an item orderable.
        yield code, raw, ean, error


def _prices(item):
    def net(tag):
        value = _get_text(item, tag)
        if not value:
            return None
        if item.find(tag).get('currency') != 'EUR' or not re.fullmatch(r'(?:[0-9]{1,9}|[0-9]{1,3}(?: [0-9]{3}){1,2})(?:[,.][0-9]{1,4})?', value):
            raise ValueError('Unsupported Vertone price or currency')
        return Decimal(value.replace(' ', '').replace(',', '.'))

    rate = _get_text(item, 'vatRate')
    if not re.fullmatch(r'[0-9]{1,2}(?:[,.][0-9]{1,2})?', rate):
        raise ValueError('Invalid Vertone VAT rate')
    vat, retail = Decimal(rate.replace(',', '.')), net('MOC_bez_DPH')
    gross = (retail * (1 + vat / 100)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP) if retail is not None else None
    return CatalogPrices(currency='EUR', purchase_net=net('NC'), retail_net=retail, retail_gross=gross,
                         vat_percent=vat, vat_source='feed')


def parse_catalog(path, supplier, cfg, feed_key='products'):
    prefix = get_supplier_prefix(cfg)
    result = Entries()
    for item, code, ean, reason in _rows(path, stock=False):
        if reason:
            result.excluded[reason] += 1
            continue
        prices = _prices(item)
        raw = _get_text(item, 'onStock')
        stock = Decimal(raw) if re.fullmatch(r'[0-9]{1,9}', raw) else None
        params = [CatalogParameter(name=node.get('name').strip(), value=node.text.strip())
                  for node in item.findall('parameters/parameter')
                  if (node.get('name') or '').strip() and (node.text or '').strip()]
        images = list(dict.fromkeys(url for node in item.findall('images/image') if (url := http_url(node.text))))
        xml = etree.tostring(item, encoding='unicode', with_tail=False)
        warnings = []
        if stock is None:
            warnings.append('supplier_stock_unverified')
        if prices.retail_gross is None:
            warnings.append('missing_retail_price')
        if not images:
            warnings.append('missing_images')
        product = CatalogProduct(
            supplier=supplier, feed_key=feed_key, code=code, eans=[ean],
            shop_code=canonical_supplier_sku(prefix, code), name=_get_text(item, 'name'),
            brand=_get_text(item, 'brand'), short_description=_get_text(item, 'shortDescription'),
            description=_get_text(item, 'description'), parameters=params, images=images,
            supplier_stock=stock, supplier_stock_raw=raw or None, prices=prices,
            supplier_available=stock > 0 if stock is not None else None, warnings=warnings,
            source_hash=hashlib.sha256(xml.encode()).hexdigest(),
        )
        result.append((product, {'xml': xml, 'fields': xml_fields(item)}))
    if not result:
        raise ValueError('No unambiguous Vertone products')
    return result
