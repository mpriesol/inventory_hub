from decimal import Decimal
import unittest

from inventory_hub.adapters.vavrys_invoice import InvoiceParseError, czech_lines, parse_invoice_text


class VavrysOriginalLayouts(unittest.TestCase):
    def test_slovak_page_break_between_matching_sku_blocks(self):
        value = """VAVRYS SK s.r.o.
Variabilný symbol: 90001
Dátum vystavenia: 01.01.2026
Dátum splatnosti: 15.01.2026
P123
Test article
231 10,00ks 10,00
… pokračovanie na druhej strane Okamih tlačeOkamih vystavenia
1.1.26 12:00:00 1.1.26 12:00:00
Zpracováno:
Informačním systémem Benefit 2000+
Pokračovanie faktúry 90001 List: 2
P123
UNI
1
cena
10,00
Cena s DPH
12,30
Počet položiek: 1
Základná sadzba dane 23 10,00 2,30 12,30
12,30Celkom za faktúru zaokrúhlené EUR"""
        self.assertEqual(parse_invoice_text(value).gross, Decimal("12.30"))
        with self.assertRaises(InvoiceParseError):
            parse_invoice_text(value.replace("90001 List:", "90002 List:"))

    def test_czech_postage_validates_both_amounts_and_preserves_no_sku(self):
        value = "000000004 ks1 6,00\nPoštovné EUR\nCelke\n1\nCena\n6,00"
        charge, = czech_lines(value)
        self.assertEqual((charge.sku, charge.gross), ("", Decimal("6.00")))
        with self.assertRaises(InvoiceParseError):
            czech_lines(value.replace("ks1 6,00", "ks1 7,00"))
