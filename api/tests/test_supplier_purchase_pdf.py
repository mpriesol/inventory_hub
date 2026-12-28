"""Synthetic layouts only. No account data or actual invoices."""
import unittest
from decimal import Decimal
from unittest.mock import patch

from sqlalchemy import text

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from test_summit_trade_invoice import FIRST as SUMMIT, LAST as SUMMIT_END
from inventory_hub.adapters import adventure_menu_invoice, cyklo_zitny_invoice, gramino_invoice, husky_invoice, invoice_pdf, sloger_invoice
from inventory_hub.services import invoice_upload

SLOGER = """DODÁVATEĽ: Faktúra 1900000001
SLOGER, j.s.a.
IČ DPH: SK2120802464
Dátum vystavenia: 01. 10. 2026
Dátum splatnosti: 08. 10. 2026
Jedn. Jedn. Celkom s
Názov a popis položky Počet Jednotka cena DPH cena DPH
bez DPH s DPH
Sample (ID 700)
Prevedenie: L (ID 12, Kód produktu: 00- 3 ks 1.01 € 23 % 1.24 € 3.73 €
XL, EAN: 4000000000006) - Cena zahŕňa recyklačný poplatok 0.02 €
Item (ID 80, Kód produktu: 007, EAN: 4000000000013) 1 ks 2.00 € 19 % 2.38 € 2.38 €
Poštovné a balné 1 1.00 € 23 % 1.23 € 1.23 €
Dobierka 1 1.00 € 23 % 1.23 € 1.23 €
Zľava 1 -1.00 € 23 % -1.23 € -1.23 €
Spôsob dodania: Kuriérom Základ DPH Výška DPH
DPH 19% 2.00 € 0.38 €
DPH 23% 4.03 € 0.93 €
Celkom 6.03 € 1.31 €
Celková suma: 7.34 €
Uhradené: 7.34 €
Vystavil: SLOGER, j.s.a.
Strana 1/1"""

HUSKY = """F A K T Ú R A
Dodávateľ : HUSKY SK, s.r.o. Rada dokladov : 310
Poradové č. faktúry: 310990001
IČ DPH : SK2020449453
Dátum splatnosti : 7. 1. 2026
Dátum vyhotovenia dokladu : 1. 1. 2026
riadok Označenie Popis dodávky Zľava % J. cena bez DPH Celkom bez DPH Celkom s DPH
č. Množstvo MJ J. cena bez DPH C. cena bez DPH Zľava 1 Zľava 2 po zľave po zľave DPH % po zľave
Dodací list 123
1 CAM A-01 Example
4000000000006
3,00 ks 11,01 33,03 45 0 6,06 18,17 23 22,35
2 SLU OST-0001 Dopravné kurier
1,00 1,00 1,00 0 0 1,00 1,00 23 1,23
4,00 34,03 19,17 23,58
Celkom k úhrade EUR 23,58
Faktúra : 310990001 Strana: 1 / 2"""
HUSKY_END = """F A K T Ú R A
Variabilný symbol : 310990001
Základná sadzba 23 19,17 4,41 23,58
Faktúra : 310990001 Strana: 2 / 2"""

ZITNY = """CYKLO ŽITNÝ, s.r.o. FAKTURA - DAŇOVÝ DOKLAD č. 26FV0001
Variabilní symbol: 260001
DIČ: CZ27930009
Datum vystavení: 01.05.2026
Datum splatnosti: 02.05.2026
Označení dodávky Množství J.cena Sleva Cena %DPH DPH Celkem
Fakturujeme Vám zboží dle Vaší objednávky:
00.01:Model 2 ks 1,23 2,46 0% 0,00 2,46
Large
DPD kurýr - platba online 1 3,00 3,00 0% 0,00 3,00
kartou
Součet položek 5,46 0,00 5,46
CELKEM K ÚHRADĚ Částky jsou uvedeny v EUR 5,46
Dodání zboží je osvobozeno od DPH dle § 64 zákona o DPH.
Rekapitulace DPH v Kč: 139,00"""


