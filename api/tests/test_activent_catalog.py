"""Activent XML identities and the read-only feed-to-Hub preview."""
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from sqlalchemy import func, select

import test_catalog_db as fixture
from inventory_hub import config_io
from inventory_hub.db_models import Product, IdentifierType, ProductIdentifier, SupplierProduct
from inventory_hub.db_models_ext import ProductSupplySource
from inventory_hub.feed_mapping_types import MappingDefinition
from inventory_hub.services import catalog, feed_mapping, supplier_availability_source as availability
from inventory_hub.services.supplier_catalog_coverage import catalog_coverage
from inventory_hub.services.supplier_readiness_detail import Breakdown, gap_page

SUPPLIER = "activent-365"
CFG = {"feeds": {"sources": {"products": {"type": "products"}}}}


def entry(ean, *, count="2", name="Demo", brand="3f-vision", variant="M--Green"):
    return (f"<entry><Produkt>{name}</Produkt><Popis>{name} &lt;varianta&gt;</Popis>"
            f"<u_brand>{brand}</u_brand><extra_EAN_Varianta>{variant}</extra_EAN_Varianta>"
            f"<extra_EAN_EAN>{ean}</extra_EAN_EAN><availability>{count}</availability>"
            "<availability7d>50</availability7d><sk_voc_eur>12,35</sk_voc_eur>"
            "<extra_pricelist_MOC>1250</extra_pricelist_MOC></entry>")


class ActiventTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "items.xml"
        self.parser = catalog.PARSERS[catalog.source_config(SUPPLIER, CFG, "products")[1]]

    def parse(self, *rows):
        self.path.write_text("<feed>" + "".join(rows) + "</feed>")
        return self.parser(self.path, SUPPLIER, CFG)

    def test_validate_whole_gtin_and_keep_empty_zero_and_future_separate(self):
        rows = self.parse(entry("00012348", count="0"), entry("5901234123457", count=""),
                          entry("4006381333931", count="many"), entry("036000291452"))
        self.assertEqual(len(rows), 4)
        first, raw = rows[0]
        self.assertEqual((first.code, first.eans, first.brand), ("00012348", ["00012348"], "3F Vision"))
        self.assertEqual(first.variant_attributes[0].value, "M--Green")
        self.assertEqual((first.supplier_available, first.supplier_stock), (False, Decimal(0)))
        self.assertIsNone(first.group_code)
        self.assertIsNone(first.manufacturer_code)
        self.assertIsNone(first.prices.purchase_net)
        self.assertIsNone(first.prices.retail_gross)
        self.assertIn("sk_voc_eur", raw["xml"])
        self.assertEqual(raw["fields"]["availability7d"], ["50"])
        self.assertIsNone(rows[1][0].supplier_available)
        self.assertIsNone(rows[2][0].supplier_stock)
        self.assertEqual(feed_mapping.native_record_paths(self.parser), ["feed/entry"])
        observed = availability.parse(self.path, SUPPLIER, CFG, "products", SUPPLIER)
        self.assertEqual([row.quantity for row in observed], [0, 2])
        self.assertEqual((observed.report()["rejected"], observed.report()["unknown"]), (1, 1))

    def test_skip_both_duplicate_rows_and_do_not_promote_bad_or_missing_codes(self):
        rows = self.parse(entry("5901234123457"), entry("036000291452"), entry("0036000291452", count="0"),
                          entry("4006381333932"), entry(""), entry("5901234123457,4006381333931"))
        self.assertEqual([p.code for p, _ in rows], ["5901234123457"])
        self.assertEqual(rows.excluded, {"duplicate": 2, "invalid": 2, "missing": 1})
        observed = availability.parse(self.path, SUPPLIER, CFG, "products", SUPPLIER)
        self.assertEqual((len(observed), observed.total), (1, 6))
        mapped = feed_mapping.parse_mapped(self.path, SUPPLIER, CFG, "products",
                                           MappingDefinition(record_path="feed/entry"), 1, self.parser)
        self.assertEqual(mapped.excluded, rows.excluded)
        self.assertEqual(mapped[0][0].code, rows[0][0].code)

    def test_invalid_xml_structure_and_no_usable_identities_fail(self):
        for row in ("", "<foo/>", entry(""), entry("00012348").replace("</entry>", "<Produkt>X</Produkt></entry>")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.parse(row)


@unittest.skipUnless(fixture.TEST_URL, "Dedicated localhost *_catalog_test database required")
class ActiventDatabaseTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.CatalogDatabaseTests.asyncSetUp
    asyncTearDown = fixture.CatalogDatabaseTests.asyncTearDown
    write_feed = fixture.CatalogDatabaseTests.write_feed

    async def test_refresh_preview_repeat_and_recovery_without_binding(self):
        path = config_io.supplier_path(SUPPLIER)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"name": "Activent", "feeds": {"sources": {
            "products": {"mode": "local", "local_path": str(self.feed)}}}}))
        self.feed.write_text("<feed>" + entry("00012348") + entry("5901234123457")
                             + entry("4006381333931") + entry("") + "</feed>")
        async with self.sessions() as db:
            for sku, brand, ean in (("TEST-ONE", "3F Vision", "00012348"), ("TEST-TWO", "Other", "5901234123457")):
                product = Product(sku=sku, brand=brand, name="Example")
                db.add(product)
                await db.flush()
                db.add(ProductIdentifier(product_id=product.id, identifier_type=IdentifierType.ean, value=ean))
            await db.commit()
            for created in (3, 0):
                result = await catalog.refresh_catalog(db, SUPPLIER)
                self.assertEqual((result["items"], result["new"]), (3, created))
                await db.commit()
            detail = Breakdown()
            coverage = (await catalog_coverage(db, {SUPPLIER}, detail=detail))[SUPPLIER]
            await detail.preview_feed(db, SUPPLIER, coverage)
            self.assertEqual(coverage["feed"]["excluded"], {"missing": 1})
            self.assertEqual(coverage["feed"]["preview"], {"candidate": 1, "unresolved": 1, "conflict": 1})
            page = await gap_page(db, detail.gaps, SUPPLIER, "feed", "3F Vision", 0)
            self.assertEqual(page["total"], 3)
            self.assertEqual([r["hub_sku"] for r in page["items"] if r["hub_sku"]], ["TEST-ONE"])
            self.assertEqual(coverage["feed"]["missing"], 3)
            self.assertEqual(await db.scalar(select(func.count()).select_from(ProductSupplySource)), 0)
            self.assertEqual(await db.scalar(select(func.count()).select_from(Product)), 2)
            self.feed.write_text("<feed>" + entry("") + "</feed>")
            with self.assertRaises(catalog.CatalogError):
                await catalog.refresh_catalog(db, SUPPLIER)
            self.assertEqual(await db.scalar(select(func.count()).select_from(SupplierProduct)), 3)
