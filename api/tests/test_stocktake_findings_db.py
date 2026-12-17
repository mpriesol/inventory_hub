"""Non-card evidence uses the real count, identity, section and approval paths."""
import asyncio
from decimal import Decimal
from pathlib import Path
import unittest
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, text

import test_stocktakes_db as fixture
from test_receiving_db import TEST_URL
from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier
from inventory_hub.services import stocktakes as service, stocktake_acceptance as acceptance


def scan(code=None, **options):
    return service.Scan(action='scan', request_id=uuid4(), code=code, separate_find=True, **options)


def description(event, **options):
    return service.DescribeFind(action='describe_find', request_id=uuid4(), scan_id=event.request_id,
                                note='Physical sample', **options)


@unittest.skipUnless(TEST_URL, 'Requires isolated localhost *_catalog_test')
class StocktakeFindingsTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.StocktakeTests.asyncTearDown
    post = fixture.StocktakeTests.post

    async def asyncSetUp(self):
        await fixture.StocktakeTests.asyncSetUp(self)
        async with self.sessions.begin() as db:
            await service.create(db, self.start, 'tester')

    async def reload(self):
        async with self.sessions.begin() as db:
            return await service.detail(db, self.id)

    async def test_unlabelled_find_is_numbered_persists_and_adjusts_only_its_original_section(self):
        section = service.CreateSection(action='create_section', request_id=uuid4(), name='Shelf B')
        await self.post(section)
        start = scan(section_id=section.request_id)
        original = await self.post(start)
        self.assertTrue((await self.post(start))['replayed'])
        pending, = (await self.reload())['pending_finds']
        self.assertIsNone(pending['ean'])
        self.assertTrue(pending['can_change_unit'])
        self.assertEqual((pending['find_no'], pending['find_kind'], pending['section_id']),
                         (2, 'no_code', str(section.request_id)))
        self.assertEqual(Decimal(original['line']['counted']), 1)
        with self.assertRaises(HTTPException):
            await self.post(service.CloseSection(action='close_section', request_id=uuid4(),
                                                  section_id=section.request_id))
        with self.assertRaises(HTTPException) as error:
            await self.post(description(start, unit='pair', quantity='0.5'))
        self.assertEqual(error.exception.detail['code'], 'stocktake_whole_units')
        self.assertEqual((await self.reload())['pending_finds'], [pending])
        save = description(start, unit='m', quantity='0.375', category='Cord', mpn='SAMPLE',
                           brand='Test', size_label='4 mm', colour='Blue', name='Line')
        writes = await asyncio.gather(self.post(save), self.post(save))
        self.assertEqual(sum(r['replayed'] for r in writes), 1)
        with self.assertRaises(HTTPException):
            await self.post(save.model_copy(update={'quantity': Decimal(2)}))
        with self.assertRaises(HTTPException):
            await self.post(description(start))
        async with self.engine.begin() as db:
            raw = await db.get_raw_connection()
            await raw.driver_connection.execute((Path(__file__).resolve().parents[2] /
                                                  'infra/db-init/082_stocktake_findings.sql').read_text())
        result = await self.reload()
        self.assertFalse(result['pending_finds'])
        line, = [l for l in result['lines'] if l['find_no']]
        self.assertEqual((line['find_no'],line['category'],line['mpn'],line['unit']), (2,'Cord','SAMPLE','m'))
        self.assertEqual(Decimal(line['counted']), Decimal('0.375'))
        self.assertEqual(Decimal(line['section_counts'][str(section.request_id)]), Decimal('0.375'))
        self.assertEqual(Decimal(result['sections'][0]['totals']['m']), Decimal('0.375'))
        self.assertIsNone(line['ean'])
        self.assertIsNone(line['product_id'])
        with self.assertRaises(HTTPException) as error:
            await self.post(service.Edit(action='edit', request_id=uuid4(), key=line['key'], version=line['version'],
                                         section_id=section.request_id, quantity='0.375', note='   '))
        self.assertEqual(error.exception.detail['code'], 'stocktake_find_note')
        async with self.sessions.begin() as db:
            events = (await service.journal(db, self.id, None, 10))['items']
            self.assertEqual([e['find_no'] for e in events], [2, 2, None])
            self.assertEqual(Decimal(events[0]['before_count']), 1)
            self.assertEqual(Decimal(events[0]['after_count']), Decimal('0.375'))

    async def test_old_merged_scan_cannot_change_existing_unit(self):
        first = scan('0000000000000')
        await self.post(first)
        await self.post(description(first, quantity=2))
        old_client = service.Scan(action='scan', code=first.code, request_id=uuid4())
        pending, = (await self.post(old_client))['pending_finds']
        self.assertFalse(pending['can_change_unit'])
        with self.assertRaises(HTTPException) as error:
            await self.post(description(old_client, unit='pack'))
        self.assertEqual(error.exception.detail['code'], 'stocktake_find_unit')
        saved = await self.post(description(old_client))
        self.assertEqual(Decimal(saved['line']['counted']), 3)

    async def test_unknown_equal_codes_do_not_merge_variants_or_create_products(self):
        first, other = scan('0000000000000'), scan('0000000000000')
        async with self.sessions.begin() as db:
            before = await db.scalar(text('SELECT count(*) FROM products'))
        async def submit(event, actor):
            async with self.sessions.begin() as db:
                return await service.apply(db, self.id, event, actor)
        a, b = await asyncio.gather(self.post(first), submit(other, 'counter2'))
        self.assertNotEqual(a['line']['key'], b['line']['key'])
        self.assertEqual(a['line']['find_kind'], 'unknown')
        await self.post(description(first, quantity='2', size_label='M', unit='pcs'))
        await submit(description(other, quantity='1', size_label='L', unit='pcs'), 'counter2')
        result = await self.reload()
        self.assertEqual({(l['size_label'], Decimal(l['counted'])) for l in result['lines'] if l['find_no']},
                         {('M', 2), ('L', 1)})
        with self.assertRaises(HTTPException) as error:
            await self.post(service.ExpectedNote(action='expected', request_id=uuid4(), name='Size L',
                                                 code=first.code, reference='Fixture', quantity=1))
        self.assertEqual(error.exception.detail['code'], 'stocktake_find_reference')
        async with self.sessions.begin() as db:
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM products')), before)
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')), 0)

    async def test_equivalent_gtin_conflict_and_operator_warning_never_choose_a_variant(self):
        # A legacy UPC and its zero-prefixed EAN can have different owners.
        async with self.sessions.begin() as db:
            other = await db.scalar(select(Product.id).where(Product.sku == 'UNCHECKED'))
            db.add_all([ProductIdentifier(product_id=self.product_id, identifier_type=IdentifierType.upc,
                                          value='727670929720'),
                        ProductIdentifier(product_id=other, identifier_type=IdentifierType.ean,
                                          value='0727670929720')])
        for event in (scan('727670929720'), scan('727670929720'), scan('5901234123457', ambiguous=True)):
            record = (await self.post(event))['line']
            self.assertEqual(record['find_kind'], 'ambiguous')
            self.assertIsNone(record['product_id'])
            self.assertEqual(record['ean'], event.code)
            await self.post(description(event))
        result = await self.reload()
        self.assertEqual(len([l for l in result['lines'] if l['find_kind'] == 'ambiguous']), 3)
        self.assertIsNone(next(l for l in result['lines'] if l['product_id']==self.product_id)['counted'])
        with self.assertRaises(HTTPException):
            await self.post(scan(ambiguous=True))

    async def test_unresolved_positive_finds_block_blanket_zero_but_allow_explicit_review(self):
        a,b = uuid4(),uuid4()
        for section,name in ((a,'Shop'),(b,'Warehouse')):
            await self.post(service.CreateSection(action='create_section', request_id=section, name=name))
        # Neither an empty section nor undoing its last scan proves a warehouse-wide zero.
        for version in (0,2):
            if version:
                await self.post(scan('5901234123457', section_id=a))
            row = (await self.post(service.Edit(action='edit', key=f'p:{self.product_id}', version=version,
                                   quantity=0, section_id=a, request_id=uuid4())))['line']
            self.assertIsNone(row['counted'])
        event = scan('5901234123457', ambiguous=True, section_id=b)
        await self.post(event)
        await self.post(description(event, quantity='2'))
        await self.post(service.Close(action='close', request_id=uuid4(), revision=7))
        async with self.sessions.begin() as db:
            with self.assertRaises(HTTPException) as error:
                await acceptance.review(db, self.id, acceptance.Review(request_id=uuid4(), include_unseen=True), 'user:1')
            self.assertEqual(error.exception.detail['code'], 'stocktake_unresolved_finds')
            self.assertIsNone(await acceptance.latest(db, self.id))
            preview = await acceptance.review(db, self.id, acceptance.Review(request_id=uuid4()), 'user:1')
            self.assertFalse(preview['plan']['changes'])
            self.assertEqual({e['reason'] for e in preview['plan']['exceptions']}, {'not_counted', 'no_card'})
            # Simulate a preview generated before this safety check existed.
            await db.execute(text('UPDATE stocktake_acceptances SET include_unseen=true WHERE id=:id'),
                             {'id':preview['id']})
            previous = acceptance.Accept(preview_id=preview['id'], preview_hash=preview['preview_hash'], confirmed=True)
            with self.assertRaises(HTTPException) as error:
                await acceptance.accept(db, self.id, previous, 'user:1', first=True)
            self.assertEqual(error.exception.detail['code'], 'stocktake_unresolved_finds')
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')), 0)