GRAMINO = """Faktura - daňový doklad VF1-0000/2030
Gramino s.r.o.
IČO: 05769884, DIČ: CZ05769884
Vystaveno: 01.03.2030
Datum splatnosti: 08.03.2030
Označení dodávky Množství MJ Cena za MJ Sazba DPH Základ [€] DPH [€] Celkem [€]
Označení
Sample M
2,00 KS 1,3065 0,00 2,61 0,00 2,61
000-M
Před slevou: 2,01 4,02 0,00 4,02
DPD Pickup – výdejní místo 1,00 0,00 0,00 0,00 0,00 0,00
Před slevou: 0,00 0,00 0,00 0,00
Celkem: 2,61 0,00 2,61
Vytištěno systémem ABRA Flexi. Stránka 1"""
GRAMINO_END = """Faktura - daňový doklad VF1-0000/2030
Celkem před slevou: 4,02
Sleva dokladu [%]: 35,00
Kurz 25,0000 CZK za 1 € Celkem k úhradě 2,61
Zálohy 0,00
Zbývá uhradit [€] 2,61
Razítko a podpis
Vytištěno systémem ABRA Flexi. Stránka 2"""


ADVENTURE = """Faktura B2B EU FE990001
Adventure Menu s.r.o.
DIČ: CZ01632523
Vystaveno: 05.01.2026
Datum splatnosti: 19.01.2026
Označení dodávky Množství MJ Cena za MJ Sazba DPH Základ [€] DPH [€] Celkem [€]
Označení Počet balení Balení Expirace Šarže
Jedlo - 10ks (BOX)
10,00 ks/pcs 1,23 0,00 12,30 0,00 12,30
999/CZ 1,00 CT 00042
Vytiskl: API
Vytištěno systémem ABRA Flexi. Stránka 1"""
ADVENTURE_END = """Faktura B2B EU FE990001
Označení dodávky Množství MJ Cena za MJ Sazba DPH Základ [€] DPH [€] Celkem [€]
Označení Počet balení Balení
Dřevěný stojan CZ 1,00 ks/pcs 0,00 0,00 0,00 0,00 0,00
M016
GLS - Balíky 1,00 0,00 0,00 0,00 0,00 0,00
DOPRAVA
Faktura 1,00 0,00 0,00 0,00 0,00 0,00
PLATBA
Tyčinka 40g 40,00 KS 1,00 0,00 40,00 0,00 40,00
1234 1,00 box 12345
Zaokrouhleno 0,00 0,00 0,00 0,00
Celkem: 52,30 0,00 52,30
Kurz 25,0000 CZK za 1 € Celkem k úhradě 52,30
Zálohy 0,00
Registrace: Zbývá uhradit [€] 52,30
Vytištěno systémem ABRA Flexi. Stránka 2"""


