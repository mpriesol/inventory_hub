import asyncio
import json
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, text

import test_receiving_db as fixture
from inventory_hub.db_models import Product
from inventory_hub.db_models_ext import StockBalance
from inventory_hub.services import stocktakes as service, stock_card_prices as prices
from inventory_hub.services.identifiers import ProductIdentifierService


@unittest.skipUnless(fixture.TEST_URL, 'Requires isolated localhost *_catalog_test')
class StocktakeTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.ReceivingDatabaseTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.ReceivingDatabaseTests.asyncSetUp(self)
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            for name in ('004_shop_product_content.sql','055_atomer_availability.sql','073_stocktakes.sql'):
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
