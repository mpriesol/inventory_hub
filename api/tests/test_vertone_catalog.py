"""Synthetic Vertone SK catalog and independent supplier availability."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from sqlalchemy import func, select

import test_catalog_db as fixture
from inventory_hub import config_io
from inventory_hub.db_models import Product, SupplierProduct
from inventory_hub.db_models_ext import ProductSupplySource
from inventory_hub.services import catalog, feed_mapping, supplier_availability as service
from inventory_hub.services import supplier_availability_source as source
from inventory_hub.services.catalog_merchandising import _listing_label
from inventory_hub.services.supplier_catalog_coverage import catalog_coverage
from inventory_hub.services.supplier_readiness_detail import Breakdown

CFG = {'product_code_prefix': 'VRT-', 'feeds': {'sources': {'products': {}, 'stock': {'type': 'stock'}}}}


def row(code, ean, count='1', *, listing=True):
    fields = (f'<code>{code}</code><EAN>{ean}</EAN><onStock>{count}</onStock>'
              '<onStockSuppliers>99</onStockSuppliers>')
    if listing:
        fields += ('<name>Example</name><brand>Demo</brand><NC currency="EUR">12,35</NC>'
                   '<MOC_bez_DPH currency="EUR">1 000,50</MOC_bez_DPH><vatRate>19</vatRate>'
                   '<parameters><parameter name="Size">S</parameter></parameters>'
                   '<images><image>https://example.org/a.jpg</image></images>')
    return '<stockitem>' + fields + '</stockitem>'


def write(path, *items):
    path.write_text('<stock>' + ''.join(items) + '</stock>')


class VertoneTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'feed.xml'
        self.parser = catalog.PARSERS[catalog.source_config('vertone', CFG, 'products')[1]]

    def test_exact_identity_currency_tax_and_separate_stock(self):
        write(self.path, row('X_001', '036000291452'), row('002', '4006381333931', ''))
        items = self.parser(self.path, 'vertone', CFG)
        product, raw = items[0]
        self.assertEqual((product.code, product.shop_code, product.eans), ('X_001', 'VRT-X_001', ['036000291452']))
        self.assertIsNone(product.manufacturer_code)
        self.assertIsNone(product.group_code)
        self.assertEqual(product.prices.purchase_net, Decimal('12.35'))
        self.assertEqual(product.prices.retail_gross, Decimal('1190.60'))
        self.assertEqual(product.parameters[0].value, 'S')
        self.assertEqual(product.images, ['https://example.org/a.jpg'])
        self.assertEqual(raw['fields']['onStockSuppliers'], ['99'])
        self.assertEqual(product.supplier_stock, 1)
        self.assertIsNone(items[1][0].supplier_stock)
        self.assertEqual(feed_mapping.native_record_paths(self.parser), ['stock/stockitem'])

    def test_duplicates_bad_gtin_and_incomplete_rows(self):
        write(self.path, row('x', '036000291452'), row('y', '0036000291452'), row('z', '4006381333931'),
              row('Z', '5901234123457'), row('a', ''), row('b', '4000000000007'), row('ok', '00012348'))
        records = self.parser(self.path, 'vertone', CFG)
        self.assertEqual([x.code for x, _ in records], ['ok'])
        self.assertEqual(records.excluded, {'duplicate': 4, 'missing': 1, 'invalid': 1})

    def test_unknown_currency_shape_and_doctype(self):
        data = row('1', '00012348')
        for change in (data.replace('EUR', 'CZK'), data.replace('</code>', '</code><code>x</code>'),
                       row('1', '00012348', listing=False), row('2', '')):
            write(self.path, change)
            with self.assertRaises(ValueError):
                self.parser(self.path, 'vertone', CFG)
        self.path.write_text('<!DOCTYPE stock><stock>' + data + '</stock>')
        with self.assertRaises(ValueError):
            self.parser(self.path, 'vertone', CFG)

    def test_only_internal_stock_counts_and_single_unit_requires_verification(self):
        write(self.path, row('1', '00012348', '0', listing=False), row('2', '4006381333931', '', listing=False),
              row('3', '5901234123457', '-1', listing=False))
        records = source.parse(self.path, 'vertone', CFG, 'stock', 'vertone')
        self.assertEqual([r.quantity for r in records], [0])
        self.assertEqual((records.report()['unknown'], records.report()['rejected']), (1, 1))
        now = datetime.now(timezone.utc)
        policy = {'orderable': 'ready', 'unknown': 'check', 'unavailable': 'off'}
        for qty, label in ((0, 'check'), (1, 'check'), (2, 'ready')):
            item = SimpleNamespace(supplier='vertone', supplier_stock=qty, supplier_stock_min=None,
                                   supplier_external_available=True, supplier_available=qty > 0)
            self.assertEqual(_listing_label(item, policy, now), label)
            fact = SimpleNamespace(quantity=qty, quantity_kind='exact', available=qty > 0,
                                   observed_at=now, expires_at=now + timedelta(seconds=60))
            projected = service.project_observation(fact, 'ready', 'vertone', now, unknown_label='check')
            self.assertEqual(projected['label'], label)
            self.assertEqual(projected.get('stock_rule'), 'verify' if qty < 2 else None)
            self.assertNotIn('suggested_visibility', projected)


@unittest.skipUnless(fixture.TEST_URL, 'Dedicated localhost *_catalog_test database required')
class VertoneDatabaseTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.CatalogDatabaseTests.asyncSetUp
    asyncTearDown = fixture.CatalogDatabaseTests.asyncTearDown
    write_feed = fixture.CatalogDatabaseTests.write_feed

    async def test_repeat_and_match_stock_by_code_and_gtin(self):
        config = config_io.supplier_path('vertone')
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({'name': 'Vertone', 'feeds': {'sources': {
            'products': {'mode': 'local', 'local_path': str(self.feed)}}}}))
        write(self.feed, row('001', '036000291452'), row('002', '4006381333931'), row('003', ''))
        async with self.sessions() as db:
            for new in (2, 0):
                result = await catalog.refresh_catalog(db, 'vertone')
                self.assertEqual((result['items'], result['new']), (2, new))
                await db.commit()
            detail = Breakdown()
            coverage = (await catalog_coverage(db, {'vertone'}, detail=detail))['vertone']
            await detail.preview_feed(db, 'vertone', coverage)
            self.assertEqual(coverage['feed']['excluded'], {'missing': 1})
            self.assertEqual(coverage['feed']['missing'], 2)
            supplier = await db.scalar(select(SupplierProduct.supplier_id).where(SupplierProduct.supplier_sku == '001'))
            write(self.feed, row('001', '0036000291452', listing=False), row('002', '5901234123457', listing=False),
                  row('999', '00012348', listing=False))
            seen = source.parse(self.feed, 'vertone', CFG, 'stock', 'vertone')
            ok = await service._vertone_catalog_matches(db, supplier, seen)
            self.assertEqual([x.sku for x in ok], ['001'])
            self.assertEqual((ok.total, ok.report()['rejected']), (3, 2))
            self.assertEqual(await db.scalar(select(func.count()).select_from(ProductSupplySource)), 0)
            self.assertEqual(await db.scalar(select(func.count()).select_from(Product)), 0)
