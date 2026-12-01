import asyncio
import json
from datetime import datetime, timezone, timedelta
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, text

import test_receiving_db as fixture
from inventory_hub.db_models import Product, ProductGroup
from inventory_hub.db_models_ext import StockBalance
from inventory_hub.services import stocktakes as service, stock_card_prices as prices, stocktake_acceptance as acceptance, stock_adjustments
from inventory_hub.stock_adjustment_types import StockAdjustmentPreview, StockAdjustmentApply
from inventory_hub.services.identifiers import ProductIdentifierService


@unittest.skipUnless(fixture.TEST_URL, 'Requires isolated localhost *_catalog_test')
class StocktakeTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.ReceivingDatabaseTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.ReceivingDatabaseTests.asyncSetUp(self)
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            for name in ('004_shop_product_content.sql','017_stock_adjustments.sql','020_user_sessions.sql','055_atomer_availability.sql','073_stocktakes.sql','074_stocktake_scopes.sql','075_stocktake_review.sql'):
                await raw.driver_connection.execute((Path(__file__).resolve().parents[2] / 'infra/db-init' / name).read_text())
        async with self.sessions() as db:
            await ProductIdentifierService(db).add_identifier(self.product_id,'5901234123457')
            await db.execute(text("""INSERT INTO stock_tracking(product_id,warehouse_id,source_type,source_id,operator_name,archived_balance)
                VALUES (:pid,:wh,'test','test','tester','{}')"""), {'pid':self.product_id,'wh':self.warehouse_id})
            db.add(StockBalance(product_id=self.product_id,warehouse_id=self.warehouse_id,qty_on_hand=5,qty_reserved=1,qty_quarantined=1))
            other = Product(sku='UNCHECKED',name='Unconfirmed')
            db.add(other)
            await db.flush()
            await ProductIdentifierService(db).add_identifier(other.id,'4006381333931')
            await db.commit()
        self.id = uuid4()
        self.start = service.Create(request_id=self.id,warehouse_id=self.warehouse_id)

    async def post(self, command):
        async with self.sessions.begin() as db:
            return await service.apply(db,self.id,command,'tester')

    async def test_frozen_census_concurrent_scans_lost_reply_edit_and_close(self):
        async with self.sessions.begin() as db:
            start = await service.create(db,self.start,'tester')
            self.assertEqual(Decimal(start['lines'][0]['expected']),5)
        async with self.sessions.begin() as db:
            await db.execute(text('UPDATE stock_balances SET qty_on_hand=6 WHERE product_id=:id'),{'id':self.product_id})
            replay = await service.create(db,self.start,'tester')
            self.assertEqual(replay['lines'],start['lines'])
        def scan(code):
            return service.Scan(action='scan',request_id=uuid4(),code=code)
        first = scan('5901234123457')
        await asyncio.gather(self.post(first), self.post(first), self.post(scan(first.code)), self.post(scan(first.code)))
        async with self.sessions.begin() as db:
            line = (await service.detail(db,self.id))['lines'][0]
            self.assertEqual((Decimal(line['counted']),line['version']), (3,3))
        change = service.Edit(action='edit',request_id=uuid4(),key=line['key'],version=3,quantity=15)
        await self.post(change)
        self.assertTrue((await self.post(change))['replayed'])
        with self.assertRaises(HTTPException):
            await self.post(change.model_copy(update={'request_id':uuid4()}))
        corrected = await self.post(change.model_copy(update={'request_id':uuid4(),'version':4,'quantity':Decimal(1)}))
        self.assertEqual(Decimal(corrected['line']['counted']),1)
        found = (await self.post(scan('001234')))['line']
        self.assertIsNone(found['product_id'])
        note = service.Edit(action='edit',request_id=uuid4(),key=found['key'],version=1,quantity=2,name='Sample',colour='Blue')
        await self.post(note)
        saved = (await self.post(scan('001234')))['line']
        self.assertEqual((saved['name'],saved['colour'],Decimal(saved['counted'])),('Sample','Blue',3))
        untracked = (await self.post(scan('4006381333931')))['line']
        self.assertIsNotNone(untracked['product_id'])
        self.assertIsNone(untracked['expected'])
        async with self.sessions.begin() as db:
            observed = await service.detail(db,self.id)
        close = service.Close(action='close',request_id=uuid4(),revision=observed['revision'])
        await self.post(close)
        self.assertTrue((await self.post(close))['replayed'])
        with self.assertRaises(HTTPException):
            await self.post(scan('001234'))
        async with self.sessions.begin() as db:
            done = await service.detail(db,self.id)
            self.assertTrue(done['closed_at'])
            self.assertEqual(len(done['lines']),3)
            self.assertEqual(await db.scalar(select(StockBalance.qty_on_hand).where(StockBalance.product_id==self.product_id)),6)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')),0)

    async def test_preview_scopes_family_identity_and_read_only_lookups(self):
        async with self.sessions.begin() as db:
            group = ProductGroup(code='BAG', name='Cestovné tašky', category='Tašky')
            db.add(group)
            await db.flush()
            first = await db.get(Product, self.product_id)
            other = await db.scalar(select(Product).where(Product.sku == 'UNCHECKED'))
            first.group_id = other.group_id = group.id
            other_id, family = other.id, f'g:{group.id}'
            await ProductIdentifierService(db).add_identifier(first.id, '96385074')
            db.add(Product(sku='STANDALONE', name='Standalone', category='Other'))
        async with self.sessions.begin() as db:
            self.assertIn('Tašky', await service.categories(db, self.warehouse_id))
            for q in ('96385074', '5901234123457', 'receipt-a', 'tasky receipt'):
                preview = await service.preview(db, self.warehouse_id, q, None, 0, 20)
                self.assertEqual([r['product_id'] for r in preview['items']], [self.product_id])
            page = await service.preview(db, self.warehouse_id, '', 'Tašky', 0, 1)
            self.assertTrue(page['has_more'])
            self.assertEqual(page['items'][0]['product_id'], self.product_id)
            self.assertFalse((await service.preview(db, self.warehouse_id, '', 'Tašky', 1, 1))['has_more'])
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stocktakes')), 0)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stocktake_events')), 0)
            self.assertIsNone((await service.preview(db, self.warehouse_id, 'UNCHECKED', None, 0, 20))['items'][0]['expected'])
        category = service.Create(request_id=self.id, warehouse_id=self.warehouse_id,
                                  scope={'kind':'category','category':'Tašky'})
        async with self.sessions.begin() as db:
            result = await service.create(db, category, 'tester')
            self.assertEqual({row['product_id'] for row in result['lines']}, {self.product_id, other_id})
            self.assertEqual({row['family_key'] for row in result['lines']}, {family})
            first = next(row for row in result['lines'] if row['product_id'] == self.product_id)
            self.assertIn('96385074', first['search_codes'])
            self.assertTrue(all(row['counted'] is None for row in result['lines']))
        # Later category or family changes cannot change this check's checklist.
        async with self.sessions.begin() as db:
            other = await db.get(Product, other_id)
            other.category, other.group_id = 'Other', None
        scan = service.Scan(action='scan',request_id=uuid4(),code='4006381333931')
        await self.post(scan)
        async with self.sessions.begin() as db:
            result = await service.create(db, category, 'tester')
            self.assertEqual(result['last_scan_key'], f'p:{other_id}')
            self.assertEqual({row['family_key'] for row in result['lines']}, {family})
        with self.assertRaises(HTTPException):
            async with self.sessions.begin() as db:
                await service.create(db, self.start, 'tester')
        with self.assertRaises(HTTPException) as err:
            await self.post(service.Scan(action='scan',request_id=uuid4(),code='001234'))
        self.assertEqual(err.exception.detail['code'], 'stocktake_outside_scope')
        one_id = uuid4()
        selected = service.Create(request_id=one_id, warehouse_id=self.warehouse_id,
                                  scope={'kind':'items','product_ids':[other_id, other_id]})
        async with self.sessions.begin() as db:
            result = await service.create(db, selected, 'tester')
            self.assertEqual(len(result['lines']), 1)
            self.assertIsNone(result['lines'][0]['expected'])
            self.assertEqual(result['lines'][0]['family_key'], f'p:{other_id}')
        with self.assertRaises(HTTPException) as err:
            async with self.sessions.begin() as db:
                await service.apply(db, one_id, service.Scan(action='scan',request_id=uuid4(),code='5901234123457'), 'tester')
        self.assertEqual(err.exception.detail['code'], 'stocktake_outside_scope')
        async with self.sessions.begin() as db:
            result = await service.detail(db, one_id)
            self.assertEqual((result['revision'], result['last_scan_key']), (0, None))
            self.assertIsNone(result['lines'][0]['counted'])
            await service.apply(db, one_id, service.Close(action='close',request_id=uuid4(),revision=0), 'tester')
            self.assertTrue((await service.detail(db, one_id))['closed_at'])
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')), 0)

    async def test_missing_selection_rolls_back_and_legacy_migration_preserves_quantities(self):
        for scope in ({'kind':'items','product_ids':[self.product_id, 999999]},
                      {'kind':'category','category':'not in this catalogue'}):
            with self.assertRaises(HTTPException):
                async with self.sessions.begin() as db:
                    await service.create(db, service.Create(request_id=self.id, warehouse_id=self.warehouse_id, scope=scope), 'tester')
        async with self.sessions.begin() as db:
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stocktakes')), 0)
            await db.execute(text("""INSERT INTO stocktakes(id,warehouse_id,started_by,closed_at)
                VALUES (:id,:wh,'tester',now())"""), {'id':self.id,'wh':self.warehouse_id})
            await db.execute(text("""INSERT INTO stocktake_lines(stocktake_id,line_key,product_id,unit,expected,counted)
                VALUES (:id,:key,:pid,'pcs',7,3)"""), {'id':self.id,'pid':self.product_id,'key':f'p:{self.product_id}'})
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            sql = (Path(__file__).resolve().parents[2] / 'infra/db-init/074_stocktake_scopes.sql').read_text()
            await raw.driver_connection.execute(sql)
            await raw.driver_connection.execute(sql)
        async with self.sessions.begin() as db:
            result = await service.detail(db, self.id)
            line = result['lines'][0]
            self.assertEqual(result['scope'], {'kind':'full'})
            self.assertEqual(line['family_key'], f'p:{self.product_id}')
            self.assertIn('5901234123457', line['search_codes'])
            self.assertEqual((Decimal(line['expected']), Decimal(line['counted'])), (7, 3))

    async def physical_adjustment(self, product_id, qty):
        async with self.sessions.begin() as db:
            sku = await db.scalar(text('SELECT sku FROM products WHERE id=:pid'), {'pid':product_id})
            wh = await db.scalar(text('SELECT code FROM warehouses WHERE id=:wh'), {'wh':self.warehouse_id})
            payload = StockAdjustmentPreview(request_id=uuid4(),sku=sku,warehouse_code=wh,counted_quantity=qty,
                counted_at=datetime.now(timezone.utc)-timedelta(seconds=1),source_reference='fixture',operator_name='fixture',
                reason='Physical opening balance for test',unit_cost='7',cost_status='known')
            preview = await stock_adjustments.preview(db, payload, commit=False)
            await stock_adjustments.apply(db, preview['id'], StockAdjustmentApply(preview_hash=preview['preview_hash'],
                confirmed=True,quantities_verified=True,costs_documented=True),commit=False)

    async def test_acceptance_preview_fifo_posting_replay_and_event_order(self):
        async with self.sessions.begin() as db:
            pid = await db.scalar(select(Product.id).where(Product.sku=='UNCHECKED'))
        await self.physical_adjustment(pid,'5')
        async with self.sessions.begin() as db:
            await service.create(db,service.Create(request_id=self.id,warehouse_id=self.warehouse_id,
                scope={'kind':'items','product_ids':[pid]}),'counter')
        scan = service.Scan(action='scan',code='4006381333931',request_id=uuid4())
        await self.post(scan)
        await self.post(scan)
        await self.post(service.Edit(action='edit',key=f'p:{pid}',version=1,quantity=3,request_id=uuid4()))
        body = acceptance.Review(request_id=uuid4())
        with self.assertRaises(HTTPException):
            async with self.sessions.begin() as db:
                await acceptance.review(db,self.id,body,'reviewer')
        await self.post(service.Close(action='close',revision=2,request_id=uuid4()))
        async with self.sessions.begin() as db:
            journal = await service.journal(db,self.id,None,2)
            self.assertTrue(journal['has_more'])
            self.assertEqual([e['event_no'] for e in journal['items']],[3,2])
            self.assertEqual(Decimal(journal['items'][1]['before_count']),1)
            self.assertEqual(Decimal(journal['items'][1]['after_count']),3)
            first = (await service.journal(db,self.id,2,2))['items'][0]
            self.assertEqual((first['event_no'],first['scanned_code'],first['before_count']),(1,scan.code,None))
            prepared = await acceptance.review(db,self.id,body,'reviewer')
            self.assertEqual(prepared['plan']['exceptions'],[])
            self.assertEqual(prepared['plan']['changes'][0]['delta'],'-2')
        async with self.sessions.begin() as db:
            self.assertEqual(await db.scalar(text('SELECT qty_on_hand FROM stock_balances WHERE product_id=:id'),{'id':pid}),5)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_adjustments')),1)
            self.assertEqual((await acceptance.review(db,self.id,body,'reviewer'))['preview_hash'],prepared['preview_hash'])
        confirm = acceptance.Accept(preview_id=body.request_id,preview_hash=prepared['preview_hash'],confirmed=True)
        async with self.sessions.begin() as db:
            posted = await acceptance.accept(db,self.id,confirm,'approver')
            self.assertEqual(posted['result']['applied'],1)
        async with self.sessions.begin() as db:
            self.assertEqual((await acceptance.accept(db,self.id,confirm,'approver'))['result'],posted['result'])
            movement = posted['result']['movements'][0]['movement_id']
            self.assertEqual(await db.scalar(text('SELECT total_cost FROM stock_movements WHERE id=:id'),{'id':movement}),14)
            self.assertEqual(await db.scalar(text('SELECT qty_on_hand FROM stock_balances WHERE product_id=:id'),{'id':pid}),3)

    async def test_acceptance_stale_second_item_rolls_back_first_item(self):
        async with self.sessions.begin() as db:
            products = [Product(sku='SPOT-1',name='One'),Product(sku='SPOT-2',name='Two')]
            db.add_all(products)
            await db.flush()
            ids = [p.id for p in products]
            await service.create(db,service.Create(request_id=self.id,warehouse_id=self.warehouse_id,
                scope={'kind':'items','product_ids':ids}),'counter')
        for pid in ids:
            await self.post(service.Edit(action='edit',key=f'p:{pid}',version=0,quantity=2,request_id=uuid4()))
        await self.post(service.Close(action='close',revision=2,request_id=uuid4()))
        async with self.sessions.begin() as db:
            prepared = await acceptance.review(db,self.id,acceptance.Review(request_id=uuid4()),'reviewer')
            self.assertEqual(len(prepared['plan']['changes']),2)
        await self.physical_adjustment(ids[1],'1')
        with self.assertRaises(HTTPException):
            async with self.sessions.begin() as db:
                await acceptance.accept(db,self.id,acceptance.Accept(preview_id=prepared['id'],
                    preview_hash=prepared['preview_hash'],confirmed=True),'approver')
        async with self.sessions.begin() as db:
            self.assertIsNone(await db.scalar(text('SELECT qty_on_hand FROM stock_balances WHERE product_id=:id'),{'id':ids[0]}))
            self.assertFalse((await acceptance.latest(db,self.id))['accepted_at'])
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM stock_movements WHERE reference_source LIKE 'stocktake:%'")),0)

    async def test_expected_without_card_has_evidence_and_never_posts(self):
        async with self.sessions.begin() as db:
            await service.create(db,self.start,'counter')
        note = service.ExpectedNote(action='expected',name='Unlabelled sample',code='00099',reference='Fixture list 1',
                                    quantity=3,request_id=uuid4())
        line = (await self.post(note))['line']
        self.assertIsNone(line['product_id'])
        self.assertEqual((Decimal(line['counted']),Decimal(line['expected']),line['expected_reference']),(0,3,note.reference))
        self.assertTrue((await self.post(note))['replayed'])
        with self.assertRaises(HTTPException):
            await self.post(note.model_copy(update={'request_id':uuid4()}))
        with self.assertRaises(HTTPException):
            await self.post(note.model_copy(update={'request_id':uuid4(),'code':'5901234123457'}))
        await self.post(service.Scan(action='scan',code='00099',request_id=uuid4()))
        await self.post(service.Close(action='close',revision=2,request_id=uuid4()))
        async with self.sessions.begin() as db:
            result = await acceptance.review(db,self.id,acceptance.Review(request_id=uuid4()),'reviewer')
            self.assertFalse(result['plan']['changes'])
            self.assertEqual({row['reason'] for row in result['plan']['exceptions']},{'no_card','not_counted'})
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')),0)
            entries = (await service.journal(db,self.id,None,5))['items']
            self.assertEqual([e['action'] for e in entries],['close','scan','expected'])

    async def test_confirming_unseen_zero_does_not_zero_untracked_or_break_reservations(self):
        async with self.sessions.begin() as db:
            await service.create(db,self.start,'counter')
        await self.post(service.Close(action='close',request_id=uuid4(),revision=0))
        async with self.sessions.begin() as db:
            preview = await acceptance.review(db,self.id,acceptance.Review(request_id=uuid4(),include_unseen=True),'reviewer')
            self.assertFalse(preview['plan']['changes'])
            self.assertIn(preview['plan']['exceptions'][0]['reason'],('fifo_cutover_required','adjustment_below_committed'))
            self.assertEqual(await db.scalar(text('SELECT qty_on_hand FROM stock_balances WHERE product_id=:id'),{'id':self.product_id}),5)

    async def test_two_person_review_requires_a_different_named_account(self):
        async with self.sessions.begin() as db:
            await service.create(db,self.start,'user:1')
        await self.post(service.Close(action='close',revision=0,request_id=uuid4()))
        body = acceptance.Review(request_id=uuid4(),require_second=True)
        with self.assertRaises(HTTPException):
            async with self.sessions.begin() as db:
                await acceptance.review(db,self.id,body,'operator-token')
        async with self.sessions.begin() as db:
            await acceptance.review(db,self.id,body,'user:1')
        async with self.sessions.begin() as db:
            # Refreshing the preview cannot remove the two-account requirement.
            preview = await acceptance.review(db,self.id,acceptance.Review(request_id=uuid4()),'user:1')
            self.assertTrue(preview['require_second'])
        confirm = acceptance.Accept(preview_id=preview['id'],preview_hash=preview['preview_hash'],confirmed=True)
        for actor in ('user:1','operator-token'):
            with self.assertRaises(HTTPException) as error:
                async with self.sessions.begin() as db:
                    await acceptance.accept(db,self.id,confirm,actor)
            self.assertEqual(error.exception.status_code,403)
        async with self.sessions.begin() as db:
            result = await acceptance.accept(db,self.id,confirm,'user:2')
            self.assertEqual(result['accepted_by'],'user:2')
            log = await service.journal(db,self.id,None,3)
            self.assertEqual(log['items'][0]['action'],'accept')

    async def test_journal_backfill_recovers_old_scans_and_absolute_edits(self):
        async with self.sessions.begin() as db:
            await service.create(db,self.start,'counter')
            key = f'p:{self.product_id}'
            for step,event in enumerate([{'action':'scan','code':'5901234123457'}, {'action':'edit','quantity':'7'},
                                         {'action':'scan','code':'5901234123457'}, {'action':'edit','quantity':'0'}]):
                await db.execute(text("""INSERT INTO stocktake_events(stocktake_id,request_id,payload,actor,line_key,created_at)
                    VALUES (:id,:rid,CAST(:payload AS jsonb),'counter',:key,now()+:n*interval '1 second')"""),
                    {'id':self.id,'rid':uuid4(),'key':key,'payload':json.dumps(event),'n':step})
            await db.execute(text('UPDATE stocktakes SET revision=4 WHERE id=:id'),{'id':self.id})
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            sql = (Path(__file__).resolve().parents[2] / 'infra/db-init/075_stocktake_review.sql').read_text()
            await raw.driver_connection.execute(sql)
            await raw.driver_connection.execute(sql)
        async with self.sessions.begin() as db:
            events = list(reversed((await service.journal(db,self.id,None,10))['items']))
            self.assertEqual([e['event_no'] for e in events],[1,2,3,4])
            self.assertEqual([None if e['before_count'] is None else Decimal(e['before_count']) for e in events],[None,1,7,8])
            self.assertEqual([Decimal(e['after_count']) for e in events],[1,7,8,0])

    async def test_native_shop_snapshot_is_distinct_from_upgates_prices(self):
        cfg = {'export_url':'https://fixture.invalid/catalogue'}
        document = {'source_config_hash':prices.atomer_availability.digest(cfg),'coverage':{'kind':'admin_complete'},
                    'source':[{'code':'RECEIPT-A','parent_code':'P','ean':'5901234123457','current_visibility':True,
                               'sale_price':{'gross':'123','original':'150','currency':'EUR','vat':'23'}},
                              {'code':'P','current_visibility':True}]}
        async with self.sessions.begin() as db:
            await db.execute(text("""INSERT INTO atomer_availability_runs(id,request_hash,warehouse_id,trigger,status,source_fetched_at,document)
                VALUES (:id,'fixture',:wh,'manual','ready',now(),CAST(:doc AS jsonb))"""),
                {'id':str(uuid4()),'wh':self.warehouse_id,'doc':json.dumps(document)})
            with patch.object(prices.atomer_availability,'source_config',return_value=cfg):
                value=await prices.overview(db,self.product_id,'receipt-test')
            shop=value['shops']['xtrek']
            self.assertTrue(shop['present'])
            self.assertEqual(shop['source'],'Atomer')
            self.assertEqual((shop['offers'][0]['gross'],shop['offers'][0]['original']),(123,150))
            self.assertIsNone(value['shops']['biketrek']['present'])
            self.assertIsNone(value['next_cost'])
