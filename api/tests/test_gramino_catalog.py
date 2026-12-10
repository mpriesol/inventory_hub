from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from inventory_hub.feed_mapping_types import MappingDefinition
from inventory_hub.services import catalog, feed_mapping, supplier_availability_source


HEADER = """<post><id>prod_A</id><sku/><title>DexShell Family</title>
<producttype>variable</producttype><parentproductid>0</parentproductid><stock>99</stock></post>"""
VARIANT = """<post><id>variant_A</id><sku>001-S</sku><title>DexShell Sock</title>
<producttype>variable</producttype><parentproductid>prod_A</parentproductid>
<produktbarva>Black</produktbarva><produktvelikost>S</produktvelikost>
<ean>0123456789012</ean><stock>3</stock><stockstatus>instock</stockstatus>
<imageurl>https://example.test/a|https://example.test/b</imageurl><price>930</price></post>"""
STANDALONE = """<post><id>variant_C</id><sku>001-C</sku><title>DexShell Cap</title>
<producttype>simple</producttype><parentproductid>0</parentproductid><produktbarva>Black</produktbarva>
<stock>0</stock><stockstatus>outofstock</stockstatus><price>490</price></post>"""
MAPPING = MappingDefinition(record_path="data/post", bindings=[
    {"target": "code", "source": "sku"}, {"target": "name", "source": "title"},
    {"target": "supplier_stock", "source": "stock"}, {"target": "group_code", "source": "parentproductid"},
    {"target": "variant_attributes", "source": "axes/axis", "param_name_path": "name", "param_value_path": "value"},
])
CFG = {"product_code_prefix": "XS-", "feeds": {"sources": {"products": {"type": "products"}}}}


class GraminoCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "feed.xml"

    def write(self, *rows):
        self.path.write_text("<data>" + "".join(rows) + "</data>", encoding="utf-8")

    def mapped(self):
        parser = catalog.source_config("gramino", CFG, "products")[1]
        return feed_mapping.parse_mapped(self.path, "gramino", CFG, "products", MAPPING, 2, catalog.PARSERS[parser])

    def test_refresh_with_existing_mapping_and_repeat(self):
        other = VARIANT.replace("variant_A", "variant_B").replace("001-S", "001-M").replace(">S<", ">M<")
        self.write(VARIANT, STANDALONE, HEADER, other)
        rows = self.mapped()
        self.assertEqual(self.mapped(), rows)
        self.assertEqual([p.code for p, _ in rows], ["001-S", "001-C", "001-M"])
        (sock, _), (cap, raw), _ = rows
        self.assertEqual((sock.shop_code, sock.group_code, sock.group_name), ("XS-001-S", "prod_A", "DexShell Family"))
        self.assertEqual(sock.eans, ["0123456789012"])
        self.assertEqual(sock.images, ["https://example.test/a", "https://example.test/b"])
        self.assertEqual([(a.name, a.value) for a in sock.variant_attributes], [("Farba", "Black"), ("Veľkosť", "S")])
        self.assertEqual((sock.supplier_stock, cap.supplier_stock), (3, 0))
        self.assertIsNone(cap.group_code)
        self.assertEqual(cap.variant_relationship, "not_provided")
        self.assertIn("missing_ean", cap.warnings)
        self.assertIn("<parentproductid>0</parentproductid>", raw["source_xml"])
        for product, _ in rows:
            self.assertEqual(product.prices.currency, "EUR")
            for key, amount in product.prices.model_dump().items():
                if key.startswith(("purchase_", "retail_", "discount_")):
                    self.assertIsNone(amount)

    def test_availability_has_exact_zero_and_missing_quantity(self):
        self.write(HEADER, VARIANT.replace("<stock>3</stock>", "<stock/>"), STANDALONE)
        rows = supplier_availability_source.parse(self.path, "gramino", CFG, "products", "gramino")
        self.assertEqual([(o.sku, o.quantity, o.available) for o in rows], [("001-C", 0, False)])
        self.assertEqual(rows.report()["unknown"], 1)

    def test_damaged_source_fails_whole_refresh(self):
        for rows in [(VARIANT,), (HEADER,), (HEADER, VARIANT, VARIANT), (HEADER, VARIANT.replace("001-S", "")),
                     (HEADER, VARIANT, STANDALONE.replace("001-C", "001-S")),
                     (HEADER, VARIANT.replace("<stock>3", "<stock>-1"))]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.write(*rows)
                self.mapped()

    def test_initial_headerless_sample_remains_readable(self):
        self.write(VARIANT.replace("</post>", "<axes><axis><name>Farba</name><value>Black</value></axis></axes></post>"),
                   STANDALONE.replace(">0</parentproductid>", "></parentproductid>"))
        rows = self.mapped()
        self.assertEqual([p.group_code for p, _ in rows], ["prod_A", None])
        self.assertEqual(rows[0][0].variant_attributes[0].value, "Black")
