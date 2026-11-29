"""Alternate supplier PDF originals verified against a previously archived print."""
from datetime import date
from decimal import Decimal
import hashlib
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import text

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from inventory_hub.adapters import northfinder_invoice as nf
from inventory_hub.invoice_archive_types import ArchiveMetadata
from inventory_hub.services import invoice_archive, invoice_finance, invoice_upload
from test_northfinder_invoice import HEADER, _page


def document(*, mailed, due='15.02.2026', sku='990001-101-102', quantity=2, price=18,
             title='Synthetic product Red M', buyer='12345678'):
    # Only PDF page extraction is stubbed. The production issuer checks, table
    # parser, receiving file preparation and archive transaction run normally.
    qty, unit_price = Decimal(quantity), Decimal(price)
    net = qty * unit_price
    gross = (net * Decimal('1.23')).quantize(Decimal('0.01'))
    def money(value):
        return f'{value:.2f}'.replace('.', ',')

    name = title if mailed else title[:17]
    unit = 'ks' if mailed else ''
    line = f'{sku}  {name}  {quantity} {unit}  {money(unit_price)}  0%  {money(unit_price)}  23%  {money(net)}  {money(gross)} EUR'
    page = _page(line, 1, 1, totals=(money(net), money(gross-net), money(gross)))
    page = page.replace('Celkom / Total:  3', f'Celkom / Total:  {quantity}  {money(gross)} EUR  {money(gross)} EUR')
    header = '\n'.join((
        f"{'NORTHFINDER  a.s.':<52}Adresa dodania",
        f"{'IČO : 35933011':<52}Synthetic buyer",
        f"{'IČ DPH : SK1111111111':<52}Fixture Street",
        f"{'Dátum vystavenia: 01.02.2026':<52}Fakturačná adresa",
        f"{'Dátum splatnosti: ' + due:<52}Synthetic buyer",
        f"{'':<52}IČO : {buyer}      IČ DPH : SK2222222222",
    ))
    page = page[:page.index('NORTHFINDER')] + header + '\n' + page[page.index(HEADER):]
    return b'%PDF-synthetic-layout\n' + page.encode()


