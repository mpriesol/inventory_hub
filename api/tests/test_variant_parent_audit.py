import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import text

from inventory_hub.variant_parent_audit import Audit, collect, shops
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
