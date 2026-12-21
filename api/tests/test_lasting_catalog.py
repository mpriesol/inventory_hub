from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from inventory_hub.adapters import lasting_catalog
from inventory_hub.services import supplier_availability_source


PRODUCTS = """<SHOP>
<SHOPITEM><CODE>SOCK-900</CODE><PRODUCTNAME>Testmerino čierne</PRODUCTNAME><MANUFACTURER>LASTING</MANUFACTURER>
<IMGURL>https://example.test/sock.jpg</IMGURL><DESCRIPTION>Ponožky</DESCRIPTION>
<CURRENCY>€</CURRENCY><PRICE>5</PRICE><PRICE2>5</PRICE2><MOC>10</MOC>
<VARIANT><VARIANT_ID>1</VARIANT_ID><VARIANT_NAME>S</VARIANT_NAME><VARIANT_CODE>SOCK-900S</VARIANT_CODE>
<VARIANT_COLOR>900</VARIANT_COLOR><VARIANT_EAN>1234567890128</VARIANT_EAN></VARIANT></SHOPITEM>
<SHOPITEM><CODE>SOCK-900</CODE><PRODUCTNAME>SOCK 900</PRODUCTNAME><MANUFACTURER>LASTING</MANUFACTURER>
<CURRENCY>€</CURRENCY><PRICE>5</PRICE><MOC>10</MOC>
<VARIANT><VARIANT_ID>2</VARIANT_ID><VARIANT_NAME>M</VARIANT_NAME><VARIANT_CODE>SOCK-900M</VARIANT_CODE>
<VARIANT_COLOR>900</VARIANT_COLOR><VARIANT_EAN>1234567890135</VARIANT_EAN></VARIANT></SHOPITEM>
<SHOPITEM><CODE>CARD</CODE><PRODUCTNAME>DÁRKOVÁ POUKÁZKA test</PRODUCTNAME></SHOPITEM></SHOP>"""

STOCK = """<SHOP>
<SHOPITEM><ID>1</ID><CODE>SOCK-900S</CODE><EAN>1234567890128</EAN><QUANTITY>41</QUANTITY></SHOPITEM>
<SHOPITEM><ID>2</ID><CODE>SOCK-900M</CODE><QUANTITY>0</QUANTITY></SHOPITEM>
<SHOPITEM><CODE>UNKNOWN</CODE><QUANTITY/></SHOPITEM>
<SHOPITEM><CODE>BAD</CODE><QUANTITY>-1</QUANTITY></SHOPITEM>
<SHOPITEM><CODE>DUP</CODE><QUANTITY>1</QUANTITY></SHOPITEM>
<SHOPITEM><CODE>DUP</CODE><QUANTITY>0</QUANTITY></SHOPITEM>
</SHOP>"""


class LastingCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "feed.xml"

    def test_confirmed_manufacturer_code_comes_only_from_the_matching_raw_leaf(self):
        self.path.write_text(PRODUCTS)
        obj, raw = lasting_catalog.parse_catalog(self.path, "lasting", {})[0]
        source = dict(obj.model_dump(), run_id=13)
        proof = lasting_catalog.confirmed_article(source, raw)
        self.assertEqual(proof["source_code"], "SOCK-900S")
        self.assertIn("VARIANT_CODE", proof["source_ref"])
        for change in (dict(code="SOCK-900"), dict(brand="Other"), dict(supplier="example"), dict(run_id=None),
                       dict(feed_key="stock"), dict(source_hash="old"), dict(group_code="OTHER"),
                       dict(manufacturer_code="SOCK-900M"), dict(eans=["1234567890135"]),
                       dict(import_blockers=["duplicate_supplier_code"]), dict(variant_attributes=[])):
            self.assertIsNone(lasting_catalog.confirmed_article(dict(source, **change), raw))
        for change in (dict(xml=raw["xml"].replace("900S", "900M")), dict(source_row_count=2)):
            self.assertIsNone(lasting_catalog.confirmed_article(source, dict(raw, **change)))

    def test_single_variant_still_needs_matching_original_and_fixed_parameters(self):
        self.path.write_text(PRODUCTS.split("</SHOPITEM>")[0] + "</SHOPITEM></SHOP>")
        obj, raw = lasting_catalog.parse_catalog(self.path, "lasting", {})[0]
        source = dict(obj.model_dump(), run_id=18)
        self.assertIsNone(source["group_code"])
        self.assertEqual(lasting_catalog.confirmed_article(source, raw)["source_code"], "SOCK-900S")
        self.assertIsNone(lasting_catalog.confirmed_article(dict(source, parameters=[]), raw))

    def test_listing_retains_explicit_skus_without_assuming_price_or_stock(self):
        self.path.write_text(PRODUCTS)
        rows = lasting_catalog.parse_catalog(self.path, "lasting", {})
        self.assertEqual(len(rows), 2)
        (small, raw), (medium, _) = rows
        self.assertEqual(small.manufacturer_code, "SOCK-900S")
        self.assertEqual(small.eans, ["1234567890128"])
        self.assertEqual(small.group_code, medium.group_code)
        self.assertEqual(small.variant_attributes[0].value, "S")
        self.assertEqual(medium.variant_attributes[0].value, "M")
        self.assertNotIn("SOCK-900M", raw["xml"])
        self.assertIsNone(small.prices.purchase_net)
        self.assertIsNone(small.prices.retail_gross)
        self.assertIsNone(small.supplier_stock)
        self.assertIn("price_basis_unconfirmed", small.warnings)
        cfg = {"adapter_settings": {"vat_rate": 23, "catalog": {
            "purchase_price_basis": "net", "retail_price_basis": "gross"}}}
        priced, _ = lasting_catalog.parse_catalog(self.path, "lasting", cfg)[0]
        self.assertEqual(priced.prices.purchase_gross, Decimal("6.15"))
        self.assertEqual(priced.prices.retail_gross, Decimal("10"))

    def test_stock_accepts_exact_zero_and_keeps_malformed_or_duplicate_rows_out(self):
        self.path.write_text(STOCK)
        cfg = {"feeds": {"sources": {"stock": {"type": "stock"}}}}
        result = supplier_availability_source.parse(self.path, "lasting", cfg, "stock", "lasting")
        self.assertEqual({row.sku: (row.quantity, row.available) for row in result},
                         {"SOCK-900S": (Decimal(41), True), "SOCK-900M": (Decimal(0), False)})
        self.assertEqual(result.report()["unknown"], 1)
        self.assertEqual(result.report()["rejected"], 3)
        self.path.write_text(PRODUCTS)
        with self.assertRaises(ValueError):
            supplier_availability_source.parse(self.path, "lasting", cfg, "stock", "lasting")
