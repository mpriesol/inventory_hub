"""Native HTML contracts and an isolated PostgreSQL test of both stock ledgers."""
from decimal import Decimal
from pathlib import Path
import unittest
from uuid import UUID, uuid4

import asyncpg
from sqlalchemy import select

import test_atomer_inventory as inventory_fixture
import test_fifo_db as fixture
from inventory_hub.adapters import atomer_warehouse as portal
from inventory_hub.atomer_warehouse_models import AtomerWarehouseEvent as Event, AtomerWarehouseSync as Sync
from inventory_hub.db_models_ext import StockBalance, StockMovement
from inventory_hub.stock_adjustment_types import StockAdjustmentApply, StockAdjustmentPreview
from inventory_hub.services import atomer_warehouse_sync as service, atomer_warehouse_worker as worker
from inventory_hub.services import stock_adjustments

NAME = inventory_fixture.WAREHOUSE
REMOTE = 41


def page(section, table=''):
    return (f'<h2>Sklad:: {NAME}</h2><a href="./index.php?logout">Odhlásiť</a>'
            f'<div id="div_zalozka_{section}">{table}<select name="range"><option>100</option></select></div>')


class PortalMarkupTests(unittest.TestCase):
    def test_distinguishes_native_stock_cards_and_empty_filters(self):
        table = ('<table id="SkladoveKartyZoznam"><tbody><tr id="skladovaKarta71"><td></td><td>71.</td>'
                 '<td>0045-A</td><td>Fixture | variant</td><td>- 3</td><td>ks</td><td>13,00</td></tr></tbody></table>')
        self.assertEqual(portal.parse_page(page('karty', table), NAME, 'karty'),
                         [portal.Card(71, '0045-A', 'Fixture | variant', Decimal(-3), 'pcs')])
        self.assertEqual(portal.parse_page(page('pohyby'), NAME, 'pohyby'), [])
        with self.assertRaisesRegex(portal.WarehouseError, 'wrong_warehouse'):
            portal.parse_page(page('pohyby'), 'Other warehouse', 'pohyby')
        with self.assertRaisesRegex(portal.WarehouseError, 'wrong_warehouse'):
            portal.parse_page('<form><input type=password></form>', NAME, 'pohyby')

    def test_issue_identity_sign_unit_and_native_warehouse(self):
        table = ('<table id="pohybySkupinyZoznam"><tbody><tr><td></td><td>100.</td><td>Výdajka</td>'
                 '<td>29.11.2026 19:15</td><td></td><td>Fixture</td>'
                 '<td><a href="javascript:detailPohybySkupina(100)">pohyby (1)</a></td></tr></tbody></table>')
        head, = portal.parse_page(page('pohyby', table), NAME, 'pohyby')
        html = ('<table><tr><td>ID dokladu:</td><td>100</td></tr><tr><td>Typ dokladu:</td><td>Výdajka</td></tr>'
                '<tr><td>Identifikátor:</td><td></td></tr><tr><td>Poznámka:</td><td>Fixture</td></tr></table>'
                '<table id="SkladovePohyby"><tbody><tr id="kartaPohyb350"><td>350</td><td>29.11.2026 19:15</td>'
                f'<td>0045-A<br>[{NAME}]</td><td>Fixture | item</td><td>- 1</td><td>ks</td></tr></tbody></table>')
        self.assertEqual(portal.parse_document(html, head).movements,
                         (portal.Movement(350, '0045-A', 'Fixture | item', NAME, Decimal(-1), 'pcs'),))
        with self.assertRaisesRegex(portal.WarehouseError, 'document_changed'):
            portal.parse_document(html.replace('>100<', '>101<'), head)
        with self.assertRaisesRegex(portal.WarehouseError, 'unexpected_page'):
            portal.parse_document(html.replace('- 1', '1'), head)
        self.assertFalse(portal.allowed_redirect(portal.ORIGIN, 'POST', 307, '/index.php'))
        self.assertFalse(portal.allowed_redirect(portal.ORIGIN, 'GET', 301, 'https://example.test'))


class RemoteWarehouse:
    def __init__(self):
        self.stock = Decimal(5)
        self.documents = []
        self.requests = []
        self.sends = 0
        self.fail = None

    async def access(self, remote, warehouse, action):
        assert (remote, warehouse) == (REMOTE, NAME)
        self.requests.append((remote, warehouse))
        return action(self)

    def changes(self, after):
        return max((x.head.id for x in self.documents), default=100), [x for x in self.documents if x.head.id > after]

    def find_receipt(self, marker):
        return next((d for d in self.documents if d.reference == marker), None)

    def add(self, kind, code, amount, ref=''):
        self.stock += amount
        identifier = 101 + len(self.documents)
        doc = portal.Document(portal.Head(identifier, kind, '29.11.2026 19:15', ref, 1), ref,
                              (portal.Movement(identifier + 1000, code, 'Fixture | item', NAME, amount, 'pcs'),))
        self.documents.append(doc)
        return doc

    def submit_receipt(self, marker, code, unit, quantity, cost):
        assert unit == 'pcs' and cost == Decimal(13)
        self.sends += 1
        if self.fail == 'without_commit':
            raise portal.WarehouseError('source_unavailable')
        doc = self.add('receipt', code, quantity, marker)
        if self.fail == 'after_commit':
            raise portal.WarehouseError('source_unavailable')
        return doc


