"""Synthetic source layouts, no original documents or customer data."""
import unittest
from decimal import Decimal
from inventory_hub.adapters import vertone_invoice as vertone, warmpeace_invoice as warmpeace
from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceParseError
from inventory_hub.services.invoice_archive import _archive_parsed_document

DATES = 'Datum vystavení: 01.01.2026\nDatum splatnosti: 02.01.2026'
HEADER = 'Označení dodávky    Množství J.cena Sleva Cena %DPH DPH Celkem'
VERTONE = f"""VERTONE s.r.o.    FAKTURA - DAŇOVÝ DOKLAD č. 999000111
DIČ: CZ09568719   Variabilní symbol: 999000111
{DATES}
{HEADER}
Fakturujeme Vám zboží dle Vaší objednávky: 11111111, 22222222
  TEST    2 ks   5,00   10,00   0%  0,00   10,00
  velký
  SAMPLE    1 pár  1,00   1,00  0%  0,00   1,00
  použitý vzorek
  .DPD na adresu VOC SK     1   3,00  3,00  0%   0,00   3,00
  Součet položek   14,00   0,00   14,00
  CELKEM K ÚHRADĚ   Částky jsou uvedeny v  EUR   14,00
  Rekapitulace DPH v Kč:"""
WP_HEADER = """ # EAN           Pol. cel.    Ref.č.   Popis zboží    Počet Cena/ks Sleva Cena
                 sazebníku                                                celkem"""
WARMPEACE = f"""FAKTURA č. 999000222
Pavel Habětín s.r.o.  DIČ: CZ26432315
{DATES}
{WP_HEADER}
 2.4000000000006  12345678    0001     TEST SIZE S  2,00    10,30    2,00  20,19
                                       green
 1.4000000000013  12345678    0001     TEST SIZE M  1,00    10,30    2,00  10,09
 3.                           GLS      DOPRAVA - GLS  1,00  4,00  0,00  4,00
                              Z1
 Cena celkem: 34,28 EUR
 - Zaplacená záloha: 0,00 EUR
 Celkem k úhradě: 34,28 EUR
 Reverse charge
FVZG0205.FR3 / test    Page 1 / 1  of invoice no. 999000222"""


class OutdoorInvoiceTests(unittest.TestCase):
    def test_vertone_without_identifiers(self):
        for pages in ([VERTONE], [VERTONE.split('Rekapitulace')[0], HEADER +
                       '\nRekapitulace DPH v Kč:\nStrana 2 dokladu 999000111']):
            inv = vertone.parse_pages(pages)
            self.assertEqual(inv.lines[0].title, 'TEST velký')
            self.assertEqual([l.line_type for l in inv.lines], ['goods', 'sample', 'freight'])
            self.assertFalse(inv.receiving_lines)
            _, lines = _archive_parsed_document('vertone', inv)
            self.assertTrue(all(not row['supplier_sku'] and not row['ean'] for row in lines))
            self.assertEqual(lines[-1]['source_facts']['line_type'], 'freight')

    def test_warmpeace_discount_and_non_unique_reference(self):
        for pages in ([WARMPEACE], [WARMPEACE.split(' Cena celkem:')[0] +
                       'FVZG0205.FR3 / test   Page 1 / 2 of invoice no. 999000222',
                       WP_HEADER + '\n Cena celkem:' + WARMPEACE.split(' Cena celkem:')[1].replace('1 / 1', '2 / 2')]):
            inv = warmpeace.parse_pages(pages)
            self.assertEqual([r.number for r in inv.receiving_lines], [2, 1])
            self.assertEqual(inv.lines[0].price, Decimal('10.0950'))
            self.assertEqual(inv.lines[0].title, 'TEST SIZE S green')
            self.assertEqual(inv.lines[-1].source_facts, {'reference': 'GLS Z1'})
            self.assertFalse(any(row.sku for row in inv.lines))
            self.assertIn(b'4000000000006', inv.csv_bytes())
            self.assertNotIn(b'GLS', inv.csv_bytes())

    def test_warmpeace_without_discount_column(self):
        page = WARMPEACE.replace('Sleva ', '').replace('2,00  20,19', '20,60').replace(
            '2,00  10,09', '10,30').replace('0,00  4,00', '4,00').replace('34,28', '34,90')
        parsed = warmpeace.parse_pages([page])
        self.assertEqual(parsed.gross, Decimal('34.90'))
        self.assertEqual(parsed.lines[0].discount_percent, 0)
        self.assertEqual(len(parsed.receiving_lines), 2)
        with self.assertRaises(InvoiceParseError):
            warmpeace.parse_pages([page.replace('Cena/ks Cena', 'Cena/ks Sleva Cena')])

    def test_incomplete_or_conflicting_data(self):
        for parser, source, changes in (
            (vertone, VERTONE, [('0%', '2%'), ('EUR', 'CZK'), ('CZ09568719', 'CZ00000000'),
                                ('14,00', '13,99'), ('2 ks', '2'), ('5,00', '4,99'), ('1 pár', '1 pár 10%')]),
            (warmpeace, WARMPEACE, [('1 / 1', '1 / 2'), ('4000000000013', '4000000000012'),
                                    ('20,19', '20,18'), ('1.400', '2.400'), ('2,00  20', '1,00  20'),
                                    ('0,00 EUR', '1,00 EUR'), ('Reverse charge', 'VAT'), ('EUR', 'CZK')]),
        ):
            for old, new in changes:
                with self.subTest(old=old), self.assertRaises(InvoiceParseError):
                    parser.parse_pages([source.replace(old, new)])
            with self.assertRaises(InvoiceParseError):
                parser.parse_invoice_pdf(b'%PDF-broken')
