"""Scoped supplier availability uses the existing durable send/recovery protocol."""
import copy
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import select
from inventory_hub import config_io
from inventory_hub.db_models import MovementType, Supplier, SupplierProduct, Product, ProductIdentifier, IdentifierType, SupplierFeed, SupplierFeedRun, FeedRunStatus
from inventory_hub.db_models_ext import ProductSupplySource, ShopProduct, StockBalance, StockMovement
from inventory_hub.order_stock_models import OrderStockPolicy
from inventory_hub.product_editor_models import ProductEditorPublication
from inventory_hub.supplier_availability_models import SupplierAvailabilitySettings, SupplierAvailabilityObservation
from inventory_hub.supplier_availability_delivery_models import SupplierAvailabilityDelivery
from inventory_hub.services import supplier_availability_publication as service
from inventory_hub.services import product_publication as publication
from inventory_hub.services import product_publication_source as source
from inventory_hub.services import merchandising_write_guard as guard
import test_product_publication_db as fixture


@unittest.skipUnless(os.environ.get('CATALOG_TEST_DATABASE_URL'), 'Requires isolated localhost *_catalog_test database')
class SupplierPublicationDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixture.PublicationDatabaseTests.asyncSetUp(self)
        async with self.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            await raw.driver_connection.execute((self.sql_root / '015_stock_sync.sql').read_text())
            await raw.driver_connection.execute((self.sql_root / '063_stock_sync_supplier_scope.sql').read_text())
            await raw.driver_connection.execute((self.sql_root / '034_supplier_availability_delivery.sql').read_text())
            await raw.driver_connection.execute((self.sql_root / '034_supplier_availability_delivery.sql').read_text())
        self.folder = tempfile.TemporaryDirectory()
        self.stack = ExitStack(); self.stack.enter_context(patch.object(config_io, 'DATA_ROOT', Path(self.folder.name)))
        self.policy = {'enabled':True,'shop_code':'biketrek','brands':['SENSOR','TOPEAK']}
        self.config = {'adapter_settings': {'availability_publication':self.policy, 'availability':{'orderable':'do 5 dní','unavailable':'vypredané','unknown':'overíme'}}}
        p = config_io.supplier_path('editor-supplier'); p.parent.mkdir(parents=True); p.write_text(json.dumps(self.config))
        async with self.sessions() as db:
            source_row = await db.scalar(select(SupplierProduct).where(SupplierProduct.supplier_id == self.supplier_id))
            source_row.brand = 'TOPEAK'; self.sku = source_row.supplier_sku
            mapping = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-2'], ShopProduct.shop_id == self.shops['biketrek']))
            mapping.external_variant_id = '22'
            await db.commit()
        self.remote = {'identity':{'code':'BIKE-2','variant_code':'BIKE-2','parent_code':'xTrek','product_id':11,'variant_id':22},
                       'options':None,'leaf':{'code':'BIKE-2','stock':'0','availability':'do 5 dní'}}
        self.stack.enter_context(patch.object(publication, 'fingerprint', return_value='a'*64))
        self.stack.enter_context(patch.object(source, 'read_remote', AsyncMock(side_effect=lambda *a, **k:copy.deepcopy(self.remote))))
        self.observation = self.stack.enter_context(patch.object(service.availability, 'source_observation', AsyncMock(return_value={'fresh':True,'available':False})))
        self.writer = self.stack.enter_context(patch.object(source, 'write_once', AsyncMock(side_effect=self.write)))
    transaction = fixture.PublicationDatabaseTests.transaction
    detail = fixture.PublicationDatabaseTests.detail
    change = fixture.PublicationDatabaseTests.change
    save = fixture.PublicationDatabaseTests.save

    async def asyncTearDown(self):
        self.stack.close(); self.folder.cleanup()
        await fixture.PublicationDatabaseTests.asyncTearDown(self)

    async def write(self, shop, identity, fingerprint, payload):
        leaf = payload['products'][0]['variants'][0]
        self.assertEqual(set(leaf), {'code','availability'}, 'Supplier stock never overwrites own quantities or prices')
        self.remote['leaf']['availability'] = leaf['availability']

    async def link_sibling_source(self, db):
        source_row = SupplierProduct(supplier_id=self.supplier_id, supplier_sku=self.sku + '-SIBLING',
            name='Second physical variant', brand='TOPEAK')
        db.add(source_row)
        await db.flush()
        db.add(ProductSupplySource(product_id=self.products['BIKE-10'], supplier_product_id=source_row.id))
        return source_row

    async def prepare(self):
        async with self.sessions() as db:
            await service._prepare_and_send(db, self.products['BIKE-2'], self.shops['biketrek'], 'editor-supplier', self.sku, 999, self.policy, self.config)
        async with self.sessions() as db:
            return await db.scalar(select(ProductEditorPublication).order_by(ProductEditorPublication.created_at.desc()))

    async def prepare_pair(self):
        async with self.sessions() as db:
            await self.link_sibling_source(db)
            mapping = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-10'],
                ShopProduct.shop_id == self.shops['biketrek']))
            mapping.external_product_id, mapping.external_variant_id = '11', '23'
            await db.commit()
        remotes = {'BIKE-2': self.remote, 'BIKE-10': copy.deepcopy(self.remote)}
        remotes['BIKE-10']['identity'].update(code='BIKE-10', variant_code='BIKE-10', variant_id=23)
        remotes['BIKE-10']['leaf']['code'] = 'BIKE-10'
        identifiers = []
        for code in ('BIKE-2', 'BIKE-10'):
            async with self.sessions() as db:
                identifiers.append(await service._prepare_and_send(db, self.products[code], self.shops['biketrek'],
                    'editor-supplier', self.sku if code == 'BIKE-2' else self.sku + '-SIBLING', 999,
                    self.policy, self.config, remote=remotes[code], send=False))
        return identifiers, remotes

    async def seed_worker_observation(self, available=False, *, next_run=False):
        self.config['feeds'] = {'sources': {'stock': {'mode': 'remote', 'remote': {'url': 'https://supplier.example.test/stock.xml'}}}}
        config_io.supplier_path('editor-supplier').write_text(json.dumps(self.config))
        now = service.editor.now()
        async with self.sessions() as db:
            feed = await db.scalar(select(SupplierFeed).where(SupplierFeed.supplier_id == self.supplier_id))
            if feed is None:
                feed = SupplierFeed(supplier_id=self.supplier_id, code='stock', name='Synthetic stock',
                    feed_type='stock', source_format='xml', mapping_config={})
                db.add(feed); await db.flush()
                db.add(SupplierAvailabilitySettings(supplier_id=self.supplier_id, feed_key='stock', enabled=True,
                    next_run_at=now + timedelta(days=1), last_success_at=now))
            run = SupplierFeedRun(feed_id=feed.id, run_number=2 if next_run else 1,
                status=FeedRunStatus.completed, started_at=now, finished_at=now)
            db.add(run); await db.flush()
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            if fact is None:
                fact = SupplierAvailabilityObservation(supplier_id=self.supplier_id, supplier_sku=self.sku,
                    feed_id=feed.id, raw={})
                db.add(fact)
            fact.run_id, fact.available = run.id, available
            fact.quantity, fact.quantity_kind = (7 if next_run else 5) if available else 0, 'exact'
            fact.observed_at, fact.expires_at = now, now + timedelta(days=2)
            await db.commit()
        self.observation.return_value = {'fresh': True, 'available': available}

    def worker_mocks(self, stack):
        stack.enter_context(patch.object(service, 'get_session_context', self.transaction))
        async def read_batch(*_args):
            return {'BIKE-2': copy.deepcopy(self.remote)}
        return stack.enter_context(patch.object(service, 'read_batch', AsyncMock(side_effect=read_batch)))

    async def test_new_feed_same_boolean_and_changed_quantity_make_no_upstream_call(self):
        await self.seed_worker_observation(True)
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.assertEqual(reader.await_count, 1)
            self.writer.assert_not_awaited()
            await self.seed_worker_observation(True, next_run=True)
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, 1, 'New timestamps/run/quantity do not dirty unchanged label')
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertEqual(delivery.desired, delivery.confirmed)
            self.assertEqual(delivery.confirmed_label, 'do 5 dní')

    async def seed_northfinder(self):
        await self.seed_worker_observation(True)
        original_config = config_io.supplier_path('editor-supplier')
        destination = config_io.supplier_path('northfinder')
        original_config.parent.rename(destination.parent)
        async with self.transaction() as db:
            supplier = await db.get(Supplier, self.supplier_id)
            supplier.code = 'northfinder'
        async def observe(db, code, sku):
            proof = await service.availability.exact_source_evidence(db, code, [sku], service.editor.now())
            return proof[sku][1]
        self.observation.side_effect = observe

    async def test_northfinder_positive_local_free_pieces_protect_only_the_configured_warehouse(self):
        await self.seed_northfinder()
        self.remote['leaf']['availability'] = 'overíme'
        product_id, shop_id = self.products['BIKE-2'], self.shops['biketrek']
        async with self.transaction() as db:
            db.add(OrderStockPolicy(shop_id=shop_id, warehouse_id=self.other_id, starts_at=service.editor.now(),
                                    status_hash='a' * 64, statuses=[], status_actions={}))
            # The import left units in the other warehouse without physical evidence.
            db.add(StockBalance(product_id=product_id, warehouse_id=self.other_id, qty_on_hand=25))
        with ExitStack() as stack:
            self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'do 5 dní')
            async with self.transaction() as db:
                policy = await db.get(OrderStockPolicy, shop_id)
                policy.warehouse_id = self.warehouse_id
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM')
            self.assertEqual(self.remote['leaf']['stock'], '0')
            self.assertFalse(await service.cycle())
            async with self.transaction() as db:
                (await db.get(OrderStockPolicy, shop_id)).warehouse_id = self.other_id
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM')
            self.assertFalse(await service.cycle())
            async with self.transaction() as db:
                (await db.get(OrderStockPolicy, shop_id)).warehouse_id = self.warehouse_id
                balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == product_id,
                                                                       StockBalance.warehouse_id == self.warehouse_id))
                balance.qty_quarantined = balance.qty_on_hand - balance.qty_reserved
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'do 5 dní')
            self.assertFalse(await service.cycle())

    async def unmanaged_fixture(self, *, opt_in=True, basket=True):
        await self.seed_northfinder()
        path = config_io.supplier_path('northfinder')
        config = json.loads(path.read_text())
        config['adapter_settings']['availability_publication'].update(
            brands=['NORTHFINDER'], allow_unmanaged_stock=opt_in)
        config['adapter_settings']['availability'].update(unavailable='overíme')
        path.write_text(json.dumps(config))
        async with self.transaction() as db:
            offer = await db.scalar(select(SupplierProduct).where(SupplierProduct.supplier_id == self.supplier_id))
            offer.brand = 'NORTHFINDER'
        self.remote['leaf'].update(stock=None, availability='overíme', can_add_to_basket_yn=basket)
        self.remote['unmanaged_stock'] = {'parent_stock': None, 'parent_availability': None, 'can_add_to_basket_yn': basket}

        async def read(shop, targets, _fingerprint, *, allow_unmanaged_stock=False):
            self.assertEqual([target['code'] for target in targets], ['BIKE-2'])
            result = copy.deepcopy(self.remote)
            if result['leaf']['stock'] is None and not (allow_unmanaged_stock and shop == 'biketrek'):
                result = source.source.SourceError('stock_publication_stock_unknown', 422)
            elif result['leaf']['stock'] is not None:
                result.pop('unmanaged_stock', None)
            return {'BIKE-2': result}

        async def write(shop, identity, _fingerprint, payload):
            self.assertEqual(shop, 'biketrek')
            self.assertEqual(identity, self.remote['identity'])
            parent, = payload['products']
            self.assertEqual(set(parent), {'code', 'variants'})
            self.assertEqual(parent['code'], self.remote['identity']['parent_code'])
            leaf, = parent['variants']
            self.assertEqual(leaf['code'], 'BIKE-2')
            self.assertLessEqual(set(leaf), {'code', 'availability', 'can_add_to_basket_yn'})
            self.remote['leaf'].update(leaf)
            self.remote['unmanaged_stock']['can_add_to_basket_yn'] = self.remote['leaf']['can_add_to_basket_yn']

        self.writer.side_effect = write
        self.stack.enter_context(patch.object(service, 'get_session_context', self.transaction))
        return self.stack.enter_context(patch.object(source, 'read_availability_many', AsyncMock(side_effect=read)))

    async def unmanaged_recheck(self, publication_ids=None):
        from inventory_hub.supplier_availability_types import SupplierAvailabilityRecheckInput
        async with self.transaction() as db:
            revision = (await db.get(SupplierAvailabilitySettings, self.supplier_id)).revision
            result = await service.request_recheck(db, 'northfinder', SupplierAvailabilityRecheckInput(
                expected_revision=revision, product_ids=[self.products['BIKE-2']], expected_publication_ids=publication_ids))
        self.assertEqual(result['queued'], 1)

    async def native_unmanaged_fixture(self, *, basket=None, parent=None, opt_in=True):
        from test_stock_sync_batch import page
        real_reader = source.read_availability_many
        reader = await self.unmanaged_fixture(opt_in=opt_in, basket=basket)
        self.native_parent = {'stock': '', 'availability': None, **(parent or {})}
        # Exercise the real same-parent native parser for preview, preflight and read-back.
        # Only HTTP is replaced, with the same per-variant state updated by the recorded PUT.
        def request(_client, method, path, *, params):
            self.assertEqual(method, 'get')
            identity = self.remote['identity']
            response = page([identity])
            row = response['variants'][0]
            row.update(self.remote['leaf'])
            if path == 'products/variants':
                return response
            self.assertEqual(path, 'products')
            response['products'] = [{'code': identity['parent_code'], 'product_id': identity['product_id'],
                                     **self.native_parent, 'variants': response.pop('variants')}]
            return response
        self.stack.enter_context(patch.object(source.source, '_client'))
        self.stack.enter_context(patch.object(source.source, '_request', side_effect=request))
        reader.side_effect = real_reader
        return reader

    async def test_unmanaged_variant_needs_reviewed_opt_in_and_rechecks_only_the_exact_leaf(self):
        reader = await self.native_unmanaged_fixture(opt_in=False, basket=False)
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        self.assertFalse(any(call.kwargs.get('allow_unmanaged_stock') for call in reader.await_args_list))
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertEqual(delivery.state, 'rejected')
            publication_id = delivery.publication_id
        from inventory_hub.services import supplier_publication_profile as profile
        from inventory_hub.supplier_availability_types import SupplierPublicationProfileInput
        async with self.transaction() as db:
            preview = await profile.preview(db, 'northfinder', 'biketrek', ['NORTHFINDER'])
            self.assertFalse(preview['allow_unmanaged_stock'])
            accepted = await profile.configure(db, 'northfinder', SupplierPublicationProfileInput(
                enabled=True, confirmed=True, expected_preview=preview['preview_token'],
                shop_code='biketrek', brands=['NORTHFINDER'], allow_unmanaged_stock=True))
            self.assertTrue(accepted['allow_unmanaged_stock'])
        with self.assertRaises(service.availability.AvailabilityError) as superseded:
            await self.unmanaged_recheck([str(uuid4())])
        self.assertEqual(superseded.exception.code, 'supplier_availability_publication_preview_changed')
        await self.unmanaged_recheck([publication_id])
        reader.reset_mock()
        self.assertTrue(await service.cycle())
        self.writer.assert_awaited_once()
        self.assertTrue(all(call.kwargs.get('allow_unmanaged_stock') is True for call in reader.await_args_list))
        self.assertGreaterEqual(reader.await_count, 3, 'Preview, immediately before send and read-back use the verified native evidence')
        self.assertEqual(self.remote['leaf'], {'code': 'BIKE-2', 'stock': None, 'availability': 'do 5 dní',
                                             'can_add_to_basket_yn': False})
        self.assertFalse(await service.cycle(), 'The acknowledged label is not sent twice')
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertEqual((delivery.state, delivery.confirmed_label), ('completed', 'do 5 dní'))

    async def test_unmanaged_approval_cannot_target_another_shop_or_another_supplier(self):
        from inventory_hub.services import supplier_publication_profile as profile
        from inventory_hub.supplier_availability_types import SupplierPublicationProfileInput
        await self.unmanaged_fixture(opt_in=False)
        path = config_io.supplier_path('northfinder')
        config = json.loads(path.read_text())
        async with self.transaction() as db:
            db.add(Supplier(code='different-supplier', name='Different synthetic supplier'))
        other_path = config_io.supplier_path('different-supplier')
        other_path.parent.mkdir()
        for supplier_code, shop, current_path in [('northfinder', 'xtrek', path), ('different-supplier', 'biketrek', other_path)]:
            with self.subTest(shop=shop, supplier=supplier_code):
                config['adapter_settings']['availability_publication']['shop_code'] = shop
                current_path.write_text(json.dumps(config))
                saved = current_path.read_bytes()
                async with self.transaction() as db:
                    preview = await profile.preview(db, supplier_code, shop, ['NORTHFINDER'])
                    with self.assertRaises(profile.AvailabilityError) as denied:
                        await profile.configure(db, supplier_code, SupplierPublicationProfileInput(
                            enabled=True, confirmed=True, allow_unmanaged_stock=True, expected_preview=preview['preview_token'],
                            shop_code=shop, brands=['NORTHFINDER']))
                    self.assertEqual(denied.exception.code, 'supplier_availability_publication_scope_conflict')
                self.assertEqual(current_path.read_bytes(), saved)
        self.writer.assert_not_awaited()

    async def test_unmanaged_variant_fresh_supplier_zero_closes_basket_and_only_its_own_change_is_restored(self):
        await self.unmanaged_fixture()
        async with self.transaction() as db:
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.quantity, fact.available = 0, False
        self.assertTrue(await service.cycle())
        self.assertEqual(self.remote['leaf']['availability'], 'overíme')
        self.assertIs(self.remote['leaf']['can_add_to_basket_yn'], False)
        self.assertIsNone(self.remote['leaf']['stock'])
        async with self.transaction() as db:
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.quantity, fact.available = 1, True
        self.assertTrue(await service.cycle())
        self.assertEqual(self.remote['leaf']['availability'], 'overíme')
        self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
        async with self.transaction() as db:
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.quantity, fact.quantity_kind = 2, 'minimum'
        self.assertTrue(await service.cycle())
        self.assertEqual(self.remote['leaf']['availability'], 'do 5 dní')
        self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
        self.assertEqual(self.writer.await_count, 3)
        self.assertIsNone(self.remote['leaf']['stock'])

    async def test_unmanaged_variant_without_a_current_quantity_preserves_shop_label_and_checkout(self):
        reader = await self.unmanaged_fixture()
        cases = (
            ('expired', 'Na objednávku', True),
            ('missing_item', None, False),
            ('boolean_positive', 'Ručný štítok', False),
            ('boolean_negative', None, True),
            ('minimum_one', None, False),
            ('no_observation', 'Pôvodný štítok', True),
        )
        for case, original_label, original_basket in cases:
            with self.subTest(case=case):
                self.remote['leaf'].update(availability=original_label, can_add_to_basket_yn=original_basket)
                self.remote['unmanaged_stock']['can_add_to_basket_yn'] = original_basket
                async with self.transaction() as db:
                    fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
                    now = service.editor.now()
                    fact.observed_at, fact.expires_at, fact.raw = now, now + timedelta(hours=6), {}
                    if case == 'expired':
                        fact.quantity, fact.quantity_kind, fact.available = 3, 'exact', True
                        fact.observed_at, fact.expires_at = now - timedelta(days=2), now - timedelta(seconds=1)
                    elif case == 'missing_item':
                        fact.quantity, fact.quantity_kind, fact.available = None, 'unknown', None
                        fact.raw = {'source': service.availability.ABSENCE_SOURCE}
                    elif case == 'minimum_one':
                        fact.quantity, fact.quantity_kind, fact.available = 1, 'minimum', True
                    elif case == 'no_observation':
                        await db.delete(fact)
                    else:
                        fact.quantity, fact.quantity_kind = None, 'boolean'
                        fact.available = case == 'boolean_positive'
                if case != 'expired':
                    await self.unmanaged_recheck()
                reader.reset_mock()
                self.writer.reset_mock()
                await service.cycle()
                self.writer.assert_not_awaited()
                if case != 'no_observation':
                    self.assertTrue(reader.await_count, 'The worker checked this real remote target')
                self.assertIsNone(self.remote['leaf']['stock'])
                self.assertEqual(self.remote['leaf']['availability'], original_label)
                self.assertIs(self.remote['leaf']['can_add_to_basket_yn'], original_basket)

    async def test_unmanaged_remote_skladom_and_confirmed_local_pieces_win_over_supplier(self):
        await self.unmanaged_fixture()
        self.remote['leaf']['availability'] = 'SKLADOM'
        async with self.transaction() as db:
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.quantity, fact.available = 0, False
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
        async with self.transaction() as db:
            db.add(OrderStockPolicy(shop_id=self.shops['biketrek'], warehouse_id=self.warehouse_id,
                                    starts_at=service.editor.now(), status_hash='a' * 64, statuses=[], status_actions={}))
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.observed_at = service.editor.now() - timedelta(days=2)
            fact.expires_at = service.editor.now() - timedelta(seconds=1)
        self.remote['leaf']['availability'] = 'overíme'
        self.assertTrue(await service.cycle())
        self.writer.assert_awaited_once()
        self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM')
        self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
        self.assertIsNone(self.remote['leaf']['stock'])

    async def unmanaged_local_fixture(self, *, basket):
        await self.unmanaged_fixture(basket=basket)
        async with self.transaction() as db:
            db.add(OrderStockPolicy(shop_id=self.shops['biketrek'], warehouse_id=self.warehouse_id,
                                    starts_at=service.editor.now(), status_hash='b' * 64, statuses=[], status_actions={}))
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['BIKE-2'],
                                                                 StockBalance.warehouse_id == self.warehouse_id))
            # All original confirmed pieces are already reserved; the next receipt will free exactly one.
            balance.qty_reserved = balance.qty_on_hand
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.available, fact.quantity = False, 0

    async def record_fixture_stock_movement(self, amount):
        async with self.transaction() as db:
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.products['BIKE-2'],
                                                                 StockBalance.warehouse_id == self.warehouse_id))
            balance.qty_on_hand += amount
            balance.total_value += balance.avg_cost * amount
            db.add(StockMovement(idempotency_key=uuid4().hex, product_id=balance.product_id,
                warehouse_id=balance.warehouse_id, movement_type=MovementType.RECEIVING_IN if amount > 0 else MovementType.SALE_OUT,
                quantity=amount, balance_after=balance.qty_on_hand, unit_cost=balance.avg_cost, avg_cost_after=balance.avg_cost))

    async def set_inherited_supplier_quantity(self, quantity):
        async with self.transaction() as db:
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.available, fact.quantity = quantity > 0, quantity

    async def test_inherited_basket_is_closed_then_restored_to_null_with_verified_parent(self):
        await self.native_unmanaged_fixture(parent={'can_add_to_basket_yn': True})
        await self.set_inherited_supplier_quantity(0)
        self.assertTrue(await service.cycle())
        self.writer.assert_awaited_once()
        self.assertIs(self.writer.await_args.args[-1]['products'][0]['variants'][0]['can_add_to_basket_yn'], False)
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            record = await db.get(ProductEditorPublication, delivery.publication_id)
            self.assertEqual(record.state, 'completed')
            self.assertIsNone(record.document['before']['can_add_to_basket_yn'])
            self.assertIs(record.document['before']['effective_basket'], True)
            self.assertIs(record.document['before']['parent_basket'], True)
            self.assertIs(record.document['after']['can_add_to_basket_yn'], False)
            self.assertIs(record.document['after']['effective_basket'], False)
            self.assertIsNone(delivery.confirmed['visibility_restore']['before'])
        self.assertFalse(await service.cycle())
        await self.set_inherited_supplier_quantity(2)
        self.assertTrue(await service.cycle())
        restored = self.writer.await_args.args[-1]['products'][0]['variants'][0]
        self.assertIn('can_add_to_basket_yn', restored)
        self.assertIsNone(restored['can_add_to_basket_yn'], 'A true override would silently replace parent inheritance')
        self.assertIsNone(self.remote['leaf']['can_add_to_basket_yn'])
        self.assertEqual(self.remote['leaf']['availability'], 'do 5 dní')
        self.assertFalse(await service.cycle())
        self.assertEqual(self.writer.await_count, 2)
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            record = await db.get(ProductEditorPublication, delivery.publication_id)
            self.assertEqual(record.state, 'completed')
            self.assertIsNone(record.document['observed']['can_add_to_basket_yn'])
            self.assertIs(record.document['observed']['effective_basket'], True)
            self.assertNotIn('visibility_restore', delivery.confirmed)

    async def test_inherited_restoration_needs_raw_null_even_when_effective_basket_is_identical(self):
        from inventory_hub.product_editor_types import PublicationResolveRequest
        await self.native_unmanaged_fixture(parent={'can_add_to_basket_yn': True})
        await self.set_inherited_supplier_quantity(0)
        self.assertTrue(await service.cycle())
        await self.set_inherited_supplier_quantity(2)
        write = self.writer.side_effect
        async def unconfirmed_clear(*args):
            await write(*args)
            leaf = args[-1]['products'][0]['variants'][0]
            self.assertIn('can_add_to_basket_yn', leaf)
            self.assertIsNone(leaf['can_add_to_basket_yn'])
            # The provider currently reports an explicit true. It permits checkout but does not inherit future parent changes.
            self.remote['leaf']['can_add_to_basket_yn'] = True
        self.writer.side_effect = unconfirmed_clear
        self.assertTrue(await service.cycle())
        self.assertEqual(self.writer.await_count, 2)
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            record = await db.get(ProductEditorPublication, delivery.publication_id)
            self.assertEqual((record.state, record.document['failure_stage']), ('uncertain', 'after_write'))
            self.assertIs(record.document['after']['effective_basket'], True)
            self.assertIsNone(record.document['after']['can_add_to_basket_yn'])
            self.assertIs(record.document['observed']['can_add_to_basket_yn'], True)
            publication_id = record.id
        self.assertFalse(await service.cycle(), 'An unconfirmed clear may not be sent again')
        # Only after the original request settles and the provider returns null can recovery certify inheritance.
        self.remote['leaf']['can_add_to_basket_yn'] = None
        async with self.sessions() as db:
            checked = await publication.resolve(db, publication_id, PublicationResolveRequest(
                confirmed=True, original_request_settled=True, note='Synthetic final native read-back'))
        self.assertEqual(checked['state'], 'completed')
        self.assertFalse(await service.cycle())
        self.assertEqual(self.writer.await_count, 2)
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertEqual(delivery.state, 'completed')
            self.assertNotIn('visibility_restore', delivery.confirmed)

    async def test_inherited_false_parent_and_preexisting_skladom_remain_untouched(self):
        await self.native_unmanaged_fixture(parent={'can_add_to_basket_yn': False})
        await self.set_inherited_supplier_quantity(0)
        self.remote['leaf']['availability'] = 'SKLADOM'
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        self.assertIsNone(self.remote['leaf']['can_add_to_basket_yn'])
        self.remote['leaf']['availability'] = 'Pôvodná dostupnosť'
        await self.unmanaged_recheck()
        self.assertTrue(await service.cycle())
        self.writer.assert_awaited_once()
        leaf = self.writer.await_args.args[-1]['products'][0]['variants'][0]
        self.assertEqual(leaf, {'code':'BIKE-2', 'availability':'overíme'})
        self.assertIsNone(self.remote['leaf']['can_add_to_basket_yn'])
        await self.set_inherited_supplier_quantity(3)
        self.assertTrue(await service.cycle())
        self.assertNotIn('can_add_to_basket_yn', self.writer.await_args.args[-1]['products'][0]['variants'][0])
        self.assertIsNone(self.remote['leaf']['can_add_to_basket_yn'])

    async def test_inherited_restoration_does_not_overwrite_a_new_explicit_shop_choice(self):
        await self.native_unmanaged_fixture(parent={'can_add_to_basket_yn': True})
        await self.set_inherited_supplier_quantity(0)
        self.assertTrue(await service.cycle())
        self.assertIs(self.remote['leaf']['can_add_to_basket_yn'], False)
        # An operator changed the variant while it was closed. The former closure no longer matches.
        self.remote['leaf']['can_add_to_basket_yn'] = True
        await self.set_inherited_supplier_quantity(3)
        self.assertTrue(await service.cycle())
        changed = self.writer.await_args.args[-1]['products'][0]['variants'][0]
        self.assertEqual(changed, {'code':'BIKE-2', 'availability':'do 5 dní'})
        self.assertIs(self.remote['leaf']['can_add_to_basket_yn'], True)
        self.assertFalse(await service.cycle())
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertNotIn('visibility_restore', delivery.confirmed)

    async def test_inherited_parent_basket_change_after_preview_stops_the_exact_write(self):
        reader = await self.native_unmanaged_fixture(parent={'can_add_to_basket_yn': True})
        await self.set_inherited_supplier_quantity(0)
        transport_read = reader.side_effect
        async def parent_change_before_write(*args, **kwargs):
            if reader.await_count == 2:
                self.native_parent['can_add_to_basket_yn'] = False
            return await transport_read(*args, **kwargs)
        reader.side_effect = parent_change_before_write
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        self.assertIsNone(self.remote['leaf']['can_add_to_basket_yn'])
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            record = await db.get(ProductEditorPublication, delivery.publication_id)
            self.assertEqual((record.state, record.document['failure_stage']), ('rejected', 'before_write'))
            self.assertEqual(record.document['error'], 'product_publication_remote_changed')

    async def test_recheck_needs_matching_failed_attempt_and_still_requires_actual_parent_basket(self):
        await self.native_unmanaged_fixture(parent={'can_add_to_basket_yn': None})
        await self.set_inherited_supplier_quantity(0)
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        async def rejected_attempt():
            async with self.sessions() as db:
                delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
                record = await db.get(ProductEditorPublication, delivery.publication_id)
                self.assertEqual((record.state, record.document['error']), ('rejected', 'supplier_availability_remote_visibility_unknown'))
                return record.id
        old = await rejected_attempt()
        await self.unmanaged_recheck([old])
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        current = await rejected_attempt()
        self.assertNotEqual(old, current)
        self.native_parent['can_add_to_basket_yn'] = True
        with self.assertRaises(service.availability.AvailabilityError) as stale:
            await self.unmanaged_recheck([old])
        self.assertEqual(stale.exception.code, 'supplier_availability_publication_preview_changed')
        await self.unmanaged_recheck([current])
        self.assertTrue(await service.cycle())
        self.writer.assert_awaited_once()
        self.assertFalse(await service.cycle())

    async def test_own_receipt_reopens_only_our_basket_and_sale_releases_only_our_skladom_with_fresh_feed(self):
        await self.unmanaged_local_fixture(basket=True)
        self.assertTrue(await service.cycle())
        self.assertFalse(self.remote['leaf']['can_add_to_basket_yn'], 'The Hub closed checkout on proven supplier zero')
        await self.record_fixture_stock_movement(1)
        self.assertTrue(await service.cycle())
        self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM')
        self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
        self.assertIsNone(self.remote['leaf']['stock'])
        async with self.transaction() as db:
            delivered = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertEqual(delivered.confirmed['local_stock_label']['identity'], self.remote['identity'])
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.observed_at, fact.expires_at = service.editor.now() - timedelta(days=2), service.editor.now() - timedelta(seconds=1)
        await self.record_fixture_stock_movement(-1)
        self.writer.reset_mock()
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM', 'A stale observation cannot release the stock label')
        async with self.transaction() as db:
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.observed_at, fact.expires_at = service.editor.now(), service.editor.now() + timedelta(hours=8)
            fact.available, fact.quantity = True, 2
        self.assertTrue(await service.cycle())
        self.writer.assert_awaited_once()
        self.assertEqual(self.remote['leaf']['availability'], 'do 5 dní')
        self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
        self.assertIsNone(self.remote['leaf']['stock'])
        self.assertFalse(await service.cycle())

    async def test_unmanaged_physical_receipt_keeps_manually_closed_checkout_and_parent_skladom(self):
        await self.unmanaged_local_fixture(basket=False)
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        await self.record_fixture_stock_movement(1)
        self.assertTrue(await service.cycle())
        self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM')
        self.assertFalse(self.remote['leaf']['can_add_to_basket_yn'])
        self.remote['unmanaged_stock']['parent_availability'] = 'SKLADOM'
        await self.record_fixture_stock_movement(-1)
        self.writer.reset_mock()
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        self.assertFalse(self.remote['leaf']['can_add_to_basket_yn'])
        self.assertIsNone(self.remote['leaf']['stock'])

    async def test_native_quantity_change_after_unmanaged_preview_prevents_the_pending_supplier_write(self):
        reader = await self.unmanaged_fixture()
        original_read = reader.side_effect

        async def changed_before_send(*args, **kwargs):
            if reader.await_count == 2:
                self.remote['leaf']['stock'] = '3'
            return await original_read(*args, **kwargs)

        reader.side_effect = changed_before_send
        self.assertTrue(await service.cycle())
        self.writer.assert_not_awaited()
        self.assertEqual(self.remote['leaf']['stock'], '3')
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            record = await db.get(ProductEditorPublication, delivery.publication_id)
            self.assertEqual((delivery.state, record.document['failure_stage']), ('rejected', 'before_write'))
        await self.unmanaged_recheck()
        self.assertTrue(await service.cycle())
        self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM')
        self.assertEqual(self.remote['leaf']['stock'], '3')
        self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])

    async def test_northfinder_thresholds_recheck_one_leaf_and_restore_only_its_owned_flag(self):
        await self.seed_northfinder()
        self.remote['leaf']['can_add_to_basket_yn'] = True
        async def write(_shop, _identity, _fingerprint, payload):
            leaf = payload['products'][0]['variants'][0]
            self.assertLessEqual(set(leaf), {'code', 'availability', 'can_add_to_basket_yn'})
            self.remote['leaf'].update(leaf)
        self.writer.side_effect = write
        async def quantity(count):
            async with self.transaction() as db:
                fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
                fact.quantity, fact.available = count, count > 0
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.writer.assert_not_awaited()
            await quantity(1)
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'overíme')
            await quantity(2)
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'do 5 dní')
            count_reads = reader.await_count
            await quantity(4)
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, count_reads)
            await quantity(0)
            self.assertTrue(await service.cycle())
            self.assertFalse(self.remote['leaf']['can_add_to_basket_yn'])
            self.assertEqual(self.remote['leaf']['availability'], 'vypredané')
            async with self.transaction() as db:
                fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
                original_period = fact.observed_at, fact.expires_at
                fact.observed_at = service.editor.now() - timedelta(days=1)
                fact.expires_at = service.editor.now() - timedelta(seconds=1)
            self.assertTrue(await service.cycle())
            self.assertFalse(self.remote['leaf']['can_add_to_basket_yn'])
            self.assertEqual(self.remote['leaf']['availability'], 'overíme')
            async with self.transaction() as db:
                fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
                fact.observed_at, fact.expires_at = original_period
            await quantity(1)
            self.assertTrue(await service.cycle())
            self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
        async with self.transaction() as db:
            product_id = self.products['BIKE-2']
            link = await db.scalar(select(ProductSupplySource).where(ProductSupplySource.product_id == product_id))
            link.orderable = False
            await db.flush()
            disabled = (await service.availability.project(db, [product_id]))[product_id]
            self.assertEqual(disabled['status'], 'unavailable_source')
            self.assertNotIn('suggested_visibility', disabled)
            self.assertNotIn('stock_rule', disabled)

    async def test_missing_variant_disables_only_it_and_successful_return_restores_orderability(self):
        await self.seed_worker_observation(True)
        self.remote['leaf']['can_add_to_basket_yn'] = True
        async with self.transaction() as db:
            row = await db.get(SupplierAvailabilitySettings, self.supplier_id)
            row.missing_visibility, row.missing_availability = 'archive', 'Mimo ponuky'
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.raw, fact.available, fact.quantity, fact.quantity_kind = {'source': service.availability.ABSENCE_SOURCE}, None, None, 'unknown'
        self.observation.return_value = {'fresh': False, 'available': None, 'status': 'missing_feed_item',
                                         'label': 'Mimo ponuky', 'missing_visibility': 'archive'}
        async def write_variant(_shop, _identity, _fingerprint, payload):
            parent, = payload['products']
            self.assertEqual(set(parent), {'code', 'variants'})
            leaf, = parent['variants']
            self.assertEqual(leaf['code'], 'BIKE-2')
            self.remote['leaf'].update(leaf)
        self.writer.side_effect = write_variant
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'Mimo ponuky')
            self.assertFalse(self.remote['leaf']['can_add_to_basket_yn'])
            async with self.transaction() as db:
                row = await db.get(SupplierAvailabilitySettings, self.supplier_id)
                row.last_error = 'supplier_availability_parse_failed'
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, 3)
            await self.seed_worker_observation(True, next_run=True)
            async with self.transaction() as db:
                row = await db.get(SupplierAvailabilitySettings, self.supplier_id)
                row.last_error = None
                fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
                fact.raw = {}
            self.assertTrue(await service.cycle())
            self.assertEqual(self.remote['leaf']['availability'], 'do 5 dní')
            self.assertTrue(self.remote['leaf']['can_add_to_basket_yn'])
            self.assertFalse(await service.cycle())
        from inventory_hub.services import product_availability_history
        async with self.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            await raw.driver_connection.execute((self.sql_root / '010_stock_publication.sql').read_text())
        async with self.sessions() as db:
            activity = await product_availability_history.status(db, self.products['BIKE-2'])
            changes = [change for change in activity['changes'] if change['kind'] == 'shop']
            self.assertEqual([(change['before'], change['after']) for change in changes],
                             [('Mimo ponuky', 'do 5 dní'), ('do 5 dní', 'Mimo ponuky')])
            shop = next(item for item in activity['shops'] if item['shop_code'] == 'biketrek')
            self.assertEqual(shop['last_sync_at'], changes[0]['changed_at'])

    async def test_changed_boolean_sends_once_then_confirms_new_target_state(self):
        await self.seed_worker_observation(False)
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.assertEqual(self.writer.await_count, 1)
            await self.seed_worker_observation(True, next_run=True)
            self.assertTrue(await service.cycle())
            calls = reader.await_count
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, calls)
            self.assertEqual(self.writer.await_count, 2)
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertTrue(delivery.confirmed['available'])
            self.assertEqual(delivery.confirmed_label, 'do 5 dní')

    async def test_read_failure_retains_dirty_value_and_confirmation_until_delayed_success(self):
        await self.seed_worker_observation(False)
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            await self.seed_worker_observation(True, next_run=True)
            reader.side_effect = source.source.SourceError('stock_publication_source_unavailable')
            self.assertTrue(await service.cycle())
            async with self.sessions() as db:
                delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
                self.assertTrue(delivery.desired['available'])
                self.assertFalse(delivery.confirmed['available'])
                self.assertEqual(delivery.state, 'rejected')
                self.assertGreater(delivery.retry_at, service.editor.now())
            self.assertFalse(await service.cycle(), 'Failure must not spin on each worker tick')
            async with self.sessions() as db:
                delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
                delivery.retry_at = service.editor.now() - timedelta(seconds=1)
                await db.commit()
            async def recovered(*args): return {'BIKE-2': copy.deepcopy(self.remote)}
            reader.side_effect = recovered
            self.assertTrue(await service.cycle())
            self.assertFalse(await service.cycle())
            self.assertEqual(self.writer.await_count, 2)

    async def test_terminal_identity_failure_does_not_repeat_for_new_feed(self):
        await self.seed_worker_observation(False)
        self.remote['identity']['variant_id'] = 123
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            await self.seed_worker_observation(False, next_run=True)
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, 1)
            self.writer.assert_not_awaited()
            async with self.sessions() as db:
                delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
                self.assertIsNone(delivery.confirmed)
                self.assertIsNone(delivery.retry_at)
                await service.invalidate_targets(db, [self.products['BIKE-2']], self.shops['biketrek'])
                await db.commit()
            self.remote['identity']['variant_id'] = 22
            self.assertTrue(await service.cycle())
            self.writer.assert_awaited_once()

    async def test_crash_after_initial_intent_recovers_without_waiting_for_changed_feed(self):
        await self.seed_worker_observation(False)
        with ExitStack() as stack:
            self.worker_mocks(stack)
            with patch.object(service, 'validate', AsyncMock(side_effect=RuntimeError('synthetic crash'))):
                with self.assertRaises(RuntimeError):
                    await service.cycle()
            self.writer.assert_not_awaited()
            async with self.sessions() as db:
                delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
                self.assertIsNone(delivery.confirmed)
                self.assertIsNotNone(delivery.retry_at)
                delivery.retry_at = service.editor.now() - timedelta(seconds=1)
                await db.commit()
            self.assertTrue(await service.cycle())
            self.assertFalse(await service.cycle())
            self.writer.assert_awaited_once()

    async def test_uncertain_delivery_never_clears_on_new_feed_or_local_recheck(self):
        await self.seed_worker_observation(False)
        self.writer.side_effect = source.source.SourceError('product_publication_write_unconfirmed', uncertain=True)
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            calls = reader.await_count
            await self.seed_worker_observation(True, next_run=True)
            async with self.sessions() as db:
                await service.invalidate_targets(db, [self.products['BIKE-2']])
                await db.commit()
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, calls)
            self.writer.assert_awaited_once()
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertEqual(delivery.state, 'uncertain')
            self.assertIsNone(delivery.confirmed)

    async def test_existing_skladom_is_protected_even_with_unconfirmed_zero_count(self):
        await self.seed_worker_observation(False)
        self.remote['leaf']['availability'] = 'SKLADOM'
        with ExitStack() as stack:
            self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.assertFalse(await service.cycle())
            self.writer.assert_not_awaited()
        self.assertEqual(self.remote['leaf']['availability'], 'SKLADOM')

    async def test_expiry_sends_unknown_once_without_zero_or_unavailable_and_without_new_feed(self):
        await self.seed_worker_observation(True)
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.writer.assert_not_awaited()
            async with self.sessions() as db:
                fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
                fact.observed_at = service.editor.now() - timedelta(days=3)
                fact.expires_at = service.editor.now() - timedelta(days=1)
                await db.commit()
            self.observation.return_value = {'fresh': False, 'available': None}
            self.assertTrue(await service.cycle())
            calls = reader.await_count
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, calls)
            self.writer.assert_awaited_once()
            self.assertEqual(self.remote['leaf'], {'code': 'BIKE-2', 'stock': '0', 'availability': 'overíme'})
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertIsNone(delivery.confirmed['available'])
            self.assertEqual(delivery.confirmed_label, 'overíme')

    async def test_expired_supplier_keeps_skladom_even_when_quantity_is_unconfirmed_zero(self):
        await self.seed_worker_observation(True)
        self.remote['leaf']['availability'] = 'SKLADOM'
        async with self.sessions() as db:
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.observed_at = service.editor.now() - timedelta(days=3)
            fact.expires_at = service.editor.now() - timedelta(days=1)
            await db.commit()
        self.observation.return_value = {'fresh': False, 'available': None}
        with ExitStack() as stack:
            self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            self.assertFalse(await service.cycle())
            self.writer.assert_not_awaited()

    async def test_two_suppliers_for_one_target_choose_one_effective_source_without_loop(self):
        await self.seed_worker_observation(False)
        second_config = copy.deepcopy(self.config)
        second_config['adapter_settings']['availability']['orderable'] = 'do 2 dní'
        path = config_io.supplier_path('other-supplier')
        path.parent.mkdir(parents=True); path.write_text(json.dumps(second_config))
        now = service.editor.now()
        async with self.sessions() as db:
            supplier = Supplier(code='other-supplier', name='Other supplier')
            db.add(supplier); await db.flush()
            item = SupplierProduct(supplier_id=supplier.id, supplier_sku='SECOND', name='Second offer', brand='TOPEAK')
            feed = SupplierFeed(supplier_id=supplier.id, code='stock', name='Stock', feed_type='stock', source_format='xml', mapping_config={})
            db.add_all([item, feed]); await db.flush()
            db.add(ProductSupplySource(product_id=self.products['BIKE-2'], supplier_product_id=item.id,
                priority=500, is_primary=False))
            run = SupplierFeedRun(feed_id=feed.id, run_number=1, status=FeedRunStatus.completed, started_at=now, finished_at=now)
            db.add(run); await db.flush()
            db.add(SupplierAvailabilitySettings(supplier_id=supplier.id, feed_key='stock', enabled=True,
                next_run_at=now + timedelta(days=1), last_success_at=now))
            db.add(SupplierAvailabilityObservation(supplier_id=supplier.id, supplier_sku=item.supplier_sku,
                feed_id=feed.id, run_id=run.id, available=True, quantity=5, quantity_kind='exact', raw={},
                observed_at=now, expires_at=now + timedelta(days=2)))
            await db.commit()
        async def facts(_db, supplier, _sku):
            return {'fresh': True, 'available': supplier == 'other-supplier'}
        self.observation.side_effect = facts
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            self.assertTrue(await service.cycle())
            calls = reader.await_count
            for _ in range(3):
                self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, calls)
            self.writer.assert_awaited_once()
        async with self.sessions() as db:
            delivery = await db.get(SupplierAvailabilityDelivery, (self.products['BIKE-2'], self.shops['biketrek']))
            self.assertEqual(delivery.confirmed['supplier'], 'other-supplier')
            self.assertEqual(delivery.confirmed_label, 'do 2 dní')

    async def test_migration_slows_enabled_only_without_reviving_observations(self):
        await self.seed_worker_observation(False)
        now = service.editor.now()
        async with self.sessions() as db:
            daily = await db.get(SupplierAvailabilitySettings, self.supplier_id)
            daily.interval_seconds, daily.freshness_seconds, daily.last_started_at = 3600, 21600, now
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            fact.observed_at, fact.expires_at = now - timedelta(days=2), now - timedelta(days=1)
            expiry = fact.expires_at
            extra = []
            for code, enabled, interval, freshness in [('disabled', False, 3600, 21600), ('weekly', True, 604800, 604800), ('sloger', True, 3600, 21600)]:
                supplier = Supplier(code=code, name=code); db.add(supplier); await db.flush()
                db.add(SupplierAvailabilitySettings(supplier_id=supplier.id, feed_key='stock', enabled=enabled,
                    interval_seconds=interval, freshness_seconds=freshness, next_run_at=now))
                extra.append((supplier.id, enabled, interval, freshness))
            await db.commit()
        async with self.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            for _ in range(2):
                await raw.driver_connection.execute((self.sql_root / '034_supplier_availability_delivery.sql').read_text())
        async with self.sessions() as db:
            daily = await db.get(SupplierAvailabilitySettings, self.supplier_id)
            self.assertEqual((daily.interval_seconds, daily.freshness_seconds, daily.revision), (86400, 172800, 2))
            self.assertGreaterEqual(daily.next_run_at, now + timedelta(days=1))
            self.assertEqual((await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))).expires_at, expiry)
            for supplier_id, enabled, interval, freshness in extra:
                row = await db.get(SupplierAvailabilitySettings, supplier_id)
                self.assertEqual((row.enabled, row.interval_seconds, row.freshness_seconds), (enabled, interval, freshness))

    async def test_exact_variant_availability_only_and_repeated_send(self):
        record = await self.prepare()
        self.assertEqual(record.state, 'completed', record.document); self.assertEqual(self.writer.await_count, 1)
        self.assertEqual(self.remote['leaf']['stock'], '0')
        async with self.sessions() as db:
            await publication.send(db, record.id)
        self.assertEqual(self.writer.await_count, 1)

    async def test_uncertain_write_keeps_original_fence(self):
        self.writer.side_effect = source.source.SourceError('product_publication_write_unconfirmed', uncertain=True)
        record = await self.prepare()
        self.assertEqual(record.state, 'uncertain', record.document)
        async with self.sessions() as db:
            await publication.send(db, record.id)
        self.assertEqual(self.writer.await_count, 1)

    async def test_unknown_source_sends_only_unknown_label_and_wrong_remote_id_never_sends(self):
        self.observation.return_value = {'fresh':False,'available':None}
        record = await self.prepare(); self.assertEqual(record.state, 'completed'); self.writer.assert_awaited_once()
        self.assertEqual(self.remote['leaf']['availability'], 'overíme')
        self.writer.reset_mock()
        self.observation.return_value = {'fresh':True,'available':False}
        self.remote['identity']['variant_id'] = 123
        record = await self.prepare(); self.assertEqual(record.state, 'rejected'); self.writer.assert_not_awaited()

    async def test_ai_and_full_stock_authority_cannot_compete_with_policy(self):
        async with self.sessions() as db:
            with self.assertRaises(Exception) as error:
                await guard.require_target_available(db, 'biketrek', 'xTrek', availability=True)
            self.assertEqual(error.exception.code, 'supplier_availability_managed_by_supplier')
        async with self.sessions() as db:
            with self.assertRaises(Exception) as error:
                await guard.require_availability_authority_available(db, 'biketrek')
            self.assertEqual(error.exception.code, 'supplier_availability_publication_enabled')

    async def test_configured_matching_links_only_same_brand_exact_ean_and_shop(self):
        from inventory_hub.services.supplier_catalog_matching import suggestions
        from inventory_hub.services.supplier_links import reconcile_supplier_links
        self.config['adapter_settings']['existing_card_matching'] = self.policy
        self.config['adapter_settings']['mapping'] = {'postprocess':{'product_code_prefix':'ZOO-'}}
        config_io.supplier_path('editor-supplier').write_text(json.dumps(self.config))
        async with self.sessions() as db:
            product = await db.get(Product,self.products['BIKE-10']); product.brand='TOPEAK'
            db.add(ProductIdentifier(product_id=product.id,identifier_type=IdentifierType.ean,value='4006381333931'))
            db.add(SupplierProduct(supplier_id=self.supplier_id,supplier_sku='OLDER-1',brand='TOPEAK',name='Synthetic older item',ean='4006381333931'))
            await db.commit()
        async with self.sessions() as db:
            result = await reconcile_supplier_links(db,'editor-supplier',product_ids=[self.products['BIKE-10']],match_catalog=True)
            self.assertEqual(result['linked'],1,result)
            await db.commit()
        async with self.sessions() as db:
            result = await reconcile_supplier_links(db,'editor-supplier',product_ids=[self.products['BIKE-10']],match_catalog=True)
            self.assertEqual(result['linked'],0);self.assertEqual(result['existing'],1)

    async def test_worker_skips_unverified_links_without_poisoning_batch_and_resumes_after_repair(self):
        from inventory_hub.services import product_editor
        self.config['feeds'] = {'sources':{'stock':{'mode':'remote','remote':{'url':'https://supplier.example.test/stock.xml'}}}}
        config_io.supplier_path('editor-supplier').write_text(json.dumps(self.config))
        now = product_editor.now()
        async with self.sessions() as db:
            feed=SupplierFeed(supplier_id=self.supplier_id,code='stock',name='Synthetic stock',feed_type='stock',source_format='xml',mapping_config={})
            db.add(feed);await db.flush()
            run=SupplierFeedRun(feed_id=feed.id,run_number=1,status=FeedRunStatus.completed,started_at=now,finished_at=now)
            db.add(run);await db.flush()
            db.add(SupplierAvailabilitySettings(supplier_id=self.supplier_id,feed_key='stock',enabled=True,next_run_at=now+timedelta(hours=1),last_success_at=now))
            db.add(SupplierAvailabilityObservation(supplier_id=self.supplier_id,supplier_sku=self.sku,feed_id=feed.id,run_id=run.id,
                available=False,quantity=0,quantity_kind='exact',raw={},observed_at=now,expires_at=now+timedelta(hours=1)))
            # This sibling has supplier evidence but no verified shop ID yet.
            second_source = await self.link_sibling_source(db)
            db.add(SupplierAvailabilityObservation(supplier_id=self.supplier_id, supplier_sku=second_source.supplier_sku,
                feed_id=feed.id, run_id=run.id, available=False, quantity=0, quantity_kind='exact', raw={},
                observed_at=now, expires_at=now+timedelta(hours=1)))
            await db.commit()
        requested = []
        async def read_batch(shop, documents, fingerprint):
            codes = [document['identity']['code'] for document in documents]; requested.extend(codes)
            self.assertEqual(len(codes), 1, 'An unverified sibling must not enter the API batch')
            remote = copy.deepcopy(self.remote); code = codes[0]
            remote['identity'].update(code=code, variant_code=code, variant_id=22 if code == 'BIKE-2' else 23)
            remote['leaf']['code'] = code
            return {code:remote}
        with patch.object(service,'get_session_context',self.transaction), patch.object(service,'read_batch',AsyncMock(side_effect=read_batch)):
            self.assertTrue(await service.cycle())
            self.assertFalse(await service.cycle())
            self.assertEqual(set(requested), {'BIKE-2'})
            async with self.sessions() as db:
                mapping = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-10'],
                    ShopProduct.shop_id == self.shops['biketrek']))
                mapping.external_product_id = '11'
                mapping.external_variant_id = '23'; await db.commit()
            self.assertTrue(await service.cycle(), 'Repair makes the same fresh observation eligible without a failed-attempt loop')
            self.assertFalse(await service.cycle())
            self.assertIn('BIKE-10', requested)
        self.assertEqual(self.writer.await_count,1)

    async def test_overview_counts_current_card_outcomes_and_keeps_unresolved_write_visible(self):
        from inventory_hub.services import supplier_availability
        now = service.editor.now()
        async with self.sessions() as db:
            for product, state, minutes, shop, workflow in [
                ('BIKE-2', 'rejected', 6, 'biketrek', service.WORKFLOW),
                ('BIKE-2', 'completed', 5, 'biketrek', service.WORKFLOW),
                ('BIKE-10', 'uncertain', 4, 'biketrek', service.WORKFLOW),
                ('BIKE-10', 'rejected', 3, 'biketrek', service.WORKFLOW),
                ('BIKE-2', 'rejected', 2, 'xtrek', service.WORKFLOW),
                ('BIKE-2', 'rejected', 1, 'biketrek', 'other_workflow')]:
                db.add(ProductEditorPublication(id=str(uuid4()), product_id=self.products[product], shop_id=self.shops[shop],
                    state=state, created_at=now-timedelta(minutes=minutes),
                    document={'workflow':workflow, 'supplier':'editor-supplier', 'shop_code':shop}))
            await db.commit()
        async with self.sessions() as db:
            value = next(row for row in (await supplier_availability.overview(db))['suppliers'] if row['supplier']=='editor-supplier')
            self.assertEqual(value['publication']['counts'], {'completed':1, 'uncertain':1})
            self.assertEqual(len(list(await db.scalars(select(ProductEditorPublication)))), 6, 'History remains intact')

    async def test_batch_send_never_repeats_uncertain(self):
        async with self.sessions() as db:
            first=await service._prepare_and_send(db,self.products['BIKE-2'],self.shops['biketrek'],
                'editor-supplier',self.sku,999,self.policy,self.config,send=False)
        # A replay through the batch service retains the same durable intent.
        async def read_batch(*args): return {'BIKE-2':copy.deepcopy(self.remote)}
        with patch.object(service,'read_batch',AsyncMock(side_effect=read_batch)):
            self.writer.side_effect=source.source.SourceError('product_publication_write_unconfirmed',uncertain=True)
            async with self.sessions() as db: await service.send_batch(db,[first])
            async with self.sessions() as db:
                record=await db.get(ProductEditorPublication,first)
                self.assertEqual(record.state,'uncertain',record.document)
                await service.send_batch(db,[first])
            self.assertEqual(self.writer.await_count,1)

    async def test_bad_leaf_before_send_does_not_reject_or_write_its_valid_sibling_twice(self):
        identifiers, remotes = await self.prepare_pair()
        async def read_batch(*args):
            return {'BIKE-2': copy.deepcopy(remotes['BIKE-2']),
                    'BIKE-10': source.source.SourceError('stock_publication_source_missing', 409)}
        with patch.object(service, 'read_batch', AsyncMock(side_effect=read_batch)) as reader:
            async with self.sessions() as db:
                await service.send_batch(db, identifiers)
            async with self.sessions() as db:
                good, bad = [await db.get(ProductEditorPublication, identifier) for identifier in identifiers]
                self.assertEqual(good.state, 'completed')
                self.assertEqual((bad.state, bad.document['error'], bad.document['failure_stage']),
                    ('rejected', 'stock_publication_source_missing', 'before_write'))
                await service.send_batch(db, identifiers)
        self.writer.assert_awaited_once()
        self.assertEqual(self.writer.await_args.args[1]['code'], 'BIKE-2')
        self.assertEqual(reader.await_count, 2)

    async def test_worker_isolates_preview_failure_and_explicit_recheck_recovers_only_that_target(self):
        from inventory_hub.supplier_availability_types import SupplierAvailabilityRecheckInput
        await self.seed_worker_observation(False)
        async with self.sessions() as db:
            sibling = await self.link_sibling_source(db)
            mapping = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-10'],
                ShopProduct.shop_id == self.shops['biketrek']))
            mapping.external_product_id, mapping.external_variant_id = '11', '23'
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            db.add(SupplierAvailabilityObservation(supplier_id=self.supplier_id, supplier_sku=sibling.supplier_sku,
                feed_id=fact.feed_id, run_id=fact.run_id, available=False, quantity=0, quantity_kind='exact', raw={},
                observed_at=fact.observed_at, expires_at=fact.expires_at))
            await db.commit()
        remotes = {'BIKE-2': self.remote, 'BIKE-10': copy.deepcopy(self.remote)}
        remotes['BIKE-10']['identity'].update(code='BIKE-10', variant_code='BIKE-10', variant_id=23)
        remotes['BIKE-10']['leaf']['code'] = 'BIKE-10'
        broken = True
        async def read_batch(shop, documents, fingerprint):
            return {document['identity']['code']: source.source.SourceError('stock_publication_invalid_response')
                if broken and document['identity']['code'] == 'BIKE-10' else copy.deepcopy(remotes[document['identity']['code']])
                for document in documents}
        async def write(shop, identity, fingerprint, payload):
            leaf = payload['products'][0]['variants'][0]
            self.assertEqual(set(leaf), {'code', 'availability'})
            remotes[identity['code']]['leaf']['availability'] = leaf['availability']
        self.writer.side_effect = write
        with patch.object(service, 'get_session_context', self.transaction), \
                patch.object(service, 'read_batch', AsyncMock(side_effect=read_batch)):
            self.assertTrue(await service.cycle())
            self.assertFalse(await service.cycle(), 'A permanent read failure must not spin automatically')
            self.writer.assert_awaited_once()
            async with self.sessions() as db:
                state = await service.publication_status(db, 'editor-supplier', state='rejected')
                self.assertEqual(state['counts'], {'completed': 1, 'rejected': 1})
                self.assertEqual(state['items'][0]['product_id'], self.products['BIKE-10'])
                self.assertEqual(state['items'][0]['failure_stage'], 'preview_read')
                self.assertTrue(state['items'][0]['recheck_eligible'])
                self.assertIsNone(state['items'][0]['retry_at'])
                queued = await service.request_recheck(db, 'editor-supplier', SupplierAvailabilityRecheckInput(
                    expected_revision=state['settings_revision'], product_ids=[self.products['BIKE-10']]))
                self.assertEqual(queued['queued'], 1)
                await db.commit()
            broken = False
            self.assertTrue(await service.cycle())
            self.assertFalse(await service.cycle())
            self.assertEqual([call.args[1]['code'] for call in self.writer.await_args_list], ['BIKE-2', 'BIKE-10'])
            async with self.sessions() as db:
                self.assertEqual((await service.publication_status(db, 'editor-supplier'))['counts'], {'completed': 2})

    async def test_shared_target_is_rejected_once_and_later_valid_target_still_publishes(self):
        from inventory_hub.supplier_availability_types import SupplierAvailabilityRecheckInput
        await self.seed_worker_observation(False)
        async with self.sessions() as db:
            bad = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-2'],
                ShopProduct.shop_id == self.shops['biketrek']))
            bad.shared_stock, bad.sale_barcodes = True, []
            extra = ShopProduct(product_id=bad.product_id, shop_id=bad.shop_id, external_code='SECOND-SALE',
                external_product_id='99', shared_stock=True, sale_barcodes=[])
            db.add(extra)
            sibling = await self.link_sibling_source(db)
            good = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-10'],
                ShopProduct.shop_id == self.shops['biketrek']))
            good.external_product_id, good.external_variant_id = '11', '23'
            fact = await db.get(SupplierAvailabilityObservation, (self.supplier_id, self.sku))
            db.add(SupplierAvailabilityObservation(supplier_id=self.supplier_id, supplier_sku=sibling.supplier_sku,
                feed_id=fact.feed_id, run_id=fact.run_id, available=False, quantity=0, quantity_kind='exact', raw={},
                observed_at=fact.observed_at, expires_at=fact.expires_at))
            await db.commit()
            bad_id, extra_id = bad.id, extra.id
        self.assertLess(self.products['BIKE-2'], self.products['BIKE-10'])
        remotes = {'BIKE-2': self.remote, 'BIKE-10': copy.deepcopy(self.remote)}
        remotes['BIKE-10']['identity'].update(code='BIKE-10', variant_code='BIKE-10', variant_id=23)
        remotes['BIKE-10']['leaf']['code'] = 'BIKE-10'
        allowed = {'BIKE-10'}
        async def read_batch(shop, documents, fingerprint):
            codes = [document['identity']['code'] for document in documents]
            self.assertTrue(set(codes) <= allowed, 'Unsupported targets must not enter an upstream request')
            return {code: copy.deepcopy(remotes[code]) for code in codes}
        async def write(shop, identity, fingerprint, payload):
            self.assertIn(identity['code'], allowed)
            leaf = payload['products'][0]['variants'][0]
            self.assertEqual(set(leaf), {'code', 'availability'})
            remotes[identity['code']]['leaf']['availability'] = leaf['availability']
        self.writer.side_effect = write
        with patch.object(service, 'get_session_context', self.transaction), \
                patch.object(service, 'read_batch', AsyncMock(side_effect=read_batch)) as reader:
            self.assertTrue(await service.cycle())
            self.writer.assert_awaited_once()
            self.assertEqual(self.writer.await_args.args[1]['code'], 'BIKE-10')
            calls = reader.await_count
            for _ in range(3):
                self.assertFalse(await service.cycle(), 'The two shared mappings must not alternate new failures')
            await self.seed_worker_observation(False, next_run=True)
            self.assertFalse(await service.cycle(), 'A fresh unchanged feed must not repeat a permanent failure')
            async with self.sessions() as db:
                state = await service.publication_status(db, 'editor-supplier', state='rejected')
                self.assertEqual(state['counts'], {'completed': 1, 'rejected': 1})
                failure = state['items'][0]
                self.assertEqual((failure['product_id'], failure['error'], failure['failure_stage']),
                    (self.products['BIKE-2'], 'product_publication_shared_sales', 'local_validation'))
                self.assertTrue(failure['known_prewrite_failure'])
                self.assertIsNone(failure['retry_at'])
                record = await db.get(ProductEditorPublication, failure['publication_id'])
                self.assertEqual(record.document['payload'], {})
                self.assertEqual(len(record.document['delivery_context']['mappings']), 2)
                self.assertEqual(len(list(await db.scalars(select(ProductEditorPublication)))), 2)
                good_delivery = await db.get(SupplierAvailabilityDelivery,
                    (self.products['BIKE-10'], self.shops['biketrek']))
                self.assertNotIn('mappings', good_delivery.desired, 'Ordinary contexts retain their original shape')
                queued = await service.request_recheck(db, 'editor-supplier', SupplierAvailabilityRecheckInput(
                    expected_revision=state['settings_revision'], product_ids=[self.products['BIKE-2']]))
                self.assertEqual(queued['queued'], 1)
                await db.commit()
            self.assertTrue(await service.cycle(), 'An explicit recheck records one fresh local decision')
            self.assertFalse(await service.cycle())
            self.assertEqual(reader.await_count, calls)
            self.writer.assert_awaited_once()
            async with self.sessions() as db:
                self.assertEqual(len(list(await db.scalars(select(ProductEditorPublication)))), 3)
                await db.delete(await db.get(ShopProduct, extra_id))
                bad = await db.get(ShopProduct, bad_id)
                bad.shared_stock, bad.sale_barcodes = False, None
                await db.commit()
            allowed.add('BIKE-2')
            self.assertTrue(await service.cycle(), 'An actual mapping repair changes context without a mass requeue')
            self.assertFalse(await service.cycle())
            self.assertEqual([call.args[1]['code'] for call in self.writer.await_args_list], ['BIKE-10', 'BIKE-2'])
            async with self.sessions() as db:
                self.assertEqual((await service.publication_status(db, 'editor-supplier'))['counts'], {'completed': 2})

    async def test_local_rejection_cannot_replace_an_uncertain_fence_arriving_after_selection(self):
        await self.seed_worker_observation(False)
        async with self.sessions() as db:
            mapping = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-2'],
                ShopProduct.shop_id == self.shops['biketrek']))
            mapping.shared_stock, mapping.sale_barcodes = True, []
            await db.commit()
        identifier, original_detail = str(uuid4()), service.editor.detail
        async def detail_with_new_fence(db, product_id):
            row = await original_detail(db, product_id)
            async with self.sessions() as other:
                other.add(ProductEditorPublication(id=identifier, product_id=product_id,
                    shop_id=self.shops['biketrek'], state='uncertain', document={'workflow': 'another_publisher'}))
                await other.commit()
            return row
        with ExitStack() as stack:
            reader = self.worker_mocks(stack)
            stack.enter_context(patch.object(service.editor, 'detail', AsyncMock(side_effect=detail_with_new_fence)))
            self.assertFalse(await service.cycle())
            reader.assert_not_awaited()
            self.writer.assert_not_awaited()
        async with self.sessions() as db:
            records = list(await db.scalars(select(ProductEditorPublication)))
            self.assertEqual([(row.id, row.state) for row in records], [(identifier, 'uncertain')])
            self.assertIsNone(await db.get(SupplierAvailabilityDelivery,
                (self.products['BIKE-2'], self.shops['biketrek'])))

    async def test_bad_leaf_after_send_keeps_only_its_own_uncertain_fence(self):
        identifiers, remotes = await self.prepare_pair()
        reads = 0
        async def read_batch(*args):
            nonlocal reads
            reads += 1
            values = copy.deepcopy(remotes)
            if reads > 1:
                values['BIKE-10'] = source.source.SourceError('stock_publication_invalid_response')
            return values
        async def write_batch(shop, items, fingerprint):
            for item in items:
                remotes[item['identity']['code']]['leaf']['availability'] = item['availability']
        with patch.object(service, 'read_batch', AsyncMock(side_effect=read_batch)), \
                patch.object(source, 'write_availability_batch_once', AsyncMock(side_effect=write_batch)) as writer:
            async with self.sessions() as db:
                await service.send_batch(db, identifiers)
            async with self.sessions() as db:
                good, bad = [await db.get(ProductEditorPublication, identifier) for identifier in identifiers]
                self.assertEqual(good.state, 'completed')
                self.assertEqual((bad.state, bad.document['failure_stage']), ('uncertain', 'after_write'))
                await service.send_batch(db, identifiers)
            writer.assert_awaited_once()
        self.writer.assert_not_awaited()

    async def test_current_diagnostics_count_all_reasons_and_page_without_remote_or_config_writes(self):
        await self.seed_worker_observation(False)
        now = service.editor.now()
        async with self.sessions() as db:
            for product, state, minutes, error, shop, workflow in [
                ('BIKE-2', 'completed', 8, None, 'biketrek', service.WORKFLOW),
                ('BIKE-2', 'rejected', 7, 'stock_publication_invalid_response', 'biketrek', service.WORKFLOW),
                ('BIKE-10', 'uncertain', 6, 'product_publication_write_unconfirmed', 'biketrek', service.WORKFLOW),
                ('BIKE-10', 'rejected', 5, 'stock_publication_invalid_response', 'biketrek', service.WORKFLOW),
                ('PART-1', 'rejected', 4, 'stock_publication_source_missing', 'biketrek', service.WORKFLOW),
                ('BIKE-2', 'rejected', 3, 'stock_publication_invalid_response', 'xtrek', service.WORKFLOW),
                ('BIKE-2', 'rejected', 2, 'stock_publication_invalid_response', 'biketrek', 'other_workflow')]:
                record = ProductEditorPublication(id=str(uuid4()), product_id=self.products[product], shop_id=self.shops[shop],
                    state=state, created_at=now-timedelta(minutes=minutes), document={
                        'workflow': workflow, 'supplier': 'editor-supplier', 'shop_code': shop, 'error': error})
                db.add(record)
                if state == 'rejected' and workflow == service.WORKFLOW and shop == 'biketrek':
                    await db.flush()
                    db.add(SupplierAvailabilityDelivery(product_id=record.product_id, shop_id=record.shop_id,
                        desired={'supplier': 'editor-supplier'}, publication_id=record.id, state=state))
            await db.commit()
        with patch.object(config_io, 'load_supplier', side_effect=AssertionError('Diagnostic must not write prefix registry')), \
                patch.object(source, 'read_availability_many', AsyncMock(side_effect=AssertionError('No upstream diagnostics'))):
            async with self.sessions() as db:
                result = await service.publication_status(db, 'editor-supplier', limit=1)
                self.assertEqual(result['counts'], {'rejected': 2, 'uncertain': 1})
                self.assertEqual(result['total'], 3)
                self.assertEqual(len(result['items']), 1)
                self.assertTrue(result['items'][0]['known_prewrite_failure'])
                self.assertTrue(result['items'][0]['recheck_eligible'])
                self.assertEqual({row['error']: row['count'] for row in result['errors']}, {
                    'stock_publication_invalid_response': 1, 'stock_publication_source_missing': 1,
                    'product_publication_write_unconfirmed': 1})
                filtered = await service.publication_status(db, 'editor-supplier', state='uncertain')
                self.assertEqual(filtered['total'], 1)
                self.assertFalse(filtered['items'][0]['recheck_eligible'])
                self.assertFalse(filtered['items'][0]['known_prewrite_failure'])
                self.assertEqual(len(list(await db.scalars(select(ProductEditorPublication)))), 7)
                self.assertFalse(db.new or db.dirty or db.deleted)

    async def test_sibling_batch_has_one_write_and_individual_receipts(self):
        async with self.sessions() as db:
            await self.link_sibling_source(db)
            second=await db.get(Product,self.products['BIKE-10'])
            mapping=await db.scalar(select(ShopProduct).where(ShopProduct.product_id==second.id,ShopProduct.shop_id==self.shops['biketrek']))
            mapping.external_product_id='11'
            mapping.external_variant_id='23';await db.commit()
        remotes={'BIKE-2':copy.deepcopy(self.remote),'BIKE-10':copy.deepcopy(self.remote)}
        remotes['BIKE-10']['identity'].update(code='BIKE-10',variant_code='BIKE-10',variant_id=23)
        remotes['BIKE-10']['leaf']['code']='BIKE-10'
        ids=[]
        for code in ('BIKE-2','BIKE-10'):
            async with self.sessions() as db:
                ids.append(await service._prepare_and_send(db,self.products[code],self.shops['biketrek'],
                    'editor-supplier',self.sku if code == 'BIKE-2' else self.sku + '-SIBLING',999,self.policy,self.config,remote=remotes[code],send=False))
        async def read_batch(*args): return copy.deepcopy(remotes)
        async def write_batch(shop,items,fingerprint):
            self.assertEqual(len(items),2)
            async with self.sessions() as check:
                self.assertEqual({(await check.get(ProductEditorPublication,id)).state for id in ids},{'sending'})
            for item in items: remotes[item['identity']['code']]['leaf']['availability']=item['availability']
        with patch.object(service,'read_batch',AsyncMock(side_effect=read_batch)) as reader, patch.object(source,'write_availability_batch_once',AsyncMock(side_effect=write_batch)) as writer:
            async with self.sessions() as db: await service.send_batch(db,ids)
            async with self.sessions() as db:
                self.assertEqual([(await db.get(ProductEditorPublication,id)).state for id in ids],['completed','completed'],
                    [(await db.get(ProductEditorPublication,id)).document.get('error') for id in ids])
            writer.assert_awaited_once();self.assertEqual(reader.await_count,2)
            async with self.sessions() as db:
                self.assertEqual({(await db.get(ProductEditorPublication,id)).state for id in ids},{'completed'})
                await service.send_batch(db,ids)
            writer.assert_awaited_once();self.writer.assert_not_awaited()

    async def test_reviewed_profile_switch_preserves_config_and_rechecks_exact_members(self):
        from inventory_hub.services import supplier_publication_profile as profiles
        from inventory_hub.supplier_availability_types import SupplierPublicationProfileInput
        from inventory_hub.stock_sync_models import StockSyncSettings
        from inventory_hub.db_models import Warehouse

        async with self.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            for file in ('010_stock_publication.sql', '026_stock_delta.sql'):
                await raw.driver_connection.execute((self.sql_root / file).read_text())
        await self.seed_worker_observation(True)
        code, shop = 'editor-supplier', 'biketrek'
        path = config_io.supplier_path(code)
        original = json.loads(path.read_text())
        original['adapter_settings'].pop('availability_publication')
        original['unrelated_field'] = {'kept': 1}
        path.write_text(json.dumps(original))

        async def review():
            async with self.sessions() as db:
                return await profiles.preview(db, code, shop, ['topeak'])

        async def change(view, enabled):
            request = SupplierPublicationProfileInput(shop_code=shop, brands=['TOPEAK'], confirmed=True,
                enabled=enabled, expected_preview=view['preview_token'])
            async with self.sessions() as db:
                return await profiles.configure(db, code, request)

        view = await review()
        self.assertEqual((view['enabled'], view['card_count'], view['variant_count'], view['simple_count'],
                          view['blockers']), (False, 1, 1, 0, []))
        self.assertEqual(json.loads(path.read_text()), original)
        async with self.sessions() as db:
            mapping = await db.scalar(select(ShopProduct).where(ShopProduct.product_id == self.products['BIKE-2'],
                ShopProduct.shop_id == self.shops[shop]))
            mapping.external_variant_id = '23'
            await db.commit()
        with self.assertRaises(profiles.AvailabilityError) as changed_target:
            await change(view, True)
        self.assertEqual(changed_target.exception.code, 'supplier_availability_publication_preview_changed')
        view = await review()
        self.assertEqual(view['variant_count'], 1)
        # An unrelated admin patch after preview must survive the scoped write.
        original['unrelated_field']['kept'] = 2
        path.write_text(json.dumps(original))
        saved = await change(view, True)
        self.assertTrue(saved['enabled'])
        updated = json.loads(path.read_text())
        self.assertEqual(updated['adapter_settings'].pop('availability_publication'), {
            'enabled': True, 'shop_code': 'biketrek', 'brands': ['TOPEAK']})
        self.assertEqual(updated, original)
        archived = [json.loads(version.read_text()) for version in (path.parent / 'config_history').glob('*.json')]
        self.assertEqual(archived, [original])
        with self.assertRaises(profiles.AvailabilityError) as stale:
            await change(view, True)
        self.assertEqual(stale.exception.code, 'supplier_availability_publication_preview_changed')
        # An active overlapping stock authority blocks enabling but still permits disabling.
        async with self.sessions() as db:
            warehouse = await db.scalar(select(Warehouse.id).limit(1))
            db.add(StockSyncSettings(shop_id=self.shops[shop], warehouse_id=warehouse,
                                     authorized=True, enabled=False, supplier_code=code))
            await db.commit()
        blocked = await review()
        self.assertIn('supplier_availability_stock_authority', blocked['blockers'])
        disabled = await change(blocked, False)
        self.assertFalse(disabled['enabled'])
        with self.assertRaises(profiles.AvailabilityError) as conflict:
            await change(disabled, True)
        self.assertEqual(conflict.exception.code, 'supplier_availability_stock_authority')
        self.writer.assert_not_awaited()

    async def test_unmanaged_profile_scope_preservation_and_read_only_one_card(self):
        from inventory_hub.services import supplier_publication_profile as profile
        from inventory_hub.supplier_availability_types import SupplierPublicationProfileInput

        async with self.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            for file in ('010_stock_publication.sql', '026_stock_delta.sql'):
                await raw.driver_connection.execute((self.sql_root / file).read_text())
        reader = await self.unmanaged_fixture(opt_in=False)
        async with self.transaction() as db:
            initial = await profile.preview(db, 'northfinder', 'biketrek', ['NORTHFINDER'])
            self.assertFalse(initial['allow_unmanaged_stock'])
            data = dict(shop_code='biketrek', brands=['NORTHFINDER'], confirmed=True, enabled=True)
            changed = await profile.configure(db, 'northfinder', SupplierPublicationProfileInput(**data,
                allow_unmanaged_stock=True, expected_preview=initial['preview_token']))
            self.assertTrue(changed['enabled'] and changed['allow_unmanaged_stock'])
            self.assertNotEqual(initial['preview_token'], changed['preview_token'])
            preserved = await profile.configure(db, 'northfinder', SupplierPublicationProfileInput(**data,
                expected_preview=changed['preview_token']))
            self.assertTrue(preserved['allow_unmanaged_stock'])
            with self.assertRaisesRegex(profile.AvailabilityError, 'preview_changed'):
                await profile.configure(db, 'northfinder', SupplierPublicationProfileInput(**data,
                    allow_unmanaged_stock=False, expected_preview=initial['preview_token']))
        async with self.transaction() as db:
            with self.assertRaisesRegex(profile.AvailabilityError, 'mapping_missing'):
                await profile.stock_evidence(db, 'northfinder', self.products['BIKE-10'])
            reader.assert_not_awaited()
            proof = await profile.stock_evidence(db, 'northfinder', self.products['BIKE-2'])
            self.assertEqual(proof['identity'], self.remote['identity'])
            self.assertFalse(proof['external_write_enabled'])
            self.assertTrue(proof['unmanaged'])
            self.assertIsNone(proof['stock'])
        error = source.source.SourceError('stock_publication_stock_unknown', 409)
        error.stock_observation = {'variant': 'null', 'parent_availability': 'string', 'other': 'invalid',
                                   'variant_detail': 'private supplier payload'}
        reader.side_effect = None
        reader.return_value = {'BIKE-2': error}
        async with self.transaction() as db:
            proof = await profile.stock_evidence(db, 'northfinder', self.products['BIKE-2'])
            self.assertEqual(proof['error'], 'stock_publication_stock_unknown')
            self.assertEqual(proof['stock_observation'], {'variant': 'null', 'parent_availability': 'string'})
        self.writer.assert_not_awaited()
