"""Synthetic Atomer order facts and isolated Hub-issued sales documents."""
import asyncio
from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
import test_atomer_order_export_source as browser_fixture
from inventory_hub.adapters import atomer_invoice_order as source
from inventory_hub.sales_billing_types import BillingProfileInput, CreditIssue, InvoiceIssue, InvoicePreview
from inventory_hub.services import invoice_export, sales_billing as service, sales_invoice_pdf as pdf


DATE = date(2026, 11, 29)
ORDER = '90242'
ISSUER = {'name': 'Testovací obchod s.r.o.', 'street': 'Testovacia 20', 'city': 'Bratislava',
          'postal_code': '851 02', 'company_id': '12345678', 'tax_id': '1234567890',
          'vat_id': 'SK1234567890', 'registry_entry': 'Syntetický register'}


def order_html():
    cart = (
        '<tr class="trTovar"><td class="tdNazov">Príklad - ľahká bunda</td><td class="catalog-id">SKU-123</td>'
        '<td class="wCount">2</td><td class="wPriceWoVAT">10,00 €</td><td class="wVAT">23%</td>'
        '<td class="wPriceWVAT">12,30 €</td></tr>'
        '<tr><td class="editTovarSumaBezDPH">20,00 €</td><td class="editTovarSumaSDPH">24,60 €</td></tr>'
        '<tr><td class="first">Platba</td><td class="editSumaPlatbaBezDPH">0,00 €</td>'
        '<td class="editSumaPlatbaDPH">23 %</td><td class="editSumaPlatbaSDPH">0,00 €</td></tr>'
        '<tr><td class="first">Doprava</td><td class="editSumaDopravaBezDPH">3,00 €</td>'
        '<td class="editDopravaDPH">23 %</td><td class="editSumaDopravaSDPH">3,69 €</td></tr>'
        '<tr><td class="first">Zľava</td><td class="editZlavaBezDph">1,00 €</td>'
        '<td class="editZlavaDph">23 %</td><td class="editZlavaSDph">1,23 €</td></tr>'
        '<tr class="trCenaKUhrade"><td class="editSumaBezDPH">22,00 €</td><td class="editSumaSDPH">27,06 €</td></tr>'
    )
    address = '<div>Syntetický odberateľ<br>Testovacia 1<br>851 01 Bratislava<br>Slovensko<br>never-copy@example.test</div>'
    return (f'<title>{source.source.PROJECT_TITLE}</title><div class="detailObjednavky"><div class="hlavicka">'
            f'<span class="item cislo">Objednávka {ORDER}</span><span class="item">29. 11. 2026</span>'
            '<div class="zmena_stavu"><select name="cbStavObjednavky">'
            '<option selected>Vybavená objednávka</option><option>Stornovaná objednávka</option></select></div></div><table><tr>'
            f'<td id="addrInvoice">{address}</td><td id="addrDelivery">{address}</td></tr></table>'
            f'<table id="nakupny-kosik">{cart}</table></div>')


def settings():
    return {'issuer': ISSUER, 'starts_on': DATE, 'revision': 1}


def input_preview():
    return InvoicePreview(order_number=ORDER, delivered_on=DATE, due_on=DATE)


