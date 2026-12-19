"""Synthetic example of the Total Outdoor two-row, split-page format."""
from decimal import Decimal
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from inventory_hub.adapters import total_outdoor_invoice as adapter
from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceParseError
from inventory_hub.services import invoice_completeness as lists, invoice_upload
from inventory_hub.services.invoice_archive import InvoiceArchiveError

NUMBER = '111000222'
TOP = f"""D A Ň O V Ý   D O K L A D    FAKTURA {NUMBER}
Dodavatel : TotalOutdoor s.r.o
15000   Praha 5"""
TABLE = """řádek Označení Popis dodávky Země původu Hmotnost
č. Množství MJ Jednotková cena Celková cena Sleva % DPH % Celkem s DPH
Objednávka:"""
FOOTER = f"""Zpracováno systémem Helios Inuvio   Vystavil : test
HELIOS Orange Faktura : {NUMBER} Strana:"""
PAGES = [f"""{TOP}
DIČ: CZ26451875
Datum splatnosti    :  09.01.2026
Datum vystavení daňového dokladu : 02.01.2026    Variabilní symbol : {NUMBER}
{TABLE}
1 00ab-XL   Trail test; XL   CZ 0,15
{FOOTER} 1 / 3""",
         f"""{TOP}
{TABLE}
Trail Lab   3,00 ks  1,05 3,15 10,00 0 2,84
2 Dopravné-shipping CZ 0,00
Služby  1,00 ks  6,00  6,00  0  6,00
3 Doběrečné 0,00
Služby  1,00   1,20  1,20  0  1,20
5,00  10,35  10,04
{FOOTER} 2 / 3""",
         f"""{TOP}
Fakturace celkem   EUR 10,04
Plnění je osvobozeno od DPH dle §64
2006/112/ES test
VAT shall be payable by customer.
{FOOTER} 3 / 3"""]


def checklist(paid=10.04, kind='Faktúra'):
    book = Workbook()
    sheet = book.active
    sheet.append(['Faktúry'])
    sheet.append(['Číslo objednávky', 'Doklad', 'Dátum vytvorenia', 'Dátum splatnosti',
                  'Cena bez DPH', 'Cena s DPH', 'Uhradené', 'Zostatok', 'Mena', 'Stav'])
    sheet.append([NUMBER, kind, '02.01.2026', '09.01.2026', 10.04, 10.04, paid, 0, 'EUR', 'Uhradené'])
    target = BytesIO()
    book.save(target)
    return target.getvalue()


