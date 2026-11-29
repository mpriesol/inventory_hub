"""Two native order snapshots are evidence for manual reconciliation of one receipt."""
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import asyncpg
import test_receiving_db as fixture

from inventory_hub.atomer_order_export_models import AtomerOrderExportFile as Original, AtomerOrderExportRun as Run
from inventory_hub.services import atomer_order_comparison as comparison
from test_atomer_order_items import line, order, source


def seen(*orders):
    return comparison.snapshot(source(*orders), len(orders))


class ComparisonTests(unittest.TestCase):
    def test_identical_quantities_from_multiple_positions_are_not_recounted(self):
        ean = '<EAN_CODE>0123456789012</EAN_CODE>'
        before = seen(order(1, line('00A', '0,0125', ean) + line('00A', '2.5')))
        after = seen(order(' 1 ', line('00A', '2.51250', '<EAN_CODE>123456789012</EAN_CODE>')))
        result = comparison.compare(before, after, 0, 50)
        self.assertEqual(result['items'], [])
        self.assertEqual(set(result['counts'].values()), {0})
        self.assertEqual(result, comparison.compare(before, after, 0, 50))

    def test_change_events_cover_order_state_items_and_partial_observations(self):
        before = seen(order(21, line('A', '2') + line('B', '8') + line('B', '0.5')),
                      order(22, line('Z', '200')))
        after = seen(order(21, line('B', '9.5') + line('C', '3'), '<STATUS>Stornovaná objednávka</STATUS>'),
                     order(23, line('Z', '200')))
        page = comparison.compare(before, after, 0, 6)
        self.assertEqual([row['kind'] for row in page['items']],
                         ['status_changed', 'item_removed', 'quantity_changed', 'item_added',
                          'not_observed_after', 'first_seen'])
        state, removed, changed, added, absent, first = page['items']
        self.assertEqual((state['before_state'], state['after_state']), ('Prijatá', 'Stornovaná objednávka'))
        self.assertEqual((removed['code'], removed['before_quantity'], removed['after_quantity']), ('A', '2', None))
        self.assertEqual((changed['code'], changed['before_quantity'], changed['after_quantity']), ('B', '8.5', '9.5'))
        self.assertEqual((added['code'], added['before_quantity'], added['after_quantity']), ('C', None, '3'))
        self.assertEqual((absent['code'], first['code'], absent['after_state']), (None, None, None))
        next_page = comparison.compare(before, after, 2, 2)
        self.assertEqual(next_page['total'], 6)
        self.assertEqual(next_page['counts'], page['counts'])
        self.assertEqual(next_page['items'], page['items'][2:4])
        self.assertNotIn('private-', json.dumps(page))

    def test_changed_state_with_original_quantity_is_preserved(self):
        before = seen(order(10, line('same', '2')))
        after = seen(order(10, line('same', '2'), '<STATUS>Stornovaná objednávka</STATUS>'))
        events = comparison.compare(before, after, 0, 50)['items']
        self.assertEqual([row['kind'] for row in events], ['status_changed'])
        self.assertIsNone(events[0]['after_quantity'])

    def test_identity_collisions_are_reported_without_false_additions_or_removals(self):
        ean1, ean2 = '<EAN_CODE>0123456789012</EAN_CODE>', '<EAN_CODE>5901234123457</EAN_CODE>'
        before = seen(order(1, line('old', '4', ean1) + line('mix', '1', ean2) + line('safe', '1')))
        after = seen(order(1, line('renamed', '4', ean1) + line('mix', '2', '<EAN_CODE>4006381333931</EAN_CODE>')
                           + line('safe', '2')))
        differences = comparison.compare(before, after, 0, 50)
        self.assertEqual([(r['code'], r['reason']) for r in differences['items'] if r['kind'] == 'unresolved'],
                         [('mix', 'identity_conflict'), ('old', 'identity_conflict'), ('renamed', 'identity_conflict')])
        self.assertEqual(differences['counts']['quantity_changed'], 1)
        self.assertEqual(differences['total'], 4)

    def test_unknown_line_identity_withholds_quantity_deltas_and_ignores_customer_fields(self):
        before = seen(order(1, line('A', '100'), '<STATUS/>'))
        after = seen(order(1, line('?', 'n/a', '<ID>private-field</ID>') + line('B', '1')))
        result = comparison.compare(before, after, 0, 50)
        self.assertEqual([r['reason'] for r in result['items']], ['state_invalid', 'items_invalid'])
        self.assertNotIn('private-', json.dumps(result))
        self.assertEqual(comparison.compare(before, {}, 0, 50)['counts']['not_observed_after'], 1)

    def test_requires_original_agreement_and_limits_size(self):
        for content, count in [(source(order(1, '')), 2), (source(order(1, ''), order(1, '')), 2), (None, 1)]:
            with self.assertRaisesRegex(comparison.exports.OrderExportError, 'comparison_source'):
                comparison.snapshot(content, count)
        self.assertEqual(comparison.snapshot(None, 0), {})
        with patch.object(comparison, 'MAX_ROWS', 1):
            with self.assertRaisesRegex(comparison.exports.OrderExportError, 'comparison_source'):
                seen(order(1, line('A', '1') + line('B', '2')))


