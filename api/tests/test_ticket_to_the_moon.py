"""Synthetic originals only. Do not copy private commercial documents into fixtures."""
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from openpyxl import Workbook

from inventory_hub.adapters import ticket_to_the_moon_catalog as moon
from inventory_hub.adapters.ticket_to_the_moon_invoice import parse_pages
from inventory_hub.services.inventory_matching.plan import compatible
from inventory_hub.services.manufacturer_references import native_manufacturer_item


def workbook(duplicate=False):
    book = Workbook()
    sheet = book.active
    sheet.title = '2026'
    sheet.append(['Masterdata'])
    sheet.append([moon.COLUMNS.get(i) for i in range(19)])
    for i, barcode in enumerate(['4000000000006', '4000000000013']):
        row = ['Mat Hammock', not i, 'TMTEST' + str(i), 'Blue', None, 'unisize'] + [None] * 13
        row[10], row[17], row[18] = '4000000000006' if duplicate else barcode, 14, 'EUR'
        sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    return stream


HEADER = """TICKET TO THE MOON GmbH
VAT: DE340315680
"""
FIRST = """Invoice INV/2026/00002
Invoice Date Due Date 07/03/2026
06/03/2026
"""
BODY = """DESCRIPTION QUANTITY PRICE DISC.% TAXES
[TMTEST0] Mat 2.00 Unit(s) Indonesia 10.000 25.000 i. g. L. 0% 15.00 €
"""
END = """Untaxed Amount 17.50 €
Tax 0.00 €
Total 17.50 €
tax free intracommunity delivery
"""
DELIVERY = 'Delivery Costs EU 1 Unit(s) 2.500 0.000 i. g. L. 0% 2.50 €\n'


class MoonTests(unittest.TestCase):
    def test_originals(self):
        page = HEADER + FIRST + BODY + DELIVERY + END + 'Page: 1 / 1'
        result = parse_pages([page])
        self.assertEqual((str(result.issue_date), str(result.due_date)), ('2026-06-03', '2026-07-03'))
        self.assertEqual((result.net, result.lines[0].price), (Decimal('17.50'), Decimal('7.50')))
        self.assertEqual([x.sku for x in result.receiving_lines], ['TMTEST0'])
        for before, after in [('DE340315680', 'other'), ('Page: 1', 'Page: 2'), ('15.00 €', '13.50 €'),
                              ('Tax 0.00', 'Tax 0.01'), ('17.50', '16.50'), ('Delivery Costs EU', 'Unknown')]:
            with self.subTest(before=before), self.assertRaises(ValueError):
                parse_pages([page.replace(before, after)])

    def test_old_wrapped_two_pages(self):
        start = 'Invoice INV202500001\nInvoice Date: Due Date:\n06/22/2025 07/22/2025\n'
        heading = 'DESCRIPTION QUANTITY PRICE TAXES\n'
        item = '[TMTEST0] Mat 2 7.500 i. g. L. 15.00 €\nBlue Unit(s) 0%\n'
        sample = '[TMTEST1] Sample 1 Unit(s) 0.000 i. g. L. 0% 0.00 €\n'
        result = parse_pages([HEADER + start + heading + item + 'Bank details:\nPage: 1 / 2',
                              HEADER + heading + sample + DELIVERY.replace(' 0.000', '') + END + 'Page: 2 / 2'])
        self.assertEqual([x.line_type for x in result.lines], ['goods', 'sample', 'freight'])
        self.assertEqual([x.title for x in result.receiving_lines], ['Mat Blue'])

    def test_master_variants_and_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cached.xml'
            path.write_bytes(workbook().read())
            cfg = {'product_code_prefix': 'TM-'}
            (offer, _), (other, _) = moon.parse_catalog(path, moon.SUPPLIER, cfg)
            self.assertIsNone(offer.supplier_stock)
            self.assertIsNone(offer.supplier_available)
            self.assertTrue(compatible('TTTM | Mat Hammock', moon.BRAND, 'TMTEST0', offer))
            self.assertFalse(compatible('TTTM | Mat Hammock Red', moon.BRAND, 'TMTEST0', offer))
            self.assertFalse(compatible('TTTM | Mat Hammock', moon.BRAND, 'TMTEST1', offer))
            self.assertEqual(native_manufacturer_item(offer.model_dump())['source_code'], 'TMTEST0')
            self.assertIsNone(native_manufacturer_item(other.model_dump()))
            self.assertIsNone(native_manufacturer_item(dict(offer.model_dump(), eans=['4000000000013'])))
            path.write_bytes(workbook(True).read())
            with self.assertRaises(ValueError):
                moon.parse_catalog(path, moon.SUPPLIER, cfg)
