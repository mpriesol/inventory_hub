"""Private native order collection with a guarded, disposable PostgreSQL database."""
import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import json
import threading
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import asyncpg
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
import test_receiving_db as fixture

from inventory_hub.atomer_availability_models import AtomerAvailabilityRun as AvailabilityRun
from inventory_hub.atomer_order_export_models import AtomerOrderExportFile as File
from inventory_hub.db_models_ext import StockMovement
from inventory_hub.services import atomer_availability, atomer_order_export_worker as worker, atomer_order_exports as service
from inventory_hub.adapters.atomer_orders import AtomerOrderSourceError, ExportResult


@unittest.skipUnless(fixture.TEST_URL, 'Requires isolated localhost *_catalog_test PostgreSQL database')
class OrderCollectionTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.ReceivingDatabaseTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.ReceivingDatabaseTests.asyncSetUp(self)
        conn = await asyncpg.connect(fixture.TEST_URL)
        try:
            await conn.execute(f'SET search_path TO "{self.schema}"')
            root = Path(__file__).resolve().parents[2] / 'infra/db-init'
            for name in ('054_mixed_receiving.sql', '055_atomer_availability.sql',
                         '066_atomer_order_exports.sql', '066_atomer_order_exports.sql'):
                await conn.execute((root / name).read_text())
        finally:
            await conn.close()
        self.clock = self.enterContext(patch.object(service, 'now', return_value=datetime(2026, 10, 24, 12, tzinfo=UTC)))
        self.configured = self.enterContext(patch.object(service.credentials, 'status', return_value={'configured': True}))
        self.collect = self.enterContext(patch.object(worker, 'collect', return_value=ExportResult(0, None)))
        self.enterContext(patch.object(worker, 'get_session_context', self.sessions.begin))
        self.enterContext(patch.object(worker.database, '_engine', self.engine))

    async def queue(self, *, request_id=None, trigger='manual', window=None, receipt_run_id=None):
        async with self.sessions.begin() as db:
            return await service.enqueue(db, request_id=request_id or uuid4(), trigger=trigger, window=window,
                                         receipt_run_id=receipt_run_id, actor='operator')

    async def settings(self):
        async with self.sessions() as db:
            return await service.options(db)

    async def configure(self, enabled):
        revision = (await self.settings())['revision']
        async with self.sessions.begin() as db:
            return await service.configure(db, expected_revision=revision, enabled=enabled, actor='admin')

    async def test_replay_integrity_expiry_and_no_stock(self):
        self.assertFalse((await self.settings())['enabled'])
        self.assertFalse(await worker.cycle())
        self.collect.assert_not_called()
        key = uuid4()
        a, b = await asyncio.gather(self.queue(request_id=key), self.queue(request_id=key))
        self.assertEqual(a, b)
        with self.assertRaisesRegex(service.OrderExportError, 'request_conflict'):
            await self.queue(request_id=key, window='since_checkpoint')
        raw = b'<ORDERS><ORDER><INTERNAL_NOTE>private fixture</INTERNAL_NOTE></ORDER></ORDERS>'
        self.collect.return_value = ExportResult(1, raw)
        self.assertTrue(await worker.cycle())
        self.collect.assert_called_once_with(a['date_from'], a['date_to'])
        self.configured.return_value = {'configured': False}
        completed = await self.queue(request_id=key)
        self.assertTrue(completed['download_available'])
        self.assertEqual(completed['order_count'], 1)
        self.assertNotIn('private fixture', repr(completed))
        async with self.sessions() as db:
            content, name, checksum = await service.download(db, key)
            self.assertEqual(content, raw)
            self.assertEqual(checksum, hashlib.sha256(raw).hexdigest())
            self.assertTrue(name.endswith('.xml'))
            self.assertEqual(await db.scalar(select(func.count()).select_from(StockMovement)), 0)
        async with self.sessions() as db:
            with self.assertRaises(DBAPIError):
                await db.execute(text("UPDATE atomer_order_export_runs SET order_count=0 WHERE id=:id"), {'id': key})
        self.clock.return_value += timedelta(days=7)
        async with self.sessions() as db:
            self.assertFalse((await service.get_run(db, key))['download_available'])
            with self.assertRaisesRegex(service.OrderExportError, 'original_unavailable'):
                await service.download(db, key)
        self.assertFalse(await worker.cycle())
        async with self.sessions() as db:
            self.assertIsNone(await db.get(File, key))
            self.assertEqual((await service.get_run(db, key))['source_sha256'], checksum)

    async def test_failed_first_window_and_today_cannot_skip_days_across_dst(self):
        first = await self.queue(window='since_checkpoint')
        self.collect.side_effect = AtomerOrderSourceError('incomplete')
        await worker.cycle()
        self.assertIsNone((await self.settings())['checkpoint_at'])
        self.clock.return_value += timedelta(days=3)
        self.collect.side_effect = None
        today = await self.queue()
        await worker.cycle()
        self.assertEqual(today['date_from'], today['date_to'])
        self.assertIsNone((await self.settings())['checkpoint_at'])
        async with self.sessions() as db:
            empty = await service.get_run(db, today['id'])
            self.assertEqual((empty['status'], empty['order_count'], empty['download_available']), ('completed', 0, False))
        retry = await self.queue(window='since_checkpoint')
        self.assertEqual(retry['date_from'], first['date_from'])
        self.assertGreater(retry['date_to'], retry['date_from'])
        await worker.cycle()
        self.assertEqual((await self.settings())['checkpoint_at'], self.clock.return_value)
        self.clock.return_value += timedelta(days=2)
        later = await self.queue(trigger='after_import')
        self.assertEqual(later['date_from'], retry['date_to'])
        self.assertEqual(service.next_midnight(first['date_to']).hour, 22)
        self.assertEqual(service.next_midnight(retry['date_to']).hour, 23)

    async def test_only_one_worker_fetches_and_backlogged_day_has_a_conservative_checkpoint(self):
        job = await self.queue()
        self.clock.return_value += timedelta(days=1)
        started, release = threading.Event(), threading.Event()

        def delayed(*args):
            started.set()
            if not release.wait(timeout=3):
                raise RuntimeError('worker did not release')
            return ExportResult(0, None)

        self.collect.side_effect = delayed
        running = asyncio.create_task(worker.cycle())
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            self.assertFalse(await worker.cycle())
        finally:
            release.set()
            self.assertTrue(await running)
        self.assertEqual(self.collect.call_count, 1)
        checkpoint = (await self.settings())['checkpoint_at']
        self.assertLess(checkpoint, service.next_midnight(job['date_to']))
        following = await self.queue(window='since_checkpoint')
        self.assertEqual(following['date_from'], job['date_from'])
        self.assertGreater(following['date_to'], job['date_to'])

    async def test_schedule_pause_and_explicit_rearm(self):
        self.configured.return_value = {'configured': False}
        with self.assertRaisesRegex(service.OrderExportError, 'not_configured'):
            await self.configure(True)
        self.configured.return_value = {'configured': True}
        await self.configure(True)
        self.collect.side_effect = AtomerOrderSourceError('authentication_failed')
        await worker.cycle()
        state = await self.settings()
        self.assertEqual(state['paused_reason'], 'atomer_orders_authentication_failed')
        self.assertEqual(state['latest_run']['trigger'], 'daily')
        self.assertIsNone(state['checkpoint_at'])
        self.clock.return_value += timedelta(hours=1)
        self.assertFalse(await worker.cycle())
        self.collect.assert_called_once()
        with self.assertRaisesRegex(service.OrderExportError, 'paused'):
            await self.queue()
        self.collect.side_effect = None
        await self.configure(True)
        await worker.cycle()
        self.assertEqual(self.collect.call_count, 2)
        self.assertFalse(await worker.cycle())
        self.assertGreater((await self.settings())['next_run_at'], self.clock.return_value)

    async def test_interrupted_native_attempt_does_not_login_again(self):
        item = await self.queue()
        async with self.sessions.begin() as db:
            self.assertEqual((await worker.claim(db))[0], UUID(item['id']))
        await worker.cycle()
        self.collect.assert_not_called()
        self.assertEqual((await self.settings())['paused_reason'], 'atomer_orders_interrupted')

    async def test_receipt_checks_survive_pruning_of_availability_previews(self):
        receipt, batch = uuid4(), uuid4()
        self.assertIsNone(await self.optional(receipt))
        await self.configure(True)
        self.assertIsNone(await self.optional(receipt))
        with self.assertRaisesRegex(service.OrderExportError, 'receipt_not_found'):
            await self.queue(trigger='before_import', receipt_run_id=receipt)
        async with self.sessions.begin() as db:
            await db.execute(text("INSERT INTO mixed_receiving_batches(id,warehouse_id,actor,status,result) "
                                  "VALUES (:id,:wh,'tester','completed',CAST(:result AS JSONB))"),
                             {'id': batch, 'wh': self.warehouse_id,
                              'result': json.dumps({'product_ids': [self.product_id], 'warehouse_code': 'receipt-test'})})
            db.add(AvailabilityRun(id=str(receipt), request_hash='x'*64, warehouse_id=self.warehouse_id, trigger='receiving',
                                   receiving_batch_id=str(batch), product_ids=[self.product_id], status='queued', document={}))
        before = await self.optional(receipt)
        self.assertEqual(before, await self.optional(receipt))
        after = await self.queue(trigger='after_import', receipt_run_id=receipt)
        self.assertNotEqual(before['id'], after['id'])
        async with self.sessions.begin() as db:
            past = self.clock.return_value - timedelta(days=32)
            preview = await db.get(AvailabilityRun, str(receipt))
            preview.completed_at, preview.status, preview.csv_content = past, 'exported', b'old'
            db.add(AvailabilityRun(id=str(uuid4()), request_hash='y'*64, warehouse_id=self.warehouse_id,
                                   trigger='manual', status='exported', document={}, completed_at=self.clock.return_value,
                                   csv_content=b'new'))
            await db.flush()
            with patch.object(atomer_availability, 'now', service.now):
                await atomer_availability.prune(db)
        async with self.sessions() as db:
            self.assertIsNone((await db.get(AvailabilityRun, str(receipt))).csv_content)
            # Historical audit linkage survives removal of an expired preview if a retention job later deletes it.
            await db.delete(await db.get(AvailabilityRun, str(receipt)))
            await db.flush()
            self.assertEqual((await service.get_run(db, before['id']))['receipt_run_id'], str(receipt))
            items = (await service.list_runs(db, receipt_run_id=receipt))['items']
            self.assertEqual({r['id'] for r in items}, {before['id'], after['id']})
            self.assertEqual((await service.list_runs(db, receipt_run_id=batch))['items'], [])

    async def optional(self, receipt):
        async with self.sessions.begin() as db:
            return await service.enqueue_for_receipt_if_enabled(db, receipt_run_id=receipt, actor='test')