class AdventureMenuTests(unittest.TestCase):
    def test_pieces_not_packages_and_services_in_middle(self):
        parse = adventure_menu_invoice.parse_pages
        invoice = parse([ADVENTURE, ADVENTURE_END])
        self.assertEqual(invoice.gross, Decimal('52.30'))
        self.assertEqual([r.line_type for r in invoice.lines], ['goods', 'sample', 'freight', 'fee', 'goods'])
        self.assertEqual([(r.sku, r.qty, r.ean) for r in invoice.receiving_lines],
                         [('999/CZ', 10, ''), ('1234', 40, '')])
        self.assertEqual(invoice.lines[0].source_facts['lot'], '00042')
        for old, new in [('CZ01632523', 'CZ00000000'), ('Stránka 2', 'Stránka 3'), ('FE990001', 'FE990002'),
                         ('10,00 ks', '1,00 ks'), ('PLATBA', '9999'), ('Zálohy 0,00', 'Zálohy 1,00'),
                         ('úhradě 52,30', 'úhradě 52,31'), ('[€] 52,30', '[€] 52,31'),
                         ('Celkem: 52,30', 'Celkem: 52,29'), ('Zaokrouhleno 0,00', 'Zaokrouhleno 0,01')]:
            with self.subTest(field=old), self.assertRaises(ValueError):
                parse([ADVENTURE, ADVENTURE_END.replace(old, new)] if old in ADVENTURE_END
                      else [ADVENTURE.replace(old, new), ADVENTURE_END])

    def test_optional_isdoc_must_match_print_and_catalogue_id_is_not_a_piece_ean(self):
        adapter = adventure_menu_invoice
        page = ADVENTURE.split('Vytiskl:')[0] + ADVENTURE_END[ADVENTURE_END.index('Zaokrouhleno'):]
        page = page.replace('52,30', '12,30').replace('Stránka 2', 'Stránka 1')
        xml = """<Invoice xmlns="http://isdoc.cz/namespace/2013">
<DocumentType>1</DocumentType><ID>FE990001</ID><IssueDate>2026-01-05</IssueDate>
<AccountingSupplierParty><Party><PartyIdentification><ID>01632523</ID></PartyIdentification></Party></AccountingSupplierParty>
<PaymentMeans><Payment><Details><PaymentDueDate>2026-01-19</PaymentDueDate></Details></Payment></PaymentMeans>
<LocalCurrencyCode>CZK</LocalCurrencyCode><ForeignCurrencyCode>EUR</ForeignCurrencyCode>
<LegalMonetaryTotal><TaxExclusiveAmountCurr>12.30</TaxExclusiveAmountCurr>
<TaxInclusiveAmountCurr>12.30</TaxInclusiveAmountCurr><PayableAmountCurr>12.30</PayableAmountCurr></LegalMonetaryTotal>
<InvoiceLines><InvoiceLine><InvoicedQuantity>10</InvoicedQuantity><UnitPrice>30.75</UnitPrice>
<LineExtensionAmountCurr>12.30</LineExtensionAmountCurr><LineExtensionAmountTaxInclusiveCurr>12.30</LineExtensionAmountTaxInclusiveCurr>
<LineExtensionTaxAmount>0</LineExtensionTaxAmount><Item><Description>Jedlo - 10ks (BOX)</Description>
<SellersItemIdentification><ID>999/CZ</ID></SellersItemIdentification>
<CatalogueItemIdentification><ID>4000000000006</ID></CatalogueItemIdentification></Item></InvoiceLine>
<InvoiceLine><LineExtensionAmountCurr>0</LineExtensionAmountCurr>
<LineExtensionAmountTaxInclusiveCurr>0</LineExtensionAmountTaxInclusiveCurr><LineExtensionTaxAmount>0</LineExtensionTaxAmount>
<Item><Description>Zaokrouhleno</Description><SellersItemIdentification><ID/></SellersItemIdentification></Item>
</InvoiceLine></InvoiceLines></Invoice>"""
        with patch('inventory_hub.adapters.purchase_pdf.PdfReader') as pdf, \
                patch('inventory_hub.adapters.invoice_isdoc.PdfReader') as embedded:
            pdf.return_value.is_encrypted = embedded.return_value.is_encrypted = False
            pdf.return_value.pages = embedded.return_value.pages = [pdf.return_value]
            pdf.return_value.extract_text.return_value = page
            embedded.return_value.attachments = {}
            self.assertEqual(adapter.parse_invoice_pdf(b'%PDF-fixture').lines[0].ean, '')
            embedded.return_value.attachments = {'invoice.isdoc': [xml.encode()]}
            result = adapter.parse_invoice_pdf(b'%PDF-fixture')
            row = result.lines[0]
            self.assertEqual((row.price, row.ean), (Decimal('1.23'), ''))
            self.assertEqual(row.source_facts['isdoc_catalogue_id'], '4000000000006')
            self.assertNotIn(b'4000000000006', result.csv_bytes())
            for old, new in [('999/CZ', '999'), ('2026-01-19', '2026-01-20'), ('EUR', 'CZK'),
                             ('>10<', '>1<'), ('4000000000006', '4000000000005'), ('>12.30<', '>12.29<')]:
                embedded.return_value.attachments = {'invoice.isdoc': [xml.replace(old, new).encode()]}
                with self.subTest(field=old), self.assertRaises(ValueError):
                    adapter.parse_invoice_pdf(b'%PDF-fixture')
            embedded.return_value.attachments = {'invoice.isdoc': [xml.encode(), xml.encode()]}
            with self.assertRaises(ValueError):
                adapter.parse_invoice_pdf(b'%PDF-fixture')