class BillingEvidenceTests(unittest.TestCase):
    def test_reads_lines_exact_net_shipping_and_discount_without_unneeded_contact(self):
        document = source.parse(order_html(), ORDER)
        self.assertEqual([line['kind'] for line in document['lines']], ['goods', 'shipping', 'discount'])
        self.assertEqual((document['net'], document['gross']), (Decimal('22.00'), Decimal('27.06')))
        self.assertEqual(document['lines'][0]['quantity'], 2)
        self.assertNotIn('example.test', str(document))
        self.assertEqual(service.snapshot(document, settings(), input_preview(), DATE)['rates']['23'],
                         [Decimal('22'), Decimal('5.06')])

    def test_conflicting_amounts_external_invoice_and_business_orders_require_review(self):
        with self.assertRaisesRegex(source.BillingOrderError, 'source_amount_conflict'):
            source.parse(order_html().replace('27,06 €', '27,07 €'), ORDER)
        for html, error in (
            (order_html().replace('never-copy@example.test', 'DIČ: 1023456789'), 'business_case_review'),
            (order_html().replace('<table id="nakupny-kosik">', '<a href="?tlacFakturu">PDF</a><table id="nakupny-kosik">'),
             'already_issued_externally'),
            (order_html().replace('Vybavená objednávka', 'Stornovaná objednávka'), 'order_cancelled'),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(source.BillingOrderError, error):
                service.snapshot(source.parse(html, ORDER), settings(), input_preview(), DATE)

    def test_business_identifiers_manual_draft_and_source_preservation(self):
        html = order_html().replace('never-copy@example.test', 'IČO: 12345678<br>DIČ: 1023456789<br>IČ DPH: SK1023456789')
        order = source.parse(html, ORDER)
        payload = input_preview().model_dump()
        payload['edits'] = {'reason':'Dohodnutá cena', 'lines':[{'position':1,'description':'Bunda L',
            'quantity':'2','unit_net':'9.45','rate':23}]}
        result = service.snapshot(order, settings(), InvoicePreview(**payload), DATE)
        self.assertEqual(result['customer_type'], 'business')
        self.assertEqual(result['gross'], Decimal('25.71'))
        self.assertEqual(order['gross'], Decimal('27.06'))
        html = pdf.render_html(result,'TEST-2026-000001')
        self.assertIn('IČO 12345678', html)
        self.assertIn('SK1023456789', html)
        january = date(2027, 1, 3)
        december = InvoicePreview(**{**payload, 'due_on': january, 'delivered_on': date(2026,12,31)})
        self.assertEqual(service.snapshot(order, settings(), december, january)['customer_type'], 'business')
        with self.assertRaisesRegex(source.BillingOrderError, 'electronic_delivery_required'):
            service.snapshot(order, settings(), december.model_copy(update={'delivered_on': january}), january)

    def test_pdf_layout_prints_original_facts_and_preserves_slovak_characters(self):
        from playwright.sync_api import sync_playwright

        facts = service.snapshot(source.parse(order_html(), ORDER), settings(), input_preview(), DATE)
        with sync_playwright() as playwright:
            local = os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH')
            chrome = local or (None if Path(playwright.chromium.executable_path).exists() else shutil.which('google-chrome'))
        with patch.dict(os.environ, {'PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH': chrome} if chrome else {}):
            content = pdf.render(facts, 'TEST-2026-000001')
        rendered = ' '.join(page.extract_text() for page in PdfReader(BytesIO(content)).pages)
        for value in ('TEST-2026-000001', 'Syntetický odberateľ', 'ľahká bunda', 'DPH spolu 5,06 EUR', '27,06 EUR'):
            self.assertIn(value, rendered)


class BillingSourceBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        browser_fixture.NativeExportTest.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        browser_fixture.NativeExportTest.tearDownClass.__func__(cls)

    def test_only_the_named_order_is_opened_after_login(self):
        context = self.browser.new_context(service_workers='block')
        self.addCleanup(context.close)
        requests = []

        def respond(route):
            request = route.request
            requests.append((request.method, request.url))
            if request.url == source.source.LOGIN and request.method == 'GET':
                body = ('<form method="post"><input type="text" name="email">'
                        '<input type="password" name="password"><input type="submit" name="btnAdminLogin"></form>')
            else:
                body = order_html()
            route.fulfill(status=200, content_type='text/html; charset=utf-8', body=body)

        context.route('**/*', respond)
        original = source.source.collect(context, {'username': 'fixture', 'password': 'fixture'}, None, None,
                                         order_number=ORDER)
        self.assertEqual(source.parse(original, ORDER)['gross'], Decimal('27.06'))
        self.assertEqual(requests, [('GET', source.source.LOGIN), ('POST', source.source.LOGIN),
                                   ('GET', source.source.ORDERS + '&id_order=' + ORDER)])


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class HubSalesDatabaseTests(InvoiceDatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fixed_date = patch.object(service, 'today', return_value=DATE)
        self.fixed_date.start()
        self.addCleanup(self.fixed_date.stop)
        async with self.engine.begin() as connection:
            raw = (await connection.get_raw_connection()).driver_connection
            migration = Path(__file__).resolve().parents[2] / 'infra/db-init/069_hub_sales_invoicing.sql'
            await raw.execute(migration.read_text())
            await raw.execute(migration.read_text())
            partial = migration.with_name('070_partial_sales_credits.sql').read_text()
            await raw.execute(partial)
            await raw.execute(partial)
            await raw.execute(migration.with_name('055_atomer_availability.sql').read_text())
            await raw.execute(migration.with_name('071_xtrek_delivery.sql').read_text())
            await raw.execute(migration.with_name('072_sales_invoice_replacements.sql').read_text())
            self.shop_id = await connection.scalar(text("SELECT id FROM shops WHERE code='xtrek'"))
        async with self.sessions() as db:
            status = await service.configure(db, BillingProfileInput(revision=0, issuer=ISSUER, series='TEST',
                first_serial=17, starts_on=DATE), 'fixture')
            self.assertFalse(status['enabled'])
            await db.commit()
        self.order = source.parse(order_html(), ORDER)

    async def source(self, number):
        self.assertEqual(number, ORDER)
        return deepcopy(self.order)

    def render(self, values, number, **kwargs):
        self.assertEqual(values['currency'], 'EUR')
        return f'%PDF-1.4\n{number}\n%%EOF'.encode()

    async def fixture_enable(self):
        async with self.sessions() as db:
            await db.execute(text('UPDATE hub_sales_billing_profiles SET enabled=TRUE'))
            await db.commit()

    async def request(self, *, age=DATE):
        params = input_preview().model_copy(update={'delivered_on': age})
        async with self.sessions() as db:
            preview = await service.preview(db, params, source=self.source)
        return InvoiceIssue(**params.model_dump(), request_id=uuid4(), preview_hash=preview['preview_hash'],
                            customer_type='consumer', delivered_and_advance_checked=True)

    async def issue(self, request):
        async with self.sessions() as db:
            result = await service.issue(db, request, 'fixture', source=self.source, renderer=self.render)
            await db.commit()
            return result

    async def test_atomic_issuance_replay_archive_and_reversing_document(self):
        request = await self.request()
        with self.assertRaisesRegex(source.BillingOrderError, 'issuing_disabled'):
            await self.issue(request)
        await self.fixture_enable()
        first, duplicate = await asyncio.gather(self.issue(request), self.issue(request))
        self.assertEqual(first, duplicate)
        self.assertEqual(first['number'], 'TEST-2026-000017')
        with self.assertRaisesRegex(source.BillingOrderError, 'order_already_invoiced'):
            await self.issue(request.model_copy(update={'request_id': uuid4()}))
        original = (await self.rows('SELECT file_path FROM invoice_files WHERE invoice_id=:id', {'id': first['invoice_id']}))[0]
        self.assertIn(b'TEST-2026-000017', Path(original['file_path']).read_bytes())
        async with self.sessions() as db:
            with self.assertRaises(IntegrityError):
                await db.execute(text('UPDATE uploaded_invoices SET due_date=NULL WHERE id=:id'), {'id': first['invoice_id']})
        request = CreditIssue(request_id=uuid4(), confirmed=True, reason='Vrátenie celého dokladu')
        async with self.sessions() as db:
            credit = await service.credit(db, first['invoice_id'], request, 'fixture', renderer=self.render)
            await db.commit()
        self.assertEqual(credit['number'], 'TEST-2026-000018')
        values = await self.rows('SELECT document_type,total_with_vat FROM uploaded_invoices ORDER BY id')
        self.assertEqual([tuple(row.values()) for row in values], [
            ('invoice', Decimal('27.06')), ('credit_note', Decimal('-27.06'))])
        self.assertEqual(await self.scalar('SELECT count(*) FROM invoice_files'), 2)
        async with self.sessions() as db:
            with await invoice_export.export(db, [first['invoice_id'], credit['invoice_id']]) as bundle, ZipFile(bundle) as zip_file:
                pdfs = [name for name in zip_file.namelist() if name.endswith('.pdf')]
                self.assertEqual(len(pdfs), 2)
                self.assertEqual(zip_file.read(next(name for name in pdfs if first['number'] in name)),
                                 Path(original['file_path']).read_bytes())
        await self.assert_no_inventory_effects()

    async def test_partial_return_and_remaining_credit_include_exact_discount(self):
        await self.fixture_enable()
        invoice = (await self.issue(await self.request()))['invoice_id']
        async def issue_credit(request):
            async with self.sessions() as db:
                result = await service.credit(db, invoice, request, 'fixture', renderer=self.render)
                await db.commit()
                return result
        first = CreditIssue(request_id=uuid4(), confirmed=True, reason='Vrátený jeden kus',
                            lines=[{'position':1,'quantity':'1'}])
        same = await asyncio.gather(issue_credit(first), issue_credit(first))
        self.assertEqual(*same)
        async with self.sessions() as db:
            options = await service.credit_options(db, invoice)
            self.assertEqual(options[0]['remaining'], 1)
        with self.assertRaisesRegex(source.BillingOrderError,'credit_quantity'):
            await issue_credit(CreditIssue(request_id=uuid4(),confirmed=True,reason='Vrátené dva kusy',
                                           lines=[{'position':1,'quantity':'2'}]))
        await issue_credit(CreditIssue(request_id=uuid4(),confirmed=True,reason='Vrátenie zvyšku'))
        self.assertEqual(await self.scalar('SELECT sum(total_with_vat) FROM uploaded_invoices'),0)
        self.assertEqual(await self.scalar('SELECT sum(total_without_vat) FROM uploaded_invoices'),0)
        self.assertEqual(await self.scalar('SELECT count(*) FROM hub_sales_issued_documents'),3)
        await self.assert_no_inventory_effects()

    async def test_january_partial_credit_for_prior_year_domestic_business_pdf(self):
        await self.fixture_enable()
        self.order['buyer'].update(ids={'IČO':'12345678'}, business_hint=True)
        request=(await self.request()).model_copy(update={'customer_type':'business'})
        original=await self.issue(request)
        with patch.object(service,'today',return_value=date(2027,1,3)):
            async with self.sessions() as db:
                partial=await service.credit(db,original['invoice_id'],CreditIssue(request_id=uuid4(),
                    reason='Vrátený jeden kus',confirmed=True,lines=[{'position':1,'quantity':1}]),'fixture',renderer=self.render)
                self.assertIn('2027', partial['number'])
                self.assertEqual((await service.credit_options(db,original['invoice_id']))[0]['remaining'],1)

    async def test_reissue_after_full_credit_preserves_original_and_tracks_each_generation(self):
        await self.fixture_enable()
        original = await self.issue(await self.request())
        params = type(input_preview()).model_validate({**input_preview().model_dump(),
            'replacement': {'invoice_id': original['invoice_id'], 'reason': 'Opravená fakturačná adresa'},
            'edits': {'reason':'Oprava adresy', 'buyer':{'name':'Firma Test','street':'Nová 21','postal_city':'811 01 Bratislava'}}})
        async with self.sessions() as db:
            with self.assertRaisesRegex(source.BillingOrderError, 'credit_original_first'):
                await service.preview(db, params, source=self.source)
            await service.credit(db, original['invoice_id'],
                CreditIssue(request_id=uuid4(), reason='Oprava adresy', confirmed=True), 'fixture', renderer=self.render)
            await db.commit()
            preview = await service.preview(db, params, source=self.source)
            self.assertIn('Nová 21', preview['buyer']['lines'])
        request = InvoiceIssue(**params.model_dump(), request_id=uuid4(), preview_hash=preview['preview_hash'],
                               customer_type='consumer', delivered_and_advance_checked=True)
        first, replay = await asyncio.gather(self.issue(request), self.issue(request))
        self.assertEqual(first, replay)
        self.assertNotEqual(first['number'], original['number'])
        async with self.sessions() as db:
            current = await service.current_order_invoice(db, await service.shop_id(db), params.order_number)
            self.assertEqual(current, first)
            self.assertEqual((await service.credit_options(db, first['invoice_id']))[0]['remaining'], 2)
            self.assertEqual((await service.credit_options(db, original['invoice_id']))[0]['remaining'], 0)
            with self.assertRaisesRegex(source.BillingOrderError, 'already_replaced'):
                await service.preview(db, params, source=self.source)
        self.assertEqual(await self.scalar('SELECT count(*) FROM hub_sales_issued_documents'), 3)
        await self.assert_no_inventory_effects()

    async def test_existing_document_can_be_linked_to_its_own_order_once(self):
        await self.fixture_enable()
        issue = await self.issue(await self.request())
        async with self.sessions() as db:
            for _ in range(2):
                result = await service.link_existing(db, issue['invoice_id'], 'fixture')
                self.assertEqual(result['status'], 'queued')
            with self.assertRaisesRegex(source.BillingOrderError, 'invoice_missing'):
                await service.link_existing(db, issue['invoice_id'] + 100, 'fixture')
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM xtrek_deliveries')), 1)

    async def test_order_reference_outbox_replays_and_crash_only_verifies(self):
        from inventory_hub.services import xtrek_delivery as delivery
        await self.fixture_enable()
        request=(await self.request()).model_copy(update={'link_to_order':True})
        result=await self.issue(request)
        self.assertEqual(await self.issue(request),result)
        async with self.sessions() as db:
            pending=await delivery.claim(db)
            self.assertFalse(pending['verify'])
            self.assertEqual(pending['payload']['order'],ORDER)
            await db.commit()
            restarted=await delivery.claim(db)
            self.assertTrue(restarted['verify'])
            self.assertEqual(restarted['id'],pending['id'])
            await delivery.finish(db, restarted['id'], 'uncertain')
            self.assertFalse(await delivery.resolve_review(db, 'fixture', invoice_id=result['invoice_id']))
            await delivery.verify_again(db, invoice_id=result['invoice_id'])
            self.assertTrue((await delivery.claim(db))['verify'])
            await delivery.finish(db, restarted['id'], 'not_observed', checked=True)
            self.assertTrue(await delivery.resolve_review(db, 'fixture', invoice_id=result['invoice_id']))
            self.assertFalse((await delivery.claim(db))['verify'])
            await delivery.finish(db,restarted['id'],None)
            await db.commit()
            self.assertEqual((await delivery.note_status(db,result['invoice_id']))['status'],'verified')
            self.assertIsNone(await delivery.claim(db))
        self.assertEqual(await self.scalar('SELECT count(*) FROM xtrek_deliveries'),1)

    async def test_changed_source_fails_without_consuming_a_number(self):
        await self.fixture_enable()
        old = await self.request()
        self.order['buyer']['lines'][1] = 'Updated synthetic street'
        with self.assertRaisesRegex(source.BillingOrderError, 'preview_changed'):
            await self.issue(old)
        self.assertEqual(await self.scalar('SELECT count(*) FROM hub_sales_invoice_series'), 0)
        self.assertEqual((await self.issue(await self.request()))['number'], 'TEST-2026-000017')
