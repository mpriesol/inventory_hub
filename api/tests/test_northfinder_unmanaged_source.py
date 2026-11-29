"""Explicit empty-stock evidence is limited to authenticated Northfinder shop-variant reads."""
import copy
from datetime import timedelta
import unittest
from unittest.mock import Mock, patch

from inventory_hub.services import product_publication_source as transport, supplier_availability_publication as publisher


def envelope(name, rows):
    return {name: rows, 'current_page': 1, 'current_page_items': len(rows),
            'number_of_items': len(rows), 'number_of_pages': int(bool(rows))}


class ScopedReaderTests(unittest.TestCase):
    def setUp(self):
        self.targets = [{'code': 'NF-V1', 'variant_code': 'NF-V1', 'parent_code': 'NF-P', 'product_id': 28, 'variant_id': 73},
                        {'code': 'NF-V2', 'variant_code': 'NF-V2', 'parent_code': 'NF-P', 'product_id': 28, 'variant_id': 74}]
        self.short = [{'code': t['code'], 'product_code': t['parent_code'], 'product_id': t['product_id'],
                       'variant_id': t['variant_id'], 'stock': None, 'availability': 'overíme', 'can_add_to_basket_yn': True}
                      for t in self.targets]
        self.parent = {'code': 'NF-P', 'product_id': 28, 'stock': '', 'availability': None, 'variants': copy.deepcopy(self.short)}
        self.calls = []

    def read(self, shop='biketrek', allowed=True):
        def request(client, method, path, *, params):
            self.assertEqual(method, 'get')
            self.calls.append((path, params))
            if path == 'products/variants':
                return envelope('variants', self.short)
            self.assertEqual((path,params['codes'],params['variants_yn']), ('products','NF-P','true'))
            return envelope('products', [self.parent])
        with patch.object(transport.source, '_client', return_value=Mock()), patch.object(transport.source, '_request', request):
            return transport._read_availability_many(shop,self.targets,'f'*64, allow_unmanaged_stock=allowed)

    def test_grouped_repeated_parent_corroborates_explicit_upper_and_lower_absence(self):
        del self.short[0]['stock']
        del self.parent['variants'][1]['stock']
        remote = self.read()
        self.assertEqual(len(self.calls),2)
        states = remote['NF-V1']['stock_observation']
        self.assertEqual((states['parent'],states['variant_detail'],states['variant']), ('empty_string','null','omitted'))
        self.assertEqual((states['variant_basket'],states['parent_availability']), ('boolean','null'))
        self.assertEqual(remote['NF-V2']['stock_observation']['variant_detail'],'omitted')
        for code, value in remote.items():
            self.assertEqual(value['identity']['code'], code)
            self.assertIsNone(value['leaf']['stock'])
            fields = transport.field_values(value, ['availability'], None)
            self.assertIsNone(fields['remote_stock'])
            self.assertTrue(fields['can_add_to_basket_yn'])
        for protected, allowed in [('biketrek',False),('xtrek',True)]:
            self.calls.clear()
            self.assertEqual(self.read(protected,allowed)['NF-V1'].code,'stock_publication_stock_unknown')
            self.assertEqual(len(self.calls),1)

    def test_numeric_rows_stay_on_existing_reader_and_missing_rows_never_qualify(self):
        self.short[0]['stock'] = 1
        self.short.pop(1)
        result = self.read()
        self.assertEqual(result['NF-V1']['leaf']['stock'],'1')
        self.assertNotIn('unmanaged_stock', result['NF-V1'])
        self.assertEqual(result['NF-V2'].code,'stock_publication_source_missing')
        self.assertEqual(len(self.calls),1)

    def test_explicit_inheritance_needs_a_boolean_parent_and_both_matching_variant_reads(self):
        key = 'can_add_to_basket_yn'
        self.short[0][key] = self.parent['variants'][0][key] = None
        for parent_value in (True, False):
            self.parent[key] = parent_value
            remote = self.read()['NF-V1']
            self.assertIsNone(remote['leaf'][key])
            snapshot = transport.field_values(remote, ['availability', key], None, track_parent_basket=True)
            self.assertIsNone(snapshot[key])
            self.assertIs(snapshot['parent_basket'], parent_value)
            self.assertIs(snapshot['effective_basket'], parent_value)
        for parent_value in (None, '', 0, 'true'):
            self.parent[key] = parent_value
            self.assertEqual(self.read()['NF-V1'].code, 'supplier_availability_remote_visibility_unknown')
        self.parent[key] = True
        del self.short[0][key]
        self.assertEqual(self.read()['NF-V1'].code, 'supplier_availability_remote_visibility_unknown')
        self.short[0][key] = None
        del self.parent['variants'][0][key]
        self.assertEqual(self.read()['NF-V1'].code, 'supplier_availability_remote_visibility_unknown')

    def test_grouped_restore_uses_json_null_only_with_a_variant_restoration_receipt(self):
        key = 'can_add_to_basket_yn'
        items = [dict(identity=self.targets[0], availability='do 5 dní', restore_inherited_basket=True,
                      can_add_to_basket_yn=None), dict(identity=self.targets[1], availability='overíme')]
        payload, _ = transport._availability_batch(items)
        self.assertEqual(payload, {'products': [{'code': 'NF-P', 'variants': [
            {'code': 'NF-V1', 'availability': 'do 5 dní', key: None}, {'code': 'NF-V2', 'availability': 'overíme'}]}]})
        del items[0]['restore_inherited_basket']
        with self.assertRaises(transport.source.SourceError):
            transport._availability_batch(items)
        invalid_simple = {'identity': {'code': 'S', 'parent_code': 'S', 'variant_code': None, 'product_id': 29,
                                       'variant_id': None}, 'availability': 'overíme', 'archived_yn': None,
                          'restore_inherited_basket': True}
        with self.assertRaises(transport.source.SourceError):
            transport._availability_batch([invalid_simple])

    def test_two_missing_stock_keys_are_not_evidence(self):
        del self.short[0]['stock']
        del self.parent['variants'][0]['stock']
        self.assertEqual(self.read()['NF-V1'].code,'supplier_availability_unmanaged_fields_missing')
        self.parent.pop('stock')
        error = self.read()['NF-V2']
        self.assertEqual(error.code,'supplier_availability_unmanaged_fields_missing')
        self.assertEqual((error.stock_observation['parent'],error.stock_observation['variant_basket']), ('omitted','boolean'))

    def test_numbers_malformed_responses_parent_stock_and_contradictory_identity_fail_closed(self):
        cases=[('native positive',lambda: self.parent.__setitem__('stock',3),'supplier_availability_parent_stock_set'),
               ('native zero',lambda: self.parent.__setitem__('stock',0),'supplier_availability_parent_stock_set'),
               ('bad short value',lambda: self.short[0].__setitem__('stock','unknown'),'stock_publication_stock_unknown'),
               ('contradictory qty',lambda: self.parent['variants'][0].__setitem__('stock',2),'supplier_availability_unmanaged_stock_conflict'),
               ('different native ID',lambda: self.parent['variants'][0].__setitem__('variant_id',75),'stock_publication_identity_changed'),
               ('duplicate ID',lambda: self.parent['variants'].append(dict(self.parent['variants'][0],code='another')),'stock_publication_identity_changed'),
               ('parent mismatch',lambda: self.parent.__setitem__('product_id',32),'stock_publication_identity_changed'),
               ('mixed source label',lambda: self.parent['variants'][0].__setitem__('availability',None),'product_publication_remote_changed'),
               ('unknown basket',lambda: self.parent['variants'][0].__setitem__('can_add_to_basket_yn',None),'supplier_availability_remote_visibility_unknown'),
               ('parent SKLADOM',lambda: self.parent.__setitem__('availability','SKLADOM'),'supplier_availability_parent_skladom')]
        for name, change, expected in cases:
            with self.subTest(name=name):
                self.setUp()
                change()
                self.assertEqual(self.read()['NF-V1'].code,expected)

    def test_unset_leaf_label_is_evidence_only_when_explicitly_reported(self):
        for leaf in (self.short[0],self.parent['variants'][0]):
            leaf['availability']=None
        self.assertIsNone(self.read()['NF-V1']['leaf']['availability'])
        self.parent['availability']='SKLADOM'
        self.assertEqual(self.read()['NF-V1']['leaf']['availability'],'SKLADOM')
        for leaf in (self.short[0],self.parent['variants'][0]):
            del leaf['availability']
        self.assertEqual(self.read()['NF-V1'].code,'supplier_availability_unmanaged_fields_missing')

    def test_one_plus_does_not_certify_one_piece(self):
        observed = dict(fresh=True, available=True, expires_at='2026-11-30T14:00:00+00:00',
                        suggested_visibility=True, stock_rule='single', quantity_kind='minimum', quantity='1')
        self.assertIsNone(publisher.unmanaged_feed_band(observed))
        self.assertEqual(publisher.unmanaged_feed_band({**observed,'quantity_kind':'exact'}),'single')
        self.assertEqual(publisher.unmanaged_feed_band({**observed,'quantity':'2','stock_rule':None}),'many')

    def test_expired_source_at_send_preserves_label_and_checkout(self):
        remote=self.read()['NF-V1']
        doc={'supplier_available':True,'allow_unmanaged_stock':True,'unmanaged_feed_band':'many',
             'unmanaged_feed_expires_at':(publisher.editor.now()-timedelta(seconds=1)).isoformat()}
        with self.assertRaisesRegex(transport.source.SourceError,'unmanaged_feed_unverified'):
            publisher.publication_label(remote,doc,{'orderable':'do 5 dní'})
        remote['leaf']['availability']='SKLADOM'
        self.assertEqual(publisher.publication_label(remote,doc,{'orderable':'do 5 dní'}),'SKLADOM')
