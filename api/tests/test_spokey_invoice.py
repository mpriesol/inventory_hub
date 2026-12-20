import unittest
from decimal import Decimal
from unittest.mock import patch

from inventory_hub.adapters import invoice_pdf, spokey_invoice
from inventory_hub.services.invoice_archive import _archive_parsed_document


HEADER = """FAKTÚRA číslo 649900001
Dodávateľ: IČO: 27860345 IČ DPH: CZ27860345
Sídlo: Spokey s.r.o., test
Dátum vystavenia: 01.03.2030
Splatnosť: 20.03.2030
Spôsob platby: Cash on deliv.
Fakturovať: bez DPH
Zoznam objednávok: 123000001
"""
LINES = """Kód Názov produktu PočetCena/jed. Zľava% Základ Celkom
K00001 TEST Lopta 2 3.10 35 6.20 6.20
Colná sadzba: 0000
S000002 Svetlo modré1 0.21 0 0.21 0.21
Recycling fee - Test (0.01 EUR / PCE)
Colná sadzba: 0001
Recycling fee Recycling fee 1 0.01 0 0.01 0.01
"""
TOTALS = """Celková hodnota faktúry v EUR: 6.40
Zálohovo zaplatené: 0.00
Celkom k úhrade: 6.40
"""
END = "I6 (c) test"


class SpokeyTests(unittest.TestCase):
    def test_two_pages_and_totals_only_last_sheet(self):
        parts = [HEADER.replace('649900001', f'649900001 ({i}/2)') + body + END
                 for i, body in enumerate((LINES, TOTALS), 1)]
        invoice = spokey_invoice.parse_pages(parts)
        metadata, lines = _archive_parsed_document('spokey', invoice)
        self.assertEqual((invoice.net, invoice.gross), (Decimal('6.42'), Decimal('6.40')))
        self.assertEqual(metadata['document_facts']['cash_rounding'], '-0.02')
        self.assertEqual(lines[-1]['source_facts']['line_type'], 'fee')
        self.assertEqual([x.sku for x in invoice.receiving_lines], ['K00001', 'S000002'])
        self.assertEqual(invoice.lines[1].title, 'Svetlo modré')
        self.assertEqual(invoice.lines[0].discount_percent, 35)
        self.assertNotIn(b'Recycling', invoice.csv_bytes())
        self.assertIn('spokey', invoice_pdf.COMPLETABLE_PDFS)
        with patch.object(spokey_invoice, 'parse_invoice_pdf', return_value=invoice):
            self.assertIs(invoice_pdf.parse_document('spokey', '.pdf', b'x'), invoice)
        for invalid in [parts[:1], parts[::-1], parts+parts, [parts[0], parts[1].replace('123000001', '333')]]:
            with self.assertRaises(ValueError):
                spokey_invoice.parse_pages(invalid)

    def test_exact_bank_total_and_fail_closed(self):
        page = HEADER + LINES + TOTALS + END
        transfer = page.replace('Cash on deliv.', 'Bank transfer').replace('6.40', '6.42')
        self.assertEqual(spokey_invoice.parse_pages([transfer]).gross, Decimal('6.42'))
        for source, value in [('Cash on deliv.', 'Bank transfer'), ('CZ27860345', 'CZ00000000'),
                              ('6.40', '6.45'), ('EUR:', 'CZK:'), ('bez DPH', 's DPH'),
                              (' 2 3.10', ' 3 3.10'), ('Colná sadzba:', 'unknown'),
                              ('K00001', '???'), ('20.03.2030', '01.01.2030')]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                spokey_invoice.parse_pages([page.replace(source, value)])