@unittest.skipUnless(fixture.TEST_URL, 'Set CATALOG_TEST_DATABASE_URL to an isolated localhost *_catalog_test DB')
class AtomerWarehouseDBTests(unittest.IsolatedAsyncioTestCase):
    existing = inventory_fixture.AtomerInventoryDatabaseTests
    transaction, open_stock, receive = existing.transaction, existing.open_stock, existing.receive
    finalize_receipt, profile = existing.finalize_receipt, existing.profile
    order = fixture.FifoDatabaseTests.order
    line = fixture.FifoDatabaseTests.line
    apply_order = fixture.FifoDatabaseTests.apply_order
    asyncTearDown = existing.asyncTearDown

    async def asyncSetUp(self):
        await self.existing.asyncSetUp(self)
        conn = await asyncpg.connect(fixture.TEST_URL)
        try:
            await conn.execute(f'SET search_path TO "{self.schema}"')
            root = Path(__file__).resolve().parents[2] / 'infra/db-init'
            await conn.execute((root / '068_atomer_warehouse_sync.sql').read_text())
            await conn.execute((root / '068_atomer_warehouse_sync.sql').read_text())
        finally:
            await conn.close()
        self.remote = RemoteWarehouse()
        await self.open_stock('SKU-A', '5', '12')
        self.opening = await self.existing.prepare(self, [('SKU-A', '5')])

    async def stage(self, *, quantity=5):
        async with self.transaction() as db:
            current = await db.get(Sync, self.supplier_id)
            args = await service.opening_candidates(db, 'fifo-receipt', UUID(self.opening['id']), [])
            state = await service.prepare(db, *args, REMOTE, 100,
                [portal.Card(71, 'SKU-A', 'Fixture | item', Decimal(quantity), 'pcs')],
                current.revision if current else 0, 'admin')
            return state.revision, len(state.scope)

    async def enable(self):
        revision, count = await self.stage()
        self.assertEqual(count, 1)
        async with self.transaction() as db:
            return (await service.switch(db, 'fifo-receipt', revision, True, 'admin')).revision

    async def tick(self, revision):
        await worker.process(self.supplier_id, revision, sessions=self.transaction, access=self.remote.access)

    async def stock(self):
        async with self.transaction() as db:
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['SKU-A']))
            incoming = await db.scalar(select(StockMovement).where(StockMovement.reference_type == service.IMPORT_REF))
            return balance.qty_on_hand, incoming

    async def test_two_receipts_and_one_native_issue_are_applied_once(self):
        revision = await self.enable()
        await self.receive('SKU-A', '2', '13')
        await self.tick(revision)
        self.assertEqual(self.remote.stock, 7)
        issue = self.remote.add('issue', 'SKU-A', Decimal(-1))
        await self.receive('SKU-A', '2', '13')
        await self.tick(revision)
        await self.tick(revision)
        count, movement = await self.stock()
        self.assertEqual((count, self.remote.stock, self.remote.sends), (8, 8, 2))
        self.assertEqual((movement.quantity, movement.total_cost, movement.reference_id), (-1, 12, str(issue.head.id)))
        async with self.transaction() as db:
            states = list(await db.scalars(select(Event.status)))
            self.assertEqual(states, ['applied'] * 3)

    async def test_uncertain_receipt_recovers_by_marker_without_second_submission(self):
        revision = await self.enable()
        await self.receive('SKU-A', '2', '13')
        self.remote.fail = 'after_commit'
        await self.tick(revision)
        async with self.transaction() as db:
            self.assertEqual(await db.scalar(select(Event.status)), 'uncertain')
        self.remote.fail = None
        await self.tick(revision)
        await self.tick(revision)
        self.assertEqual((self.remote.stock, self.remote.sends), (7, 1))
        async with self.transaction() as db:
            self.assertEqual(await db.scalar(select(Event.status)), 'applied')

    async def test_new_receipt_and_issue_wait_for_uncertain_receipt_to_be_found(self):
        revision = await self.enable()
        await self.receive('SKU-A', '2', '13')
        self.remote.fail = 'without_commit'
        await self.tick(revision)
        async with self.transaction() as db:
            marker = await db.scalar(select(Event.marker))
        await self.receive('SKU-A', '2', '13')
        self.remote.add('issue', 'SKU-A', Decimal(-1))
        self.remote.fail = None
        await self.tick(revision)
        self.assertEqual(self.remote.sends, 1)
        async with self.transaction() as db:
            self.assertCountEqual(await db.scalars(select(Event.status)), ['uncertain', 'queued', 'queued'])
        self.remote.add('receipt', 'SKU-A', Decimal(2), marker)
        await self.tick(revision)
        await self.tick(revision)
        self.assertEqual(((await self.stock())[0], self.remote.stock, self.remote.sends), (8, 8, 2))
        async with self.transaction() as db:
            self.assertCountEqual(await db.scalars(select(Event.status)), ['applied'] * 3)

    async def test_hub_only_preserves_audit_and_allows_receiving_without_atomer(self):
        revision = await self.enable()
        await self.receive('SKU-A', '2', '13')
        self.remote.fail = 'without_commit'
        await self.tick(revision)
        await self.tick(revision)
        self.assertEqual((self.remote.stock, self.remote.sends), (5, 1))
        async with self.transaction() as db:
            off = await service.switch(db, 'fifo-receipt', revision, False, 'admin')
            self.assertFalse(off.enabled)
            self.assertIsNone(off.prepared_at)
            current_revision = off.revision
            self.assertEqual(await db.scalar(select(Event.status)), 'uncertain')
        before = len(self.remote.requests)
        self.remote.add('issue', 'SKU-A', Decimal(-1))
        await self.receive('SKU-A', '3', '13')
        await self.apply_order(self.order(self.line('SKU-A', '2')))
        identifier = uuid4()
        async with self.transaction() as db:
            preview = await stock_adjustments.preview(db, StockAdjustmentPreview(
                request_id=identifier, sku='SKU-A', warehouse_code='fifo-central',
                counted_quantity='7', counted_at=fixture.NOW, source_reference='Verified count',
                reason='Isolated count after ending the connector', operator_name='fixture'))
        async with self.transaction() as db:
            await stock_adjustments.apply(db, identifier, StockAdjustmentApply(preview_hash=preview['preview_hash'],
                confirmed=True, quantities_verified=True, costs_documented=True))
        await self.tick(revision)
        await self.tick(current_revision)
        self.assertEqual(len(self.remote.requests), before)
        self.assertEqual((await self.stock())[0], 7)
        async with self.transaction() as db:
            with self.assertRaisesRegex(portal.WarehouseError, 'invalid_baseline'):
                await service.switch(db, 'fifo-receipt', current_revision, True, 'admin')

    async def test_only_equal_balances_are_eligible_and_newer_hub_movements_invalidate_preview(self):
        revision, size = await self.stage(quantity=4)
        self.assertEqual(size, 0)
        async with self.transaction() as db:
            with self.assertRaisesRegex(portal.WarehouseError, 'invalid_baseline'):
                await service.switch(db, 'fifo-receipt', revision, True, 'admin')
        revision, size = await self.stage()
        self.assertEqual(size, 1)
        await self.receive('SKU-A', '2', '13')
        async with self.transaction() as db:
            with self.assertRaisesRegex(portal.WarehouseError, 'baseline_changed'):
                await service.switch(db, 'fifo-receipt', revision, True, 'admin')

    async def test_native_issue_after_hub_sale_requires_review_without_second_debit(self):
        revision = await self.enable()
        await self.apply_order(self.order(), 'issue')
        self.remote.add('issue', 'SKU-A', Decimal(-1))
        await self.tick(revision)
        await self.tick(revision)
        self.assertEqual(await self.stock(), (4, None))
        async with self.transaction() as db:
            event = await db.scalar(select(Event).where(Event.direction == 'inbound'))
            self.assertEqual((event.status, event.reason), ('blocked', 'atomer_warehouse_local_movement_review'))

    async def test_reserved_or_other_warehouse_issues_cannot_double_debit_hub(self):
        revision = await self.enable()
        async with self.transaction() as db:
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['SKU-A']))
            balance.qty_reserved = Decimal(4)
        unrelated = portal.Movement(1100, 'SKU-A', 'Fixture | item', 'Other warehouse', Decimal(-1), 'pcs')
        self.remote.add('issue', 'SKU-A', Decimal(-2))
        self.remote.documents.append(portal.Document(portal.Head(102, 'issue', '', '', 1), '', (unrelated,)))
        await self.tick(revision)
        await self.tick(revision)
        self.assertEqual(await self.stock(), (5, None))
        async with self.transaction() as db:
            self.assertEqual(await db.scalar(select(Event.reason)), 'atomer_warehouse_quantity_committed')

    async def test_switch_off_during_remote_read_prevents_new_booking_or_send(self):
        revision = await self.enable()
        await self.receive('SKU-A', '2', '13')
        self.remote.add('issue', 'SKU-A', Decimal(-1))

        async def disable_while_reading(remote, name, operation):
            result = await self.remote.access(remote, name, operation)
            async with self.transaction() as db:
                await service.switch(db, 'fifo-receipt', revision, False, 'admin')
            return result

        await worker.process(self.supplier_id, revision, sessions=self.transaction, access=disable_while_reading)
        self.assertEqual((await self.stock(), self.remote.sends), ((7, None), 0))