class TotalOutdoorTests(unittest.TestCase):
    def test_fragmented_row_fee_and_receiving(self):
        inv = adapter.parse_pages(PAGES)
        self.assertEqual([row.line_type for row in inv.lines], ['goods', 'freight', 'fee'])
        self.assertEqual(inv.lines[0].price, Decimal('0.9467'))
        self.assertEqual(inv.lines[0].sku, '00ab-XL')
        self.assertFalse(inv.lines[0].ean)
        self.assertEqual(inv.lines[0].source_facts['brand'], 'Trail Lab')
        self.assertEqual(inv.receiving_lines, inv.lines[:1])
        self.assertEqual(inv.gross, Decimal('10.04'))
        self.assertEqual(len(inv.csv_bytes().splitlines()), 2)

    def test_conflicts_and_missing_page(self):
        for old, new in (('CZ26451875', 'CZ10000000'), ('2 / 3', '3 / 3'), ('3,15', '3,14'),
                         ('10,00', '11,00'), ('2,84', '2,83'), ('5,00', '4,00'), ('10,35', '11,35'),
                         ('EUR', 'CZK'), ('09.01.2026', '09.01.2025'), ('3 Doběrečné', '4 Doběrečné'),
                         ('0 2,84', '21 2,84'), ('1 00ab-XL', '1'), ('EUR 10,04', 'EUR 10,05')):
            with self.subTest(old=old), self.assertRaises(InvoiceParseError):
                adapter.parse_pages([p.replace(old, new) for p in PAGES])
        with self.assertRaises(InvoiceParseError):
            adapter.parse_pages(PAGES[0:2])

    def test_checklist_requires_explicit_owner_and_correct_payment(self):
        for supplier in ('', 'another'):
            with self.assertRaises(InvoiceArchiveError):
                lists.parse('test.xlsx', checklist(), supplier)
        for data in (checklist(0), checklist(kind='Objednávka')):
            self.assertTrue(lists.parse('test.xlsx', data, 'total-outdoor')['rows'][0]['issue'])


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class TotalOutdoorDatabaseTests(InvoiceDatabaseCase):
    async def test_checklist_then_original_and_replay(self):
        cfg = self.data_root / 'suppliers' / 'total-outdoor' / 'config.json'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({'code': 'total-outdoor', 'name': 'Total Outdoor'}))
        request = lists.ChecklistRequest(supplier_code='total-outdoor', date_from='2026-01-01', date_to='2026-12-31',
                                         **lists.parse('test.xlsx', checklist(), 'total-outdoor'))
        async with self.sessions() as db:
            report = await lists.register_missing(db, request, 'test')
            await db.commit()
            self.assertEqual(len(report['created']), 1)
            with patch.object(adapter, 'parse_invoice_pdf', return_value=adapter.parse_pages(PAGES)):
                for retry in (False, True):
                    result = await invoice_upload.upload(db, supplier_code='total-outdoor', filename='example.pdf',
                                                         content=b'%PDF-1.6\nsynthetic\n%%EOF', historical_import=True)
                    self.assertEqual(result['id'], report['created'][0]['invoice_id'])
                    self.assertEqual(result['replayed'], retry)
                    self.assertEqual(result['processing']['status'], 'complete')
            self.assertEqual(len((await lists.compare(db, request))['found']), 1)
        self.assertEqual(await self.scalar("SELECT source_paid_amount FROM uploaded_invoices"), Decimal('10.04'))
        self.assertEqual(await self.scalar("SELECT count(*) FROM uploaded_invoice_lines"), 3)
        await self.assert_no_inventory_effects()

    async def test_b2b_proof_is_separate_from_pdf_and_never_reuses_a_code_across_brands(self):
        from sqlalchemy import text
        from inventory_hub.services import total_outdoor_evidence as service
        cfg = self.data_root / 'suppliers' / 'total-outdoor' / 'config.json'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({'code': 'total-outdoor', 'name': 'Total Outdoor'}))
        async with self.sessions() as db:
            with patch.object(adapter, 'parse_invoice_pdf', return_value=adapter.parse_pages(PAGES)):
                await invoice_upload.upload(db, supplier_code='total-outdoor', filename='example.pdf',
                    content=b'%PDF-1.6\nsynthetic\n%%EOF', historical_import=True)
            await db.execute(text("UPDATE products SET brand='Trail Lab' WHERE id=:id"), {'id':self.product_id})
            await db.execute(text("""
                INSERT INTO product_identifiers(product_id,value,identifier_type) VALUES (:id,'4000000000006','ean')
            """), {'id':self.product_id})
            await db.commit()
            raw = NUMBER + '\t4000000000006\t00ab-XL\tTrail test\tTrail Lab\t3\t2,84'
            async def preview(content):
                return await service.reconcile(db,service.Statement(year=2026,detail=content),'test')
            for mismatch in [raw.replace('2,84','2,85'), raw.replace('Trail Lab','Other'),
                             raw.replace('Trail test','Trail helmet'),raw+'\n'+raw,
                             raw+'\n'+raw.replace('4000000000006','4000000000013').replace('2,84','2,80')]:
                self.assertEqual((await preview(mismatch))['matched'], 0)
            details = await preview(raw)
            self.assertEqual(len(details['items']),1)
            self.assertEqual(details['matched'],1)
            self.assertFalse(await db.scalar(text("SELECT count(*) FROM uploaded_invoice_lines WHERE matched_product_id IS NOT NULL")))
            confirm = service.Statement(year=2026,detail=raw,confirmed=True,preview_hash=details['preview_hash'],codes=['00ab-XL'])
            with self.assertRaises(InvoiceArchiveError):
                await service.reconcile(db,confirm.model_copy(update={'codes':['different']}),'test')
            for replay in (False,True):
                result = await service.reconcile(db,confirm,'test')
                self.assertEqual((result['linked'],result['replayed']),(1,replay))
                await db.commit()
            line = (await db.execute(text("SELECT * FROM uploaded_invoice_lines WHERE line_number=1"))).first()
            self.assertEqual(line.matched_product_id, self.product_id)
            self.assertFalse(line.ean)
            self.assertEqual(line.raw_data['total_b2b']['ean'],'4000000000006')
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM product_identifiers WHERE value='00ab-XL'")),0)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM sync_log WHERE sync_type='total_outdoor_detail'")),1)
        await self.assert_no_inventory_effects()
