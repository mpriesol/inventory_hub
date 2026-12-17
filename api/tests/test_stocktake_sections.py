"""Section allocation changes are evidence inside a single stocktake."""
import asyncio
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException
import httpx
from pydantic import SecretStr
from sqlalchemy import text

import test_stocktakes_db as fixture
from test_receiving_db import TEST_URL
from inventory_hub.database import get_session
from inventory_hub.routers import auth, stocktakes
from inventory_hub.services import stocktakes as service
from inventory_hub.settings import settings


@unittest.skipUnless(TEST_URL, 'Requires isolated localhost *_catalog_test')
class StocktakeSectionTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.StocktakeTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.StocktakeTests.asyncSetUp(self)
        self.key = f'p:{self.product_id}'
        async with self.sessions.begin() as db:
            await service.create(db, service.Create(request_id=self.id, warehouse_id=self.warehouse_id,
                scope={'kind':'full', 'report_only':True}), 'counter-a')

    async def post(self, event, actor='counter-a'):
        async with self.sessions.begin() as db:
            return await service.apply(db, self.id, event, actor)

    async def create(self, name):
        section = service.CreateSection(action='create_section', request_id=uuid4(), name=name)
        await self.post(section)
        return section.request_id

    def scan(self, section):
        return service.Scan(action='scan', request_id=uuid4(), code='5901234123457', section_id=section)

    def transfer(self, src, dst, version, qty=1, key=None):
        return service.MoveSection(action='move_section', request_id=uuid4(), key=key or self.key,
            from_section_id=src, to_section_id=dst, version=version, quantity=qty)

    async def reject(self, command, reason):
        with self.assertRaises(HTTPException) as error:
            await self.post(command)
        self.assertEqual(error.exception.detail['code'], 'stocktake_' + reason)

    async def test_parallel_scanners_and_replayed_transfer_preserve_totals_and_original_evidence(self):
        a, b = await self.create('Predajňa'), await self.create('Sklad')
        first = self.scan(a)
        await asyncio.gather(self.post(first), self.post(first), self.post(self.scan(a)), self.post(self.scan(a)),
                             self.post(self.scan(b),'counter-b'), self.post(self.scan(b),'counter-b'))
        close = service.CloseSection(action='close_section', request_id=uuid4(), section_id=b)
        closed = await self.post(close, 'counter-b')
        self.assertTrue((await self.post(close, 'counter-b'))['replayed'])
        self.assertIsNotNone(closed['sections'][1]['closed_at'])
        self.assertEqual([Decimal(s['totals']['pcs']) for s in closed['sections']], [3,2])
        await self.reject(self.scan(b),'section_closed')
        await self.reject(first.model_copy(update={'section_id':b}),'request_conflict')
        movement = self.transfer(a,b,5)
        first_reply, retry = await asyncio.gather(self.post(movement), self.post(movement))
        self.assertEqual({first_reply['replayed'],retry['replayed']},{False, True})
        self.assertEqual([Decimal(s['totals']['pcs']) for s in first_reply['sections']],[2,3])
        await self.reject(self.transfer(a,b,5),'changed')
        await self.reject(self.transfer(a,b,6,3),'section_quantity')
        await self.reject(self.transfer(a,b,6,'0.5'),'whole_units')
        await self.reject(self.transfer(a,a,6),'section_same')
        await self.reject(self.transfer(a,uuid4(),6),'section_missing')
        await self.reject(self.transfer(None,b,6),'section_quantity')
        await self.reject(service.Edit(action='edit', request_id=uuid4(), section_id=b, key=self.key,
                                       version=6, quantity=4),'section_closed')
        async with self.sessions.begin() as db:
            detail = await service.detail(db,self.id)
            line = detail['lines'][0]
            self.assertEqual((detail['revision'],line['version'],Decimal(line['counted'])),(9,6,5))
            self.assertEqual({k:Decimal(v) for k,v in line['section_counts'].items()},{str(a):2,str(b):3})
            log = (await service.journal(db,self.id,None,30))['items']
            move = log[0]
            self.assertEqual((move['actor'],move['from_section_name'],move['to_section_name'],move['moved_quantity']),
                             ('counter-a','Predajňa','Sklad','1'))
            self.assertIsNotNone(move['created_at'])
            self.assertEqual((Decimal(move['before_count']), Decimal(move['after_count'])), (5,5))
            scans = [e for e in log if e['action']=='scan']
            self.assertEqual(len(scans),5)
            self.assertEqual(sum(e['section_name']=='Predajňa' for e in scans),3)
            self.assertEqual(sum(e['actor']=='counter-b' and e['section_name']=='Sklad' for e in scans),2)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')),0)
        await self.post(service.Close(action='close', request_id=uuid4(), revision=9))
        self.assertTrue((await self.post(movement))['replayed'])
        await self.reject(self.transfer(b,a,6),'closed')

    async def test_existing_unassigned_units_are_explicit_and_edits_only_change_open_section(self):
        await self.post(self.scan(None))
        a = await self.create('Oddelenie 1')
        await self.reject(service.CreateSection(action='create_section', request_id=uuid4(), name=' ODDELENIE  1 '),
                          'section_duplicate')
        await self.reject(self.scan(None),'section_required')
        await self.reject(self.scan(uuid4()),'section_missing')
        b = await self.create('Oddelenie 2')
        line = (await self.post(self.scan(b)))['line']
        self.assertEqual(Decimal(line['unassigned']),1)
        await self.post(self.transfer(None,a,2))
        await self.reject(self.transfer(None,a,3),'section_quantity')
        for version, number in [(3,5),(4,1),(5,0)]:
            event = service.Edit(action='edit',request_id=uuid4(),key=self.key,section_id=b,
                                 version=version,quantity=number)
            result = await self.post(event)
            self.assertEqual(Decimal(result['line']['counted']),number+1)
            self.assertEqual(Decimal(result['line']['section_counts'][str(a)]),1)
            self.assertEqual(Decimal(result['line']['unassigned']),0)
            self.assertEqual(Decimal(result['sections'][1]['totals'].get('pcs','0')),number)
        self.assertEqual(result['line']['section_counts'], {str(a):'1.000'})
        sql = Path(__file__).resolve().parents[2] / 'infra/db-init/081_stocktake_sections.sql'
        async with self.engine.begin() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql.read_text())
        async with self.sessions.begin() as db:
            self.assertEqual((await service.detail(db,self.id))['sections'], result['sections'])

    async def test_fractional_find_must_be_described_before_section_close_or_transfer(self):
        a, b = await self.create('A'), await self.create('B')
        scan = service.Scan(action='scan',request_id=uuid4(),code=None,section_id=a)
        line = (await self.post(scan))['line']
        close = service.CloseSection(action='close_section',request_id=uuid4(),section_id=a)
        await self.reject(close,'pending_find')
        await self.reject(self.transfer(a,b,1,key=line['key']),'pending_find')
        await self.reject(service.Edit(action='edit',request_id=uuid4(),key=line['key'],section_id=a,
                                       version=1,quantity=1),'pending_find')
        note = service.DescribeFind(action='describe_find',request_id=uuid4(),scan_id=scan.request_id,
                                    unit='m',quantity='0.25',note='Cable')
        await self.post(note, 'counter-b')
        await self.post(close)
        result = await self.post(self.transfer(a,b,2,'0.125',line['key']))
        self.assertEqual([s['totals'] for s in result['sections']],[{'m':'0.125'},{'m':'0.125'}])
        self.assertEqual(Decimal(result['line']['counted']),Decimal('0.25'))
        self.assertIsNone(result['line']['product_id'])
        async with self.sessions.begin() as db:
            log = (await service.journal(db,self.id,None,30))['items']
            self.assertEqual(next(e['section_name'] for e in log if e['action']=='describe_find'), 'A')

    async def test_event_api_protects_section_writes_and_attributes_them_to_authenticated_user(self):
        async def session():
            async with self.sessions.begin() as db:
                yield db

        app = FastAPI()
        auth.install(app)
        app.include_router(stocktakes.router)
        app.dependency_overrides[get_session] = session
        url = f'/stocktakes/{self.id}'
        section_id = str(uuid4())
        payload = {'request_id':section_id, 'action':'create_section', 'name':'Shelf'}
        with patch.object(settings, 'AI_CONTENT_ACCESS_TOKEN', SecretStr('synthetic-fixture-token-not-a-credential')), \
                patch.object(settings, 'USE_POSTGRES', True), \
                patch.object(auth, 'get_session_context', self.sessions.begin), \
                patch.object(auth.auth, 'session_user', return_value={'id':17, 'role':'operator'}):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://hub.test') as client:
                async def post(body):
                    return await client.post(url+'/events', json=body)
                self.assertEqual((await post(payload)).status_code,401)
                self.assertEqual((await client.get(url+'/findings')).status_code,401)
                self.assertEqual((await client.post(url+'/findings/export', json={})).status_code,401)
                client.cookies.set(auth.auth.COOKIE, 'fixture-session')
                self.assertEqual((await post(payload)).status_code,403)
                self.assertEqual((await client.post(url+'/findings/confirm', json={})).status_code,403)
                client.headers.update({'X-Hub-Request':'1', 'Origin':'https://hub.test'})
                for invalid in ({**payload, 'name':'   '}, {**payload, 'actor':'other'}):
                    self.assertEqual((await post(invalid)).status_code,422)
                created = await post(payload)
                self.assertEqual(created.status_code,200)
                self.assertEqual(created.json()['sections'][0]['id'],section_id)
                self.assertEqual(created.json()['sections'][0]['created_by'],'user:17')
                self.assertTrue((await post(payload)).json()['replayed'])
                scanned = await post({'action':'scan', 'request_id':str(uuid4()), 'code':'5901234123457',
                                      'section_id':section_id})
                self.assertEqual(scanned.json()['line']['section_counts'],{section_id:'1.000'})
                detail = await client.get(url)
                self.assertEqual(detail.headers['Cache-Control'],'no-store')
                self.assertEqual(detail.json()['revision'],2)
                findings = await client.get(url+'/findings')
                self.assertEqual(findings.headers['Cache-Control'],'no-store')
                self.assertEqual(findings.json(), {'ready':0, 'cases':[], 'batches':[]})
                self.assertEqual(detail.json()['sections'][0]['totals'],{'pcs':'1.000'})
