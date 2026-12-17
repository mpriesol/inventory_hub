"""Rehearse H3 against isolated PostgreSQL with real stocktake events."""
import asyncio
from decimal import Decimal
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, text

import test_stocktakes_db as fixture
from test_receiving_db import TEST_URL
from inventory_hub.db_models import Product
from inventory_hub.services import stocktakes, stocktake_batches as batches, stocktake_practice as practice
from inventory_hub.services import stocktake_acceptance as acceptance, stocktake_recovery as recovery


@unittest.skipUnless(TEST_URL, 'Requires isolated localhost *_catalog_test')
class StocktakePracticeTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.StocktakeTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.StocktakeTests.asyncSetUp(self)
        self.body = practice.Practice(request_id=self.id, warehouse_id=self.warehouse_id, product_id=self.product_id)

    async def start_practice(self, *, actor='user:1', body=None):
        async with self.sessions.begin() as db:
            return await practice.create_practice(db, body or self.body, actor)

    async def test_concurrent_replay_seeds_once_and_cannot_post_counts(self):
        async with self.sessions.begin() as db:
            before = await recovery.state(db, self.product_id, self.warehouse_id)
        session, replay = await asyncio.gather(self.start_practice(), self.start_practice())
        self.assertEqual(session, replay)
        self.assertTrue(session['practice'])
        self.assertEqual(session['scope'], {'kind': 'items', 'report_only': True, 'product_ids': [self.product_id]})
        self.assertFalse(session['pending_finds'])
        locations = {row['name']: row for row in session['sections']}
        self.assertIsNotNone(locations['Skúška - Predajňa']['closed_at'])
        self.assertIsNone(locations['Skúška - Sklad']['closed_at'])
        self.assertEqual(sorted(Decimal(row['totals']['pcs']) for row in locations.values()), [6, 10])
        original, = [line for line in session['lines'] if line['product_id']]
        self.assertIsNone(original['counted'])
        finds = sorted((line for line in session['lines'] if line['find_no']), key=lambda line: line['find_no'])
        self.assertEqual([Decimal(line['counted']) for line in finds], [5] + [1] * 11)
        self.assertTrue(all(line['find_kind'] == 'no_code' and line['unit'] == 'pcs' and line['note']
                            and not line['ean'] and not line['sku'] and not line['mpn'] for line in finds))
        async with self.sessions.begin() as db:
            await stocktakes.apply(db, self.id, stocktakes.Close(action='close', request_id=uuid4(),
                revision=session['revision']), 'user:1')
            with self.assertRaises(HTTPException) as exc:
                await acceptance.review(db, self.id, acceptance.Review(request_id=uuid4()), 'user:1')
            self.assertEqual(exc.exception.detail['code'], 'stocktake_report_only')
            self.assertEqual(await recovery.state(db, self.product_id, self.warehouse_id), before)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM products')), 2)
        closed = await self.start_practice()
        self.assertIsNotNone(closed['closed_at'])
        self.assertEqual(closed['lines'], session['lines'])

    async def test_ten_and_two_have_disjoint_ids_and_only_the_original_first_gets_a_sku(self):
        session = await self.start_practice()
        numbers = sorted(row['find_no'] for row in session['lines'] if row['find_no'])
        downloaded = []
        async with self.sessions.begin() as db:
            for number, size in enumerate((10, 2), 1):
                command = batches.ExportBatch(request_id=uuid4())
                original = await batches.export_batch(db, self.id, command, 'user:1')
                sample = await practice.sample_file(db, self.id, command.request_id)
                self.assertEqual(sample, await practice.sample_file(db, self.id, command.request_id))
                self.assertEqual(original, {**sample, 'results': original['results']})
                self.assertEqual((sample['number'], len(sample['items']), len(sample['results'])), (number, size, size))
                for item, answer in zip(sample['items'], sample['results'], strict=True):
                    self.assertEqual((item['find_no'], item['version']), (answer['find_no'], answer['version']))
                    self.assertTrue(item['updated_at'] and item['sections'])
                    downloaded.append(item['find_no'])
                    if item['find_no'] == numbers[0]:
                        self.assertEqual(answer['sku'], 'RECEIPT-A')
                        self.assertIsNone(answer['question'])
                        self.assertEqual(Decimal(item['quantity']), 5)
                    else:
                        self.assertIsNone(answer['sku'])
                        self.assertTrue(answer['question'])
            self.assertEqual(downloaded, numbers)
            self.assertEqual((await batches.overview(db, self.id))['ready'], 0)

    async def test_normal_count_and_practice_cannot_reuse_each_others_request(self):
        normal = self.start.model_copy(update={'scope': stocktakes.ItemScope(kind='items',
            product_ids=[self.product_id], report_only=True)})
        async with self.sessions.begin() as db:
            await stocktakes.create(db, normal, 'user:1')
            with self.assertRaises(HTTPException) as exc:
                await practice.sample_file(db, self.id, uuid4())
            self.assertEqual(exc.exception.detail['code'], 'stocktake_batch_practice')
        with self.assertRaises(HTTPException):
            await self.start_practice()
        async with self.sessions.begin() as db:
            self.assertEqual((await stocktakes.detail(db, self.id))['revision'], 0)
            other = await db.scalar(select(Product.id).where(Product.sku == 'UNCHECKED'))
        trial = self.body.model_copy(update={'request_id': uuid4()})
        await self.start_practice(body=trial)
        with self.assertRaises(HTTPException):
            await self.start_practice(body=trial, actor='user:2')
        with self.assertRaises(HTTPException):
            await self.start_practice(body=trial.model_copy(update={'product_id': other}))
        async with self.sessions.begin() as db:
            with self.assertRaises(HTTPException) as exc:
                await stocktakes.create(db, normal.model_copy(update={'request_id': trial.request_id}), 'user:1')
            self.assertEqual(exc.exception.detail['code'], 'stocktake_batch_practice')

    async def test_unsupported_cards_and_midway_failure_leave_no_partial_practice(self):
        async with self.sessions.begin() as db:
            for index, fields in enumerate(({'item_type': 'service'}, {'stock_unit': 'm'}, {'is_active': False})):
                product = Product(sku=f'BAD-{index}', name='Unsupported', **fields)
                db.add(product)
                await db.flush()
                with self.assertRaises(HTTPException) as exc:
                    await practice.create_practice(db, self.body.model_copy(update={'product_id': product.id}), 'user:1')
                self.assertEqual(exc.exception.detail['code'], 'stocktake_batch_practice')
            with patch.object(stocktakes, 'apply', side_effect=RuntimeError('interrupted')):
                with self.assertRaises(RuntimeError):
                    await practice.create_practice(db, self.body, 'user:1')
            self.assertFalse(await stocktakes.list_sessions(db))
