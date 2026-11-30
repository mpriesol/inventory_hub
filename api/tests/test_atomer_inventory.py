"""Native workbook format and reviewed corrections into the real FIFO ledger."""
import asyncio
from datetime import timedelta
from decimal import Decimal
import io
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import asyncpg
from openpyxl import Workbook
from sqlalchemy import func, select

import test_fifo_db as fixture
from inventory_hub.atomer_availability_models import AtomerAvailabilityRun
from inventory_hub.atomer_inventory_types import AdoptInput, ProfileInput
from inventory_hub.db_models import IdentifierType, MovementType, Product, ProductIdentifier, Shop
from inventory_hub.db_models_ext import ShopProduct, StockBalance, StockMovement
from inventory_hub.fifo_models import FifoLayer
from inventory_hub.services import atomer_inventory as service, atomer_warehouse_sync, fifo
from inventory_hub.adapters.atomer_warehouse import WarehouseError
from inventory_hub.services.atomer_inventory_source import InventoryError, parse
from inventory_hub.stock_tracking_models import StockTracking

WAREHOUSE = 'SKLAD príklad'
HEADER = 'Katalógové číslo;Názov;Sklad;Počet;Merná jednotka\n'


class AtomerSourceTests(unittest.TestCase):
    def test_native_xlsx_codes_and_quantities_are_distinct(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = 'MojeSidlo.sk'
        sheet.append(HEADER.strip().split(';') + ['Nákupná cena'])
        sheet.append([1234, 'Item', WAREHOUSE, -2, 'ks', 230])
        sheet['A2'].number_format = '000000'
        sheet.append([100.006, 'Item', WAREHOUSE, 2, 'ks', 431])
        sheet.append(['ABSENT', 'Item', WAREHOUSE, None, 'ks', 123])
        sheet.append(['FORMULA', 'Item', WAREHOUSE, '=1+1', 'ks', 0])
        sheet.append(['001234', 'Inactive warehouse entry', 'Old', 9, 'ks', 2])
        output = io.BytesIO()
        workbook.save(output)
        rows, other = parse(output.getvalue(), WAREHOUSE)
        self.assertEqual(other, 1)
        self.assertEqual([(r['code'], r['source_quantity'], r['quantity'], r['source_issue']) for r in rows], [
            ('001234', '-2', '0', None), ('100.006', '2', '2', None),
            ('ABSENT', None, None, 'quantity_invalid'), ('FORMULA', None, None, 'quantity_invalid')])
        self.assertNotIn('cost', rows[0])

    def test_wrong_export_profile_and_duplicates(self):
        with self.assertRaisesRegex(InventoryError, 'not_warehouse_export'):
            parse('Kat. číslo;Kat. číslo rodiča;Počet kusov\nX;P;1\n'.encode(), WAREHOUSE)
        with self.assertRaisesRegex(InventoryError, 'warehouse_missing'):
            parse((HEADER + 'X;Item;Other;2;ks\n').encode(), WAREHOUSE)
        rows, _ = parse((HEADER + f'X;Item;{WAREHOUSE};3;ks\nx;Item;{WAREHOUSE};4;ks\n').encode('cp1250'), WAREHOUSE)
        self.assertTrue(all(r['source_issue'] == 'code_duplicate' for r in rows))

    def test_ambiguous_local_export_time_requires_offset(self):
        with self.assertRaisesRegex(InventoryError, 'source_timestamp'):
            service.source_time('2026-10-25T02:30:00')
        self.assertEqual(service.source_time('2026-11-29T19:15:39').utcoffset(), timedelta(hours=1))


@unittest.skipUnless(fixture.TEST_URL, 'Set CATALOG_TEST_DATABASE_URL to an isolated localhost *_catalog_test DB')
class AtomerInventoryDatabaseTests(unittest.IsolatedAsyncioTestCase):
    transaction = fixture.FifoDatabaseTests.transaction
    open_stock = fixture.FifoDatabaseTests.open_stock
    receive = fixture.FifoDatabaseTests.receive
    finalize_receipt = fixture.FifoDatabaseTests.finalize_receipt
    asyncTearDown = fixture.FifoDatabaseTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.FifoDatabaseTests.asyncSetUp(self)
        connection = await asyncpg.connect(fixture.TEST_URL)
        try:
            await connection.execute(f'SET search_path TO "{self.schema}"')
            sql_root = Path(__file__).resolve().parents[2] / 'infra/db-init'
            for file in ('015_stock_sync.sql', '017_stock_adjustments.sql', '025_stock_native.sql', '026_stock_delta.sql',
                         '036_stock_sync_dirty.sql', '055_atomer_availability.sql', '063_stock_sync_supplier_scope.sql',
                         '067_atomer_inventory.sql'):
                await connection.execute((sql_root / file).read_text())
            await connection.execute((sql_root / '067_atomer_inventory.sql').read_text())
        finally:
            await connection.close()
        async with self.transaction() as db:
            (await db.get(Product, self.products['SKU-A'])).supplier_id = self.supplier_id
            (await db.get(Product, self.products['SKU-B'])).brand = 'Fixture manufacturer'
            await service.configure(db, 'fifo-receipt', self.profile(), 'admin')

    def profile(self, revision=0, enabled=True):
        return ProfileInput(expected_revision=revision, warehouse_code='fifo-central', source_warehouse=WAREHOUSE,
                            brand='Fixture manufacturer', enabled=enabled)

    async def prepare(self, codes, *, identifier=None, stamp=None, names=None):
        names = names or {}
        content = (HEADER + ''.join(f'{code};{names.get(code, "Test item")};{WAREHOUSE};{qty};ks\n'
                                    for code, qty in codes)).encode()
        async with self.transaction() as db:
            return await service.prepare(db, identifier or uuid4(), 'fifo-receipt', (stamp or fixture.NOW).isoformat(), content, 'admin')

    async def adopt(self, run, *, part=0):
        async with self.transaction() as db:
            return await service.adopt(db, UUID(run['id']), AdoptInput(preview_hash=run['preview_hash'], part=part,
                confirmed=True), 'admin')

    async def test_one_off_across_suppliers_reuses_export_and_never_expands_automation(self):
        await self.open_stock('LEGACY', '5', '12')
        await self.open_stock('UNOPENED', '3', '10')
        original = await self.prepare([('SKU-A', '-1'), ('LEGACY', '2'), ('UNKNOWN', '6')])
        self.assertEqual(original['counts']['outside_scope'], 1)
        source_id = UUID(original['id'])
        async with self.transaction() as db:
            wide = await service.all_linked_preview(db, source_id, 'admin')
            self.assertEqual(wide['scope'], 'all_linked')
            self.assertEqual(wide['source_run_id'], str(source_id))
            self.assertEqual(wide['source_sha256'], original['source_sha256'])
            self.assertEqual((wide['counts']['ready'], wide['counts']['blocked']), (2, 1))
            self.assertEqual((await service.all_linked_preview(db, source_id, 'admin'))['id'], wide['id'])
            with self.assertRaisesRegex(WarehouseError, 'invalid_baseline'):
                await atomer_warehouse_sync.opening_candidates(db, 'fifo-receipt', UUID(wide['id']), [])
        result = await self.adopt(wide)
        self.assertEqual(result, await self.adopt(wide))
        self.assertEqual({r['status'] for r in result['items']}, {'adopted'})
        async with self.transaction() as db:
            counts = dict((await db.execute(select(StockBalance.product_id, StockBalance.qty_on_hand)
                .where(StockBalance.warehouse_id == self.warehouse_id))).all())
            self.assertEqual([counts[self.products[sku]] for sku in ('LEGACY', 'SKU-A', 'UNOPENED')], [2, 0, 3])
            self.assertEqual(set(await db.scalars(select(StockMovement.reference_type)
                .where(StockMovement.reference_type == 'stock_adjustment'))), {'stock_adjustment'})

    async def test_all_linked_excludes_parent_duplicate_and_conflicting_shop_codes(self):
        async with self.transaction() as db:
            shop_id = await db.scalar(select(Shop.id).where(Shop.code == 'xtrek'))
            db.add(ShopProduct(shop_id=shop_id, product_id=self.products['SKU-B'], external_code='SKU-A',
                               external_product_id='201', external_variant_id='501', is_variant=True, parent_code='LEGACY'))
        original = await self.prepare([('SKU-A', 2), ('LEGACY', 1), ('SAME', 1), ('SAME', 1)])
        async with self.transaction() as db:
            wide = await service.all_linked_preview(db, UUID(original['id']), 'admin')
            page = await service.page(db, UUID(wide['id']), 0, 50, 'blocked')
            self.assertEqual([r['reason'] for r in page['items']],
                             ['identity_conflict', 'variant_required', 'code_duplicate', 'code_duplicate'])
            self.assertEqual(wide['parts'], 0)

    async def test_opening_negative_override_tracked_and_repeat_receipt(self):
        await self.open_stock('SKU-A', '5', '12')
        run = await self.prepare([('SKU-A', '2'), ('SKU-B', '-1'), ('LEGACY', '52'), ('MISSING', '5')])
        self.assertEqual(run['counts'], {'ready': 2, 'outside_scope': 1, 'blocked': 1,
                                         'negative_to_zero': 1, 'other_warehouses': 0})
        result, replay = await asyncio.gather(self.adopt(run), self.adopt(run))
        self.assertEqual(result, replay)
        by_product = {r['product_id']: r for r in result['items']}
        self.assertEqual(by_product[self.products['SKU-A']]['delta'], '-3')
        self.assertIsNone(by_product[self.products['SKU-B']]['movement_id'])
        async with self.transaction() as db:
            adjusted = await db.get(StockMovement, by_product[self.products['SKU-A']]['movement_id'])
            self.assertEqual((adjusted.movement_type, adjusted.total_cost), (MovementType.ADJUSTMENT_OUT, Decimal(36)))
            tracked = await db.get(StockTracking, (self.products['SKU-B'], self.warehouse_id))
            self.assertEqual(tracked.source_type, 'stock_adoption')
            self.assertIsNone(await db.get(StockTracking, (self.products['LEGACY'], self.warehouse_id)))
        await self.receive('SKU-A', '2', '15')
        await self.receive('SKU-A', '2', '17')
        async with self.transaction() as db:
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['SKU-A']))
            self.assertEqual(balance.qty_on_hand, 6)
            self.assertEqual(list(await db.scalars(select(FifoLayer.quantity_remaining)
                .where(FifoLayer.product_id == self.products['SKU-A']).order_by(FifoLayer.id))), [2, 2, 2])
        self.assertEqual(await self.adopt(run), result)

    async def test_reconciles_one_row_after_another_changes_and_never_overwrites_commitments(self):
        await self.open_stock('SKU-A', '5', '10')
        async with self.transaction() as db:
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['SKU-A']))
            balance.qty_reserved = Decimal(2)
        blocked = await self.prepare([('SKU-A', '-1')])
        self.assertEqual(blocked['parts'], 0)
        run = await self.prepare([('SKU-A', '3'), ('SKU-B', '1')])
        async with self.transaction() as db:
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['SKU-A']))
            balance.qty_reserved = Decimal(1)
        result = await self.adopt(run)
        self.assertEqual([(r['status'], r.get('error')) for r in result['items']],
                         [('rejected', 'atomer_inventory_row_changed'), ('adopted', None)])
        async with self.transaction() as db:
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['SKU-A']))
            self.assertEqual((balance.qty_on_hand, balance.qty_reserved), (5, 1))

    async def test_activation_scope_freshness_and_recovery(self):
        with self.assertRaisesRegex(InventoryError, 'source_timestamp'):
            await self.prepare([('SKU-A', '3')], stamp=fixture.NOW - timedelta(days=1))
        request = uuid4()
        run = await self.prepare([('SKU-A', '3')], identifier=request)
        self.assertEqual(run, await self.prepare([('SKU-A', '3')], identifier=request))
        with self.assertRaisesRegex(InventoryError, 'request_conflict'):
            await self.prepare([('SKU-A', '4')], identifier=request)
        async with self.transaction() as db:
            await service.configure(db, 'fifo-receipt', self.profile(1, False), 'admin')
        with self.assertRaisesRegex(InventoryError, 'profile_missing'):
            await self.adopt(run)
        async with self.transaction() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(StockMovement)), 0)

    async def test_since_export_receipt_protected(self):
        await self.open_stock('SKU-A', '5', '10')
        with patch.object(fifo, 'now', return_value=fixture.NOW + timedelta(minutes=5)):
            run = await self.prepare([('SKU-A', '2')], stamp=fixture.NOW - timedelta(minutes=1))
        self.assertEqual(run['parts'], 0)
        async with self.transaction() as db:
            page = await service.page(db, UUID(run['id']), 0, 50, 'blocked')
            self.assertEqual(page['items'][0]['reason'], 'hub_stock_newer')

    async def test_fiscal_family_code_requires_exact_distinct_child_name_barcode_and_live_mapping(self):
        pid = self.products['SKU-A']
        stamp = fixture.NOW - timedelta(minutes=3)
        parent, child = 'MODEL', 'SKU-A'
        fiscal_name = 'Fixture manufacturer | Speed Black'
        ean = '4006381333931'
        native = [dict(code=parent, parent_code='', ean='', name='Fixture manufacturer | Speed', reasons=[]),
                  dict(code=child, parent_code=parent, ean=ean, name=fiscal_name, reasons=[])]
        async with self.transaction() as db:
            shop_id = await db.scalar(select(Shop.id).where(Shop.code == 'xtrek'))
            db.add(ProductIdentifier(product_id=pid, identifier_type=IdentifierType.ean, value=ean))
            db.add(ShopProduct(shop_id=shop_id, product_id=pid, external_code=child, external_product_id='201',
                               external_variant_id='501', is_variant=True, parent_code=parent))
            db.add(AtomerAvailabilityRun(id='complete-family', request_hash='a'*64, warehouse_id=self.warehouse_id,
                trigger='manual', status='ready', source_fetched_at=stamp,
                document={'source': native, 'coverage': {'kind': 'admin_complete', 'admin_source_at': stamp.isoformat()}}))
        original = await self.prepare([(parent, '1')], names={parent: fiscal_name})
        async with self.transaction() as db:
            preview = await service.all_linked_preview(db, UUID(original['id']), 'admin')
            page = await service.page(db, UUID(preview['id']), 0, 20, 'all')
            self.assertEqual((page['items'][0]['product_id'], page['items'][0]['status']), (pid, 'ready'))
            snapshot = await db.get(AtomerAvailabilityRun, 'complete-family')
            snapshot.document = {**snapshot.document, 'source': [*native, {**native[1], 'code': 'OTHER', 'ean': ''}]}
        # A second SKU with the same full name makes the former attribution unsafe.
        result = await self.adopt(preview)
        self.assertEqual(result['items'][0]['status'], 'rejected')

    async def test_unlinked_foreign_brand_parent_and_missing_leaf_in_same_export(self):
        async with self.transaction() as db:
            shop_id = await db.scalar(select(Shop.id).where(Shop.code == 'xtrek'))
            db.add(ShopProduct(shop_id=shop_id, product_id=self.products['SKU-A'], external_code='SKU-A',
                               external_product_id='201', external_variant_id='101', is_variant=True,
                               parent_code='MODEL'))

        run = await self.prepare([(code, '1') for code in ('FOREIGN', 'UNKNOWN', 'MISSING', 'MODEL', 'SKU-A')], names={
            'FOREIGN': 'Other Brand | Product',
            'UNKNOWN': 'Title without a brand',
            'MISSING': 'FIXTURE MANUFACTURER | Unlinked variant',
            'MODEL': 'Fixture manufacturer | Parent product',
            'SKU-A': 'Other Brand | A product supplied by this supplier',
        })
        self.assertEqual(run['counts'], {'outside_scope': 1, 'blocked': 3, 'ready': 1,
                                         'other_warehouses': 0, 'negative_to_zero': 0})
        async with self.transaction() as db:
            issues = await service.page(db, UUID(run['id']), 0, 50, 'blocked')
            self.assertEqual([(row['code'], row['reason']) for row in issues['items']], [
                ('UNKNOWN', 'identity_missing'), ('MISSING', 'identity_missing'), ('MODEL', 'variant_required'),
            ])
            whole_warehouse = await service.page(db, UUID(run['id']), 0, 50, 'all')
            foreign, *_, variant = whole_warehouse['items']
            self.assertEqual((foreign['code'], foreign['status'], foreign['product_id']), ('FOREIGN', 'outside_scope', None))
            self.assertEqual((variant['status'], variant['product_id']), ('ready', self.products['SKU-A']))
            self.assertEqual(await db.scalar(select(func.count()).select_from(StockMovement)), 0)

    async def test_matches_old_variant_code_by_recent_unique_catalogue_barcode_and_unchanged_parent(self):
        ean_a, ean_b = '4006381333931', '5901234123457'
        source = [dict(code=code, parent_code=parent, ean=ean, reasons=[]) for code, parent, ean in (
            ('LEGACY-A', 'MODEL', ean_a), ('MODEL', '', ean_a),
            ('LEGACY-B', 'DIFFERENT', ean_b),
        )]
        async with self.transaction() as db:
            shop_id = await db.scalar(select(Shop.id).where(Shop.code == 'xtrek'))
            for code, ean, native_id in [('SKU-A', ean_a, '501'), ('SKU-B', ean_b, '502')]:
                pid = self.products[code]
                db.add(ProductIdentifier(product_id=pid, identifier_type=IdentifierType.ean, value=ean))
                db.add(ShopProduct(shop_id=shop_id, product_id=pid, external_code=code,
                                   external_product_id='201', external_variant_id=native_id, is_variant=True,
                                   parent_code='MODEL'))
            db.add(AtomerAvailabilityRun(id='snapshot-current', request_hash='snapshot', warehouse_id=self.warehouse_id,
                trigger='daily', status='exported', source_fetched_at=fixture.NOW - timedelta(hours=1),
                document={'source': source}))

        codes = [('LEGACY-A', '1'), ('LEGACY-B', '1')]
        names = {code: 'Fixture manufacturer | Variant' for code, _ in codes}
        run = await self.prepare(codes, names=names)
        async with self.transaction() as db:
            page = await service.page(db, UUID(run['id']), 0, 50, 'scope')
            linked, other = page['items']
            self.assertEqual((linked['sku'], linked['status']), ('SKU-A', 'ready'))
            self.assertEqual((other['sku'], other['reason']), (None, 'identity_missing'))
            self.assertEqual(await db.scalar(select(func.count()).select_from(StockMovement)), 0)
            snapshot = await db.get(AtomerAvailabilityRun, 'snapshot-current')
            snapshot.document = {'source': source + [dict(code='OTHER-VARIANT', parent_code='MODEL', ean=ean_a)]}
        duplicate = await self.prepare(codes, names=names)
        self.assertEqual(duplicate['counts']['blocked'], 2)
        outcome = await self.adopt(run)
        self.assertEqual([(item['status'], item['error']) for item in outcome['items']],
                         [('rejected', 'atomer_inventory_row_changed')])
        async with self.transaction() as db:
            snapshot = await db.get(AtomerAvailabilityRun, 'snapshot-current')
            snapshot.document = {'source': source}
            snapshot.source_fetched_at = fixture.NOW - timedelta(hours=25)
            self.assertEqual(await db.scalar(select(func.count()).select_from(StockMovement)), 0)
        stale = await self.prepare(codes, names=names)
        self.assertEqual(stale['counts']['blocked'], 2)

    async def test_export_brand_and_exact_catalogue_link_recover_unclassified_cards_only(self):
        async with self.transaction() as db:
            shop_id = await db.scalar(select(Shop.id).where(Shop.code == 'xtrek'))
            other_brand = Product(sku='OTHER-BRAND', name='Already classified', brand='Other manufacturer')
            no_link = Product(sku='NO-LINK', name='Only a name in the export')
            wrong_owner = Product(sku='OTHER-OWNER', name='Conflicting catalogue owner')
            db.add_all([other_brand, no_link, wrong_owner])
            await db.flush()
            db.add(StockBalance(product_id=self.products['LEGACY'], warehouse_id=self.warehouse_id,
                                qty_on_hand=Decimal(5)))
            for code, product_id in [('SHOP-LEGACY', self.products['LEGACY']), ('ATOMER-ID', self.products['UNOPENED']),
                                     ('OTHER-BRAND', other_brand.id), ('SKU-A', wrong_owner.id)]:
                db.add(ShopProduct(shop_id=shop_id, product_id=product_id, external_code=code, external_product_id=code))
        codes = ['LEGACY', 'ATOMER-ID', 'OTHER-BRAND', 'NO-LINK', 'SKU-A']
        plain = await self.prepare([('LEGACY', '1')], names={'LEGACY': 'Fixture manufacturer-like | Product'})
        self.assertEqual(plain['counts']['outside_scope'], 1)
        run = await self.prepare([(code, '-1') for code in codes],
                                 names={code: 'Fixture manufacturer | Product' for code in codes})
        self.assertEqual(run['counts'], {'ready': 2, 'outside_scope': 2, 'blocked': 1,
                                         'negative_to_zero': 2, 'other_warehouses': 0})
        async with self.transaction() as db:
            page = await service.page(db, UUID(run['id']), 0, 50, 'blocked')
            self.assertEqual([(row['code'], row['reason']) for row in page['items']], [('SKU-A', 'identity_conflict')])
        result = await self.adopt(run)
        self.assertEqual({r['product_id'] for r in result['items'] if r['status'] == 'adopted'},
                         {self.products['LEGACY'], self.products['UNOPENED']})
        async with self.transaction() as db:
            track = await db.get(StockTracking, (self.products['LEGACY'], self.warehouse_id))
            count = await db.scalar(select(StockBalance.qty_on_hand).where(StockBalance.product_id == self.products['LEGACY']))
            self.assertEqual((count, track.archived_balance['qty_on_hand']), (0, '5'))
