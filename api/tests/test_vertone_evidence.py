"""Printed originals take precedence over unsupported or mismatched attachments."""
import json
import unittest
from unittest.mock import patch
from decimal import Decimal

from sqlalchemy import text
from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from test_outdoor_invoices import VERTONE, WARMPEACE
from inventory_hub.adapters import vertone_invoice as vi, warmpeace_invoice as wp
from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceParseError
from inventory_hub.services import invoice_archive, invoice_upload


def xml():
    head = """<Invoice xmlns="http://isdoc.cz/namespace/2013">
    <DocumentType>1</DocumentType><ID>999000111</ID><IssueDate>2026-01-01</IssueDate>
    <ForeignCurrencyCode>EUR</ForeignCurrencyCode>
    <AccountingSupplierParty><Party><PartyIdentification><ID>09568719</ID></PartyIdentification></Party></AccountingSupplierParty>
    <PaymentMeans><Payment><Details><PaymentDueDate>2026-01-02</PaymentDueDate>
    <VariableSymbol>999000111</VariableSymbol></Details></Payment></PaymentMeans>
    <LegalMonetaryTotal><TaxExclusiveAmountCurr>14</TaxExclusiveAmountCurr>
    <TaxInclusiveAmountCurr>14</TaxInclusiveAmountCurr><PayableAmountCurr>14</PayableAmountCurr>
    <PaidDepositsAmountCurr>0</PaidDepositsAmountCurr><PayableRoundingAmountCurr>0</PayableRoundingAmountCurr>
    </LegalMonetaryTotal><InvoiceLines>"""
    for title, qty, net in [('TEST velký', 2, 10), ('SAMPLE použitý vzorek', 1, 1),
                            ('samolepka TEST', 3, 0), ('.DPD na adresu VOC SK', 1, 3)]:
        code = '''<SellersItemIdentification><ID>00-TEST</ID></SellersItemIdentification>
            <CatalogueItemIdentification><ID>4000000000006</ID></CatalogueItemIdentification>''' if qty == 2 else ''
        head += f"""<InvoiceLine><Item><Description>{title}</Description>{code}</Item>
        <InvoicedQuantity>{qty}</InvoicedQuantity><UnitPrice>123.45</UnitPrice>
        <LineExtensionAmountCurr>{net}</LineExtensionAmountCurr>
        <LineExtensionAmountTaxInclusiveCurr>{net}</LineExtensionAmountTaxInclusiveCurr>
        <LineExtensionTaxAmount>0</LineExtensionTaxAmount></InvoiceLine>"""
    return (head + '</InvoiceLines></Invoice>').encode()