@unittest.skipUnless(fixture.TEST_URL, 'Requires isolated localhost *_catalog_test PostgreSQL database')
class RetainedComparisonTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.ReceivingDatabaseTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.ReceivingDatabaseTests.asyncSetUp(self)
        conn = await asyncpg.connect(fixture.TEST_URL)
        try:
            await conn.execute(f'SET search_path TO "{self.schema}"')
            await conn.execute((Path(__file__).resolve().parents[2] / 'infra/db-init/066_atomer_order_exports.sql').read_text())
        finally:
            await conn.close()
        self.started = datetime(2026, 8, 12, 12, tzinfo=UTC)
        self.clock = self.enterContext(patch.object(comparison.exports, 'now', return_value=self.started + timedelta(hours=1)))
        self.receipt = str(uuid4())

    async def run_at(self, trigger, minute, content=None, **overrides):
        when = self.started + timedelta(minutes=minute)
        identifier = uuid4()
        data = dict(id=identifier, trigger=trigger, window='since_checkpoint', receipt_run_id=self.receipt, actor='test',
                    automatic=False, status='completed', date_from=when.date(), date_to=when.date(),
                    created_at=when, started_at=when, completed_at=when + timedelta(seconds=5), order_count=int(content is not None))
        if content is not None:
            data.update(source_sha256=hashlib.sha256(content).hexdigest(), expires_at=when + comparison.exports.RETENTION)
        data.update(overrides)
        async with self.sessions.begin() as db:
            db.add(Run(**data))
            await db.flush()
            if content is not None:
                db.add(Original(run_id=identifier, expires_at=data['expires_at'], content=content))
        return identifier

    async def result(self, identifier):
        async with self.sessions() as db:
            return await comparison.page(db, identifier, offset=0, limit=50)

    async def test_auto_selects_latest_eligible_before_for_only_its_receipt(self):
        before = source(order(1, line('P', '1')))
        after = source(order(1, line('P', '2')))
        await self.run_at('before_import', 0)
        selected = await self.run_at('before_import', 2, before)
        await self.run_at('before_import', 3, receipt_run_id=str(uuid4()))
        await self.run_at('before_import', 4, status='failed', error='atomer_orders_timeout', order_count=None)
        target = await self.run_at('after_import', 9, after)
        await self.run_at('before_import', 10)
        await self.run_at('before_import', 5, completed_at=self.started + timedelta(minutes=11))
        result = await self.result(target)
        self.assertEqual((result['before_run_id'], result['after_run_id'], result['receipt_run_id']),
                         (selected, target, self.receipt))
        self.assertEqual([(r['code'], r['before_quantity'], r['after_quantity']) for r in result['items']], [('P', '1', '2')])
        self.assertEqual(result, await self.result(target))

    async def test_expired_empty_baseline_scope_and_coverage_do_not_imply_no_changes(self):
        target = await self.run_at('after_import', 15)
        await self.run_at('before_import', 3, receipt_run_id=str(uuid4()))
        with self.assertRaisesRegex(comparison.exports.OrderExportError, 'comparison_baseline'):
            await self.result(target)
        manual = await self.run_at('manual', 4, receipt_run_id=None)
        with self.assertRaisesRegex(comparison.exports.OrderExportError, 'comparison_scope'):
            await self.result(manual)
        await self.run_at('before_import', -24*60)
        with self.assertRaisesRegex(comparison.exports.OrderExportError, 'comparison_window'):
            await self.result(target)
        await self.run_at('before_import', 4)
        self.assertEqual((await self.result(target))['total'], 0)
        self.clock.return_value += timedelta(days=7)
        with self.assertRaisesRegex(comparison.exports.OrderExportError, 'original_unavailable'):
            await self.result(target)
