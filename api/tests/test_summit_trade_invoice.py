"""Synthetic Summit Trade layouts without customer or order data."""
import unittest
from decimal import Decimal

from inventory_hub.adapters.summit_trade_invoice import parse_pages


PAGE = """FAKTURA - DAŇOVÝ DOKLAD Číslo faktury: 2500001
Číslo prodejní objednávky: 10000
Číslo dodacího listu: ABC123
Strana: 1 / 2"""
FIRST = PAGE + """
SUMMIT TRADE, s.r.o.
DIČ: CZ29400015
Forma úhrady: Platba dobírkou Datum vystavení: 3. 4. 2026
Datum splatnosti: 10. 4. 2026
Označení dodávky Množství DPH bez DPH Sleva DPH DPH
Example Pair 1 Pár 10.00 20.00 % 8.00 8.00
EAN: 4000000000006
Example Size 10 2 ks 2.00 2.00 4.00
-20cm
EAN: 4000000000013B
Example Yellow 1 ks 2.00 2.00 2.00
EAN: 4000000000013Y
Dopravné (3,00 €) 1 ks 3.00 3.00 3.00
Doprava: Dobírka 1 ks 1.00 1.00 1.00"""
FINAL = PAGE.replace('1 / 2', '2 / 2')
TOTAL = 'QR platba Celkem včetně DPH (EUR): 18.00\nNEPLATIT!'
RECAP = """Daňová rekapitulace (EUR)
DPH % Základ DPH Částka DPH Celkem
0 18.00 0.00 18.00
21% Dodání zboží osvobozené od daně podle §64 zákona o DPH."""
LAST = '\n'.join((FINAL, TOTAL, RECAP))


class SummitTradeTests(unittest.TestCase):
    def test_receiving_keeps_pair_and_variants_and_excludes_costs(self):
        doc = parse_pages([FIRST, LAST])
        self.assertEqual((doc.number, str(doc.issue_date), str(doc.due_date)), ('2500001', '2026-04-03', '2026-04-10'))
        self.assertEqual((doc.net, doc.vat, doc.gross), (18, 0, 18))
        pair, blue, yellow = doc.receiving_lines
        self.assertEqual((pair.unit, pair.qty, pair.price, pair.ean), ('Pár', 1, Decimal('8'), '4000000000006'))
        self.assertEqual((blue.title, blue.sku, yellow.sku), ('Example Size 10-20cm', '4000000000013B', '4000000000013Y'))
        self.assertEqual((blue.ean, yellow.ean), ('', ''))
        self.assertEqual([r.line_type for r in doc.lines[-2:]], ['freight', 'fee'])
        self.assertEqual(doc.csv_bytes().count(b'\n'), 4)
        moved = parse_pages([FIRST + '\n' + TOTAL, FINAL + '\n' + RECAP])
        self.assertEqual(doc.fingerprint(), moved.fingerprint())

    def test_rejects_mixed_pages_invalid_identifiers_financial_errors_and_unknown_charges(self):
        for before, after in [('CZ29400015', 'other'), ('4000000000006', '4000000000005'),
                              ('10. 4. 2026', '1. 4. 2026'), ('20.00 %', '19.99 %X'), ('2 ks', '3 ks'),
                              ('Dopravné', 'Iné'), ('2.00 4.00', '2.00 4.01'), ('Doprava: Dobírka', 'Fee')]:
            with self.subTest(field=before), self.assertRaises(ValueError):
                parse_pages([FIRST.replace(before, after), LAST])
        for last in [LAST.replace('2500001', '2500002'), LAST.replace('ABC123', 'ABC999'),
                     LAST.replace('2 / 2', '1 / 2'), LAST.replace('EUR', 'CZK'),
                     LAST.replace('18.00', '19.00'), LAST.replace('0.00', '0.01'), LAST + '\nEAN: 4000000000006']:
            with self.subTest(last=last), self.assertRaises(ValueError):
                parse_pages([FIRST, last])
        with self.assertRaises(ValueError):
            parse_pages([FIRST])