class AttachmentTests(unittest.TestCase):
    def test_isdoc_only_identifies_matching_goods(self):
        old = vi.parse_pages([VERTONE])
        inv = vi.with_isdoc(old, xml())
        self.assertEqual(len(inv.receiving_lines), 1)
        self.assertEqual(inv.lines[0].ean, '4000000000006')
        self.assertEqual(inv.lines[0].price, Decimal('5.00'))
        self.assertEqual(len(inv.source_facts['unprinted_free_items']), 1)
        for key in (b'09568719', b'2026-01-02', b'4000000000006', b'999000111', b'EUR',
                    b'>10<', b'TEST velk', b'samolepka'):
            with self.subTest(key=key), self.assertRaises((ValueError, ArithmeticError)):
                vi.with_isdoc(old, xml().replace(key, b'>11<' if key == b'>10<' else b'bad'))

    def test_invoice_rounding_requires_exact_unrounded_discount(self):
        # 2 x 10.30 + 1 x 10.30 at 2% off = 30.282. Add 4.00 freight.
        source = WARMPEACE
        self.assertEqual(wp.parse_pages([source]).net, Decimal('34.28'))
        example = source.replace('2,00    10,30', '1,00    10,30').replace('20,19', '10,09').replace('34,28', '24,19')
        record = wp.parse_pages([example])
        self.assertEqual(record.net, Decimal('24.19'))
        self.assertEqual(sum(r.net for r in record.lines), Decimal('24.18'))
        with self.assertRaises(InvoiceParseError):
            wp.parse_pages([example.replace('24,19', '24,17')])


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class UpgradeTests(InvoiceDatabaseCase):
    async def test_only_same_original_preserves_payment_and_line_ids(self):
        cfg = self.data_root / 'suppliers' / 'vertone' / 'config.json'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({'code': 'vertone', 'name': 'Vertone'}))
        original = vi.parse_pages([VERTONE])
        async with self.sessions() as db:
            with patch.object(vi, 'parse_invoice_pdf', return_value=original):
                saved = await invoice_upload.upload(db, supplier_code='vertone', filename='example.pdf',
                    content=b'%PDF-1.6\nsynthetic\n%%EOF', historical_import=True)
            await db.execute(text("UPDATE uploaded_invoices SET source_paid_amount=14, payment_revision=3"))
            await db.commit()
            ids = await self.rows('SELECT id FROM uploaded_invoice_lines ORDER BY id')
            with patch.object(vi, 'parse_invoice_pdf', return_value=vi.with_isdoc(original, xml())):
                with self.assertRaises(invoice_archive.InvoiceArchiveError):
                    await invoice_upload.upload(db, supplier_code='vertone', filename='other.pdf',
                        content=b'%PDF-1.6\nother\n%%EOF', expected_id=saved['id'])
                await db.rollback()
                for _ in range(2):
                    result = await invoice_upload.reparse_supplier_pdf(db, saved['id'], actor='test')
                    self.assertTrue(result['processing']['receiving_ready'])
                    self.assertEqual(result['id'], saved['id'])
            self.assertEqual(await self.rows('SELECT id FROM uploaded_invoice_lines ORDER BY id'), ids)
            self.assertEqual(await self.scalar("SELECT ean FROM uploaded_invoice_lines WHERE line_number=1"), '4000000000006')
            self.assertEqual(await self.scalar("SELECT source_paid_amount FROM uploaded_invoices"), Decimal(14))
            self.assertEqual(await self.scalar("SELECT payment_revision FROM uploaded_invoices"), 3)
            await self.assert_no_inventory_effects()

    async def test_unrelated_barcode_owner_does_not_override_invoice_code(self):
        from inventory_hub.services import invoice_products
        cfg = self.data_root / 'suppliers' / 'vertone' / 'config.json'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({'code': 'vertone', 'name': 'Vertone'}))
        original = vi.with_isdoc(vi.parse_pages([VERTONE]), xml())
        async with self.sessions() as db:
            await db.execute(text("""
                INSERT INTO product_identifiers(product_id,value,identifier_type) VALUES (:id,'4000000000006','ean')
            """), {'id': self.product_id})
            await db.commit()
            with patch.object(vi, 'parse_invoice_pdf', return_value=original):
                for _ in range(2):
                    result = await invoice_upload.upload(db, supplier_code='vertone', filename='example.pdf',
                        content=b'%PDF-1.6\nsynthetic\n%%EOF', historical_import=True)
                    self.assertTrue(result['processing']['identity_review'])
                    self.assertFalse(result['processing']['receiving_ready'])
                    self.assertIsNone(result['csv_path'])
            header = (await db.execute(text('SELECT * FROM uploaded_invoices'))).one()
            rows = (await db.execute(text('SELECT * FROM uploaded_invoice_lines ORDER BY line_number'))).all()
            self.assertEqual((rows[0].supplier_sku, rows[0].ean), ('00-TEST', '4000000000006'))
            self.assertIsNone(rows[0].matched_product_id)
            view = await invoice_products.project(db, header, rows)
            self.assertEqual(view[rows[0].id]['card_status'], 'ambiguous')
            self.assertFalse(view[rows[0].id]['can_prepare'])
            await self.assert_no_inventory_effects()