def read_fixture_pdf(stream):
    raw = stream.getvalue()
    if not raw.startswith(b'%PDF-synthetic-layout\n'):
        raise ValueError('Unsupported PDF fixture')
    page = SimpleNamespace(extract_text=Mock(return_value=raw.split(b'\n', 1)[1].decode()))
    return SimpleNamespace(is_encrypted=False, pages=[page])


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class AlternatePrintDatabaseTests(InvoiceDatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enterContext(patch.object(nf, 'PdfReader', side_effect=read_fixture_pdf))
        async with self.sessions() as db:
            await db.execute(text("UPDATE suppliers SET code='northfinder' WHERE id=:id"), {'id': self.supplier_id})
            await db.commit()
        self.primary_bytes = document(mailed=False)
        parser = invoice_archive._parsed_pdf

        def legacy_parser(supplier, content):
            metadata, rows = parser(supplier, content)
            metadata.pop('document_facts', None)
            for row in rows:
                for key in ('source_facts', 'unit', 'unit_price_before_discount', 'discount_percent'):
                    row.pop(key, None)
            return metadata, rows

        with patch.object(invoice_archive, '_parsed_pdf', side_effect=legacy_parser):
            first = await self.upload(self.primary_bytes, 'web.pdf')
        self.invoice_id = first['id']
        self.assertTrue(first['processing']['receiving_ready'])
        async with self.sessions() as db:
            await invoice_finance.apply_payment(db, self.invoice_id, invoice_finance.PaymentRequest(
                request_id=uuid4(), expected_revision=0, kind='payment', amount='2.00',
                paid_at='2026-02-02T10:00:00Z', opening_paid_amount='0.00'), actor='fixture')
            await db.commit()

    async def upload(self, content, filename='mail.pdf'):
        async with self.sessions() as db:
            return await invoice_upload.upload(db, supplier_code='northfinder', filename=filename, content=content)

    async def primary_snapshot(self):
        header = await self.rows('SELECT source_key,file_path,due_date,processing_status,'
                                 'receiving_session_id,payment_revision FROM uploaded_invoices')
        lines = await self.rows('SELECT id,supplier_sku,product_name,quantity,unit_price,total_price FROM uploaded_invoice_lines')
        ledger = await self.rows('SELECT id,kind,amount,paid_at FROM invoice_payments ORDER BY id')
        index = self.data_root / 'suppliers/northfinder/invoices/index.latest.json'
        return header, lines, ledger, index.read_bytes()

    async def test_second_print_keeps_originals_primary_goods_payment_and_index_on_replay(self):
        before = await self.primary_snapshot()
        mailed = document(mailed=True)
        header, lines = invoice_archive.parse_uploaded_document('northfinder', 'web.pdf', self.primary_bytes)
        primary_hash = invoice_archive.source_hash(ArchiveMetadata.model_validate(header), lines)
        for filename in ('mail.pdf', 'another-name.pdf'):
            response = await self.upload(mailed, filename)
            self.assertEqual(response['id'], self.invoice_id)
            self.assertTrue(response['processing']['alternate_print'])
            self.assertFalse(response['processing']['receiving_ready'])
            self.assertEqual(response['processing']['status'], 'complete')
            self.assertEqual(await self.scalar('SELECT source_hash FROM uploaded_invoices'), primary_hash)
        self.assertEqual(before, await self.primary_snapshot())
        files = await self.rows('SELECT sha256,file_path,parsed_document FROM invoice_files ORDER BY id')
        self.assertEqual(len(files), 2)
        for attachment, raw in zip(files, (self.primary_bytes, mailed)):
            self.assertEqual(attachment['sha256'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(Path(attachment['file_path']).read_bytes(), raw)
        parsed = files[1]['parsed_document']
        self.assertEqual(parsed['comparison']['status'], 'alternate_print')
        self.assertEqual(parsed['header']['document_facts']['parties']['buyer']['company_id'], '12345678')
        self.assertEqual((parsed['lines'][0]['product_name'], parsed['lines'][0]['unit']), ('Synthetic product Red M', 'ks'))
        await self.assert_no_inventory_effects()

    async def test_only_confirmed_due_date_can_be_adopted_and_stale_confirmation_fails(self):
        from inventory_hub.services import invoice_print_versions

        before = await self.primary_snapshot()
        await self.upload(document(mailed=True, due='28.02.2026'))
        self.assertEqual(before, await self.primary_snapshot())
        alternate, = await self.rows("SELECT id,parsed_document FROM invoice_files WHERE filename='mail.pdf'")
        comparison = alternate['parsed_document']['comparison']
        self.assertEqual((comparison['status'], comparison['original_due_date'], comparison['incoming_due_date']),
                         ('due_date_conflict', '2026-02-15', '2026-02-28'))
        async with self.sessions() as db:
            with self.assertRaises(invoice_archive.InvoiceArchiveError):
                await invoice_print_versions.use_due_date(db, self.invoice_id, alternate['id'], date(2026, 2, 14), actor='fixture')
            await db.rollback()
            await invoice_print_versions.use_due_date(db, self.invoice_id, alternate['id'], date(2026, 2, 15), actor='fixture')
            await db.commit()
        self.assertEqual(await self.scalar('SELECT due_date FROM uploaded_invoices'), date(2026, 2, 28))
        async with self.sessions() as db:
            indexed = await invoice_archive.reconcile_supplier(db, {'supplier_code': 'northfinder'})
            await db.commit()
        self.assertEqual((indexed['existing'], indexed['conflicts']), (1, []))
        self.assertEqual(await self.scalar("SELECT source_data->'due_date_selections'->0->>'actor' FROM uploaded_invoices"), 'fixture')
        replay = await self.upload(document(mailed=True, due='28.02.2026'))
        self.assertEqual(replay['id'], self.invoice_id)
        self.assertEqual(await self.scalar('SELECT due_date FROM uploaded_invoices'), date(2026, 2, 28))
        self.assertEqual(before[1:], (await self.primary_snapshot())[1:])
        await self.assert_no_inventory_effects()

    async def test_changed_commercial_identity_never_becomes_an_alternate_original(self):
        before = await self.primary_snapshot()
        # First three all retain issue date, issuer and invoice number.
        for changes in ({'sku': '990001-101-999'}, {'quantity': 3}, {'price': 19},
                        {'buyer': '12345679'}, {'title': 'Different product'}):
            with self.subTest(changes=changes), self.assertRaises(invoice_archive.InvoiceArchiveError):
                await self.upload(document(mailed=True, **changes))
        self.assertEqual(before, await self.primary_snapshot())
        self.assertEqual(await self.scalar('SELECT count(*) FROM invoice_files'), 1)
        await self.assert_no_inventory_effects()
