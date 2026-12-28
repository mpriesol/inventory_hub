from decimal import Decimal
import unittest

from inventory_hub.adapters.activent_invoice import parse_pages
from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceParseError


def sample():
    def row(category, description, sku, values):
        return f'{category:<12}{description:<24}{sku:<14}{values}'
    return '\n'.join([
        'Invoice 999999999', 'Document no.: 999999999   Due for payment: 12. 3. 2026',
        'Issue date: 1. 3. 2026', 'Supplier:                Customer:',
        'Activent 365 s.r.o.       Example customer', 'VAT no.: CZ03659496',
        row('Category', 'Description', 'PLU', 'Quantity   Basic Unit  Discount  Unit Price   VAT   Unit Price   Price Total'),
        'Price without VAT incl. VAT', row('Mat','Example mat','TEST A','2  6,00  10%  5,40  0%  5,40  10,80'),
        row('','Red','',''), row('Freight','Delivery','dopr.','1  4,00  4,00  0%  4,00  4,00'),
        'Total: 3   14,80', '0%    370,00   0,00    Total:   14,80  EUR', 'Issued by: Page 1 of 1',
    ])


class ActiventInvoiceTests(unittest.TestCase):
    def test_czech_shop_layout_checks_units_and_preserves_totals(self):
        page = """Faktura
999999999
Dodavatel: Activent 365 s.r.o.
DIČ: CZ03659496
Variabilní symbol: 999999999
Datum vystavení: 01.05.2024
Datum splatnosti: 15.05.2024
Kód Quantity Název produktu Cena/J bez DPH DPH% Celkem
Example bag Red
123456 2 Varianta:Red 6.395 12.79 0 (0%) 12.79
Původní cena bez DPH: 9
dopr. 1 Delivery 1 1 0 (0%) 1
Celkem 13,79 0,00 13,79
Celkem bez DPH: 13,79 €
0% 13,79 € 0,00 € 13,79 €
DPH: 0,00 €
Celkem s DPH: 13,79 €
Zaokrouhlení: 0,21 €
Celkem s DPH: 14,00 €"""
        parsed = parse_pages([page])
        self.assertEqual(parsed.gross, Decimal('14'))
        self.assertEqual(len(parsed.receiving_lines), 1)
        self.assertEqual(parsed.lines[0].price, Decimal('6.395'))
        conflict = parse_pages([page.replace('0,21', '0,00')])
        self.assertEqual(conflict.gross, Decimal('14.00'))
        self.assertTrue(conflict.source_facts['activent_totals']['conflict'])
        payable = page.replace('0,21', '0,00') + '\nK zaplacení 13,79 €'
        self.assertEqual(parse_pages([payable]).gross, Decimal('13.79'))
        with self.assertRaises(InvoiceParseError):
            parse_pages([payable.replace('K zaplacení 13,79', 'K zaplacení 13,80')])
        for bad in ['6.395', '13,79', 'CZ03659496', '14,00']:
            with self.assertRaises(InvoiceParseError):
                parse_pages([page.replace(bad, '0', 1)])

    def test_goods_and_freight(self):
        invoice = parse_pages([sample()])
        self.assertEqual(invoice.gross, Decimal('14.80'))
        self.assertEqual(len(invoice.lines), 2)
        line, = invoice.receiving_lines
        self.assertEqual((line.sku, line.title, line.price), ('TEST A', 'Example mat Red', Decimal('5.40')))

    def test_changing_identity_currency_or_totals_rejects_the_document(self):
        for old, new in [('CZ03659496','CZ00000000'), ('EUR','CZK'), ('Total: 3','Total: 2'),
                         ('10,80','20,80'), ('Page 1 of 1','Page 2 of 2'), ('0%  5,40','21%  5,40')]:
            with self.subTest(old=old), self.assertRaises(InvoiceParseError):
                parse_pages([sample().replace(old,new)])
