import hashlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import text

from inventory_hub.variant_parent_audit import Audit, ShopEvidence, xtrek_plan, collect, shops, digest, pilot, save, undo
from invoice_db_fixture import InvoiceDatabaseCase, TEST_URL, DATABASE_REQUIRED


def sample(*groups):
    return Audit({i: SimpleNamespace(group_id=g, brand='X') for i, g in enumerate(groups, 1)},
                 {g: SimpleNamespace(id=g, brand='X', is_active=True) for g in groups if g})


class PlanTests(unittest.TestCase):
    def test_scoped_singletons_and_standalone(self):
        audit = sample(None, None, None)
        audit.add(1, 'feed', '42')
        audit.add(2, 'shop', '42')
        rows = list(audit.plan())
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({target for _, action, target, _ in rows if action == 'create'}), 2)

    def test_verified_sibling(self):
        audit = sample(10, None)
        for pid in (1, 2):
            audit.add(pid, 'feed', 'model')
            audit.add(pid, 'shop', '123')
        self.assertIn((2, 'attach', '10', []), audit.plan())
        self.assertEqual(list(audit.plan()), list(audit.plan()))

    def test_conflicts(self):
        for kind in ('groups', 'colours', 'brand', 'chain'):
            audit = sample(1, 2 if kind == 'groups' else None, None)
            for pid in (1, 2, 3):
                if kind != 'chain' or pid < 3:
                    audit.add(pid, 'feed', 'model', 'Y' if kind == 'brand' else 'X')
                if kind != 'chain' or pid > 1:
                    audit.add(pid, 'shop', 'blue' if kind == 'colours' and pid == 1 else 'red')
            self.assertFalse(any(row[1] in ('create', 'attach') for row in audit.plan()), kind)

    def test_pos_preview_keeps_shop_and_hub_evidence_separate(self):
        cards = sample(10, 10, 10, None).cards
        group = SimpleNamespace(id=10, code='xTrek', is_active=True, brand=None)
        audit = Audit(cards, {10: group}, (10, 55))
        for pid in cards:
            audit.add(pid, 'biketrek', '55', 'Mixed', 'weak_identity')
        audit.add(1, 'xtrek_upgates', '55')
        audit.add(2, 'feed', 'another')
        audit.add(4, 'feed', 'another')
        actions = {pid: (action, target) for pid, action, target, _ in audit.plan()}
        self.assertEqual(actions[3], ('pos_only', ''))
        self.assertEqual(actions[2], actions[4])
        self.assertEqual(actions[1], ('create', '["xtrek_upgates", "55"]'))
        self.assertNotEqual(actions[1], actions[2])
        self.assertEqual(cards[1].group_id, 10)
        self.assertEqual(audit.pos_links[1], {'hub', 'biketrek'})
        with self.assertRaises(ValueError):
            Audit(cards, {10: group}, (1, 55))

    def test_shop_preview_requires_both_complete_families(self):
        audit = sample(None, None)
        proof = ShopEvidence()
        barcodes = [SimpleNamespace(barcodes=[ean]) for ean in ('4006381333931', '5901234123457')]
        for source in ('xtrek_upgates', 'xtrek_atomer'):
            proof.count_gtins(source, [(leaf,) for leaf in barcodes])
        for pid, gtin in [(1, '4006381333931'), (2, '5901234123457')]:
            card = audit.cards[pid]
            card.sku = f'EX-{pid}'
            for source, parent in [('xtrek_upgates', '42'), ('xtrek_atomer', 'model')]:
                audit.add(pid, source, parent)
                proof.record(audit, source, SimpleNamespace(code=card.sku, barcodes=[gtin], is_variant=True,
                    parent_code='X', external_id=str(pid)), parent,
                    SimpleNamespace(product_id=pid, matched_by='shared_sku', mapping_id=pid),
                    False, SimpleNamespace(product_barcodes={pid: [gtin]}), {1, 2})
        def preview(occupied=()):
            return proof.preview(audit, {'42': ('X', 'Example')}, occupied)
        self.assertEqual(preview()[0][0]['cards'], [[1, 'EX-1'], [2, 'EX-2']])
        self.assertFalse(preview({'x'})[0])
        audit.pos_links[1].add('hub')
        self.assertFalse(preview()[0])
        audit.pos_links.clear()
        rows = proof.rows['xtrek_upgates', '42']
        rows.append(rows[0])
        self.assertFalse(preview()[0])
        rows.pop()
        rows.append((None, 'extra', '33', 'X', [], 'blocked_or_unlinked'))
        self.assertFalse(preview()[0])
        rows.pop()
        original = rows[0]
        rows[0] = (*original[:4], ['005901234123457'], None)
        self.assertIn('different_shop_gtins', next(iter(preview()[1].values())))
        rows[0] = (*original[:-1], 'missing_verified_mapping')
        self.assertFalse(preview()[0])

    def test_incomplete(self):
        audit = sample(None, None)
        audit.add(1, 'shop', None)
        audit.add(2, 'shop', '123', issue='partial')
        self.assertEqual([r[1] for r in audit.plan()], ['review', 'review'])


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class DatabaseTests(InvoiceDatabaseCase):
    async def test_read_only_current_offer(self):
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            for migration in ('037_atomer_progress.sql', '055_atomer_availability.sql'):
                await raw.driver_connection.execute((Path(__file__).resolve().parents[2] / 'infra/db-init' / migration).read_text())
            await raw.driver_connection.execute("""
                INSERT INTO suppliers(id,code,name) VALUES (9101,'example','Example');
                INSERT INTO supplier_feeds(id,supplier_id,code,name,feed_type)
                    VALUES (9102,9101,'products','Example','products');
                INSERT INTO supplier_feed_runs(id,feed_id,run_number,status,items_fetched)
                    VALUES (9103,9102,1,'completed',1);
                UPDATE supplier_feeds SET last_run_id=9103,last_run_at=now() WHERE id=9102;
                INSERT INTO supplier_products(id,supplier_id,source_feed_id,last_seen_run_id,
                    supplier_sku,name,supplier_group_code,attributes)
                    VALUES (9104,9101,9102,9103,'child','Example','family','{"catalog":{"variant_relationship":"explicit"}}');
                INSERT INTO products(id,sku,name) VALUES (9105,'EX-1','Example');
                INSERT INTO product_supply_sources(product_id,supplier_product_id) VALUES (9105,9104);
            """)
        async with self.sessions() as db:
            await db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            with patch.object(shops, '_biketrek', return_value=None), patch.object(shops, '_xtrek_upgates', return_value=None):
                audit = await collect(db)
            self.assertIn((9105, 'create', '["example/9102", "family"]', []), audit.plan())
            self.assertIsNone(await db.scalar(text('SELECT group_id FROM products WHERE id=9105')))

    async def test_pilot_recheck_apply_and_revert(self):
        async with self.sessions() as db:
            raw = await (await db.connection()).get_raw_connection()
            await raw.driver_connection.execute("""
                INSERT INTO suppliers(id,code,name) VALUES (9101,'lasting','Lasting');
                INSERT INTO supplier_feeds(id,supplier_id,code,name,feed_type,mapping_config)
                    VALUES (9102,9101,'products','Example','products','{"catalog_parser":"lasting"}');
                INSERT INTO supplier_feed_runs(id,feed_id,run_number,status,items_fetched)
                    VALUES (9103,9102,1,'completed',2);
                UPDATE supplier_feeds SET last_run_id=9103,last_run_at=now() WHERE id=9102;
            """)
            for size, ean in [('M', '4006381333931'), ('L', '5901234123457')]:
                code = 'MODEL-' + size
                xml = f"""<SHOPITEM><CODE>MODEL</CODE><MANUFACTURER>Lasting</MANUFACTURER>
                    <PRODUCTNAME>Shirt</PRODUCTNAME><VARIANT><VARIANT_CODE>{code}</VARIANT_CODE>
                    <VARIANT_EAN>{ean}</VARIANT_EAN><VARIANT_NAME>{size}</VARIANT_NAME>
                    <VARIANT_COLOR>blue</VARIANT_COLOR></VARIANT></SHOPITEM>"""
                source = dict(code=code, shop_code='LA-' + code, supplier='lasting', feed_key='products',
                              group_name='Shirt', name='Shirt', run_id=9103, brand='Lasting', group_code='MODEL',
                              source_hash=hashlib.sha256((xml+'1').encode()).hexdigest(), manufacturer_code=code,
                              eans=[ean], variant_relationship='explicit',
                              variant_attributes=[dict(name='Veľkosť', value=size), dict(name='Farba', value='blue')])
                offer = await db.scalar(text("""INSERT INTO supplier_products(supplier_id,source_feed_id,last_seen_run_id,
                    supplier_sku,name,supplier_group_code,attributes) VALUES
                    (9101,9102,9103,:code,'Shirt','MODEL',CAST(:data AS jsonb)) RETURNING id"""),
                    dict(code=code, data=json.dumps(dict(catalog=source))))
                await db.execute(text("""INSERT INTO supplier_feed_items_raw(feed_id,run_id,item_hash,raw_data,
                    processed,supplier_product_id) VALUES(9102,9103,:hash,CAST(:raw AS jsonb),true,:offer)"""),
                    dict(hash=source['source_hash'], raw=json.dumps(dict(xml=xml, source_row_count=1)), offer=offer))
                pid = await db.scalar(text("""INSERT INTO products(sku,name,brand)
                    VALUES (:sku,'Shirt','Lasting') RETURNING id"""), dict(sku='LA-'+code))
                await db.execute(text("""INSERT INTO product_identifiers(product_id,identifier_type,value)
                    VALUES(:pid,'ean',:ean)"""), dict(pid=pid, ean=ean))
                await db.execute(text("""INSERT INTO product_supply_sources(product_id,supplier_product_id)
                    VALUES(:pid,:offer)"""), dict(pid=pid, offer=offer))
            await db.commit()
            for reader in ('_biketrek', '_xtrek_upgates', '_xtrek'):
                self.enterContext(patch.object(shops, reader, return_value=('complete', 'date', [])))
            plan, skipped = await pilot(db, await collect(db))
            self.assertEqual(skipped, {})
            self.assertEqual(len(plan['groups']), 1)
            token = digest(plan)
            with self.assertRaises(ValueError):
                await save(db, plan, 'wrong')
            await db.execute(text("INSERT INTO product_groups(code,name) VALUES ('LA-G-MODEL','older')"))
            self.assertFalse((await pilot(db, await collect(db)))[0]['groups'])
            await db.rollback()
            log_id = await save(db, plan, token)
            await db.commit()
            self.assertFalse((await pilot(db, await collect(db)))[0]['groups'])
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM products WHERE group_id IS NOT NULL")), 2)
            await db.execute(text("UPDATE products SET name='Edited' WHERE id=:pid"), dict(pid=pid))
            with self.assertRaisesRegex(ValueError, 'members_changed'):
                await undo(db, log_id, token)
            await db.rollback()
            await undo(db, log_id, token)
            await db.commit()
            self.assertEqual((await pilot(db, await collect(db)))[0], plan)
            self.assertEqual(await db.scalar(text("SELECT status FROM sync_log WHERE id=:id"), dict(id=log_id)), 'reverted')

    async def test_xtrek_preview_with_native_mappings_and_distinct_parent_codes(self):
        from inventory_hub.services.product_identity import RemoteIdentity
        from inventory_hub.variant_parent_audit import xtrek_preview

        observed = '2026-01-01T12:00:00+00:00'
        ug, legacy = [], []
        async with self.sessions() as db:
            sid = await db.scalar(text("SELECT id FROM shops WHERE code='xtrek'"))
            for vid, ean in [('11', '4006381333931'), ('12', '5901234123457')]:
                sku = 'EX-' + vid
                pid = await db.scalar(text("""INSERT INTO products(sku,name,brand) VALUES(:sku,'Test','Example')
                    RETURNING id"""), dict(sku=sku))
                await db.execute(text("INSERT INTO product_identifiers(product_id,identifier_type,value) VALUES(:p,'ean',:e)"),
                                 dict(p=pid, e=ean))
                await db.execute(text("""INSERT INTO shop_products(shop_id,product_id,external_product_id,
                    external_variant_id,external_code,is_variant,parent_code) VALUES (:s,:p,'42',:v,:sku,true,'ROOT')"""),
                    dict(s=sid, p=pid, v=vid, sku=sku))
                ug.append((RemoteIdentity(sid, sku, True, vid, 'ROOT', (ean,), external_product_id='42'),
                           'Example', set(), False, 'Leaf'))
                legacy.append((RemoteIdentity(0, 'OLD-' + vid, parent_code='OLD', barcodes=(ean,)),
                               'Example', set(), False, 'Legacy'))
            await db.commit()
            self.enterContext(patch.object(shops, '_xtrek', return_value=('atomer_combined', observed, legacy)))
            self.enterContext(patch.object(shops, '_xtrek_upgates', return_value=('upgates_cache', observed, ug)))
            self.enterContext(patch.object(shops, '_biketrek', return_value=('upgates_cache', observed, [])))
            cache = dict(pulled_at=observed, products=[dict(product_id=42, code='ROOT', variants=[{}, {}],
                         descriptions=[dict(language='sk', title='Test parent')])])
            self.enterContext(patch('inventory_hub.routers.upgates_sync._cache_load', return_value=cache))
            await db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            proof = ShopEvidence()
            audit = await collect(db, evidence=proof)
            groups, skipped = await xtrek_preview(db, audit, proof)
            self.assertEqual(skipped, {})
            self.assertEqual([(g['code'], g['name'], len(g['cards'])) for g in groups], [('ROOT', 'Test parent', 2)])
            await db.rollback()
            plan = xtrek_plan(groups)
            token = digest(plan)
            self.assertNotEqual(token, digest(groups))
            with self.assertRaisesRegex(ValueError, 'empty_or_changed_plan'):
                await save(db, xtrek_plan([dict(groups[0], brand='Changed')]), token)
            log_id = await save(db, plan, token)
            await db.commit()
            self.assertEqual(await db.scalar(text("SELECT brand FROM product_groups WHERE code='ROOT'")), 'Example')
            self.assertEqual(await db.scalar(text("""SELECT count(*) FROM products p
                JOIN product_groups g ON p.group_id=g.id WHERE g.code='ROOT'""")), 2)
            proof = ShopEvidence()
            fresh = await collect(db, evidence=proof)
            self.assertEqual((await xtrek_preview(db, fresh, proof))[0], [])
            with self.assertRaisesRegex(ValueError, 'wrong_repair_type'):
                await undo(db, log_id, token)
            await db.rollback()
            await undo(db, log_id, token, xtrek=True)
            await db.commit()
            proof = ShopEvidence()
            restored = await collect(db, evidence=proof)
            self.assertEqual(digest(xtrek_plan((await xtrek_preview(db, restored, proof))[0])), token)
            # A second listing using the same GTIN must block even when it is a standalone.
            legacy.append((RemoteIdentity(0, 'OTHER', barcodes=legacy[0][0].barcodes), 'Example', set(), False, 'Other'))
            proof = ShopEvidence()
            fresh = await collect(db, evidence=proof)
            groups, skipped = await xtrek_preview(db, fresh, proof)
            self.assertFalse(groups)
            self.assertIn('duplicate_gtin', next(iter(skipped.values())))
            legacy.pop()
            # A matching SKU and mapping without a valid Upgates GTIN cannot pass.
            from dataclasses import replace
            ug[0] = (replace(ug[0][0], barcodes=('123',)), *ug[0][1:])
            proof = ShopEvidence()
            fresh = await collect(db, evidence=proof)
            groups, skipped = await xtrek_preview(db, fresh, proof)
            self.assertFalse(groups)
            self.assertIn('gtin_conflict_or_missing', next(iter(skipped.values())))
