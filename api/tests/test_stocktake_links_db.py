"""Finding-to-card transfers inside an isolated PostgreSQL stocktake."""
import asyncio
from decimal import Decimal
import unittest
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, text

import test_stocktakes_db as fixture
from test_receiving_db import TEST_URL
from inventory_hub.db_models import IdentifierType, Product, ProductIdentifier
from inventory_hub.services import stocktake_acceptance as acceptance, stocktake_link
from inventory_hub.services import stocktake_recovery as recovery, stocktakes as count


KNOWN = '5901234123457'
OTHER = '4006381333931'
UNKNOWN = '0000000000000'


def scan(code, section=None, **options):
    return count.Scan(request_id=uuid4(), action='scan', code=code, section_id=section, **options)


@unittest.skipUnless(TEST_URL, 'Requires isolated localhost *_catalog_test')
class StocktakeLinkTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.StocktakeTests.asyncTearDown
    physical_adjustment = fixture.StocktakeTests.physical_adjustment
    post = fixture.StocktakeTests.post

    async def asyncSetUp(self):
        await fixture.StocktakeTests.asyncSetUp(self)
        async with self.sessions.begin() as db:
            self.other_id = await db.scalar(select(Product.id).where(Product.sku == 'UNCHECKED'))

    async def begin(self, *products):
        scope = {'kind': 'items', 'product_ids': list(products)} if products else {'kind': 'full'}
        async with self.sessions.begin() as db:
            await count.create(db, count.Create(request_id=self.id, warehouse_id=self.warehouse_id,
                                                scope=scope), 'tester')

    async def detail(self):
        async with self.sessions.begin() as db:
            return await count.detail(db, self.id)

    async def describe_scan(self, event, quantity=1, unit='pcs'):
        await self.post(event)
        saved = await self.post(count.DescribeFind(action='describe_find', request_id=uuid4(),
            scan_id=event.request_id, quantity=quantity, unit=unit, note='Label checked by hand'))
        return saved['line']['key']

    async def link(self, key, sku='RECEIPT-A'):
        # The result importer holds the count lock while validating and transferring.
        async with self.sessions.begin() as db:
            head = await count.one(db, 'SELECT * FROM stocktakes WHERE id=:id FOR UPDATE', id=self.id)
            line = await count.one(db, '''SELECT * FROM stocktake_lines
                WHERE stocktake_id=:id AND line_key=:key''', id=self.id, key=key)
            card = await stocktake_link.plan_link(db, self.id, head, line, sku)
            await stocktake_link.apply_link(db, self.id, head, line, card)

    async def reject(self, operation, reason):
        with self.assertRaises(HTTPException) as error:
            await operation
        self.assertEqual(error.exception.detail['code'], 'stocktake_' + reason)

    async def test_split_find_combines_with_existing_scans_without_duplicating_counts_or_evidence(self):
        await self.begin()
        await self.post(scan(KNOWN))  # Counted before sections were introduced.
        a, b = uuid4(), uuid4()
        for section, name in ((a, 'Shop'), (b, 'Back room')):
            await self.post(count.CreateSection(action='create_section', request_id=section, name=name))
        existing = (await self.post(scan(KNOWN, a)))['line']
        original = scan(UNKNOWN, a, separate_find=True)
        key = await self.describe_scan(original, 3)
        await self.post(count.CloseSection(action='close_section', request_id=uuid4(), section_id=b))
        await self.post(count.MoveSection(action='move_section', request_id=uuid4(), key=key, version=2,
                                          from_section_id=a, to_section_id=b, quantity=1))
        before = await self.detail()
        await self.link(key)
        after = await self.detail()
        row, = after['lines']
        self.assertEqual(row['key'], existing['key'])
        self.assertEqual(after['last_scan_key'], row['key'])
        self.assertEqual((Decimal(row['expected']), Decimal(row['counted']), Decimal(row['unassigned'])), (5, 5, 1))
        self.assertEqual({k: Decimal(v) for k, v in row['section_counts'].items()}, {str(a): 3, str(b): 1})
        self.assertEqual(after['sections'], before['sections'])
        self.assertEqual([Decimal(s['totals']['pcs']) for s in after['sections']], [3, 1])
        replay = await self.post(original)
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['line'], row)

        async with self.sessions.begin() as db:
            self.assertEqual(await db.scalar(text('SELECT count(*) FROM stock_movements')), 0)
            evidence = await count.one(db, '''SELECT version,resolved_key,note FROM stocktake_lines
                WHERE stocktake_id=:id AND line_key=:key''', id=self.id, key=key)
            self.assertEqual((evidence['resolved_key'], evidence['note']), (row['key'], 'Label checked by hand'))
            events = (await count.journal(db, self.id, None, 20))['items']
            self.assertEqual([e['scanned_code'] for e in events if e['line_key'] == key and e['action'] == 'scan'],
                             [UNKNOWN])
        await self.reject(self.link(key), 'find_resolved')
        await self.reject(self.post(count.Edit(action='edit', request_id=uuid4(), key=key,
            version=evidence['version'], section_id=a, quantity=2)), 'changed')
        await self.reject(self.post(count.MoveSection(action='move_section', request_id=uuid4(), key=key,
            version=evidence['version'], from_section_id=a, to_section_id=b, quantity=1)), 'changed')
        await self.reject(self.post(count.Edit(action='edit', request_id=uuid4(), key=row['key'],
            version=existing['version'], section_id=a, quantity=2)), 'changed')
        await self.reject(self.post(count.ExpectedNote(action='expected', request_id=uuid4(), code=UNKNOWN,
            name='Label', reference='Packing list', quantity=1)), 'find_resolved')
        self.assertEqual(await self.detail(), after)

    async def test_same_unknown_code_starts_another_find_even_for_legacy_scanner(self):
        await self.begin()
        key = await self.describe_scan(scan(UNKNOWN), 2)
        await self.link(key)
        other = await self.describe_scan(scan(UNKNOWN))
        self.assertNotEqual(other, key)
        lines = {row['key']: row for row in (await self.detail())['lines']}
        self.assertEqual(len(lines), 2)
        self.assertIsNone(lines[other]['product_id'])
        self.assertEqual(Decimal(lines[other]['counted']), 1)
        self.assertEqual(Decimal(lines[f'p:{self.product_id}']['counted']), 2)

    async def test_existing_barcode_owner_required_and_next_scan_uses_canonical_card(self):
        await self.begin()
        key = await self.describe_scan(scan(KNOWN, ambiguous=True), 2)
        before = await self.detail()
        await self.reject(self.link(key, 'UNCHECKED'), 'link_code')
        self.assertEqual(await self.detail(), before)
        await self.link(key)
        row = (await self.post(scan(KNOWN)))['line']
        self.assertEqual((row['product_id'], Decimal(row['counted'])), (self.product_id, 3))
        self.assertEqual((await self.detail())['lines'], [row])

    async def test_equivalent_upc_and_ean_allow_only_a_real_owner_and_do_not_reassign_the_barcode(self):
        upc = '727670929720'
        ean = '0' + upc
        async with self.sessions.begin() as db:
            db.add_all([Product(sku='UNRELATED', name='Another variant'),
                        ProductIdentifier(product_id=self.product_id, identifier_type=IdentifierType.upc, value=upc),
                        ProductIdentifier(product_id=self.other_id, identifier_type=IdentifierType.ean, value=ean)])
        await self.begin()
        key = await self.describe_scan(scan(upc), 2)
        await self.reject(self.link(key, 'UNRELATED'), 'link_code')
        await self.link(key, 'UNCHECKED')
        again = await self.post(scan(upc))
        self.assertEqual((again['line']['find_kind'], again['line']['product_id']), ('ambiguous', None))
        self.assertNotEqual(again['line']['key'], key)
        rows = {r['product_id']: r for r in (await self.detail())['lines']}
        self.assertIsNone(rows[self.product_id]['counted'])
        self.assertEqual(Decimal(rows[self.other_id]['counted']), 2)
        async with self.sessions.begin() as db:
            owners = await db.execute(select(ProductIdentifier.value, ProductIdentifier.product_id)
                                      .where(ProductIdentifier.value.in_([upc, ean])))
            self.assertCountEqual(owners.all(), [(upc, self.product_id), (ean, self.other_id)])

    async def test_link_does_not_discard_expected_reference_or_accept_pending_or_wrong_units(self):
        await self.begin(self.product_id)
        await self.post(count.ExpectedNote(action='expected', request_id=uuid4(), code=UNKNOWN,
            name='Documented goods', reference='Packing list', quantity=4))
        documented = await self.describe_scan(scan(UNKNOWN), 3)
        metres = await self.describe_scan(scan(None), '0.375', 'm')
        item = await self.describe_scan(scan(None))
        pending = (await self.post(scan(None)))['line']['key']
        before = await self.detail()
        await self.reject(self.link(documented), 'find_reference')
        await self.reject(self.link(metres), 'find_unit')
        await self.reject(self.link(item, 'UNCHECKED'), 'outside_scope')
        await self.reject(self.link(item, 'MISSING'), 'link_card')
        await self.reject(self.link(pending), 'pending_find')
        self.assertEqual(await self.detail(), before)

    async def test_concurrent_finds_add_one_untracked_card_without_starting_stock(self):
        await self.begin()
        first = await self.describe_scan(scan(None), 2)
        second = await self.describe_scan(scan(None), 3)
        await asyncio.gather(self.link(first, 'UNCHECKED'), self.link(second, 'UNCHECKED'))
        state = await self.detail()
        self.assertEqual(len(state['lines']), 2)
        late, = [row for row in state['lines'] if row['product_id'] == self.other_id]
        self.assertIsNone(late['expected'])
        self.assertEqual(Decimal(late['counted']), 5)
        async with self.sessions.begin() as db:
            for table in ('stock_tracking', 'stock_balances', 'stock_movements'):
                self.assertEqual(await db.scalar(text(f'SELECT count(*) FROM {table} WHERE product_id=:pid'),
                                                 {'pid': self.other_id}), 0)

    async def test_card_created_mid_count_preserves_metres_in_the_original_section(self):
        await self.begin()
        section = uuid4()
        await self.post(count.CreateSection(action='create_section', request_id=section, name='Cable rack'))
        key = await self.describe_scan(scan(None, section), '0.375', 'm')
        async with self.sessions.begin() as db:
            db.add_all([Product(sku='CABLE', name='Cable', stock_unit='m'),
                        Product(sku='INACTIVE', name='Old cable', stock_unit='m', is_active=False),
                        Product(sku='LABOUR', name='Fitting', item_type='service')])
        for invalid in ('INACTIVE', 'LABOUR', 'cable'):
            await self.reject(self.link(key, invalid), 'link_card')
        await self.link(key, 'CABLE')
        session = await self.detail()
        row, = [r for r in session['lines'] if r['sku'] == 'CABLE']
        self.assertEqual((row['unit'], row['counted'], row['section_counts']), ('m', '0.375', {str(section): '0.375'}))
        self.assertEqual(session['sections'][0]['totals'], {'m': '0.375'})

    async def test_acceptance_and_backup_include_only_the_target_and_post_one_fifo_difference(self):
        await self.physical_adjustment(self.other_id, '5')
        await self.begin(self.other_id)
        await self.post(scan(OTHER))
        key = await self.describe_scan(scan(None), 2)
        await self.link(key, 'UNCHECKED')
        await self.post(count.Close(action='close', request_id=uuid4(), revision=(await self.detail())['revision']))
        async with self.sessions.begin() as db:
            preview = await acceptance.review(db, self.id, acceptance.Review(request_id=uuid4(), include_unseen=True),
                                              'user:1')
            self.assertEqual(preview['plan']['exceptions'], [])
            change, = preview['plan']['changes']
            self.assertEqual((change['product_id'], Decimal(change['target']), Decimal(change['delta'])),
                             (self.other_id, 3, -2))
            confirm = acceptance.Accept(preview_id=preview['id'], preview_hash=preview['preview_hash'], confirmed=True)
            await acceptance.accept(db, self.id, confirm, 'user:1', first=True)
        async with self.sessions.begin() as db:
            posted = await acceptance.accept(db, self.id, confirm, 'user:2')
            self.assertEqual(posted['result']['applied'], 1)
        async with self.sessions.begin() as db:
            self.assertEqual((await acceptance.accept(db, self.id, confirm, 'user:2'))['result'], posted['result'])
            backup = await recovery.backup(db, self.id)
            saved, = backup['baseline']
            self.assertEqual((saved['key'], Decimal(saved['before']), Decimal(saved['counted'])),
                             (f'p:{self.other_id}', 5, 3))
            self.assertEqual(len(backup['changes']), 1)
            self.assertEqual(await db.scalar(text('SELECT qty_on_hand FROM stock_balances WHERE product_id=:pid'),
                                             {'pid': self.other_id}), 3)
            self.assertEqual(await db.scalar(text('SELECT sum(quantity_remaining) FROM fifo_layers WHERE product_id=:pid'),
                                             {'pid': self.other_id}), 3)
