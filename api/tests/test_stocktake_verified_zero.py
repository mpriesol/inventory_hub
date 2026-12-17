"""A targeted, double-approved opening for explicitly checked zeroes only."""
import unittest
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, text

import test_stocktakes_db as fixture
from inventory_hub.db_models import Product
from inventory_hub.services import stocktakes as count, stocktake_acceptance as review, stocktake_recovery as recovery


@unittest.skipUnless(fixture.fixture.TEST_URL, 'Requires isolated localhost *_catalog_test')
class VerifiedZeroTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.StocktakeTests.asyncSetUp
    asyncTearDown = fixture.StocktakeTests.asyncTearDown
    post = fixture.StocktakeTests.post
    restore_preview = fixture.StocktakeTests.restore_preview

    async def preview(self, group):
        async with self.sessions.begin() as db:
            return await count.preview(db, self.warehouse_id, '', None, 0, 20, group)

    async def test_separate_zero_batch_preserves_unknowns_and_existing_stock_through_restore(self):
        async with self.sessions.begin() as db:
            bid = await db.scalar(select(Product.id).where(Product.sku == 'UNCHECKED'))
            unknown = Product(sku='STILL-UNKNOWN', name='Never counted')
            db.add_all([unknown, Product(sku='LABOUR', name='Service', item_type='service')])
            await db.flush()
            unknown_id = unknown.id
            await db.execute(text('UPDATE stock_balances SET qty_on_hand=2 WHERE product_id=:pid'), {'pid':self.product_id})
        before = await self.preview('unconfirmed')
        self.assertEqual(dict(before['coverage']), dict(total=3, confirmed=1, positive=1, zero=0, unconfirmed=2))
        self.assertEqual({r['product_id'] for r in before['items']}, {bid, unknown_id})
        self.assertTrue(all(r['expected'] is None for r in before['items']))
        self.assertFalse((await self.preview('zero'))['items'])

        # Include the unverified control in the same list, but leave its count blank.
        async with self.sessions.begin() as db:
            await count.create(db, count.Create(request_id=self.id, warehouse_id=self.warehouse_id,
                scope={'kind':'items','product_ids':[bid,unknown_id]}), 'user:1')
        entry = count.Edit(action='edit', key=f'p:{bid}', version=0, quantity=0, request_id=uuid4())
        await self.post(entry)
        self.assertTrue((await self.post(entry))['replayed'])
        await self.post(count.Close(action='close', revision=1, request_id=uuid4()))
        async with self.sessions.begin() as db:
            batch = await review.review(db,self.id,review.Review(request_id=uuid4()),'user:1')
            self.assertEqual([r['product_id'] for r in batch['plan']['changes']], [bid])
            self.assertTrue(batch['plan']['changes'][0]['starts_tracking'])
            self.assertEqual([(r['product_id'],r['reason']) for r in batch['plan']['exceptions']],
                             [(unknown_id,'not_counted')])
            body = review.Accept(preview_id=batch['id'],preview_hash=batch['preview_hash'],confirmed=True)
            await review.accept(db,self.id,body,'user:1',first=True)
        with self.assertRaises(HTTPException) as same:
            async with self.sessions.begin() as db:
                await review.accept(db,self.id,body,'user:1')
        self.assertEqual(same.exception.detail['code'], 'stocktake_different_approver')
        self.assertEqual(await self.preview('unconfirmed'), before)
        async with self.sessions.begin() as db:
            accepted = await review.accept(db,self.id,body,'user:2')
        async with self.sessions.begin() as db:
            self.assertEqual((await review.accept(db,self.id,body,'user:2'))['result'], accepted['result'])
            saved = await recovery.backup(db,self.id)
            self.assertEqual(saved['acceptance_id'],batch['id'])
            self.assertEqual(len(saved['baseline']),2)
            self.assertEqual([item['sku'] for item in saved['changes']],['UNCHECKED'])
            self.assertIsNone(saved['changes'][0]['to_qty'])
            for table in ('stock_movements', 'fifo_layers'):
                self.assertEqual(await db.scalar(text(f'SELECT count(*) FROM {table}')),0)
            self.assertIsNone(await db.scalar(text('SELECT last_purchase_price FROM stock_balances WHERE product_id=:p'),{'p':bid}))
        after = await self.preview('confirmed')
        self.assertEqual(dict(after['coverage']), dict(total=3, confirmed=2, positive=1, zero=1, unconfirmed=1))
        self.assertEqual([(r['product_id'],Decimal(r['expected'])) for r in after['items']],[(self.product_id,2),(bid,0)])
        self.assertEqual([r['product_id'] for r in (await self.preview('positive'))['items']],[self.product_id])
        self.assertEqual([r['product_id'] for r in (await self.preview('zero'))['items']],[bid])
        self.assertEqual([r['product_id'] for r in (await self.preview('unconfirmed'))['items']],[unknown_id])
        undo, plan = await self.restore_preview()
        self.assertEqual(len(plan),1)
        with self.assertRaises(HTTPException) as same:
            async with self.sessions.begin() as db:
                await recovery.confirm_restore(db,self.id,undo,'user:2')
        self.assertEqual(same.exception.detail['code'], 'stocktake_different_approver')
        async with self.sessions.begin() as db:
            await recovery.confirm_restore(db,self.id,undo,'user:3')
        self.assertEqual(await self.preview('unconfirmed'), before)
        async with self.sessions.begin() as db:
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')),0)
