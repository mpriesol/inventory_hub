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
        self.assertEqual(row["invoices"], {"total": 3, "headers": 1, "parsed": 1, "credits": 1, "lines_only": 0})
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
        await self.check_offer_review('vertone', 'feed')

    async def test_existing_card_review_supports_other_feeds_only_with_current_evidence(self):
        await self.check_offer_review('gramino', 'feed')

    async def test_existing_card_review_supports_indexed_b2b_and_does_not_expand_shop_creation(self):
        from inventory_hub.services.readiness_cards import Review
        for source in ('xtrek', 'xtrek_upgates', 'biketrek'):
            with self.assertRaises(ValueError):
                Review(snapshot='a'*32, supplier='ariga', source=source, brand='Brand')
        await self.check_offer_review('ariga', 'b2b')

    async def test_total_outdoor_reads_options_and_the_exact_mapped_shop_leaf(self):
        await self.check_offer_review('total-outdoor', 'feed')

    async def check_offer_review(self, supplier, channel):
        from datetime import datetime, timezone
        from catalog_fixtures import product
        from inventory_hub.db_models import SupplierFeed, SupplierFeedRun, FeedRunStatus
        from inventory_hub.services import catalog, readiness_cards
        self.config(supplier, {'name':supplier.title(), 'is_active':True})
        opts = [{'name':'Veľkosť','value':'M'}]
        total = supplier == 'total-outdoor'
        item = product(parameters=opts) if total else product(variant_attributes=opts)
        item.supplier, item.code, item.brand, item.eans = supplier, '007', 'Brand', ['4000000000006']
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE suppliers SET code=:code WHERE id=:id"), {'code':supplier, 'id':self.supplier_id})
            await db.execute(text("UPDATE products SET brand='Brand' WHERE id=:id"), {'id':self.product_id})
            await db.execute(text("""
                INSERT INTO product_identifiers(product_id,value,identifier_type) VALUES (:id,'4000000000006','ean')
            """),{'id':self.product_id})
            feed = SupplierFeed(supplier_id=self.supplier_id,code='products',name='Listing',feed_type='products')
            run = SupplierFeedRun(feed=feed,run_number=1,status=FeedRunStatus.completed,items_fetched=1)
            db.add(run)
            await db.flush()
            feed.last_run_id, feed.last_run_at = run.id, datetime.now(timezone.utc)
            await catalog.store_catalog_records(db,feed,run,[(item,{})],feed.last_run_at)
        query = readiness_cards.Review(snapshot='a'*32, supplier=supplier, source=channel)
        key = (supplier,'Brand',channel)
        row = ('007',item.name,'4000000000006','candidate','ARCHIVE-1')
        entry = (None,{key:[row]})
        async with self.sessions.begin() as db:
            async def submit(payload, snapshot=entry):
                return await readiness_cards.prepare(db, snapshot, payload, lambda:[supplier], 'test')
            preview = await submit(query)
            self.assertEqual([x['hub_sku'] for x in preview['items']], ['ARCHIVE-1'])
            self.assertEqual(preview['items'][0]['attributes'], [{'name':'Veľkosť','value':'M'}])
            self.assertFalse(await db.scalar(text('SELECT count(*) FROM product_supply_sources')))
            apply = query.model_copy(update={'confirmed':True, 'codes':['007'], 'preview_hash':preview['preview_hash']})
            if total:
                self.assertIsNone(preview['items'][0]['parent'])
                await db.execute(text("""INSERT INTO shop_products(shop_id, product_id, external_code, is_variant,
                    parent_code,external_product_id,external_variant_id,is_listed)
                    VALUES (:shop,:pid,'LEAF',true,'FAMILY','7','11',true)"""),
                    dict(shop=self.shop_id, pid=self.product_id))
                other = [dict(name='Veľkosť', value='L')]
                data = dict(product_id=7, parameters=other, variants=[
                    dict(variant_id=12, code='OTHER', parameters=other),
                    dict(variant_id=11, code='LEAF', parameters=opts)])
                await db.execute(text("""INSERT INTO shop_product_content(shop_id, external_code, data, pulled_at)
                    VALUES (:shop, 'FAMILY', CAST(:data AS jsonb),now())"""), dict(shop=self.shop_id, data=json.dumps(data)))
                current = await submit(query)
                self.assertEqual(current['items'][0]['hub_attributes'], opts)
                with self.assertRaises(readiness_cards.Changed):
                    await submit(apply)
                await db.execute(text("""UPDATE shop_product_content SET data=jsonb_set(data,
                    '{variants,1,parameters,0,value}', '"L"') WHERE shop_id=:shop"""), dict(shop=self.shop_id))
                self.assertFalse((await submit(query))['items'])
                await db.execute(text("DELETE FROM shop_product_content WHERE shop_id=:shop"), dict(shop=self.shop_id))
            with self.assertRaises(readiness_cards.Changed):
                await submit(apply, (None,{key:[(*row[:2],'4000000000013',*row[3:])]}))
            await db.execute(text("UPDATE supplier_feeds SET is_active=false WHERE supplier_id=:id"), {'id':self.supplier_id})
            self.assertFalse((await submit(query))['items'])
            with self.assertRaises(readiness_cards.Changed):
                await submit(apply)
            await db.execute(text("UPDATE supplier_feeds SET is_active=true WHERE supplier_id=:id"), {'id':self.supplier_id})
            await db.execute(text("""INSERT INTO product_variant_attributes(product_id,attribute_name,attribute_value)
                VALUES (:id,'Veľkosť','L')"""), {'id':self.product_id})
            self.assertFalse((await submit(query))['items'])
            await db.execute(text("UPDATE product_variant_attributes SET attribute_value='M' WHERE product_id=:id"),
                             {'id':self.product_id})
            with self.assertRaises(readiness_cards.Changed):
                await submit(apply)
            apply.preview_hash = (await submit(query))['preview_hash']
            self.assertEqual((await submit(apply))['saved'], 1)
            await db.flush()
            self.assertTrue((await submit(apply, None))['replayed'])
            self.assertFalse((await submit(query))['items'])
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
        self.assertEqual(shop["split"], dict(total=dict(parents=2, variants=1),
                                              linked=dict(parents=1, variants=0),
                                              missing=dict(parents=1, variants=1)))
        self.assertEqual(shop["split"], row["coverage"]["xtrek"]["split"])
        self.assertEqual(row["coverage"]["card_split"]["total"], dict(parents=1, variants=0))
        self.assertIsNone(row["coverage"]["feed"]["split"]["total"])
        self.assertEqual(result["unassigned"]["xtrek"], 1)
        self.assertEqual(result["unassigned_brands"], [
            dict(name="Shared", xtrek=dict(total=1, linked=0, split=dict(
                total=dict(parents=1, variants=0), linked=dict(parents=0, variants=0),
                missing=dict(parents=1, variants=0))), biketrek=None)])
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

    async def inventory_fixture(self):
        from datetime import datetime, timezone
        from catalog_fixtures import product
        from inventory_hub.db_models import SupplierFeed, SupplierFeedRun, FeedRunStatus
        from inventory_hub.services.catalog import store_catalog_records
        self.config('archive-fixture', {'name': 'Trail', 'is_active': True})
        now = datetime.now(timezone.utc)
        async with self.sessions.begin() as db:
            brand_id = await db.scalar(text("""
                INSERT INTO sku_brands(code,name,kind,suppliers,source_ref,created_by)
                VALUES ('QA','Trail Lab','brand','[{"name":"Trail"}]','test','test') RETURNING id"""))
            await db.execute(text("""INSERT INTO sku_brand_aliases(alias_key,brand_id,alias,source_ref,created_by)
                                  VALUES ('trail lab',:id,'Trail Lab','test','test')"""), {'id':brand_id})
            await db.execute(text("UPDATE products SET brand='Trail Lab',name='Model A1' WHERE id=:pid"), {'pid':self.product_id})
            await db.execute(text("INSERT INTO product_identifiers(product_id,value,identifier_type) VALUES (:id,'4000000000006','ean')"),
                             {'id': self.product_id})
            feed = SupplierFeed(supplier_id=self.supplier_id, code='products', name='Listing', feed_type='products')
            run = SupplierFeedRun(feed=feed, run_number=1, status=FeedRunStatus.completed, items_fetched=3)
            db.add(run)
            await db.flush()
            feed.last_run_id, feed.last_run_at = run.id, now
            items = []
            for n, ean in enumerate(['4000000000006','4000000000013','4000000000020'], 1):
                obj = product(n)
                obj.supplier, obj.code, obj.name = 'archive-fixture', f'V-{n}', f'Model A{n}'
                obj.brand, obj.eans = 'Trail Lab', [ean]
                if n == 2:
                    obj.manufacturer_code = '0002'
                    obj.mapping_provenance = {'fields': {'manufacturer_code': {
                        'manufacturer_code_confirmed':True,'value':'0002','scope':'feed','source':'mpn','revision':1}}}
                items.append((obj, {}))
            await store_catalog_records(db, feed, run, items, now)

    async def test_portal_follows_working_name_and_creation_rejects_duplicate_suppliers(self):
        async with self.sessions.begin() as db:
            await invoice_progress.add_names(db, [], invoice_progress.Roster(kind="goods",
                names=[dict(name="Trail Outfitters", aliases=["Old Trail"])]), "test")
        report = (await self.client.get('/suppliers/readiness?year=2026')).json()
        pending, = [r for r in report['items'] if r['card'] == 'pending']
        self.assertEqual(pending['invoice_download'], dict(status='unknown', checked=None, configured=False))
        review = dict(snapshot=report['snapshot'], expected=0, confirmed=True,
                      changes=[dict(subject=pending['subject'], status='order')])
        endpoint = '/suppliers/readiness/portals'
        for change, status in [(dict(subject='goods:missing', status='order'), 409),
                               (dict(subject=pending['subject'], status='untrusted'), 422)]:
            self.assertEqual((await self.client.post(endpoint, json=dict(review, changes=[change]))).status_code, status)
        response = await self.client.post(endpoint, json=review)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((await self.client.post(endpoint, json=review)).status_code, 409)
        new = dict(code='trail-outfitters', name='Trail  Outfitters', product_prefix='TR-')
        response = await self.client.post('/suppliers', json=new)
        self.assertEqual(response.status_code, 200, response.text)
        report = (await self.client.get('/suppliers/readiness?year=2025')).json()
        self.assertEqual(len([r for r in report['items'] if r['card']=='pending']), 0)
        row, = [r for r in report['items'] if r['code'] == new['code']]
        self.assertEqual(row['invoice_download']['status'], 'order')
        self.assertTrue(row['invoice_download']['checked'])
        self.assertIsNone(row['invoice_check'])
        self.assertIn('Old Trail', row['aliases'])
        self.config('retired', dict(name='Past Brand', is_active=False))
        for duplicate in ['Trail-Outfitters', 'OLD TRAIL', 'Past Brand', 'Trail Outfitters']:
            response = await self.client.post('/suppliers', json=dict(new, code='repeat', name=duplicate, product_prefix='ZZ-'))
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()['detail']['code'], 'supplier_identity_conflict')
        self.assertFalse(config_io.supplier_path('repeat').exists())
        self.assertEqual(await self.scalar("SELECT count(*) FROM uploaded_invoices"), 0)
        await self.assert_no_inventory_effects()

    def test_invoice_login_is_separate_from_catalog_and_portal(self):
        from inventory_hub.services.invoice_portals import configured
        login = dict(username='test', password='test')
        download = dict(web=dict(login=login), strategy='northfinder-web')
        self.assertTrue(configured('northfinder', download))
        self.assertFalse(configured('other', download))
        self.assertFalse(configured('northfinder', dict(download, strategy='manual')))
        self.assertFalse(configured('zookee', dict(download, strategy='zookee-web')))
        self.assertTrue(configured('zookee', dict(download, strategy='zookee-web', buyer_company_id='00000000')))

    async def test_brand_rules_are_versioned_and_block_only_new_cards(self):
        from inventory_hub.services.inventory_matching import plan, job
        await self.inventory_fixture()
        async with self.sessions.begin() as db:
            previous = await job.stamp(db)
            await db.execute(text("""INSERT INTO invoice_progress_names(kind,name_key,name,aliases,actor)
                VALUES ('goods','trail','Trail','{}','test')"""))
        report = (await self.client.get('/suppliers/readiness?year=2026')).json()
        change = dict(name='Trail Lab', supplier='archive-fixture', links_only=True)
        request = dict(snapshot=report['snapshot'], expected=0, changes=[change], confirmed=True)
        endpoint = '/suppliers/readiness/brands'
        for invalid in [dict(change, name='Made up'), dict(change, supplier='unknown')]:
            self.assertEqual((await self.client.post(endpoint, json=dict(request, changes=[invalid]))).status_code, 409)
        result = await self.client.post(endpoint, json=request)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((await self.client.post(endpoint, json=request)).status_code, 409)
        async with self.sessions.begin() as db:
            self.assertNotEqual(previous, await job.stamp(db))
            self.assertEqual(await db.scalar(text('SELECT supplier_code FROM invoice_progress_names')), 'archive-fixture')
            items, stats = await plan.build(db)
            self.assertEqual([i['source'] for i in items], ['link'], stats)
            self.assertEqual(stats['archive-fixture']['held'], 1)
        fresh = (await self.client.get('/suppliers/readiness?year=2026')).json()
        self.assertEqual(fresh['brand_assignments']['rules']['trail lab'], change)
        request.update(snapshot=fresh['snapshot'], expected=result.json()['revision'],
                       changes=[dict(change, supplier=None, links_only=False)])
        self.assertEqual((await self.client.post(endpoint, json=request)).status_code, 200)
        async with self.sessions() as db:
            self.assertEqual(len((await plan.build(db))[0]), 2)

    async def test_moon_master_upload_and_refresh(self):
        from starlette.datastructures import UploadFile
        from test_ticket_to_the_moon import workbook
        from inventory_hub.services import catalog
        code = 'ticket-to-the-moon'
        self.config(code, {'name':'Ticket To The Moon', 'product_code_prefix':'TM-', 'is_active':True})
        async with self.sessions.begin() as db:
            result = await catalog.upload_masterdata(db, code, UploadFile(workbook(), filename='master.xlsx'))
            self.assertEqual(result['new'], 2)
        row = (await self.rows_for(2026))[code]
        self.assertIsNone(row['invoice_check'])
        self.assertTrue(row['feed_configured'])
        self.assertEqual(row['coverage']['feed']['total'], 2)
        self.assertEqual(row['formats'], ['PDF'])
        async with self.sessions.begin() as db:
            self.assertTrue((await catalog.catalog_status(db, code))['sources'][0]['configured'])
            self.assertEqual((await catalog.refresh_catalog(db, code))['new'], 0)
            self.assertFalse(await db.scalar(text("SELECT count(*) FROM product_supply_sources")))

    async def test_matching_existing_alias_requires_the_same_barcode_owner(self):
        from inventory_hub.services.inventory_matching import plan, write
        await self.inventory_fixture()
        async with self.sessions.begin() as db:
            await db.execute(text("""INSERT INTO product_identifiers(product_id,value,identifier_type,supplier_id)
                                  VALUES (:id,'V-1','supplier_sku',:sid),(:id,'V-2','supplier_sku',:sid)"""),
                             dict(id=self.product_id, sid=self.supplier_id))
            await db.execute(text("""UPDATE products SET source_supplier_product_id=(
                SELECT id FROM supplier_products WHERE supplier_id=:sid AND supplier_sku='V-1') WHERE id=:pid"""),
                dict(sid=self.supplier_id, pid=self.product_id))
            items, stats = await plan.build(db)
            self.assertEqual([(i['source'], i['sku']) for i in items], [('link', 'ARCHIVE-1')], stats)
            delta, receipts = await write.page(db, items, 7, 'test')
            self.assertEqual((delta['created'], delta['linked']), (0, 1), receipts)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM product_identifiers WHERE value='V-1'")), 1)
            self.assertFalse((await plan.build(db))[0])
            await db.execute(text("UPDATE product_supply_sources SET is_active=false"))
            self.assertFalse((await plan.build(db))[0])
            self.assertEqual((await write.page(db, items, 7, 'test'))[0]['skipped'], 1)
        await self.assert_no_inventory_effects()

    def test_existing_card_needs_a_full_model_and_all_axes(self):
        from catalog_fixtures import product
        from inventory_hub.services.inventory_matching.existing import matches
        offer = product(variant_relationship='explicit', group_name='Test | Alpha',
                        variant_attributes=[dict(name='Veľkosť', value='S'), dict(name='Farba', value='čierna')])
        card = dict(name='Test | Alpha S Black', sku='A-001', brand='Test', attributes=[])
        self.assertTrue(matches(card, offer))
        self.assertFalse(matches(dict(card, name='Test | Alpha XS Black'), offer))
        self.assertFalse(matches(dict(card, name='Test | Alpha'), offer))
        attrs = [dict(name='Color', value='black'), dict(name='Size', value='S')]
        self.assertTrue(matches(dict(card, name='Test | Alpha', attributes=attrs), offer))
        self.assertFalse(matches(dict(card, name='Test | Alpha Pro', attributes=attrs), offer))
        self.assertFalse(matches(dict(card, attributes=[dict(name='Size', value='M')]), offer))
        offer.name = offer.group_name = 'Pánske nohavice ALPHA 2'
        offer.supplier, offer.brand, offer.code = 'northfinder', 'NORTHFINDER', '123456-114-201'
        card.update(brand='Northfinder', sku='ZZ-123AB-114S', name='Northfinder | Alpha II S Black')
        self.assertTrue(matches(card, offer))
        self.assertTrue(matches(dict(card, name='Northfinder | Alpha II – ZZ-123AB-114S'), offer))
        ref = 'NF-' + offer.code
        encoded = dict(card, name='Northfinder Alpha II – ' + ref, sku=ref)
        self.assertTrue(matches(encoded, offer))
        self.assertFalse(matches(dict(encoded, sku='NF-123456-114-202'), offer))
        for title in ['Alpha S Black', 'Alpha III S Black', 'Alpha II XS Black', 'Alpha II S Blue']:
            self.assertFalse(matches(dict(card, name=title), offer))
        for sku in ['ZZ-123AB-112S', 'ZZ-123AB-114XS']:
            self.assertFalse(matches(dict(card, sku=sku), offer))

    async def test_all_catalogues_show_possible_cards_including_mixed_gap_pages(self):
        await self.inventory_fixture()
        report = (await self.client.get('/suppliers/readiness?year=2026')).json()
        row = next(r for r in report['items'] if r['code'] == 'archive-fixture')
        counts = row['coverage']['feed']['preview']
        self.assertEqual(counts, dict(candidate=1, unresolved=2))
        page = (await self.client.get('/suppliers/readiness/gaps', params=dict(
            snapshot=report['snapshot'], supplier='archive-fixture', source='feed'))).json()
        self.assertEqual(page['total'], 3)
        self.assertEqual({r['code']: r['reason'] for r in page['items']},
                         {'V-1': 'candidate', 'V-2': 'unresolved', 'V-3': 'unresolved'})
        self.assertEqual(page['items'][0]['hub_sku'], 'ARCHIVE-1')
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_supply_sources"), 0)

    async def test_xtrek_cache_as_independent_evidence_and_unprefixed_owner_guard(self):
        from datetime import datetime, timezone
        from inventory_hub.services import supplier_shop_coverage as shops
        from inventory_hub.services.inventory_matching import plan, write
        await self.inventory_fixture()
        async with self.sessions.begin() as db:
            sid = await db.scalar(text("SELECT id FROM shops WHERE code='xtrek'"))
            self.assertTrue(sid)
            store = [dict(product_id=3, code='QA-NEW', manufacturer='Trail Lab', ean='4000000000020',
                          descriptions=[{'language':'sk','name':'Model A3'}]),
                     dict(product_id=4, code='QA-ARCHIVE-1', manufacturer='Trail Lab', ean='4000000000037',
                          descriptions=[{'language':'sk','name':'Different title'}])]
            snapshot = shops._bike_leaves(sid, store, datetime.now(timezone.utc), strict=True)
            with patch.object(shops, '_xtrek_upgates', return_value=snapshot):
                items, stats = await plan.build(db)
                self.assertEqual([(i['source'], i['sku']) for i in items],
                    [('link','ARCHIVE-1'),('xtrek_upgates','QA-NEW'),('catalog','QA-0002')], stats)
                delta, receipts = await write.page(db, items, 7, 'test')
                self.assertEqual((delta['created'], delta['linked']), (2,3), receipts)
                self.assertFalse((await plan.build(db))[0])
                self.assertEqual(await db.scalar(text("SELECT created_from_source FROM products WHERE sku='QA-NEW'")),
                                 'upgates:xtrek')
                self.assertEqual(await db.scalar(text("SELECT count(*) FROM shop_products")), 0)
        await self.assert_no_inventory_effects()

    async def stock_fixture(self, records, *, refs=None):
        from inventory_hub.services import supplier_availability as service
        from inventory_hub.supplier_availability_types import SupplierAvailabilityInput
        await self.inventory_fixture()
        self.config('archive-fixture', {
            'name': 'Trail', 'is_active': True,
            'feeds': {'sources': {'stock': {'type': 'stock', 'catalog_parser': 'zookee',
                                           'remote': {'url': 'https://supplier.example.test/stock'}}}},
            'adapter_settings': {'manufacturer_references': {'products': refs or {}}},
        })
        async with self.sessions.begin() as db:
            await db.execute(text("""UPDATE supplier_products SET attributes=jsonb_set(attributes,
                '{catalog,warnings}', '["stock_feed_only"]') WHERE supplier_sku='V-2'"""))
            await service.configure(db, 'archive-fixture',
                SupplierAvailabilityInput(expected_revision=0, enabled=True, feed_key='stock'))
            await db.flush()
            run = await service.start_run(db, self.supplier_id)
            await service.accept_run(db, run, records)
        return run

    async def test_stock_only_requires_current_positive_quantity_at_preview_and_write(self):
        from inventory_hub.services.inventory_matching import plan, write, job
        from inventory_hub.services.supplier_availability_source import observation
        run = await self.stock_fixture([observation('V-2', '1+')])
        async with self.sessions.begin() as db:
            items, stats = await plan.build(db)
            stock = [i for i in items if i['source'] == 'stock']
            self.assertEqual([i['sku'] for i in stock], ['QA-0002'], stats)
            self.assertEqual(stock[0]['stock_run'], run['run_id'])
            self.assertEqual(stats['archive-fixture']['stock'], 1)
            # A different pack, a stale/missing row, boolean flag, a fraction
            # or zero can never authorize creating a card from this source.
            for change in (
                "raw='{\"identity\":{\"ean\":\"4000000000006\"}}'",
                "expires_at=observed_at",
                "quantity=NULL,quantity_kind='boolean'",
                "quantity=0.5",
                "quantity=0,available=false",
            ):
                async with db.begin_nested() as sp:
                    await db.execute(text("UPDATE supplier_availability_observations SET "+change+
                                         " WHERE supplier_sku='V-2'"))
                    after, _ = await plan.build(db)
                    self.assertEqual([i['source'] for i in after], ['link'], change)
                    self.assertEqual((await write.page(db, stock, 7, 'test'))[0]['skipped'], 1)
                    await sp.rollback()
            stamp = await job.stamp(db)
            async with db.begin_nested() as sp:
                await db.execute(text("UPDATE supplier_availability_settings SET revision=revision+1"))
                self.assertNotEqual(await job.stamp(db), stamp)
                self.assertEqual([i['source'] for i in (await plan.build(db))[0]], ['link'])
                await sp.rollback()
            delta, receipts = await write.page(db, items, 7, 'test')
            self.assertEqual((delta['created'], delta['linked']), (1, 2), receipts)
            self.assertFalse((await plan.build(db))[0])
            self.assertEqual((await write.page(db, stock, 8, 'test'))[0]['skipped'], 1)
        await self.assert_no_inventory_effects()

    async def test_stock_only_invoice_exception_requires_exact_pack_and_existing_sku_proof(self):
        from inventory_hub.services.inventory_matching import plan, write
        from inventory_hub.services.supplier_availability_source import observation
        await self.stock_fixture([observation('V-2', '0')])
        async with self.sessions.begin() as db:
            self.assertEqual([i['source'] for i in (await plan.build(db))[0]], ['link'])
            await invoice_archive.ingest_invoice(db, direction='purchase',source_kind='upload',source_key='order',
                service_invoice=False, supplier_id=self.supplier_id,
                metadata={'invoice_number':'order','invoice_date':'2026-01-02','document_type':'invoice'},
                lines=[{'line_number':1,'supplier_sku':'V-2','quantity':'1','product_name':'Model A2',
                        'ean':'4000000000013'}],files=[])
            items, stats = await plan.build(db)
            self.assertEqual([i['source'] for i in items], ['link','invoice'], stats)
            self.assertEqual((await write.page(db, items, 7, 'test'))[0]['created'], 1)
        await self.assert_no_inventory_effects()

    async def test_independent_stock_creates_only_verified_pack_and_preserves_catalog(self):
        from inventory_hub.services.inventory_matching import plan, write
        from inventory_hub.services.supplier_availability_source import observation
        records = []
        for code, ean in [('EXTRA', '4000000000037'), ('NO-PROOF', '4000000000044'),
                          ('WRONG-CODE', '4000000000020'), ('NO-EAN', '')]:
            fact = observation(code, '1')
            fact.raw['identity'] = dict(ean=ean, title='Extra '+code, brand='Trail Lab')
            records.append(fact)
        await self.stock_fixture(records, refs={'EXTRA': dict(brand='Trail Lab', gtin='4000000000037',
            manufacturer_code='TRUE-4', source_ref='https://supplier.example.test/pack')})
        async with self.sessions.begin() as db:
            items, stats = await plan.build(db)
            stock = [i for i in items if i.get('stock_run')]
            self.assertEqual([i['sku'] for i in stock], ['QA-TRUE-4'], stats)
            self.assertGreaterEqual(stats['archive-fixture']['conflict'], 1)
            self.assertGreaterEqual(stats['archive-fixture']['proof'], 1)
            self.assertFalse(await db.scalar(text("SELECT count(*) FROM supplier_products WHERE supplier_sku='EXTRA'")))
            delta, receipts = await write.page(db, stock, 7, 'test')
            self.assertEqual((delta['created'], delta['linked']), (1, 1), receipts)
            self.assertTrue(receipts[0]['offer_id'])
            self.assertEqual(await db.scalar(text("""SELECT attributes->'supplier_identity'->>'source'
                FROM supplier_products WHERE supplier_sku='EXTRA'""")), 'supplier_availability')
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM supplier_products WHERE source_feed_id IS NOT NULL")), 3)
            self.assertEqual((await write.page(db, stock, 8, 'test'))[0]['skipped'], 1)
            self.assertFalse([i for i in (await plan.build(db))[0] if i.get('stock_run')])
        await self.assert_no_inventory_effects()

    async def test_stock_without_title_needs_independent_identity_and_resists_reuse(self):
        from inventory_hub.services.inventory_matching import plan, write
        from inventory_hub.services.supplier_availability_source import observation
        raw = observation('ARCHIVE-1', '0')
        raw.raw['identity'] = {'ean':'4000000000006'}
        extra = observation('SPARE', '2')
        extra.raw['identity'] = {'ean':'4000000000037'}
        await self.stock_fixture([raw,extra])
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE supplier_products SET is_active=false WHERE supplier_sku='V-1'"))
            items, stats = await plan.build(db)
            self.assertEqual([(i['source'],i['sku']) for i in items], [('link','ARCHIVE-1')], stats)
            self.assertGreater(stats['archive-fixture']['identity'], 0)
            async with db.begin_nested() as sp:
                await db.execute(text("UPDATE supplier_availability_observations SET raw=jsonb_set(raw,"
                    "'{identity,ean}',to_jsonb('4000000000044'::text)) WHERE supplier_sku='ARCHIVE-1'"))
                self.assertEqual((await write.page(db, items, 7, 'test'))[0]['skipped'], 1)
                await sp.rollback()
            delta, receipts = await write.page(db, items, 7, 'test')
            self.assertEqual((delta['created'], delta['linked']), (0, 1), receipts)
            self.assertFalse((await plan.build(db))[0])
        await self.assert_no_inventory_effects()

    async def test_stock_only_omission_in_new_partial_run_does_not_reuse_prior_quantity(self):
        from inventory_hub.services.inventory_matching import plan, write
        from inventory_hub.services import supplier_availability as service
        from inventory_hub.services.supplier_availability_source import observation
        from inventory_hub.supplier_availability_types import SupplierAvailabilityRunInput
        await self.stock_fixture([observation('V-2', '1'), observation('OTHER', '5')])
        async with self.sessions.begin() as db:
            before, _ = await plan.build(db)
            stock = [i for i in before if i['source']=='stock']
            self.assertEqual(len(stock), 1)
            await service.request_run(db, 'archive-fixture', SupplierAvailabilityRunInput(expected_revision=1))
            second = await service.start_run(db, self.supplier_id)
            await service.accept_run(db, second, [observation('OTHER','4')])
            self.assertEqual(await db.scalar(text("""SELECT quantity FROM supplier_availability_observations
                WHERE supplier_sku='V-2'""")), 1)
            self.assertEqual([i['source'] for i in (await plan.build(db))[0]], ['link'])
            self.assertEqual((await write.page(db, stock, 7, 'test'))[0]['skipped'], 1)
        await self.assert_no_inventory_effects()

    async def test_inventory_matching(self):
        from inventory_hub.services.inventory_matching import plan, write
        await self.inventory_fixture()
        async with self.sessions.begin() as db:
            items, stats = await plan.build(db)
            self.assertEqual([(i['source'], i['sku']) for i in items], [('link','ARCHIVE-1'),('catalog','QA-0002')], stats)
            self.assertEqual(stats['archive-fixture']['proof'], 1)
            self.assertFalse(await db.scalar(text("SELECT count(*) FROM product_supply_sources")))
            delta, receipts = await write.page(db, items, 7, 'test')
            self.assertEqual((delta['created'],delta['linked']), (1,2), receipts)
        async with self.sessions.begin() as db:
            self.assertFalse((await plan.build(db))[0])
            self.assertEqual((await write.page(db, items, 7, 'test'))[0]['skipped'], 2)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM product_sku_identities")), 1)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM product_supply_sources")), 2)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM shop_products")), 0)
        await self.assert_no_inventory_effects()

    async def test_matching_status_with_skipped_batch_is_readable_without_replay(self):
        from inventory_hub.services.inventory_matching import job
        route = '/suppliers/readiness/matching'
        async with self.sessions.begin() as db:
            row = job.record(db, 'watching', dict(enabled=True, hours=24, minutes=5, skipped=7,
                created=1, linked=2, actor='fixture', stamp='private', checked=0), total=3)
            row.items_success, row.items_skipped = 2, 1
        for _ in range(2):
            response = await self.client.get(route)
            self.assertEqual(response.status_code, 200)
            result = response.json()
            self.assertEqual((result['done'], result['skipped'], result['linked'], result['created']), (3,1,2,1))
            self.assertFalse({'actor','stamp','checked'} & result.keys())
        response = await self.client.post(route, json=dict(action='schedule', expected=result['id'], minutes=15))
        self.assertEqual(response.json()['minutes'], 15)
        self.assertEqual(await self.scalar("SELECT count(*) FROM sync_log WHERE sync_type='inventory_match_batch'"), 0)
        await self.assert_no_inventory_effects()

    async def test_inventory_worker(self):
        from inventory_hub.services.inventory_matching import job
        await self.inventory_fixture()
        route = '/suppliers/readiness/matching'
        self.assertEqual((await self.client.post(route, json={'action':'preview','expected':0}, headers={'Authorization':''})).status_code,401)
        self.assertEqual((await self.client.post(route, json={'action':'preview','expected':0,'minutes':0})).status_code,422)
        request = (await self.client.post(route, json={'action':'preview','expected':0})).json()
        self.assertEqual(request['state'],'checking')
        await job.cycle(self.sessions.begin)
        pending = (await self.client.get(route)).json()
        self.assertEqual(pending['state'],'ready',pending)
        self.assertEqual(pending['total'], 2)
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_supply_sources"), 0)
        data = dict(expected=pending['id'],action='enable',preview=pending['preview'])
        self.assertEqual((await self.client.post(route,json=dict(data,preview='0'*64))).status_code,409)
        self.assertEqual((await self.client.post(route,json=data)).status_code,200)
        self.assertEqual((await self.client.post(route,json=data)).status_code,409)
        await job.cycle(self.sessions.begin)
        result = (await self.client.get(route)).json()
        self.assertEqual(result['state'],'watching',result)
        self.assertEqual((result['created'],result['linked'],result['skipped']), (1,2,0))
        await job.cycle(self.sessions.begin)
        self.assertEqual((await self.client.get(route)).json()['id'],result['id'])
        from datetime import timedelta
        with patch.object(job,'now',return_value=job.now()+timedelta(minutes=6)):
            await job.cycle(self.sessions.begin)
            self.assertEqual((await self.client.get(route)).json()['id'],result['id'])
        with patch.object(job,'now',return_value=job.now()+timedelta(hours=25)):
            await job.cycle(self.sessions.begin)
            await job.cycle(self.sessions.begin)
        daily = (await self.client.get(route)).json()
        self.assertEqual((daily['state'], daily['total']),('watching',0),daily)
        self.assertEqual(daily['cumulative']['archive-fixture'],{'saved_links':2,'saved_cards':1})
        stopped = (await self.client.post(route,json=dict(expected=daily['id'],action='stop'))).json()
        self.assertEqual((stopped['state'],stopped['enabled']),('stopped',False))
        await self.assert_no_inventory_effects()

    async def test_matching_changes_require_a_new_preview_and_disabled_source_stays_disabled(self):
        from inventory_hub.services.inventory_matching import job, plan
        await self.inventory_fixture()
        route = '/suppliers/readiness/matching'
        await self.client.post(route, json={'action':'preview','expected':0})
        await job.cycle(self.sessions.begin)
        pending = (await self.client.get(route)).json()
        async with self.sessions.begin() as db:
            await db.execute(text("""INSERT INTO product_supply_sources(product_id,supplier_product_id,is_active)
                SELECT :id,id,false FROM supplier_products WHERE supplier_sku='V-1'"""), {'id':self.product_id})
        await self.client.post(route,json=dict(expected=pending['id'],action='enable',preview=pending['preview']))
        await job.cycle(self.sessions.begin)
        fresh = (await self.client.get(route)).json()
        self.assertEqual((fresh['state'],fresh['enabled'],fresh['changed'],fresh['total']),('ready',False,True,1))
        self.assertEqual(fresh['stats']['archive-fixture']['held'],1)
        self.assertEqual(await self.scalar("SELECT count(*) FROM products"),1)
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_supply_sources WHERE is_active"),0)
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE supplier_feeds SET last_run_status='failed'"))
            self.assertFalse((await plan.build(db))[0])
            await db.execute(text("UPDATE supplier_feeds SET last_run_status='completed'"))
            await db.execute(text("UPDATE supplier_products SET ean='4000000000013' WHERE supplier_sku='V-3'"))
            self.assertFalse((await plan.build(db))[0])
        await self.assert_no_inventory_effects()

    async def test_matching_invoice_and_complete_atomer_leaf_priority(self):
        import hashlib
        from inventory_hub.services.inventory_matching import plan, write
        await self.inventory_fixture()
        csv = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
               "MODEL;;1;1;Model;Trail Lab;\n"
               "EX-1;MODEL;2;1;Model A3;Trail Lab;4000000000020\n"
               "EX-2;;3;1;Test M;Trail Lab;4000000000037\n").encode()
        async with self.sessions.begin() as db:
            await db.execute(text("""
                INSERT INTO atomer_availability_admin_sources(id,complete,source_sha256,imported_at,content)
                VALUES (1,true,:sha,now(),:csv)
            """), {'sha': hashlib.sha256(csv).hexdigest(), 'csv': csv})
            await invoice_archive.ingest_invoice(db, direction='purchase',source_kind='upload',source_key='order',
                service_invoice=False, supplier_id=self.supplier_id,
                metadata={'invoice_number':'order','invoice_date':'2026-01-02','document_type':'invoice'},
                lines=[{'line_number':1,'supplier_sku':'V-2','quantity':'1','product_name':'Model A2',
                        'ean':'4000000000013'}],files=[])
            items, stats = await plan.build(db)
            self.assertEqual([(i['source'],i['sku']) for i in items],
                             [('link','ARCHIVE-1'),('xtrek','EX-1'),('xtrek','EX-2'),('invoice','QA-0002')],stats)
            delta, receipts = await write.page(db,items,15,'test')
            self.assertEqual((delta['created'],delta['linked']), (3,3),receipts)
            self.assertFalse((await plan.build(db))[0])
        await self.assert_no_inventory_effects()

    async def test_lasting_verified_xml_guarded_creation_resume_and_replay(self):
        from datetime import datetime, timezone
        from test_lasting_catalog import PRODUCTS
        from inventory_hub.adapters import lasting_catalog
        from inventory_hub.db_models import SupplierFeed, SupplierFeedRun, FeedRunStatus
        from inventory_hub.services import catalog
        from inventory_hub.services.inventory_matching import plan, write
        self.config('lasting', {'name': 'Lasting', 'is_active': True})
        path = self.data_root / 'listing.xml'
        path.write_text(PRODUCTS.replace('SOCK 900', 'Testmerino čierne'))
        now = datetime.now(timezone.utc)
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE suppliers SET code='lasting', name='Lasting' WHERE id=:sid"),{'sid':self.supplier_id})
            await db.execute(text("""INSERT INTO sku_brands(code,name,kind,suppliers,source_ref,created_by)
                VALUES ('LA','Lasting','brand','[{"name":"Lasting"}]','test','test')"""))
            await db.execute(text("""INSERT INTO sku_brand_aliases(alias_key,brand_id,alias,source_ref,created_by)
                SELECT 'lasting',id,name,'test','test' FROM sku_brands WHERE code='LA'"""))
            feed = SupplierFeed(supplier_id=self.supplier_id,code='products',name='Listing',feed_type='products')
            run = SupplierFeedRun(feed=feed,run_number=1,status=FeedRunStatus.completed,items_fetched=2)
            db.add(run)
            await db.flush()
            feed.last_run_id, feed.last_run_at = run.id, now
            await catalog.store_catalog_records(db,feed,run,lasting_catalog.parse_catalog(path,'lasting',{}),now)
            await db.flush()
            items, stats = await plan.build(db)
            self.assertEqual([x['sku'] for x in items], ['LA-SOCK-900M','LA-SOCK-900S'], stats)
            delta, receipts = await write.page(db,items[:1],17,'test')
            self.assertEqual((delta['created'],delta['linked']), (1,1),receipts)
            self.assertEqual((await write.page(db,items[:1],18,'test'))[0]['skipped'],1)
            self.assertEqual([x['sku'] for x in (await plan.build(db))[0]], ['LA-SOCK-900S'])
            await db.execute(text("UPDATE supplier_feed_items_raw SET raw_data='{}' WHERE run_id=:run"),{'run':run.id})
            self.assertEqual((await write.page(db,items[1:],19,'test'))[0]['skipped'],1)
            self.assertFalse((await plan.build(db))[0])
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM product_sku_identities WHERE source_ref LIKE 'lasting:%'")),1)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM products WHERE sku LIKE 'LA-%'")),1)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM shop_products")),0)
        await self.assert_no_inventory_effects()

    async def test_ariga_native_sku_and_model_without_inventing_a_barcode(self):
        from datetime import datetime, timezone
        from catalog_fixtures import product
        from inventory_hub.db_models import SupplierFeed, SupplierFeedRun, FeedRunStatus
        from inventory_hub.services import catalog, supplier_shop_coverage as shops
        from inventory_hub.services.inventory_matching import plan, write
        self.config('ariga', {'name': 'Ariga', 'is_active': True})
        now = datetime.now(timezone.utc)
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE suppliers SET code='ariga', name='Ariga' WHERE id=:sid"),{'sid':self.supplier_id})
            bike_id = await db.scalar(text("SELECT id FROM shops WHERE code='biketrek'"))
            await db.execute(text("""INSERT INTO sku_brands(code,name,kind,suppliers,source_ref,created_by)
                VALUES ('FX','Fenix','brand','[{"name":"Ariga"}]','test','test')"""))
            feed = SupplierFeed(supplier_id=self.supplier_id,code='products',name='Listing',feed_type='products')
            run = SupplierFeedRun(feed=feed,run_number=1,status=FeedRunStatus.completed,items_fetched=4)
            db.add(run)
            await db.flush()
            feed.last_run_id, feed.last_run_at = run.id, now
            store, records = [], []
            for n, (code, local, barcode) in enumerate([('LR60R','LR60R',''),('HM70R','HM70R','4000000000037'),
                    ('LR50R','LR50',''),('LR40R','LR40R','invalid')],1):
                obj = product(n)
                obj.supplier,obj.code,obj.name = 'ariga',code,'Svítilna Fenix '+code
                obj.brand,obj.eans = 'Fenix',[]
                records.append((obj,{}))
                store.append(dict(product_id=n, code='FX-'+code, manufacturer='Fenix',ean=barcode,
                                  descriptions=[{'language':'sk','name':'Fenix | '+local}]))
            await catalog.store_catalog_records(db,feed,run,records,now)
            await db.flush()
            with patch.object(shops,'_biketrek',return_value=shops._bike_leaves(bike_id,store,now,strict=True)):
                items, stats = await plan.build(db)
                self.assertEqual([x['sku'] for x in items],['FX-HM70R','FX-LR60R'],stats)
                delta, receipts = await write.page(db,items,14,'test')
                self.assertEqual((delta['created'],delta['linked']), (2,2),receipts)
                self.assertFalse((await plan.build(db))[0])
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM product_identifiers WHERE identifier_type='ean'")),1)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM shop_products")),0)
        await self.assert_no_inventory_effects()

    async def test_vavrys_tilak_review_uses_shop_evidence_and_checks_again_on_apply(self):
        import hashlib
        from datetime import datetime, timezone
        from inventory_hub.services import supplier_shop_coverage as shops

        for code in ('tilak', 'vavrys'):
            self.config(code, dict(name=code.title(), is_active=True))
        csv = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
               "MODEL;;1;1;Model;Tilak;\n"
               "TI-ALFA-BLACK-L;MODEL;2;1;Tilak | Alfa L Black;Tilak;\n").encode()
        fresh = [
            dict(code='P100005', parent='FI', name='Primus | Classic Bottle Black', brand='Primus', ean='4000000000044'),
            dict(code='P100006', name='Primus | Stove II', brand='Primus', ean='4000000000051'),
            dict(code='P100001', parent='P100001', name='Primus | Stove', brand='Primus', ean='4000000000006'),
            dict(code='P100002', name='Primus | Bottle', brand='Primus', ean='4000000000014'),
            dict(code='P100003', name='Primus | Flask', brand='Primus', ean='4000000000020'),
            dict(code='P100004', name='Primus | Pot', brand='Primus', ean='4000000000020'),
            dict(code='TI-ALFA-BLACK-M', name='Tilak | Alfa M Čierna', brand='Tilak'),
            dict(code='TI-ALFA-BLACK-S', name='Tilak | Alfa M Red', brand='Tilak'),
            dict(code='TI-ALFA-BLACK-XS', name='Tilak | Alfa XS Black', brand='Tilak'),
            dict(code='TI-ALFA-BLACK-XL', name='Tilak | Alfa XL Black', brand='Tilak')]
        async with self.sessions.begin() as db:
            bike_id = await db.scalar(text("SELECT id FROM shops WHERE code='biketrek'"))
            await db.execute(text("""INSERT INTO sku_brands(code, name, kind, suppliers, source_ref, created_by)
                VALUES ('TI','Tilak','brand','[{"name":"Tilak"}]','test','test'),
                       ('PM','Primus','brand','[{"name":"Vavrys"}]','test','test')"""))
            await db.execute(text("""INSERT INTO atomer_availability_admin_sources
                (id,complete,source_sha256,imported_at,content) VALUES (1,true,:sha,now()-interval '2 days',:csv)"""),
                dict(sha=hashlib.sha256(csv).hexdigest(), csv=csv))
            await db.execute(text("""INSERT INTO atomer_progress_sources(imported_at,identities,sha256,source_rows)
                VALUES (now(), CAST(:items AS jsonb), repeat('b',64), :n)"""), dict(items=json.dumps(fresh), n=len(fresh)))
        now = datetime.now(timezone.utc)
        variants = [dict(code='TI-ALFA-BLACK-'+size,variant_id=i,product_code='TI-ALFA',product_id=7)
                    for i,size in enumerate(('L','M','S','XL'),1)]
        variants[0]['parameters'] = [dict(name='Veľkosť', value='L'),dict(name='Farba', value='Black')]
        variants[-1]['ean'] = '4000000000037'
        family = dict(code='TI-ALFA',product_id=7,manufacturer='Tilak',variants=variants,
                      descriptions=[dict(language='sk', title='Tilak | Alfa – pánske nohavice')])
        supplier_meta = [dict(key='supplier_name', value='Vavrys (Primus nové)')]
        child = dict(code='PR-P100005', variant_id=832, product_code='PR-FI', product_id=200,
                     parameters=[dict(name='Farba', value='Black')], ean='4000000000044')
        bottle = dict(code='PR-FI', product_id=200, manufacturer='Primus', variants=[child], metas=supplier_meta,
                      descriptions=[dict(language='sk', title='Primus Classic – termoska')])
        stove = dict(code='PR-P100006', product_id=201, manufacturer='Primus', metas=supplier_meta, ean='4000000000051')
        def read(shop_id, strict=False, reviewed_variants=frozenset()):
            self.assertFalse(reviewed_variants)
            return shops._bike_leaves(shop_id, [family, bottle, stove], now, strict=strict)
        self.enterContext(patch.object(shops, '_biketrek', side_effect=read))
        route = '/suppliers/readiness/cards/'
        for supplier, brand, expected in (('tilak','Tilak',['TI-ALFA-BLACK-L','TI-ALFA-BLACK-M']),
                                          ('vavrys','Primus',['P100001','P100005','P100006'])):
            report = (await self.client.get('/suppliers/readiness?year=2026')).json()
            scope = dict(snapshot=report['snapshot'], supplier=supplier, brand=brand, source='xtrek')
            preview = await self.client.post(route+'preview', json=scope)
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertCountEqual([row['code'] for row in preview.json()['items']], expected)
            excluded = {i['code']: i['reason'] for i in preview.json()['excluded']}
            self.assertEqual(preview.json()['checked'], len(expected) + len(excluded))
            if supplier == 'vavrys':
                self.assertEqual(excluded, {'P100002':'primus', 'P100003':'shopEan', 'P100004':'shopEan'})
            else:
                self.assertEqual(excluded['TI-ALFA-BLACK-XS'], 'tilak')
            blocked = dict(scope, codes=[next(iter(excluded))], confirmed=True, preview_hash=preview.json()['preview_hash'])
            self.assertEqual((await self.client.post(route+'apply', json=blocked)).status_code, 409)
            data = dict(scope, codes=expected, confirmed=True, preview_hash=preview.json()['preview_hash'])
            if supplier == 'vavrys':
                self.assertEqual({i.get('bike_code') for i in preview.json()['items']}, {None,'PR-P100005','PR-P100006'})
                for attr, value in [('code','WRONG'), ('ean','4000000000075'), ('product_code','PR-OTHER'),
                                    ('parameters',[dict(name='Farba',value='Red')])]:
                    orig, child[attr] = child[attr], value
                    self.assertEqual((await self.client.post(route+'apply', json=data)).status_code, 409)
                    child[attr] = orig
                supplier_meta[0]['value'] = 'Other supplier'
                self.assertEqual((await self.client.post(route+'apply', json=data)).status_code, 409)
                supplier_meta[0]['value'] = 'Vavrys (Primus nové)'
            if supplier == 'tilak':
                ref = 'TI-ALFA-BLACK-XS\t300\tAlfa\tBlack\tXS'
                for bad in (ref+'\n'+ref, ref+'\n'+ref.replace('XS','XXL'), ref.replace('\t300', '\t-1')):
                    self.assertEqual((await self.client.post(route+'preview', json=dict(scope, variant_evidence=bad))).status_code,409)
                for wrong in (ref.replace('Black', 'Red'), ref.replace('300','2'), ref.replace('Alfa','Beta')):
                    self.assertFalse((await self.client.post(route+'preview', json=dict(scope,variant_evidence=wrong))).json()['items'])
                with_file = dict(scope, variant_evidence=ref)
                single = (await self.client.post(route+'preview', json=with_file)).json()
                self.assertEqual([(i['code'], i['native_id']) for i in single['items']], [('TI-ALFA-BLACK-XS','300')])
                write = dict(with_file, codes=['TI-ALFA-BLACK-XS'], confirmed=True, preview_hash=single['preview_hash'])
                self.assertEqual((await self.client.post(route+'apply', json={**write,'variant_evidence':ref.replace('300','301')})).status_code,409)
                self.assertEqual((await self.client.post(route+'apply', json=write)).json()['saved'], 1)
                variants[0]['parameters'][0]['value'] = 'XS'
                self.assertEqual((await self.client.post(route+'apply', json=data)).status_code, 409)
                variants[0]['parameters'][0]['value'] = 'L'
                variants[0]['variant_id'] = 999
                self.assertEqual((await self.client.post(route+'apply', json=data)).status_code, 409)
                variants[0]['variant_id'] = 1
            self.assertEqual((await self.client.post(route+'apply', json={**data,'codes':['OTHER']})).status_code, 409)
            for replay in (False, True):
                result = await self.client.post(route+'apply', json=data)
                self.assertEqual(result.json(), {'saved':len(expected), 'skipped':0, 'replayed':replay})
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE brand IN ('Tilak','Primus')"), 6)
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_identifiers WHERE identifier_type='ean'"), 3)
        self.assertEqual(await self.scalar("""SELECT count(*) FROM product_identifiers i JOIN products p ON p.id=i.product_id
            WHERE i.identifier_type='internal_sku' AND i.value='PR-' || p.sku AND p.brand='Primus'"""), 2)
        self.assertEqual(await self.scalar("SELECT count(*) FROM shop_products"), 0)
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_supply_sources"), 0)
        await self.assert_no_inventory_effects()

    async def test_compact_shop_evidence_keeps_slovak_model_without_html(self):
        import sqlite3
        from contextlib import closing
        from inventory_hub.services.atomer_catalog_checkpoint import archived_parents
        source = dict(code='FX-TEST', product_id=5, manufacturer='Fenix',
                      descriptions=[dict(language='sk',title='Fenix Test',description='long'),
                                    dict(language='en',name='Different name')],
                      variants=[dict(code='FX-TEST-B',variant_id=6,
                                     descriptions=[dict(language='sk',name='Test Blue',description='long')])])
        with closing(sqlite3.connect(self.data_root / 'demo.sqlite3')) as db:
            db.executescript('CREATE TABLE cursor(id, document); CREATE TABLE parents(id, payload);')
            db.execute("INSERT INTO cursor VALUES(1,?)", [json.dumps(dict(phase='ready',final_started='2026-01-02'))])
            db.execute("INSERT INTO parents VALUES(5,?)", [json.dumps(source)])
            db.commit()
        for include in (False, True):
            raw, _ = archived_parents(self.data_root,'demo',identities_only=True,include_supplier=include)
            self.assertEqual('descriptions' in raw['5'], include)
            if include:
                self.assertEqual(raw['5']['descriptions'], [{'language':'sk','title':'Fenix Test'}])
                self.assertEqual(raw['5']['variants'][0]['descriptions'], [{'language':'sk','title':'Test Blue'}])

    async def test_shop_titles_with_subtitle_and_different_sku_block_new_tilak_cards(self):
        from datetime import datetime, timezone
        from inventory_hub.services import readiness_store_cards as review, supplier_shop_coverage as shops
        from inventory_hub.services.supplier_readiness_detail import Breakdown

        now = datetime.now(timezone.utc)
        codes = ('TI-TEST-21-VALIANT-RED-BLUE-S', 'TI-TEST-21-VALIANT-RED-BLUE-M')
        rows = [dict(code=code, name=f'Tilak | Test 21 {size} Vailant Red / Blue',
                     parent='FAMILY', brand='Tilak') for code, size in zip(codes, ('S', 'M'))]
        trek = shops._atomer('atomer_buyers', now, rows)
        bike = shops._bike_leaves(7, [dict(product_id=21, code='FAMILY', manufacturer='Tilak',
            descriptions=[dict(language='sk', title='Tilak Test 21 – bunda')],
            variants=[dict(code='T-Test-111-S', variant_id=71, parameters=[
                dict(name='Farba', value='Valiant red / Blue'), dict(name='Veľkosť', value='S')])])],
            now, strict=True)
        content = ('Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n'
                   'SAMPLE;;1;1;Sample;Other;\n').encode()
        excluded = {}
        page = [(r['code'], r['name'], '', 'unresolved') for r in rows]
        review._verified(content, page, 'tilak', Breakdown(), trek, bike, set(), set(), {}, excluded)
        self.assertEqual(excluded, {codes[0]:'shopTitle', codes[1]:'tilak'})
        regular = [(code, name.replace('Vailant', 'Valiant'), ean, status) for code, name, ean, status in page]
        trek = shops._atomer('atomer_buyers', now, [dict(r, name=entry[1]) for r, entry in zip(rows, regular)])
        proof = {code: (str(40+i), 'Test 21', 'Valiant Red / Blue', size)
                 for i, (code, size) in enumerate(zip(codes, ('S', 'M')))}
        excluded = {}
        selected = review._verified(content, regular, 'tilak', Breakdown(), trek, bike, set(), set(), proof, excluded)
        self.assertEqual(excluded, {})
        self.assertEqual([(i['code'], i.get('hub_sku')) for i in selected],
                         [(codes[0], 'T-Test-111-S'), (codes[1], None)])
        # A compact catalogue without axes must still prevent a second card.
        old = bike[2][0]
        bike[2][0] = (*old[:4], old[4].partition(' · ')[0])
        excluded = {}
        self.assertEqual(review._verified(content, regular, 'tilak', Breakdown(), trek, bike,
                                           set(), set(), proof, excluded), [])
        self.assertEqual(excluded, {c:'bikeIncomplete' for c in codes})
        targets = {codes[0]: ('FAMILY', 'T-Test-111-S', '71')}
        candidates = review._verified(content, regular, 'tilak', Breakdown(), trek, bike,
                                       set(), set(), proof, excluded, targets)
        self.assertEqual([(i['code'], i.get('hub_sku'), i['require_hub_axes']) for i in candidates],
                         [(codes[0], 'T-Test-111-S', True)])

    async def test_tilak_existing_variant_alias_and_bike_only_review(self):
        import hashlib
        from datetime import datetime, timezone
        from inventory_hub.services import supplier_shop_coverage as shops

        self.config('tilak', dict(name='Tilak', is_active=True))
        csv = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
               "DEMO;;1;1;Demo;Tilak;\n").encode()
        fresh = [dict(code='431', name='Tilak | Test S Black', parent='FAMILY', brand='Tilak')]
        async with self.sessions.begin() as db:
            await db.execute(text("""INSERT INTO sku_brands(code, name, kind, suppliers, source_ref, created_by)
                VALUES ('TI','Tilak','brand','[{"name":"Tilak"}]','test','test')"""))
            await db.execute(text("""INSERT INTO atomer_availability_admin_sources
                (id,complete,source_sha256,imported_at,content) VALUES (1,true,:sha,now()-interval '2 days',:csv)"""),
                dict(sha=hashlib.sha256(csv).hexdigest(), csv=csv))
            await db.execute(text("""INSERT INTO atomer_progress_sources(imported_at,identities,sha256,source_rows)
                VALUES (now(), CAST(:items AS jsonb), repeat('b',64), 1)"""), dict(items=json.dumps(fresh)))
            pid = await db.scalar(text("""INSERT INTO products(sku,name,brand)
                VALUES ('T-Test-111-S','Tilak Test – T-Test-111-S','Tilak') RETURNING id"""))
            await db.execute(text("""INSERT INTO shop_products(shop_id, product_id, external_code, is_variant,
                parent_code,external_product_id,external_variant_id)
                SELECT id,:id,'T-Test-111-S',true,'FAMILY','7','11' FROM shops WHERE code='biketrek'"""), {'id':pid})
        now = datetime.now(timezone.utc)
        variants = [dict(code=code, variant_id=i, product_id=7, product_code='FAMILY', parameters=[
            dict(name='Farba', value='Black'), dict(name='Veľkosť', value=code[-1])])
            for i, code in enumerate(('T-Test-111-S', 'TI-TEST-BLACK-M'),11)]
        parent = dict(code='FAMILY', product_id=7, manufacturer='Tilak', variants=variants,
                      descriptions=[dict(language='sk', title='Tilak Test – bunda')])
        extra = []
        def read(shop_id, strict=False, reviewed_variants=frozenset()):
            return shops._bike_leaves(shop_id, [parent, *extra], now, strict=strict,
                                      reviewed_variants=reviewed_variants)
        self.enterContext(patch.object(shops, '_biketrek', side_effect=read))
        route = '/suppliers/readiness/cards/'
        for source, code, ident, size in [('xtrek','431','431','S'),('biketrek','TI-TEST-BLACK-M','12','M')]:
            report = (await self.client.get('/suppliers/readiness?year=2026')).json()
            scope = dict(snapshot=report['snapshot'], supplier='tilak', brand='Tilak', source=source)
            if source == 'biketrek':
                self.assertEqual((await self.client.post(route+'preview', json=scope)).status_code, 409)
            scope['variant_evidence'] = f'{code}\t{ident}\tTest\tBlack\t{size}'
            if source == 'biketrek':
                variants.append(dict(code='LEGACY',variant_id=13,product_id=7,product_code='FAMILY',ean='4000000000006'))
                extra.append(dict(code='OTHER',product_id=91,ean='4000000000006'))
            original = variants[0 if source == 'xtrek' else 1].pop('parameters')
            self.assertFalse((await self.client.post(route+'preview', json=scope)).json()['items'])
            remote = 'T-Test-111-S' if source == 'xtrek' else code
            native = '11' if source == 'xtrek' else '12'
            full = scope['variant_evidence'] + f'\tFAMILY\t{remote}\t{native}'
            extended = dict(scope, variant_evidence=full)
            if source == 'xtrek':
                self.assertFalse((await self.client.post(route+'preview', json=extended)).json()['items'])
                async with self.sessions.begin() as db:
                    await db.execute(text("""INSERT INTO product_variant_attributes
                        (product_id, attribute_name, attribute_value, display_order)
                        VALUES (:id,'Farba','Black',0), (:id,'Veľkosť','S',1)"""), {'id':pid})
            for bad in (full.replace('FAMILY','WRONG'), full+'0', full.replace(remote,remote+'-B')):
                self.assertFalse((await self.client.post(route+'preview', json=dict(scope, variant_evidence=bad))).json()['items'])
            empty_view = (await self.client.post(route+'preview', json=extended)).json()
            self.assertEqual([i['code'] for i in empty_view['items']], [code])
            if source == 'biketrek':
                normal = read(1, strict=True)
                self.assertTrue(all(r[3] for r in normal[2]))
                inspected = read(1, strict=True, reviewed_variants={('FAMILY',code,native)})
                self.assertEqual([r[0].code for r in inspected[2] if not r[3]], [code])
                for field, value in [('ean','4000000000006'), ('ean','invalid'), ('product_code','OTHER')]:
                    variants[1][field] = value
                    self.assertFalse((await self.client.post(route+'preview', json=extended)).json()['items'])
                    variants[1].pop(field)
                variants[1]['product_code'] = 'FAMILY'
                parent['set_yn'] = True
                self.assertFalse((await self.client.post(route+'preview', json=extended)).json()['items'])
                del parent['set_yn']
                extra.clear()
                variants.pop()
            variants[0 if source == 'xtrek' else 1]['parameters'] = original
            wrong = dict(scope, variant_evidence=scope['variant_evidence'].replace('Black','Blue'))
            self.assertFalse((await self.client.post(route+'preview', json=wrong)).json()['items'])
            preview = await self.client.post(route+'preview', json=scope)
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertEqual(len(preview.json()['items']), 1, preview.text)
            item = preview.json()['items'][0]
            self.assertEqual(item.get('hub_sku'), 'T-Test-111-S' if source == 'xtrek' else None)
            data = dict(scope, codes=[code], confirmed=True, preview_hash=preview.json()['preview_hash'])
            variants[0 if source == 'xtrek' else 1]['parameters'][0]['value'] = 'Red'
            self.assertFalse((await self.client.post(route+'preview', json=extended)).json()['items'])
            self.assertEqual((await self.client.post(route+'apply', json=data)).status_code, 409)
            variants[0 if source == 'xtrek' else 1]['parameters'][0]['value'] = 'Black'
            for replay in (False, True):
                result = await self.client.post(route+'apply', json=data)
                self.assertEqual(result.json(), dict(saved=1, skipped=0, replayed=replay))
        self.assertEqual(await self.scalar("SELECT count(*) FROM products WHERE brand='Tilak'"), 2)
        self.assertEqual(await self.scalar("SELECT product_id FROM product_identifiers WHERE identifier_type='internal_sku' AND value='431'"),pid)
        self.assertEqual(await self.scalar("SELECT count(*) FROM shop_products"), 1)
        self.assertEqual(await self.scalar("SELECT count(*) FROM product_supply_sources"), 0)
        await self.assert_no_inventory_effects()
