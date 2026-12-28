"""Private archive and supplier statement coverage with the guarded PostgreSQL fixture."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from sqlalchemy import text

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from inventory_hub.services import invoice_archive as archive, invoice_progress as progress
from inventory_hub.services.invoice_completeness import register_missing


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class InvoiceProgressTests(InvoiceDatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        sql = (Path(__file__).resolve().parents[2] / "infra/db-init/078_invoice_progress.sql").read_text()
        async with self.sessions.begin() as db:
            for _ in range(2):
                for part in sql.split(';'):
                    if part.strip():
                        await db.execute(text(part))
        self.configs = [SimpleNamespace(code="archive-fixture", name="Fixture", is_active=True, config_error=None),
                        SimpleNamespace(code="config-only", name="No DB", is_active=False, config_error=None)]

    def statement(self, numbers, **kwargs):
        request = dict(supplier_code="archive-fixture", date_from="2024-01-01", date_to="2024-12-31",
                       rows=[dict(number=n, row=i, issuer="archive-fixture", raw="discard", invoice_date="2024-05-01")
                             for i, n in enumerate(numbers, 1)])
        return progress.Statement(**{"subject": "goods:archive-fixture", "revision": 0, "source": "owner",
                                     "checklist": request, **kwargs})

    async def report(self, year=2024):
        async with self.sessions() as db:
            items = (await progress.report(db, self.configs, year))["items"]
            return {row['subject']: row for row in items}

    async def test_archive_dates_files_candidates_and_source_gaps_are_distinct(self):
        async with self.sessions.begin() as db:
            for n, day in [('001', '2024-05-01'), ('002', '2024-03-04'), ('003', '2023-02-01'),
                           ('001_20240502000001', None)]:
                await archive.ingest_invoice(db, direction='purchase', supplier_id=self.supplier_id,
                    source_kind='upload', source_key=n, metadata=dict(invoice_number=n, invoice_date=day),
                    files=[dict(filename=n+'.pdf', content=b'%PDF-fixture-' + n.encode(), role='original')])
            await db.execute(text("UPDATE uploaded_invoices SET archived_at=now() WHERE invoice_number <> '001'"))
        folder = self.data_root / 'suppliers/archive-fixture/invoices/csv'
        folder.mkdir(parents=True, exist_ok=True)
        for key in ('001', '003', 'orphan'):
            (folder / f'{key}.csv').write_text('test')
        (folder.parent / 'index.latest.json').write_text('[{"number":"001","csv_path":"csv/001.csv"}]')
        items = await self.report()
        found = items['goods:archive-fixture']
        self.assertEqual(found['card'], 'active')
        self.assertEqual(items['goods:config-only']['card'], 'inactive')
        self.assertEqual(items['goods:archive-other']['card'], 'database')
        self.assertEqual(found['evidence'], {'csv': 3, 'unlinked': 1, 'numbers': ['orphan']})
        docs = found['documents']
        self.assertEqual([d['number'] for d in docs], ['001', '002', '001_20240502000001'])
        self.assertEqual([d['archived'] for d in docs], [False, True, True])
        self.assertTrue(docs[-1]['possible_copy'])
        self.assertIsNone(docs[-1]['date'])
        self.assertEqual(docs[0]['state'], 'available')
        self.assertEqual(docs[0]['evidence_state'], 'originalOnly')
        path = await self.scalar("SELECT file_path FROM uploaded_invoices WHERE invoice_number='001'")
        Path(path).unlink()
        self.assertEqual((await self.report())['goods:archive-fixture']['documents'][0]['state'], 'unavailable')
        await self.assert_no_inventory_effects()

    async def test_csv_restoration_fills_only_missing_facts_and_checks_revision(self):
        from inventory_hub.services.invoice_statement_fill import FillRequest, fill
        from inventory_hub.services.invoice_related import add
        statement = self.statement(['CSV1', 'CONFLICT'], source='b2b')
        for entry in statement.checklist.rows:
            entry.amount, entry.currency = '15.40', 'EUR'
        async with self.sessions.begin() as db:
            saved = await archive.ingest_invoice(db, direction='purchase', supplier_id=self.supplier_id,
                source_kind='supplier', source_key='CSV1', metadata=dict(invoice_number='CSV1'),
                lines=[dict(line_number=1, product_name='Fixture', quantity='1')],
                files=[dict(filename='CSV1.csv', content=b'fixture csv')])
            await archive.ingest_invoice(db, direction='purchase', supplier_id=self.supplier_id,
                source_kind='upload', source_key='CONFLICT', metadata=dict(invoice_number='CONFLICT', currency='USD'))
            await db.execute(text("UPDATE uploaded_invoices SET archived_at=now() WHERE invoice_number='CSV1'"))
            rev = await progress.save_list(db, self.configs, statement, 'fixture')
        request = FillRequest(year=2024, supplier_code='archive-fixture', revision=rev['revision'])
        async with self.sessions.begin() as db:
            plan = await fill(db, request, 'fixture')
            self.assertEqual(plan['skipped'], ['CONFLICT'])
            self.assertEqual([(i['id'], i['restore']) for i in plan['items']], [(saved['id'], True)])
            confirm = request.model_copy(update=dict(confirmed=True, preview_hash=plan['preview_hash']))
            await fill(db, confirm, 'fixture')
            with self.assertRaises(archive.InvoiceArchiveError):
                await fill(db, confirm, 'fixture')
            self.assertFalse((await fill(db, request, 'fixture'))['items'])
        async def state():
            docs = (await self.report())[statement.subject]['documents']
            return next(d for d in docs if d['id'] == saved['id'])
        self.assertEqual((await state())['evidence_state'], 'linesOnly')
        self.assertFalse((await state())['archived'])
        for kind, expected in [('delivery', 'linesOnly'), ('pdf', 'withLines')]:
            async with self.sessions.begin() as db:
                await add(db, filename=kind+'.pdf', content=b'%PDF-'+kind.encode(), kind=kind,
                          code=None, invoice_id=saved['id'], reference=None, actor='fixture')
            self.assertEqual((await state())['evidence_state'], expected)
        await self.assert_no_inventory_effects()

    async def test_supplier_csv_keeps_existing_b2b_header(self):
        check = self.statement(['A01']).checklist
        check.rows[0].currency, check.rows[0].amount = 'EUR', '12.30'
        async with self.sessions.begin() as db:
            registered = (await register_missing(db, check, 'fixture'))['created'][0]
            args = dict(direction='purchase', supplier_id=self.supplier_id, source_kind='supplier',
                        source_key='A01', files=[dict(filename='A01.csv', content=b'source')],
                        lines=[dict(line_number=1, product_name='Item', quantity='2')])
            with self.assertRaises(archive.InvoiceArchiveError):
                await archive.ingest_invoice(db, metadata=dict(invoice_number='A01', currency='USD'), **args)
            for _ in range(2):
                result = await archive.ingest_invoice(db, metadata=dict(invoice_number='A01'), **args)
                self.assertEqual(result['id'], registered['invoice_id'])
            row = (await db.execute(text('SELECT * FROM uploaded_invoices WHERE id=:id'),
                                    {'id': result['id']})).mappings().one()
            self.assertEqual((row['invoice_date'], row['currency'], row['items_count']),
                             (check.rows[0].invoice_date, 'EUR', 1))
            self.assertEqual(str(round(row['total_with_vat'], 2)), '12.30')
        await self.assert_no_inventory_effects()

    async def test_partial_header_does_not_invent_issue_date(self):
        check = self.statement(['PART']).checklist
        entry = check.rows[0]
        entry.due_date, entry.invoice_date = entry.invoice_date, None
        async with self.sessions.begin() as db:
            result = await register_missing(db, check, 'fixture')
            self.assertEqual(len(result['created']), 1)
            self.assertFalse((await register_missing(db, check, 'fixture'))['created'])
        doc, = (await self.report())['goods:archive-fixture']['documents']
        self.assertIsNone(doc['date'])
        self.assertEqual(doc['evidence_state'], 'headerOnly')
        await self.assert_no_inventory_effects()

    async def test_readiness_distinguishes_unverified_incomplete_and_confirmed(self):
        s = self.statement(['001'], source='b2b')
        async with self.sessions.begin() as db:
            owners = await progress.supplier_roster(db, self.configs)
            self.assertFalse(await progress.coverage(db, owners, 2024))
            await progress.save_list(db, self.configs, s, 'test')
            self.assertFalse(await progress.coverage(db, owners, 2025))
            check = (await progress.coverage(db, owners, 2024))[s.subject]
            self.assertEqual((check['complete'],check['missing']), (False,1))
            await register_missing(db, s.checklist, 'test')
            check = (await progress.coverage(db, owners, 2024))[s.subject]
            self.assertEqual((check['complete'],check['source'],str(check['through'])), (True,'b2b','2024-12-31'))
            await register_missing(db, self.statement(['002']).checklist, 'test')
            check = (await progress.coverage(db, owners, 2024))[s.subject]
            self.assertEqual((check['complete'], check['extra']), (False,1))

    async def test_list_invoice_count_excludes_credits_even_if_not_archived(self):
        async with self.sessions.begin() as db:
            owners = await progress.supplier_roster(db, self.configs)
            s = self.statement(['001', '002'])
            s.checklist.rows[1].document_type = 'credit_note'
            result = await progress.save_list(db, self.configs, s, 'test')
            item = (await progress.coverage(db, owners, 2024))[s.subject]
            self.assertEqual((item['invoice_count'], item['expected'], item['missing']), (1, 2, 2))
            s.revision = result['revision']
            s.checklist.rows.pop(0)
            await progress.save_list(db, self.configs, s, 'test')
            self.assertEqual((await progress.coverage(db, owners, 2024))[s.subject]['invoice_count'], 0)
            self.assertEqual(await progress.coverage(db, owners, 2025), {})

    async def test_latest_list_rechecked_and_retries_do_not_post_documents(self):
        s = self.statement(['001', '002'])
        async with self.sessions.begin() as db:
            result = await progress.save_list(db, self.configs, s, 'test')
            self.assertEqual(result, await progress.save_list(db, self.configs, s, 'test'))
            with self.assertRaisesRegex(archive.InvoiceArchiveError, "conflict"):
                await progress.save_list(db, self.configs, self.statement(['003']), 'test')
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_progress_lists"), 1)
        self.assertNotIn('discard', str(await self.scalar("SELECT entries FROM invoice_progress_lists")))
        self.assertEqual(await self.scalar("SELECT count(*) FROM uploaded_invoices"), 0)
        self.assertIsNone((await self.report(2023))['goods:archive-fixture']['check'])
        self.assertEqual((await self.report())['goods:archive-fixture']['check']['missing'], ['001', '002'])
        async with self.sessions.begin() as db:
            await register_missing(db, self.statement(['001', '003']).checklist, 'test')
        item = (await self.report())['goods:archive-fixture']
        self.assertEqual(item['check']['found'], 1)
        self.assertEqual(item['check']['missing'], ['002'])
        self.assertEqual(len(item['check']['extra']), 1)
        self.assertEqual(item['documents'][0]['state'], 'header')
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE uploaded_invoices SET archived_at=now() WHERE invoice_number='001'"))
        self.assertEqual((await self.report())['goods:archive-fixture']['check']['review'],
                         [{'number':'001','reason':'archived'}])
        await self.assert_no_inventory_effects()

    async def test_private_roster_no_card_or_payment_and_review_survives_link(self):
        names = progress.Roster(kind='goods', names=[dict(name='New supplier', aliases=['Former'])])
        async with self.sessions.begin() as db:
            for _ in range(2):
                await progress.add_names(db, self.configs, names, 'test')
            await progress.add_names(db, self.configs, progress.Roster(kind='service', names=[dict(name='New supplier')]), 'test')
        self.assertEqual(await self.scalar("SELECT count(*) FROM suppliers"), 2)
        items = await self.report()
        self.assertTrue(items['service:newsupplier']['service'])
        pending, = [v for k, v in items.items() if k.startswith('pending:')]
        self.assertEqual(pending['aliases'], ['Former'])
        s = self.statement(['001'], subject=pending['subject'])
        s.checklist.supplier_code = None
        s.checklist.rows[0].issuer = 'New supplier'
        async with self.sessions.begin() as db:
            self.assertEqual(len((await progress.compare(db, self.configs, s))['missing']), 1)
            await progress.save_list(db, self.configs, s, 'test')
            await progress.add_names(db, self.configs, progress.Roster(kind='goods',
                names=[dict(name='New supplier', code='archive-fixture')]), 'test')
        items = await self.report()
        self.assertNotIn(pending['subject'], items)
        self.assertEqual(items['goods:archive-fixture']['check']['missing'], ['001'])
        await self.assert_no_inventory_effects()

    async def test_no_false_confirmation(self):
        async with self.sessions.begin() as db:
            for bad in [self.statement(['001', '001']), self.statement(['']), self.statement(['004'])]:
                if bad.checklist.rows[0].number == '004':
                    bad.checklist.rows[0].issuer = 'Different issuer'
                with self.assertRaisesRegex(archive.InvoiceArchiveError, 'invoice_progress_rows'):
                    await progress.save_list(db, self.configs, bad, 'test')
            bad = self.statement(['005'])
            bad.checklist.date_from = bad.checklist.date_to
            with self.assertRaisesRegex(archive.InvoiceArchiveError, 'invoice_progress_dates'):
                await progress.save_list(db, self.configs, bad, 'test')
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_progress_lists"), 0)

    async def test_comparison_retains_payment_before_source_selection_without_persisting_owner_claims(self):
        statement = self.statement(['FA-8'])
        row = statement.checklist.rows[0]
        row.currency, row.amount, row.paid = 'EUR', '80.00', '30.00'
        row.outstanding, row.settlement = '50.00', 'partial'
        async with self.sessions.begin() as db:
            compared, = (await progress.compare(db, self.configs, statement))['missing']
            self.assertEqual((compared['paid'], compared['outstanding'], compared['settlement']),
                             ('30.00', '50.00', 'partial'))
            self.assertIsNone(compared['raw'])
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM invoice_progress_lists')), 0)
            await progress.save_list(db, self.configs, statement, 'operator')
            entry, = await db.scalar(text('SELECT entries FROM invoice_progress_lists'))
            self.assertFalse({'paid', 'outstanding', 'settlement', 'raw'}.intersection(entry))
        self.assertEqual(await self.scalar('SELECT count(*) FROM invoice_payments'), 0)

    async def test_b2b_claim_separate_from_local_finance(self):
        statement = self.statement(['FA-7'], source='b2b')
        row = statement.checklist.rows[0]
        row.currency, row.amount, row.outstanding = 'CZK', '123.45', '0.00'
        async with self.sessions.begin() as db:
            saved = await archive.ingest_invoice(db, direction='purchase', supplier_id=self.supplier_id,
                source_kind='upload', source_key='example', assume_unpaid=True,
                metadata=dict(invoice_number='FA-7', invoice_date='2024-05-01',
                              currency='CZK', total_with_vat='123.45'))
            await progress.save_list(db, self.configs, statement, 'operator')
            state = (await progress.b2b_balances(db, [saved['id']]))[saved['id']]
            self.assertEqual((state['comparison'], state['status'], state['currency']), ('mismatch', 'paid', 'CZK'))
            self.assertEqual(state['outstanding'], '0.00')
        self.assertEqual(await self.scalar('SELECT count(*) FROM invoice_payments'), 0)
        self.assertIsNone(await self.scalar('SELECT source_paid_amount FROM uploaded_invoices'))

    async def test_statement_status_without_amount_paid_is_not_a_ledger_entry(self):
        from inventory_hub.services.invoice_completeness import parse
        data = ("Číslo faktúry;Dátum vystavenia;Suma;Mena;Stav úhrady\n"
                "FA-20;2024-05-01;120,00;EUR;Čiastočne uhradená\n").encode()
        parsed = parse('b2b.csv', data, 'archive-fixture')['rows']
        self.assertEqual(parsed[0]['settlement'], 'partial')
        self.assertIsNone(parsed[0]['outstanding'])
        self.assertIsNone(parsed[0]['paid'])
