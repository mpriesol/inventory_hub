"""End-to-end hand-off between counters and the operator identifying findings."""
import asyncio
from copy import deepcopy
from decimal import Decimal
import unittest
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text

import test_stocktakes_db as fixture
from test_receiving_db import TEST_URL
from inventory_hub.db_models import Product
from inventory_hub.services import stocktakes as count, stocktake_batches as batches, stocktake_results as results


@unittest.skipUnless(TEST_URL, 'Requires isolated localhost *_catalog_test')
class StocktakeBatchTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.StocktakeTests.asyncTearDown
    post = fixture.StocktakeTests.post

    async def asyncSetUp(self):
        await fixture.StocktakeTests.asyncSetUp(self)
        async with self.sessions.begin() as db:
            await count.create(db, self.start, 'tester')

    async def find(self, qty=1):
        scan = count.Scan(action='scan', code=None, request_id=uuid4())
        await self.post(scan)
        return (await self.post(count.DescribeFind(action='describe_find', scan_id=scan.request_id,
            request_id=uuid4(), quantity=qty, note='Label checked', colour='Modrá', size_label='M')))['line']

    async def export(self, request=None, actor='tester'):
        async with self.sessions.begin() as db:
            return await batches.export_batch(db, self.id, batches.ExportBatch(request_id=request or uuid4()), actor)

    async def summary(self):
        async with self.sessions.begin() as db:
            return await batches.overview(db, self.id)

    async def process(self, file, preview=None):
        body = results.Preview(file=file) if preview is None else results.Confirm(
            file=file, preview_hash=preview['preview_hash'], confirmed=True)
        async with self.sessions.begin() as db:
            return await results.process(db, self.id, body, 'tester')

    async def reject(self, operation, reason):
        with self.assertRaises(HTTPException) as exc:
            await operation
        self.assertEqual(exc.exception.detail['code'], 'stocktake_' + reason)

    async def test_parallel_export_and_reply_keep_physical_totals_and_exact_evidence(self):
        for i in range(12):
            await self.find(5 if i == 0 else 1)
        await self.post(count.Scan(action='scan', code=None, request_id=uuid4()))
        self.assertEqual((await self.summary())['ready'], 12)
        first, rest = sorted(await asyncio.gather(self.export(), self.export()), key=lambda f: f['number'])
        self.assertEqual([len(first['items']),len(rest['items'])], [10,2])
        self.assertEqual(len({x['find_no'] for x in first['items'] + rest['items']}), 12)
        self.assertEqual(await self.export(first['batch_id']), first)
        await self.reject(self.export(first['batch_id'], 'another'), 'request_conflict')
        await self.reject(self.export(), 'batch_empty')
        returned = deepcopy(first)
        returned['results'][0]['sku'] = 'RECEIPT-A'
        for answer in returned['results'][1:]:
            answer['question'] = 'Aký je kód?'
        preview = await self.process(returned)
        self.assertFalse(preview['applied'])
        self.assertEqual({x['status'] for x in (await self.summary())['cases']}, {'sent'})
        replies = await asyncio.gather(self.process(returned, preview), self.process(returned, preview))
        self.assertEqual(sorted(r['replayed'] for r in replies), [False, True])
        returned['results'].reverse()
        self.assertTrue((await self.process(returned))['replayed'])
        returned['results'][0]['question'] = 'Changed'
        await self.reject(self.process(returned), 'batch_returned')
        cases = (await self.summary())['cases']
        self.assertEqual([x['status'] for x in cases], ['resolved'] + ['question']*9 + ['sent']*2)
        self.assertEqual(cases[0]['product_id'], self.product_id)
        self.assertEqual(Decimal(cases[0]['quantity']), 5)
        self.assertEqual(cases[1]['question'], 'Aký je kód?')
        async with self.sessions.begin() as db:
            self.assertEqual(await batches.batch_file(db, self.id, first['batch_id']), first)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stocktake_find_results')), 1)
            session = await count.detail(db, self.id)
            # 16 complete pieces plus the pending description, never part of a batch.
            self.assertEqual(sum(Decimal(x['counted'] or 0) for x in session['lines']), 17)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')), 0)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM products')), 2)

    async def test_edit_blocks_stale_preview_and_requeues_only_the_corrected_case(self):
        line = await self.find(3)
        await self.find(2)
        document = await self.export()
        for r in document['results']:
            r['sku'] = 'RECEIPT-A'
        old = await self.process(document)
        await self.post(count.Edit(request_id=uuid4(), action='edit', key=line['key'],
                                   version=line['version'], quantity=4, note='Recounted'))
        await self.reject(self.process(document, old), 'batch_changed')
        self.assertEqual([x['status'] for x in (await self.summary())['cases']], ['changed','sent'])
        fresh = await self.process(document)
        self.assertEqual([x['status'] for x in fresh['items']], ['changed','resolved'])
        await self.process(document, fresh)
        updated = await self.export()
        item, = updated['items']
        self.assertEqual((item['find_no'], Decimal(item['quantity']), item['note']), (line['find_no'],4,'Recounted'))
        self.assertEqual(item['version'], line['version']+1)
        updated['results'][0]['question'] = 'Size?'
        await self.process(updated, await self.process(updated))
        self.assertEqual([x['status'] for x in (await self.summary())['cases']], ['question','resolved'])
        async with self.sessions.begin() as db:
            rows = (await count.detail(db, self.id))['lines']
            self.assertEqual(sorted(Decimal(x['counted']) for x in rows), [2,4])

    async def test_new_card_after_export_change_after_preview_and_parallel_unrelated_scan(self):
        await self.find(2)
        await self.find(3)
        file = await self.export()
        for answer in file['results']:
            answer['sku'] = 'LATE'
        await self.reject(self.process(file), 'link_card')
        async with self.sessions.begin() as db:
            db.add(Product(sku='LATE', name='New card'))
        old = await self.process(file)
        async with self.sessions.begin() as db:
            await db.execute(text("UPDATE products SET name='Corrected' WHERE sku='LATE'"))
        await self.reject(self.process(file, old), 'batch_changed')
        preview = await self.process(file)
        await self.post(count.Scan(action='scan', code='5901234123457', request_id=uuid4()))
        await self.process(file, preview)
        async with self.sessions.begin() as db:
            current = await count.detail(db, self.id)
            self.assertEqual({x['sku']:Decimal(x['counted']) for x in current['lines']}, {'LATE':5,'RECEIPT-A':1})
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')), 0)
        await self.post(count.Close(action='close', request_id=uuid4(), revision=current['revision']))
        self.assertTrue((await self.process(file, preview))['replayed'])
        await self.reject(self.export(), 'closed')

    async def test_wrong_count_changed_evidence_partial_duplicate_or_conflicting_answers(self):
        await self.find()
        await self.find()
        doc = await self.export()
        await self.reject(self.process(doc), 'batch_file')
        for answer in doc['results']:
            answer['sku'] = 'RECEIPT-A'
        first, second = doc['results']
        for values in (dict(stocktake_id=str(uuid4())), dict(number=4),
                       dict(items=[{**x,'quantity':'25'} for x in doc['items']]),
                       dict(results=[first]), dict(results=[first, first]),
                       dict(results=[first, {**second,'question':'Uncertain'}]),
                       dict(results=[first, {**second,'version':55}])):
            await self.reject(self.process({**doc,**values}), 'batch_file')
        preview = await self.process(doc)
        second.update(question='Uncertain', sku=None)
        await self.reject(self.process(doc, preview), 'batch_changed')
        self.assertFalse((await self.summary())['batches'][0]['returned'])

    async def test_combined_answers_cannot_overflow_one_card(self):
        await self.find(999999999)
        await self.find(1)
        file = await self.export()
        for answer in file['results']:
            answer['sku'] = 'RECEIPT-A'
        await self.reject(self.process(file), 'find_quantity')
