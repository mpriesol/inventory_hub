"""Authenticated readiness report across supplier files and isolated PostgreSQL."""
import json
from pathlib import Path
import secrets
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from inventory_hub import config_io
from inventory_hub.database import get_session
from inventory_hub.routers import suppliers
from inventory_hub.services import invoice_archive, invoice_progress
from inventory_hub.settings import settings


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class SupplierReadinessTests(InvoiceDatabaseCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        migrations = Path(__file__).resolve().parents[2] / "infra/db-init"
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            for name in ("021_product_feed_mapping.sql", "029_sku_policy.sql", "037_atomer_progress.sql",
                         "055_atomer_availability.sql", "059_sku_brand_management.sql", "078_invoice_progress.sql"):
                await raw.driver_connection.execute((migrations / name).read_text())

        async def session():
            async with self.sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(suppliers.router)
        app.dependency_overrides[get_session] = session
        token = secrets.token_urlsafe(24)
        self.enterContext(patch.object(settings, "AI_CONTENT_ACCESS_TOKEN", SecretStr(token)))
        self.enterContext(patch.object(suppliers, "DATA_ROOT", self.data_root))
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
            headers={"Authorization": "Bearer " + token}))

    def config(self, code, data):
        path = config_io.supplier_path(code)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path

    async def rows_for(self, year):
        response = await self.client.get("/suppliers/readiness", params={"year": year})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["year"], year)
        return {row["code"]: row for row in body["items"]}

    async def test_report_counts_current_headers_originals_parsed_and_credits_by_issue_year(self):
        async with self.sessions.begin() as db:
            for number in ("header", "parsed", "original", "credit", "archived", "prior", "service"):
                await invoice_archive.ingest_invoice(
                    db, direction="purchase", source_kind="upload", source_key=number,
                    service_invoice=number == "service", issuer_name="Fixture service" if number == "service" else None,
                    supplier_id=None if number == "service" else self.supplier_id,
                    metadata={"invoice_number": number, "invoice_date": "2025-12-31" if number == "prior" else "2026-01-01",
                              "document_type": "credit_note" if number == "credit" else "invoice"},
                    lines=[{"line_number": 1, "quantity": "1", "product_name": "Test"}] if number == "parsed" else [],
                    files=[{"filename": number + ".pdf", "role": "original", "content": b"%PDF-" + number.encode()}]
                    if number in ("original", "parsed") else [])
            await db.execute(text("UPDATE uploaded_invoices SET archived_at=now() WHERE invoice_number='archived'"))
            await invoice_progress.add_names(db, [], invoice_progress.Roster(
                kind="goods", names=[{"name": "Pending goods"}]), "fixture")
            offer = await db.scalar(text("""
                INSERT INTO supplier_products (supplier_id, supplier_sku, name)
                VALUES (:supplier, 'OFF-1', 'Offer') RETURNING id
            """), {"supplier": self.supplier_id})
            await db.execute(text("""
                INSERT INTO product_supply_sources (product_id, supplier_product_id) VALUES (:card, :offer)
            """), {"card": self.product_id, "offer": offer})
            await db.execute(text("""
                INSERT INTO shop_products (shop_id, product_id, external_code)
                SELECT id, :card, 'EXT-1' FROM shops WHERE code='biketrek'
            """), {"card": self.product_id})

        current = await self.rows_for(2026)
        self.assertEqual(set(current), {"archive-fixture", "archive-other", None})
        self.assertEqual(current[None]["name"], "Pending goods")
        self.assertIsNone(current[None]["coverage"])
        row = current["archive-fixture"]
        self.assertEqual(row["invoices"], {"total": 3, "headers": 1, "parsed": 1, "credits": 1})
        self.assertEqual(row["coverage"]["cards"], 1)
        self.assertEqual(row["coverage"]["biketrek"]["linked"], 1)
        self.assertIsNone(row["coverage"]["biketrek"]["missing"])
        self.assertIsNone(row["feed_configured"])
        self.assertIsNone(row["b2b_configured"])
        prior = await self.rows_for(2025)
        self.assertEqual(prior["archive-fixture"]["invoices"]["total"], 1)
        self.assertEqual(prior["archive-fixture"]["coverage"], row["coverage"])
        await self.assert_no_inventory_effects()

    async def test_private_connections_and_mapped_feed_are_independent_of_indexed_totals(self):
        denied = await self.client.get("/suppliers/readiness?year=2026", headers={"Authorization": ""})
        self.assertEqual(denied.status_code, 401)
        login = {"username": "private-fixture", "password": secrets.token_hex(16)}
        self.config("ariga", {"feeds": {"sources": {"products": {
            "mode": "ariga-b2b", "remote": {"auth": login}}}}})
        self.config("husky", {"adapter_settings": {"husky": login}})
        self.config("northfinder", {
            "invoices": {"download": {"web": {"login": login}}},
            "feeds": {"sources": {"products": {"remote": {"url": "https://private-fixture.invalid/list"}}}}})
        self.config("lasting", {"feeds": {"sources": {
            "stock": {"remote": {"url": "https://private-fixture.invalid/stock"}}}}})
        self.config("broken", {}).write_text("invalid")
        self.config("archive-fixture", {})
        async with self.sessions.begin() as db:
            await db.execute(text("""
                INSERT INTO supplier_feeds (supplier_id, code, name, feed_type, mapping_config)
                VALUES (:supplier, 'products', 'Mapped', 'products', '{"mapping_source_path":"private-fixture.feed"}')
            """), {"supplier": self.supplier_id})
            await db.execute(text("""
                INSERT INTO product_feed_mappings (supplier_id, feed_key, revision, definition)
                VALUES (:supplier, 'products', 1, '{}')
            """), {"supplier": self.supplier_id})

        rows = await self.rows_for(2026)
        self.assertNotIn(login["username"], str(rows))
        self.assertNotIn(login["password"], str(rows))
        self.assertTrue(rows["archive-fixture"]["feed_configured"])
        self.assertIsNone(rows["archive-fixture"]["coverage"]["feed"]["total"])
        self.assertEqual(rows["broken"]["card"], "error")
        self.assertIsNone(rows["broken"]["b2b_configured"])
        self.assertFalse(rows["ariga"]["feed_configured"])
        self.assertFalse(rows["lasting"]["feed_configured"])
        self.assertEqual(rows["lasting"]["availability"]["source"], "stock")
        self.assertTrue(rows["northfinder"]["feed_configured"])
        for code in ("ariga", "northfinder", "husky"):
            self.assertTrue(rows[code]["b2b_configured"])
            self.assertIsNone(rows[code]["coverage"]["b2b"]["total"])
        self.assertCountEqual(rows["lasting"]["formats"], ["PDF", "ISDOC"])
        self.assertCountEqual(rows["northfinder"]["formats"], ["PDF", "XLS", "XLSX"])

    async def test_registered_brand_before_first_invoice_without_creating_offers(self):
        self.config("total-outdoor", {"name": "Total Outdoor", "is_active": True})
        async with self.sessions.begin() as db:
            await db.execute(text("""
                INSERT INTO sku_brands(code, name, kind, suppliers, source_ref, created_by)
                VALUES ('QA','Trail Lab','brand','[{"name":"Total Outdoor"}]','test','test')
            """))
            await db.execute(text("UPDATE products SET brand='Trail Lab' WHERE id=:id"), {"id": self.product_id})
        row = (await self.rows_for(2026))["total-outdoor"]
        self.assertEqual([x["name"] for x in row["brands"]], ["Trail Lab"])
        self.assertEqual((row["coverage"]["cards"], row["coverage"]["linked_cards"]), (1, 0))
        async with self.sessions() as db:
            self.assertFalse(await db.scalar(text("SELECT count(*) FROM suppliers WHERE code='total-outdoor'")))
        self.config("another", {"name": "Total Outdoor", "is_active": True})
        row = (await self.rows_for(2026))["total-outdoor"]
        self.assertFalse(row["brands"])

    async def test_total_variants_require_exact_preview_and_keep_store_sku(self):
        import hashlib
        self.config('total-outdoor', {'name': 'Total Outdoor', 'is_active': True})
        csv = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
               "MODEL;;1;1;Model;Trail Lab;\n"
               "EX-1;MODEL;2;1;Test L;Trail Lab;4000000000006\n"
               "EX-2;;3;1;Test M;Trail Lab;4000000000013\n").encode()
        async with self.sessions.begin() as db:
            await db.execute(text("""
                INSERT INTO sku_brands(code, name, kind, suppliers, source_ref, created_by)
                VALUES ('QA','Trail Lab','brand','[{"name":"Total Outdoor"}]','test','test')
            """))
            await db.execute(text("""
                INSERT INTO atomer_availability_admin_sources(id,complete,source_sha256,imported_at,content)
                VALUES (1,true,:sha,now(),:csv)
            """), {'sha': hashlib.sha256(csv).hexdigest(), 'csv': csv})
        report = (await self.client.get('/suppliers/readiness?year=2026')).json()
        query = dict(supplier='total-outdoor', source='xtrek', brand='Trail Lab', snapshot=report['snapshot'])
        route = '/suppliers/readiness/cards/'
        self.assertEqual((await self.client.post(route+'preview', json=query, headers={'Authorization':''})).status_code, 401)
        self.assertEqual((await self.client.post(route+'apply', json=query)).status_code, 422)
        response = await self.client.post(route+'preview', json=query)
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertCountEqual([row['code'] for row in preview['items']], ['EX-1','EX-2'])
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE sku LIKE 'EX-%'"), 0)
        data = dict(query, confirmed=True, preview_hash=preview['preview_hash'], codes=['EX-1'])
        for changes in (dict(preview_hash='0'*64), dict(codes=['MODEL']), dict(codes=['EX-1']*2)):
            self.assertEqual((await self.client.post(route+'apply', json={**data, **changes})).status_code, 409)
        for replay in (False, True):
            result = await self.client.post(route+'apply', json=data)
            self.assertEqual(result.json(), {'saved': 1, 'skipped': 0, 'replayed': replay})
        self.assertEqual((await self.client.post(route+'apply', json={**data, 'codes':['EX-2']})).status_code, 409)
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE sku LIKE 'EX-%'"), 1)
        self.assertEqual(await self.scalar("""SELECT value FROM product_identifiers i
            JOIN products p ON p.id=i.product_id WHERE sku='EX-1'"""), '4000000000006')
        self.assertEqual((await self.client.post(route+'preview', json=query)).status_code, 409)
        self.assertEqual(await self.scalar("SELECT count(*) FROM sync_log WHERE sync_type='readiness_cards'"), 1)
        await self.assert_no_inventory_effects()

    async def test_vertone_uses_confirmed_codes_and_rechecks_ean_and_owner(self):
        from catalog_fixtures import product
        from inventory_hub.services import readiness_cards
        self.config('vertone', {'name':'Vertone', 'is_active':True})
        data = product().model_dump(mode='json')
        data.update(supplier='vertone', code='007', brand='Brand', eans=['4000000000006'])
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE suppliers SET code='vertone' WHERE id=:id"), {'id':self.supplier_id})
            await db.execute(text("UPDATE products SET brand='Brand' WHERE id=:id"), {'id':self.product_id})
            await db.execute(text("""
                INSERT INTO product_identifiers(product_id,value,identifier_type) VALUES (:id,'4000000000006','ean')
            """),{'id':self.product_id})
            await db.execute(text("""
                INSERT INTO supplier_products(supplier_id,supplier_sku,name,brand,ean,attributes)
                VALUES (:id,'007','Test','Brand','4000000000006',CAST(:catalog AS jsonb))
            """),{'id':self.supplier_id,'catalog':json.dumps({'catalog':data})})
        query = readiness_cards.Review(snapshot='a'*32, supplier='vertone', source='feed')
        key = ('vertone','Brand','feed')
        row = ('007',data['name'],'4000000000006','candidate','ARCHIVE-1')
        entry = (None,{key:[row]})
        async with self.sessions.begin() as db:
            async def submit(payload, snapshot=entry):
                return await readiness_cards.prepare(db, snapshot, payload, lambda:['vertone'], 'test')
            preview = await submit(query)
            self.assertEqual([x['hub_sku'] for x in preview['items']], ['ARCHIVE-1'])
            self.assertFalse(await db.scalar(text('SELECT count(*) FROM product_supply_sources')))
            apply = query.model_copy(update={'confirmed':True, 'codes':['007'], 'preview_hash':preview['preview_hash']})
            with self.assertRaises(readiness_cards.Changed):
                await submit(apply, (None,{key:[(*row[:2],'4000000000013',*row[3:])]}))
            self.assertEqual((await submit(apply))['saved'], 1)
        self.assertEqual(await self.scalar('SELECT count(*) FROM product_supply_sources'), 1)
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_identifiers WHERE value='007'"), 1)
        self.assertEqual(await self.scalar("SELECT sku FROM products WHERE id=:id", {'id':self.product_id}), 'ARCHIVE-1')
        await self.assert_no_inventory_effects()

    async def test_shared_brand_requires_independent_matching_offer(self):
        import hashlib
        from catalog_fixtures import product
        from inventory_hub.services import readiness_cards
        self.config('vertone', {'name':'Vertone', 'is_active':True})
        data = product().model_dump(mode='json')
        data.update(supplier='vertone', code='EX-1', brand='Trail Lab', eans=['4000000000006'])
        csv = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
               "EX-1;;2;1;Test L;Trail Lab;4000000000006\n").encode()
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE suppliers SET code='vertone' WHERE id=:id"), {'id':self.supplier_id})
            await db.execute(text("""
                INSERT INTO atomer_availability_admin_sources(id,complete,source_sha256,imported_at,content)
                VALUES (1,true,:sha,now(),:csv)
            """), {'sha': hashlib.sha256(csv).hexdigest(), 'csv': csv})
            query = readiness_cards.Review(snapshot='a'*32, supplier='vertone', source='xtrek', brand='Trail Lab')
            entry = (None,{('vertone','Trail Lab','xtrek'):[('EX-1','Test L','4000000000006','unresolved')]})
            async def submit(payload):
                return await readiness_cards.prepare(db, entry, payload, lambda:['vertone'], 'test')
            self.assertFalse((await submit(query))['items'])
            await db.execute(text("""
                INSERT INTO supplier_products(supplier_id,supplier_sku,name,brand,ean,attributes)
                VALUES (:id,'EX-1','Test','Trail Lab','4000000000006',CAST(:catalog AS jsonb))
            """),{'id':self.supplier_id,'catalog':json.dumps({'catalog':data})})
            preview = await submit(query)
            self.assertEqual(len(preview['items']), 1)
            apply = query.model_copy(update={'confirmed':True, 'codes':['EX-1'], 'preview_hash':preview['preview_hash']})
            self.assertEqual((await submit(apply))['saved'], 1)
        self.assertEqual(await self.scalar('SELECT count(*) FROM product_supply_sources'), 1)
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE sku='EX-1'"), 1)
        await self.assert_no_inventory_effects()

    async def test_complete_csv_keeps_hidden_child_with_newer_buyers_source_and_scoped_gaps(self):
        csv = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
               "MODEL;;1;1;Model;Snow lab;\n"
               "HIDDEN;1;2;0;Hidden;;4006381333931\n"
               "ARCHIVE-1;;3;1;Standalone;;\n").encode()
        async with self.sessions.begin() as db:
            await db.execute(text("""
                INSERT INTO sku_brands(code, name, kind, suppliers, source_ref, created_by)
                VALUES ('QX','Snow Lab','brand','[{"name":"Invoice fixture supplier"}]','test','test'),
                       ('QW','Second','brand','[{"name":"Invoice fixture supplier"}]','test','test'),
                       ('QJ','Shared','brand','[{"name":"Invoice fixture supplier"},{"name":"Other fixture supplier"}]',
                        'test','test')
            """))
            await db.execute(text("UPDATE products SET brand='Snow Lab' WHERE id=:id"), {"id": self.product_id})
            await db.execute(text("""
                INSERT INTO atomer_availability_admin_sources(id,complete,source_sha256,imported_at,content)
                VALUES (1,true,repeat('a',64),now()-interval '2 days',:csv)
            """), {"csv": csv})
            await db.execute(text("""
                INSERT INTO atomer_progress_sources(imported_at,identities,sha256,source_rows)
                VALUES (now(), CAST(:items AS jsonb), repeat('b',64), 4)
            """), {"items": json.dumps([{"code": "ARCHIVE-1"}, {"code": "NEW", "brand": "Snow Lab"},
                                         {"code": "HIDDEN", "parent_code": "1"},
                                         {"code": "SHARED", "brand": "Shared"}])})
        url = "/suppliers/readiness?year=2026"
        self.assertIsNone((await self.client.get(url + "&cached=true")).json())
        result = (await self.client.get(url)).json()
        row = next(item for item in result["items"] if item["code"] == "archive-fixture")
        self.assertEqual(row["coverage"]["cards"], 1)
        self.assertEqual(row["coverage"]["linked_cards"], 0)
        self.assertEqual([b["name"] for b in row["brands"]], ["Second", "Shared", "Snow Lab"])
        shop = row["brands"][-1]["coverage"]["xtrek"]
        self.assertEqual((shop["total"], shop["linked"], shop["missing"]), (3, 1, 2))
        self.assertEqual(shop["source"], "atomer_combined")
        self.assertEqual(result["unassigned"]["xtrek"], 1)
        self.assertEqual((await self.client.get(url + "&cached=true")).json(), result)
        self.assertIsNone((await self.client.get("/suppliers/readiness?year=2024&cached=true")).json())
        path = "/suppliers/readiness/gaps"
        params = dict(supplier="archive-fixture", source="xtrek", brand="Snow Lab", snapshot=result["snapshot"])
        gaps = await self.client.get(path, params=params)
        self.assertTrue(all(gap["reason"] == "unresolved" for gap in gaps.json()["items"]))
        self.assertCountEqual([gap["code"] for gap in gaps.json()["items"]], ["HIDDEN", "NEW"])
        self.assertEqual((await self.client.get(path, params=params, headers={"Authorization": ""})).status_code, 401)
        self.assertEqual((await self.client.get(path, params=dict(params, snapshot="0" * 32))).status_code, 409)
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_supply_sources"), 0)
        await self.assert_no_inventory_effects()
