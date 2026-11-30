"""Manual reconciliation reads evidence from each order without customer or price fields."""
import hashlib
import json
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from inventory_hub.services import atomer_order_items as items


def order(number, children, state='<STATUS> Prijatá </STATUS>'):
    return (f'<ORDER><ORDER_NUMBER>{number}</ORDER_NUMBER>{state}<EMAIL>private-customer</EMAIL>'
            f'<ITEMS>{children}</ITEMS></ORDER>')


def line(code, qty, extra=''):
    return (f'<ITEM><ID>{code}</ID><COUNT>{qty}</COUNT><NAME>private-product-name</NAME>'
            f'<PRICE_VAT>private-price</PRICE_VAT>{extra}</ITEM>')


def source(*orders):
    return ('<ORDERS>' + ''.join(orders) + '</ORDERS>').encode()


class OrderItemsTests(unittest.TestCase):
    def test_exact_codes_duplicate_lines_decimal_positions_and_global_pagination(self):
        content = source(order(' 101 ', line(' 001 ', ' 1,250 ', '<EAN_CODE> 0123456789012 </EAN_CODE>')
                              + line('001', '2.50', '<EAN_CODE/>') + line('Case', '0.125')),
                         order(102, line('001', '1') + line('case', '2')))
        page = items.page_from_original(content, 2, set(), 0, 10)
        self.assertTrue(page['complete'])
        self.assertEqual((page['source_total'], page['matched_total'], page['issue_count']), (5, 5, 2))
        self.assertEqual([(r['order_number'], r['line_ref'], r['quantity']) for r in page['items']],
                         [('101', 1, '1.25'), ('101', 2, '2.5'), ('101', 3, '0.125'), ('102', 1, '1'), ('102', 2, '2')])
        self.assertEqual([r['issues'] for r in page['items']], [['repeated_code'], ['repeated_code'], [], [], []])
        self.assertEqual((page['items'][0]['ean'], page['items'][1]['ean']), ('0123456789012', None))
        self.assertEqual(page['items'][0]['state'], 'Prijatá')
        self.assertNotIn('private-', json.dumps(page))
        filtered = items.page_from_original(content, 2, {'001'}, 1, 1)
        self.assertEqual((filtered['source_total'], filtered['matched_total'], len(filtered['items'])), (5, 3, 1))
        self.assertEqual(filtered['items'][0], page['items'][1])
        self.assertEqual(items.page_from_original(content, 2, {'case'}, 0, 50)['matched_total'], 1)
        exact_order = items.page_from_original(content, 2, {'001'}, 0, 10, order_number='102')
        self.assertEqual([(row['order_number'], row['quantity']) for row in exact_order['items']], [('102', '1')])
        self.assertEqual(items.page_from_original(content, 2, set(), 0, 50, order_number='100')['matched_total'], 0)

    def test_ambiguous_or_missing_values_are_reported_even_if_filtered_out(self):
        content = source(order(11, line('A', '0', '<ID>B</ID><EAN_CODE>private-malformed</EAN_CODE>') +
                              line('B', '1 000') + '<ADJUSTMENT/>', '<STATUS>OK</STATUS><STATUS>Other</STATUS>'),
                         order(12, ''), order(13, line('C','1.000')))
        full = items.page_from_original(content, 3, set(), 0, 20)
        first = full['items'][0]
        self.assertEqual((first['code'], first['quantity'], first['ean'], first['state']), (None,None,None,None))
        self.assertEqual(set(first['issues']), {'code_invalid', 'quantity_invalid', 'ean_invalid','order_state_invalid'})
        self.assertIn('quantity_invalid', full['items'][1]['issues'])
        self.assertIn('items_invalid', full['items'][2]['issues'])
        self.assertIsNone(full['items'][3]['line_ref'])
        filtered = items.page_from_original(content, 3, {'C'}, 0, 2)
        self.assertEqual(filtered['items'][0]['quantity'], '1')
        self.assertFalse(filtered['complete'])
        self.assertEqual(filtered['issue_count'], 4)
        self.assertNotIn('private-', json.dumps(full))

    def test_printed_barcode_never_becomes_evidence_without_hub_checksum(self):
        content = source(order(1, line('A', '1', '<EAN_CODE>0123456789013</EAN_CODE>') +
                               line('B', '1', '<EAN_CODE>0000000000000</EAN_CODE>')))
        page = items.page_from_original(content, 1, set(), 0, 10)
        self.assertFalse(page['complete'])
        for row in page['items']:
            self.assertIsNone(row['ean'])
            self.assertEqual(row['issues'], ['ean_invalid'])

    def test_duplicate_order_numbers_and_metadata_mismatch_never_imply_complete(self):
        with self.assertRaises(items.exports.OrderExportError):
            items.page_from_original(source(order(1, ''), order(1, '')), 2, set(), 0, 50)
        with self.assertRaises(items.exports.OrderExportError):
            items.page_from_original(source(order(1, '')), 2, set(), 0, 50)


class RetainedOrderItemsTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_verified_empty_export_accepts_missing_xml(self):
        run_id = uuid4()
        read = AsyncMock(return_value={'source_sha256': None, 'status': 'completed', 'order_count': 0})
        with patch.object(items.exports,'get_run',read), patch.object(items.exports,'download',AsyncMock()) as download:
            empty = await items.page(None, run_id, codes=[], offset=0, limit=50)
            self.assertTrue(empty['complete'])
            self.assertEqual(empty['items'], [])
            self.assertIsNone(empty['source_sha256'])
            download.assert_not_awaited()
            read.return_value['status'] = 'fetching'
            with self.assertRaises(items.exports.OrderExportError) as error:
                await items.page(None, run_id, codes=[], offset=0, limit=50)
            self.assertEqual(error.exception.code, 'atomer_orders_items_not_ready')
            read.return_value.update(status='completed', source_sha256='a'*64, order_count=1)
            download.side_effect = items.exports.OrderExportError('atomer_orders_original_unavailable', 410)
            with self.assertRaises(items.exports.OrderExportError) as gone:
                await items.page(None, run_id, codes=[], offset=0, limit=50)
            self.assertEqual(gone.exception.status, 410)

    async def test_items_bound_to_one_retained_copy(self):
        content = source(order(123, line('A', '1')))
        run_id = uuid4()
        sha = hashlib.sha256(content).hexdigest()
        with patch.object(items.exports, 'get_run', AsyncMock(return_value={'source_sha256':sha, 'status':'completed','order_count':1})), \
                patch.object(items.exports, 'download', AsyncMock(return_value=(content, '', sha))):
            result = await items.page(None, run_id, codes=['A'], offset=0, limit=10)
        self.assertEqual((result['run_id'], result['source_sha256'], result['items'][0]['order_number']), (run_id, sha, '123'))
