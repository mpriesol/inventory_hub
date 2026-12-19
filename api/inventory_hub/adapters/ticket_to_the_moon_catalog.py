"""Manufacturer's annual master data. An order form flag is not an available quantity."""
from decimal import Decimal
import hashlib
import json
import re
from zipfile import ZipFile

from openpyxl import load_workbook

from inventory_hub.catalog_types import CatalogParameter, CatalogPrices, CatalogProduct
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.supplier_prefix import canonical_supplier_sku, get_supplier_prefix

SUPPLIER = 'ticket-to-the-moon'
BRAND = 'Ticket to the Moon'
COLUMNS = {0: 'Product name (original) (X)', 1: 'Order Form 2026',
           2: 'Vendor product variant number (as on invoice)', 3: 'Vendor color name (X)',
           5: 'Size (X)', 10: 'Barcode number (X)', 17: 'Sales price (MSRP) (X)',
           18: 'Purchase and Sales price currency (X)'}


def require(ok):
    if not ok:
        raise ValueError('Invalid Ticket To The Moon master data')


def _rows(path):
    # The catalog cache uses an XML suffix even for binary downloads.
    require(path.stat().st_size <= 12 * 1024 * 1024)
    with path.open('rb') as raw:
        with ZipFile(raw) as z:
            require(len(z.infolist()) < 512 and sum(i.file_size for i in z.infolist()) < 40 * 1024 * 1024)
        raw.seek(0)
        book = load_workbook(raw, read_only=True, data_only=True, keep_links=False)
        try:
            require('2026' in book.sheetnames)
            rows = book['2026'].iter_rows(min_row=2, max_col=19, values_only=True)
            labels = next(rows, ())
            require(len(labels) == 19 and all(labels[i] == name for i, name in COLUMNS.items()))
            for n, row in enumerate(rows, 3):
                require(n <= 10000)
                if not any(row[i] for i in (0, 2, 10, 17)):
                    continue
                yield n, row
        finally:
            book.close()


def parse_catalog(path, supplier, cfg, feed_key='products'):
    require(supplier == SUPPLIER and feed_key == 'products')
    prefix = get_supplier_prefix(cfg)
    records, seen, barcodes = [], set(), set()
    for n, cells in _rows(path):
        title, listed, code, colour, _, size = cells[:6]
        require(isinstance(title, str) and title.strip() and isinstance(code, str)
                and re.fullmatch(r'TM[A-Z0-9._-]{1,75}', code) and code not in seen)
        upc = str(cells[10]).removesuffix('.0')
        gtin = ProductIdentifierService.gtin_key(upc)
        require(re.fullmatch(r'\d{12,13}', upc) and gtin and gtin not in barcodes and cells[18] == 'EUR')
        seen.add(code)
        barcodes.add(gtin)
        axes = []
        for label, value in (('Farba', colour), ('Veľkosť', size)):
            if value and str(value).strip().lower() not in ('-', 'unisize'):
                require(isinstance(value, str) and len(value) <= 100 and not value.startswith('#'))
                axes.append(CatalogParameter(name=label, value=value.strip()))
        # No VAT basis or purchase column is certified here. Preserve the printed
        # MSRP only as a raw field, not a Hub price or a cost.
        msrp = str(cells[17]).replace(',', '.') if cells[17] is not None else ''
        require(not msrp or re.fullmatch(r'\d{1,7}(?:\.\d{1,4})?', msrp) and Decimal(msrp) > 0)
        name = ' '.join((title.strip(), *(a.value for a in axes)))
        fields = {label: str(cells[i]) if cells[i] is not None else '' for i, label in COLUMNS.items()}
        fields[COLUMNS[10]] = upc
        identity = {'master': '2026', 'variant': code, 'barcode': upc,
                    'order_form': 'yes' if listed is True else 'unconfirmed', 'model': title.strip()}
        digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
        record = CatalogProduct(
            supplier=supplier, feed_key=feed_key, code=code, shop_code=canonical_supplier_sku(prefix, code),
            brand=BRAND, manufacturer_code=code, name=name, eans=[upc], variant_attributes=axes,
            metadata=identity, prices=CatalogPrices(currency='EUR'), source_hash=digest,
            warnings=['supplier_stock_unverified', 'missing_retail_price', 'missing_images'])
        records.append((record, {'sheet': '2026', 'row': n, 'fields': fields}))
    require(records)
    return records


def confirmed_variant(source):
    meta = source.get('metadata') or {}
    code = source.get('code')
    if (source.get('supplier') == SUPPLIER and source.get('feed_key') == 'products'
            and source.get('brand') == BRAND and meta.get('master') == '2026'
            and meta.get('variant') == code == source.get('manufacturer_code')
            and re.fullmatch(r'TM[A-Z0-9._-]{1,75}', code or '') and meta.get('model')
            and source.get('eans') == [meta.get('barcode')]
            and ProductIdentifierService.gtin_key(meta.get('barcode'))):
        return meta
    return None
