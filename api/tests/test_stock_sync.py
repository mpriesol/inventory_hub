"""The regular transport never broadens a leaf payload or retries a PUT."""
import unittest
from unittest.mock import AsyncMock, Mock, patch
from pydantic import ValidationError
from inventory_hub.stock_sync_types import ShopSyncInput, SyncRunInput, SyncResolveInput
from inventory_hub.services import stock_sync_source as source
from inventory_hub.services.stock_sync import matches


class NorthfinderStockPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_physical_and_fresh_supplier_evidence_determine_the_leaf_policy(self):
        from inventory_hub.services import availability_catalog, stock_sync, supplier_availability
        target = {'variant_code': None}
        row = {'product_id': 11, 'errors': [], 'target': target}
        offer = {'supplier': 'northfinder', 'fresh': True}
        with (
            patch.object(stock_sync.stock_projection, 'preview', AsyncMock(return_value={'rows': [row]})),
            patch.object(supplier_availability, 'project', AsyncMock(return_value={11: offer})),
            patch.object(availability_catalog, 'get_product_overrides', AsyncMock(return_value={})),
        ):
            for own, label, visible, expected_label, expected_state in (
                    ('0', 'do 5 dní', True, 'do 5 dní', 'restore'), ('0', 'overíme', True, 'overíme', 'restore'),
                    ('0', 'overíme', False, 'overíme', 'close'), ('0', 'overíme', None, 'overíme', 'keep'),
                    ('3', 'overíme', False, 'SKLADOM', 'restore')):
                with self.subTest(own=own, label=label, visible=visible):
                    row['qty_available'] = own
                    offer.update(label=label, suggested_visibility=visible)
                    _, value = await stock_sync.desired(None, 'biketrek', 'NF-TEST')
                    self.assertEqual((value['stock'], value['availability'], value['supplier_visibility']),
                                     (own, expected_label, expected_state))
                    self.assertEqual('archived_yn' in value, expected_state == 'close')


class StockSyncContractTests(unittest.TestCase):
    def test_northfinder_zero_stale_and_return_restore_only_hub_closed_visibility(self):
        from types import SimpleNamespace
        from inventory_hub.services import stock_delta
        for originally_orderable in (True, False):
            with self.subTest(originally_orderable=originally_orderable):
                observed = {'can_add_to_basket_yn': originally_orderable, 'archived_yn': not originally_orderable}
                cp = SimpleNamespace(metadata_values=stock_delta.metadata(observed), last_observation=dict(observed), local_quantity=0,
                                     native_quantity=0, revision=1)
                state = {'native': '0', 'value': {'stock':'0', 'availability':'overíme', 'can_add_to_basket_yn':False,
                                                  'archived_yn':True, 'supplier_visibility':'close'}}
                close = stock_delta.payload(cp, state, observed)
                self.assertFalse(close['can_add_to_basket_yn'])
                self.assertEqual(close.get('archived_yn'), True if originally_orderable else None)
                cp.metadata_values = stock_delta.snapshot(cp, state, close, observed)['metadata_values']
                self.assertEqual(bool(cp.metadata_values.get('managed_supplier_basket')), originally_orderable)
                state['value'].pop('archived_yn')
                state['value'].update(can_add_to_basket_yn=True, supplier_visibility='keep')
                keep = stock_delta.payload(cp, state)
                self.assertFalse(keep['can_add_to_basket_yn'])
                self.assertNotIn('archived_yn', keep)
                cp.metadata_values = stock_delta.snapshot(cp, state, keep)['metadata_values']
                state['value']['supplier_visibility'] = 'restore'
                restore = stock_delta.payload(cp, state, {'can_add_to_basket_yn':False, 'archived_yn':True})
                self.assertEqual(restore['can_add_to_basket_yn'], originally_orderable)
                self.assertEqual(restore.get('archived_yn'), False if originally_orderable else None)

    def test_activation_does_not_accept_truthy_strings(self):
        base = dict(shop_code='biketrek', expected_revision=0, enabled=False, authorized=False, confirmed=True)
        for field in ('enabled','authorized','confirmed','hub_is_stock_authority','external_stock_writers_disabled','orders_reconciled','native_order_stock_enabled'):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                ShopSyncInput(**{**base, field: 'true'})
        for value in (1, 'true', False):
            with self.assertRaises(ValidationError):
                SyncResolveInput(confirmed=True, external_requests_finished=value)

    def test_manual_scope_is_exact_and_bounded(self):
        for skus in ([], ['A','A'], [' A'], ['A\n'], ['A'] * 101):
            with self.assertRaises(ValidationError):
                SyncRunInput(shop_code='biketrek', confirmed=True, skus=skus)
        self.assertEqual(SyncRunInput(shop_code='xtrek', confirmed=True, skus=['SKU-01']).skus, ['SKU-01'])

    def test_variant_payload_does_not_touch_umbrella_or_siblings(self):
        identity = {'code':'SKU-A','parent_code':'xTrek','variant_code':'SKU-A','product_id':9,'variant_id':8}
        desired = {'stock':'4','availability':'do 7 dní','can_add_to_basket_yn':True}
        client = Mock()
        ack = {'products':[{'code':'xTrek','product_id':9,'updated_yn':True,
                           'variants':[{'code':'SKU-A','variant_id':8,'updated_yn':True}]}]}
        with patch.object(source.transport, '_client', return_value=client), patch.object(source.transport, '_request', return_value=ack) as request:
            source._write('biketrek', identity, desired, 'a'*64)
        self.assertEqual(request.call_args.kwargs['payload'], {'products':[{'code':'xTrek','variants':[
            {'code':'SKU-A','stock':4,'availability':'do 7 dní','can_add_to_basket_yn':True}]}]})
        client.session.close.assert_called_once()

    def test_ambiguous_ack_never_retries(self):
        identity = {'code':'A','parent_code':'A','variant_code':None,'product_id':9,'variant_id':None}
        with patch.object(source.transport,'_client',return_value=Mock()), patch.object(source.transport,'_request',return_value={}) as request:
            with self.assertRaises(source.SourceError) as raised:
                source._write('xtrek',identity,{'stock':'0','availability':'overíme','can_add_to_basket_yn':True},'a'*64)
        self.assertTrue(raised.exception.uncertain)
        request.assert_called_once()

    def test_readback_checks_orderability_and_availability_not_only_stock(self):
        desired = {'stock':'0','availability':'overíme','can_add_to_basket_yn':True}
        self.assertFalse(matches({'stock':'0'},desired))
        self.assertFalse(matches({**desired,'can_add_to_basket_yn':False},desired))
        self.assertTrue(matches({**desired,'identity':{}},desired))

    def test_outgoing_fields_are_whitelisted_and_unknown_stock_is_not_zero(self):
        valid = {'stock':'0','availability':'overíme','can_add_to_basket_yn':True}
        for value in ({**valid,'stock':None},{**valid,'price':1},{**valid,'can_add_to_basket_yn':None}):
            with self.assertRaises(source.SourceError):
                source._fields(value)
