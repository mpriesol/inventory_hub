"""Existing Atomer variants confirmed by an independent Warmpeace original."""
import asyncio
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from inventory_hub.access import admin_access, operator_access
from inventory_hub.adapters import warmpeace_invoice
from inventory_hub.database import get_session
from inventory_hub.routers import invoices_unified as routes
from inventory_hub.services import warmpeace_cards
from inventory_hub.services.invoice_archive import InvoiceArchiveError
from test_outdoor_invoices import WARMPEACE

CSV = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
       "W0001;;1;1;Test;Warmpeace;\n"
       "4000000000006;W0001;2;1;Test S;Warmpeace;4000000000006\n"
       "4000000000013;W0001;3;0;Test M;Warmpeace;4000000000013\n").encode()


class WarmpeaceCardTests(unittest.TestCase):
    def test_require_exact_barcode_name_model_and_one_source_owner(self):
        evidence = [(1, '4000000000006', '0001')]
        self.assertEqual(warmpeace_cards._review(CSV, evidence)[0]['name'], 'Test S')
        for raw in (CSV.replace(b'W0001', b'W1111'), CSV.replace(b'Warmpeace', b'Other'),
                    CSV.replace(b'Test S;', b';'), CSV.replace(b'4000000000013\n', b'4000000000006\n'),
                    CSV.replace(b'4000000000006;', b'4000000000013;')):
            with self.assertRaises(InvoiceArchiveError):
                warmpeace_cards._review(raw, evidence)


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class WarmpeaceCardDatabaseTests(InvoiceDatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            for name in ('029_sku_policy.sql', '055_atomer_availability.sql'):
                await raw.driver_connection.execute((Path(__file__).resolve().parents[2] / 'infra/db-init' / name).read_text())
            await conn.execute(text("UPDATE suppliers SET code='warmpeace' WHERE id=:id"), {'id': self.supplier_id})
            await conn.execute(text("""
                INSERT INTO atomer_availability_admin_sources(id,complete,source_sha256,imported_at,content)
                VALUES (1,true,:sha,now(),:csv)
            """), {'sha': hashlib.sha256(CSV).hexdigest(), 'csv': CSV})
        cfg = self.data_root / 'suppliers' / 'warmpeace' / 'config.json'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({'code': 'warmpeace', 'name': 'Warmpeace'}))
        app = FastAPI()
        app.include_router(routes.router)

        async def session():
            async with self.sessions() as db:
                yield db

        app.dependency_overrides[get_session] = session
        app.dependency_overrides[operator_access] = lambda: 'operator'
        app.dependency_overrides[admin_access] = lambda: 'admin'
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app), base_url='http://test'))
        with patch.object(warmpeace_invoice, 'parse_invoice_pdf', return_value=warmpeace_invoice.parse_pages([WARMPEACE])):
            saved = await self.client.post('/invoices/upload', data={'supplier_code': 'warmpeace'},
                                           files={'file': ('test.pdf', b'%PDF-1.7\nsynthetic\n%%EOF')})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.path = '/invoices/' + str(saved.json()['id']) + '/warmpeace-cards/'
        self.selection = {'line_ids': [r['id'] for r in await self.rows('SELECT id FROM uploaded_invoice_lines WHERE ean IS NOT NULL')]}

    async def test_preview_confirmation_concurrency_and_replay(self):
        preview = await self.client.post(self.path + 'preview', json=self.selection)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(len(preview.json()['items']), 2)
        wrong = dict(**self.selection, preview_hash='b' * 64, confirmed=True)
        self.assertEqual((await self.client.post(self.path + 'apply', json=wrong)).status_code, 409)
        self.assertEqual((await self.client.post(self.path + 'apply', json=self.selection)).status_code, 422)
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE created_from_source='atomer'"), 0)
        data = dict(**self.selection, preview_hash=preview.json()['preview_hash'], confirmed=True)
        results = await asyncio.gather(*(self.client.post(self.path + 'apply', json=data) for _ in range(2)))
        self.assertEqual([x.status_code for x in results], [200, 200], [x.text for x in results])
        self.assertEqual(sum(r.json()['created'] for r in results), 2)
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE created_from_source='atomer'"), 2)
        self.assertEqual(await self.scalar('SELECT count(*) FROM uploaded_invoice_lines WHERE matched_product_id IS NOT NULL'), 2)
        self.assertEqual(await self.scalar('SELECT count(*) FROM shop_products'), 0)
        await self.assert_no_inventory_effects()

    async def test_changed_export_or_existing_card_blocks_whole_batch(self):
        preview = await self.client.post(self.path + 'preview', json=self.selection)
        data = dict(**self.selection, preview_hash=preview.json()['preview_hash'], confirmed=True)
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE products SET sku='4000000000013' WHERE id=:id"), {'id': self.product_id})
        self.assertEqual((await self.client.post(self.path + 'apply', json=data)).status_code, 409)
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE products SET sku='OLD' WHERE id=:id"), {'id': self.product_id})
            await db.execute(text("UPDATE atomer_availability_admin_sources SET complete=false"))
        self.assertEqual((await self.client.post(self.path + 'apply', json=data)).status_code, 409)
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE created_from_source='atomer'"), 0)
        await self.assert_no_inventory_effects()
