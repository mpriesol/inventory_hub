"""Order collection summaries are operator-visible. Original customer XML stays private."""
import hashlib
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from inventory_hub.database import get_session
from inventory_hub.routers import atomer_order_exports as routes
from inventory_hub.settings import settings


class OrderExportRoutesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(settings, 'AI_CONTENT_ACCESS_TOKEN', SecretStr('x' * 32)))
        app = FastAPI()
        @app.middleware('http')
        async def account(request, call_next):
            role = request.headers.get('x-test-role')
            if role:
                request.state.hub_user = {'role': role, 'id': 8}
                request.state.hub_bearer = True
            return await call_next(request)

        app.include_router(routes.router)
        self.db = object()
        app.dependency_overrides[get_session] = lambda: self.db
        self.client = self.enterContext(TestClient(app))
        self.base = '/atomer-order-exports'
        self.admin = {'x-test-role': 'admin'}
        self.operator = {'x-test-role': 'operator'}
        self.id = uuid4()
        self.run = {'id': str(self.id), 'status': 'queued', 'trigger': 'manual', 'window': 'today',
            'receipt_run_id': None, 'date_from': '2026-11-30', 'date_to': '2026-11-30', 'timezone': 'Europe/Bratislava',
            'created_at': '2026-11-30T05:00:00+00:00', 'started_at': None, 'completed_at': None,
            'order_count': None, 'source_sha256': None, 'download_available': False, 'expires_at': None, 'error': None}
        self.opts = {'enabled': False, 'revision': 0, 'next_run_at': None, 'checkpoint_at': None,
                     'paused_reason': None, 'credentials_configured': False, 'latest_run': None}

    def test_private_settings_writes_and_customer_download_require_admin(self):
        details = self.base + f'/runs/{self.id}/original'
        with patch.object(routes.exports, 'download', AsyncMock()) as download, \
                patch.object(routes.credentials, 'save') as save, \
                patch.object(routes.exports, 'configure', AsyncMock(return_value=self.opts)) as configure:
            for method, url, body in [
                ('GET', details, None), ('PUT', self.base + '/settings', {'enabled': True, 'expected_revision': 0}),
                ('PUT', self.base + '/credentials', {'username': 'some-user', 'password': 'private-value'}),
            ]:
                for role, code in (({}, 401), (self.operator, 403)):
                    with self.subTest(method=method, url=url, code=code):
                        response = self.client.request(method, url, json=body, headers=role)
                        self.assertEqual(response.status_code, code)
                        self.assertEqual(response.headers['cache-control'], 'no-store')
            save.assert_not_called()
            download.assert_not_awaited()
            configure.assert_not_awaited()
            ok = self.client.put(self.base + '/settings', json={'enabled': False, 'expected_revision': 2}, headers=self.admin)
            self.assertEqual(ok.status_code, 200)
            configure.assert_awaited_once_with(self.db, enabled=False, expected_revision=2, actor='user:8')

    def test_validation_and_credential_status_never_echo_login(self):
        url = self.base + '/credentials'
        with patch.object(routes.credentials, 'save', return_value={'configured': True, 'username': 'sensitive-name'}) as save:
            body = {'username': 'sensitive-name', 'password': 'sensitive-value'}
            for invalid in ({**body, 'extra': 'sensitive-value'}, {**body, 'password': 'x' * 501},
                            {**body, 'username': 'sensitive-name\n'}):
                response = self.client.put(url, json=invalid, headers=self.admin)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()['detail']['code'], 'atomer_order_request_invalid')
                self.assertNotIn('sensitive', response.text)
            response = self.client.put(url, content=iter([b'{' + b'x' * 8000, b'x' * 11000]), headers={
                **self.admin, 'Content-Type': 'application/json'})
            self.assertEqual(response.status_code, 413)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            save.assert_not_called()
            self.assertEqual(self.client.put(url, json=body, headers=self.admin).json(), {'configured': True})
            save.assert_called_once()

    def test_receipt_run_and_window_validation_precedes_queue_and_replays_same_request(self):
        url = self.base + '/runs'
        body = {'request_id': str(self.id), 'trigger': 'manual', 'window': 'since_checkpoint'}
        receipt = uuid4()
        with patch.object(routes.exports, 'enqueue', AsyncMock(return_value=self.run)) as enqueue:
            for invalid in ({**body, 'trigger': 'daily'}, {**body, 'trigger': 'before_import', 'window': 'today'},
                            {**body, 'receipt_run_id': str(receipt)}, {**body, 'window': 'all'},
                            {**body, 'trigger': 'after_import', 'window': 'today', 'receipt_run_id': str(receipt)}):
                self.assertEqual(self.client.post(url, json=invalid, headers=self.operator).status_code, 422)
            enqueue.assert_not_awaited()
            body.update(trigger='after_import', receipt_run_id=str(receipt))
            for _ in range(2):
                response = self.client.post(url, json=body, headers=self.operator)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(response.json()['id'], str(self.id))
                self.assertEqual(enqueue.call_args.kwargs, dict(request_id=self.id, trigger='after_import',
                    window='since_checkpoint', receipt_run_id=receipt, actor='user:8'))

    def test_summaries_filter_private_fields_and_original_forces_attachment(self):
        original = b'<orders><order id="synthetic-private"/></orders>'
        checksum = hashlib.sha256(original).hexdigest()
        raw = {**self.run, 'customer_name': 'sensitive-name', 'xml': original}
        with patch.object(routes.exports, 'options', AsyncMock(return_value={**self.opts, 'latest_run': raw,
                'password': 'sensitive-name'})), patch.object(routes.exports, 'list_runs', AsyncMock(return_value={'items':[raw]})), \
                patch.object(routes.exports, 'get_run', AsyncMock(return_value=raw)), \
                patch.object(routes.exports, 'download', AsyncMock(return_value=(original, 'bad\r\nHeader.xml', checksum))) as download:
            for endpoint in ('settings', 'runs', f'runs/{self.id}'):
                with self.subTest(endpoint=endpoint):
                    response = self.client.get(self.base + '/' + endpoint, headers=self.operator)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn('sensitive', response.text)
                    self.assertNotIn('synthetic-private', response.text)
                    self.assertEqual(response.headers['cache-control'], 'no-store')
            response = self.client.get(self.base + f'/runs/{self.id}/original', headers=self.admin)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, original)
            self.assertEqual(response.headers['content-type'], 'application/xml')
            self.assertEqual(response.headers['content-disposition'], f'attachment; filename="atomer-orders-{self.id}.xml"')
            self.assertEqual(response.headers['x-content-sha256'], checksum)
            self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
            self.assertEqual(response.headers['cache-control'], 'no-store')
            download.assert_awaited_once_with(self.db, self.id)

    def test_operator_view_is_paged_and_filters_receipt_history_before_limit(self):
        receipt = uuid4()
        page = {'run_id': str(self.id), 'source_sha256': 'a'*64, 'source_total': 2, 'matched_total': 1,
                'issue_count': 0, 'complete': True, 'offset': 0, 'limit': 1, 'items': [{
                    'order_number': '151', 'state': 'OK', 'line_ref': 1, 'code': 'a', 'ean': None, 'quantity': '1',
                    'issues': [], 'address': 'private-street'}]}
        url = self.base + f'/runs/{self.id}/items'
        with patch.object(routes.atomer_order_items, 'page', AsyncMock(return_value=page)) as read, \
                patch.object(routes.exports, 'list_runs', AsyncMock(return_value={'items':[]})) as history:
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url, params={'limit': 201}, headers=self.operator).status_code, 422)
            self.assertEqual(self.client.get(url, params={'code': 'a'*101}, headers=self.operator).status_code, 422)
            read.assert_not_awaited()
            response = self.client.get(url + '?code=a&code=b&order_number=151&limit=1', headers=self.operator)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertNotIn('private-street', response.text)
            read.assert_awaited_once_with(self.db, self.id, codes=['a','b'], offset=0, limit=1, order_number='151')
            response = self.client.get(self.base + '/runs', params={'receipt_run_id': str(receipt)}, headers=self.operator)
            self.assertEqual(response.status_code, 200)
            history.assert_awaited_once_with(self.db, receipt_run_id=receipt)

    def test_private_comparison_uses_only_the_after_run_and_exposes_public_evidence(self):
        from inventory_hub.services import atomer_order_comparison
        before, receipt = uuid4(), uuid4()
        page = {'after_run_id': self.id, 'before_run_id': before, 'receipt_run_id': receipt,
                'offset': 0, 'limit': 1, 'total': 1, 'counts': {'quantity_changed': 1}, 'items': [{
                    'kind': 'quantity_changed', 'order_number': '33', 'code':'TEST', 'ean':None,
                    'before_quantity':'1', 'after_quantity':'2', 'before_state':'OK', 'after_state':'OK',
                    'reason':None, 'customer':'private-customer'}]}
        url = self.base + f'/runs/{self.id}/comparison'
        with patch.object(atomer_order_comparison, 'page', AsyncMock(return_value=page)) as compare:
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url + '?limit=101', headers=self.operator).status_code, 422)
            compare.assert_not_awaited()
            response = self.client.get(url + '?limit=1', headers=self.operator)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('private-customer', response.text)
            self.assertEqual(response.json()['before_run_id'], str(before))
            self.assertEqual(response.headers['cache-control'], 'no-store')
            compare.assert_awaited_once_with(self.db, self.id, offset=0, limit=1)

    def test_service_error_propagates_only_its_typed_code(self):
        with patch.object(routes.exports, 'get_run', AsyncMock(side_effect=routes.exports.OrderExportError(
                'atomer_orders_not_found', 404))):
            response = self.client.get(self.base + f'/runs/{self.id}', headers=self.operator)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()['detail']['code'], 'atomer_orders_not_found')
            self.assertEqual(response.headers['cache-control'], 'no-store')