class PurchaseLayoutTests(unittest.TestCase):
    def reject_changes(self, parser, pages, changes):
        for old, new in changes:
            self.assertIn(old, pages[0])
            with self.subTest(field=old), self.assertRaises(ValueError):
                parser([pages[0].replace(old, new, 1), *pages[1:]])

    def test_gramino_eur_after_discount_and_reject_ambiguous_documents(self):
        parse = gramino_invoice.parse_pages
        pages = [GRAMINO, GRAMINO_END]
        invoice = parse(pages)
        self.assertEqual(invoice.gross, Decimal('2.61'))
        self.assertEqual(invoice.lines[1].line_type, 'freight')
        self.assertEqual([(r.sku, r.qty, r.price, r.unit_price_before_discount, r.discount_percent, r.ean)
                          for r in invoice.receiving_lines],
                         [('000-M', 2, Decimal('1.3065'), Decimal('2.01'), 35, '')])
        self.assertNotIn(b'DPD', invoice.csv_bytes())
        self.reject_changes(parse, pages, [
            ('CZ05769884', 'other'), ('Gramino', 'other'), ('000-M', ''), ('Stránka 1', 'Stránka 9'),
            ('2,00 KS', '1,00 KS'), ('1,3065', '1,3066'), ('1,3065 0,00', '1,3065 1,00'),
            ('DPD Pickup', 'Unknown'), ('Před slevou: 2,01', 'Před slevou: 2,02'),
            ('Celkem: 2,61', 'Celkem: 2,62'), ('Základ [€]', 'Základ [Kč]'),
            ('Sample M', 'Sample M\nExtra'), ('08.03.2030', '01.02.2030'),
        ])
        for old, new in [('VF1-0000', 'VF1-1234'), ('35,00', '36,00'), ('4,02', '3,00'),
                         ('uhradit [€]', 'uhradit [Kč]'), ('úhradě 2,61', 'úhradě 2,62'),
                         ('Zálohy 0,00', 'Zálohy 1,00')]:
            with self.subTest(field=old), self.assertRaises(ValueError):
                parse([GRAMINO, GRAMINO_END.replace(old, new)])
        for bad in ([GRAMINO], pages[::-1], [*pages, GRAMINO_END]):
            with self.assertRaises(ValueError):
                parse(bad)

    def test_gramino_without_discount_repeated_heading_and_inline_name(self):
        head = GRAMINO.split('Označení dodávky')[0]
        block = gramino_invoice.HEADING + '\nOznačení\nItem 2,00 KS 1,00 0,00 2,00 0,00 2,00\nCODE\n'
        first = head + block + 'Vytištěno systémem ABRA Flexi. Stránka 1'
        last = (head.splitlines()[0] + '\n' + block.replace('CODE', 'SECOND') + 'Celkem: 4,00 0,00 4,00\n'
                + 'Kurz ' + GRAMINO_END.split('Kurz ')[1].replace('2,61', '4,00'))
        invoice = gramino_invoice.parse_pages([first, last])
        self.assertEqual([r.sku for r in invoice.lines], ['CODE', 'SECOND'])
        self.assertIsNone(invoice.lines[0].discount_percent)
        self.assertEqual(invoice.lines[1].price, Decimal('1.00'))

    def test_sloger_variants_services_discounts_and_rate_rounding(self):
        parse = sloger_invoice.parse_pages
        invoice = parse([SLOGER])
        self.assertEqual(invoice.vat, Decimal('1.31'))
        self.assertEqual([(r.sku, r.ean) for r in invoice.receiving_lines],
                         [('00-XL', '4000000000006'), ('007', '4000000000013')])
        self.assertEqual(invoice.lines[0].title, 'Sample Prevedenie: L')
        self.assertEqual([r.line_type for r in invoice.lines[2:]], ['freight', 'fee', 'discount'])
        self.reject_changes(parse, [SLOGER], [('SK2120802464', 'other'), ('4000000000006', '4000000000005'),
            ('3 ks', '2 ks'), ('7.34', '7.35'), ('4.03', '4.04'), ('19% 2.00', '23% 2.00'),
            ('Dobierka', 'Misc'), ('1/1', '1/2'), ('08. 10.', '01. 09.')])

    def test_husky_multi_page_cost_from_discounted_line(self):
        pages = [HUSKY, HUSKY_END]
        parse = husky_invoice.parse_pages
        invoice = parse(pages)
        self.assertEqual([r.sku for r in invoice.receiving_lines], ['A-01'])
        self.assertEqual(invoice.lines[0].price, Decimal('6.0567'))
        self.assertEqual(invoice.lines[0].discount_percent, 45)
        self.assertEqual(invoice.lines[1].sku, '')
        self.reject_changes(parse, pages, [('310990001', '310990002'), ('4000000000006', '4000000000005'),
            ('CAM', 'XXX'), ('45 0', '45 5'), ('18,17', '18,18'), ('EUR', 'CZK'), ('4,00', '3,00')])
        with self.assertRaises(ValueError):
            parse([HUSKY])

    def test_cyklo_zitny_preserves_code_and_uses_eur(self):
        parse = cyklo_zitny_invoice.parse_pages
        invoice = parse([ZITNY])
        self.assertEqual(invoice.net, Decimal('5.46'))
        self.assertEqual([(r.sku, r.title, r.ean) for r in invoice.receiving_lines], [('00.01', 'Model Large', '')])
        self.reject_changes(parse, [ZITNY], [('260001', '260002'), ('2 ks', '1 ks'), ('EUR', 'CZK'),
            ('0%', '23%'), ('CZ27930009', 'other'), ('DPD', 'Unknown'), ('5,46', '6,46')])


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class PurchaseCompletionTests(InvoiceDatabaseCase):
    async def test_process_original_twice_preserves_history_payments_and_stock(self):
        async with self.sessions() as db:
            for code, pages in [('adventure-menu', [ADVENTURE, ADVENTURE_END]),
                                ('summit-trade', [SUMMIT, SUMMIT_END]),
                                ('sloger', [SLOGER]), ('husky', [HUSKY, HUSKY_END]),
                                ('cyklo-zitny', [ZITNY]), ('gramino', [GRAMINO, GRAMINO_END])]:
                adapter = invoice_pdf.PARSERS[code]
                invoice = adapter.parse_pages(pages)
                await db.execute(text('INSERT INTO suppliers(code,name) VALUES (:code,:code)'), {'code': code})
                with patch.dict(invoice_pdf.PARSERS):
                    del invoice_pdf.PARSERS[code]
                    original = await invoice_upload.upload(db, supplier_code=code, filename='original.pdf',
                        content=b'%PDF-fixture-' + code.encode(), historical_import=True,
                        invoice_number=invoice.number, gross_total=str(invoice.gross), gross_currency='EUR')
                identifier = original['id']
                await db.execute(text("""INSERT INTO invoice_payments(invoice_id, kind, amount, currency, actor)
                    VALUES (:id, 'payment', 0.50, 'EUR', 'fixture')"""), {'id': identifier})
                await db.commit()
                with patch.object(adapter, 'parse_invoice_pdf', return_value=invoice):
                    for _ in range(2):
                        result = await invoice_upload.reparse_supplier_pdf(db, identifier, actor='fixture')
                        self.assertEqual((result['id'], result['processing']['stored_lines']), (identifier, len(invoice.lines)))
                        self.assertTrue(result['processing']['receiving_ready'])
                self.assertEqual(await db.scalar(text('SELECT count(*) FROM invoice_files WHERE invoice_id=:id'),
                                                 {'id': identifier}), 1)
            self.assertEqual(await db.scalar(text('SELECT sum(amount) FROM invoice_payments')), Decimal('3.00'))
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM uploaded_invoices WHERE payment_assumed_unpaid')), 0)
        await self.assert_no_inventory_effects()
