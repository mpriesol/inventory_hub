"""The production shops use different IDs. Coverage must never create links."""
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

import asyncpg
from sqlalchemy import select

import test_receiving_db as fixture
from inventory_hub.atomer_availability_models import AtomerAvailabilityAdminSource, AtomerAvailabilityRun
from inventory_hub.db_models import Product, Shop, Supplier, SupplierProduct
from inventory_hub.db_models_ext import ProductSupplySource, ShopProduct
from inventory_hub.routers import upgates_sync
from inventory_hub.services.supplier_readiness_detail import Breakdown
from inventory_hub.services.supplier_shop_coverage import _atomer, _overlay, shop_coverage


class AtomerParentTests(unittest.TestCase):
    def test_partial_observation_preserves_explicit_parent_and_blocks_disagreement(self):
        now = datetime.now(timezone.utc)
        full = _atomer("atomer_admin", now, [dict(code="PARENT"), dict(code="SKU", parent="PARENT")])
        for value, blocked in (("", False), ("23", False), ("OTHER", True), ("24", True)):
            partial = _atomer("atomer_buyers", now, [dict(code="SKU", parent=value, ean="4006381333931")])
            rows = _overlay(full, partial, {"23": "PARENT", "24": None})[2]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0].parent_code, "PARENT")
            self.assertEqual(bool(rows[0][3]), blocked)
            if not blocked:
                self.assertEqual(rows[0][0].barcodes, ("4006381333931",))


@unittest.skipUnless(fixture.TEST_URL, "Dedicated localhost *_catalog_test database required")
class SupplierShopCoverageTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.ReceivingDatabaseTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.ReceivingDatabaseTests.asyncSetUp(self)
        connection = await asyncpg.connect(fixture.TEST_URL)
        try:
            await connection.execute(f'SET search_path TO "{self.schema}"')
            root = Path(__file__).resolve().parents[2] / "infra/db-init"
            for filename in ("037_atomer_progress.sql", "055_atomer_availability.sql"):
                await connection.execute((root / filename).read_text())
        finally:
            await connection.close()
        self.cache = patch.object(upgates_sync.settings, "INVENTORY_DATA_ROOT", self.config_folder.name)
        self.cache.start()
        self.addCleanup(self.cache.stop)
        async with self.sessions.begin() as db:
            shop = await db.scalar(select(Shop).where(Shop.code == "biketrek"))
            db.add(ShopProduct(shop_id=shop.id, product_id=self.product_id, external_code="BIKE",
                               is_variant=True, parent_code="PARENT", external_product_id="1", external_variant_id="2"))
            for code in ("ONE", "TWO"):
                offer = SupplierProduct(supplier_id=self.supplier_id, supplier_sku=code, name=code)
                db.add(offer)
                await db.flush()
                db.add(ProductSupplySource(product_id=self.product_id, supplier_product_id=offer.id))

    async def test_no_snapshot_shows_only_distinct_listed_cards(self):
        async with self.sessions() as db:
            data, unknown = await shop_coverage(db, {"receipt-test"})
            self.assertEqual(data["receipt-test"]["biketrek"],
                             dict(source="hub_links", total=None, missing=None, as_of=None, linked=1,
                                  split=dict(total=None, missing=None, linked=dict(parents=0, variants=1))))
            self.assertEqual(unknown, {"biketrek": None, "xtrek": None})
            self.assertEqual(data["receipt-test"]["xtrek"]["source"], "unavailable")

    async def test_two_xtreks_never_share_native_ids_and_hub_counts_each_variant_once(self):
        upgates_sync._cache_save("xtrek", [
            dict(code="NEW", product_id=1, variants=[
                dict(code="RECEIPT-A", variant_id=2, ean="4006381333931"),
                dict(code="SECOND", variant_id=3, ean="5901234123457")])])
        async with self.sessions.begin() as db:
            shop = await db.scalar(select(Shop).where(Shop.code == "xtrek"))
            if not shop:
                shop = Shop(code="xtrek", name="xTrek")
                db.add(shop)
                await db.flush()
            db.add(ShopProduct(shop_id=shop.id, product_id=self.product_id, external_code="RECEIPT-A",
                               is_variant=True, parent_code="NEW", external_product_id="1", external_variant_id="2"))
            db.add(Product(sku="SECOND", name="Second", brand="Peak"))
            db.add(AtomerAvailabilityRun(id="old", status="ready", trigger="manual", request_hash="hash",
                warehouse_id=self.warehouse_id, source_fetched_at=datetime.now(timezone.utc),
                document={"source": [dict(code="RECEIPT-A", parent_code="OLD", ean="4006381333931"),
                                     dict(code="SECOND", brand="Peak", ean="4000000000006")]}))
            await db.flush()
            detail = Breakdown()
            detail.owners["Peak"] = "receipt-test"
            data, unknown = await shop_coverage(db, {"receipt-test"}, detail=detail)
            row = data["receipt-test"]
            combined = dict(row, cards=1, feed=dict(total=None, linked=None, missing=None, source='unavailable'))
            detail.rows("receipt-test", combined)
            self.assertEqual(combined["card_split"]["total"], dict(parents=0, variants=2))
            self.assertEqual(row["xtrek"]["source"], "atomer_buyers")
            self.assertEqual(row["xtrek_upgates"]["source"], "upgates_cache")
            self.assertEqual(row["xtrek_upgates"]["mapped"], 1)
            self.assertEqual(row["xtrek_upgates"]["families"], 1)
            self.assertEqual(len(detail.variant_cards), 2)
            audit = detail.shop_audit["xtrek_upgates"]
            self.assertEqual((audit["saved"], audit["verified"], audit["identified"]), (1, 1, 1))
            reviewed, = audit["identified_cards"]
            self.assertEqual((reviewed["sku"], reviewed["code"], reviewed["parent"]), ("SECOND", "SECOND", "NEW"))
            self.assertEqual(audit["atomer"]["different_gtin"], 1)
            mismatch, = audit["atomer"]["differences"]
            self.assertEqual(mismatch["code"], "SECOND")
            self.assertEqual(mismatch["atomer_gtin"], ["04000000000006"])
            self.assertEqual(mismatch["upgates_gtin"], ["05901234123457"])
            self.assertEqual(audit["atomer"]["same_code"], 2)
            self.assertEqual(len((await db.scalars(select(ShopProduct))).all()), 2)

    async def test_catalog_brand_only_fills_blanks_and_rejects_conflicting_gtin_attribution(self):
        async with self.sessions.begin() as db:
            detail = Breakdown()
            detail.brands["peak"] = "Peak Sports"
            detail.brands["peak sports"] = "Peak Sports"
            for sku, ean, brand in (("A", "4006381333931", "Peak Sports"), ("B", "5901234123457", "Peak"),
                                    ("C", "5901234123457", "Other")):
                db.add(SupplierProduct(supplier_id=self.supplier_id, supplier_sku=sku,
                                       name=sku, ean=ean, brand=brand))
            rows = [
                {"code": "NO-BRAND", "ean": "4006381333931"},
                {"code": "ALIAS", "ean": "4006381333931", "brand": "Peak"},
                {"code": "MISMATCH", "ean": "4006381333931", "brand": "Other"},
                {"code": "AMBIGUOUS", "ean": "5901234123457"},
            ]
            db.add(AtomerAvailabilityRun(id="by-gtin", status="ready", trigger="manual", request_hash="hash",
                                         warehouse_id=self.warehouse_id, source_fetched_at=datetime.now(timezone.utc),
                                         document={"source": rows, "coverage": {"kind": "buyers_only"}}))
            await db.flush()
            data, unknown = await shop_coverage(db, {"receipt-test"}, detail=detail)
            self.assertEqual(unknown["xtrek"], 2)
            self.assertEqual(detail.unassigned_brands(), [
                dict(name=name, xtrek=dict(total=1, linked=0, split=dict(total=dict(parents=1, variants=0),
                     linked=dict(parents=0, variants=0), missing=dict(parents=1, variants=0))), biketrek=None)
                for name in ("", "Other")])
            self.assertEqual(data["receipt-test"]["xtrek"]["total"], 2)
            group = detail.gaps["receipt-test", "Peak Sports", "xtrek"]
            self.assertCountEqual([item[0] for item in group], ["NO-BRAND", "ALIAS"])
            self.assertEqual(len((await db.scalars(select(ProductSupplySource))).all()), 2)

    async def test_unassigned_counts_each_shop_leaf_once_even_when_a_card_exists(self):
        upgates_sync._cache_save("biketrek", [
            {"code": "FAMILY", "product_id": 41, "manufacturer": "Peak", "variants": [
                {"code": "LEAF", "variant_id": 42}, {"code": "LEAF2", "variant_id": 43}]},
            {"code": "BIKE-OTHER", "product_id": 44, "manufacturer": "Beta",
             "metas": [{"key": "supplier_name", "value": "Unknown label"}]},
        ])
        raw = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;EAN kód\n"
               "FAMILY;;1;1;Parent;Peak Sports;\n"
               "LEAF;1;2;0;Hidden;;\n"
               "ORPHAN;;3;1;No manufacturer;;\n"
               "RECEIPT-A;;4;1;Assigned;Registered;\n").encode()
        async with self.sessions.begin() as db:
            db.add(AtomerAvailabilityAdminSource(id=1, complete=True, content=raw, source_sha256="b" * 64))
            db.add(Product(sku="LEAF", name="Test leaf", brand="Peak Sports"))
            db.add(Product(sku="ORPHAN", name="Unbranded in shop", brand="Card only"))
            await db.flush()
            detail = Breakdown()
            detail.brands["peak"] = "Peak Sports"
            data, unknown = await shop_coverage(db, {"receipt-test"}, detail=detail)
            self.assertEqual(unknown, {"biketrek": 3, "xtrek": 2})
            self.assertEqual(data["receipt-test"]["xtrek"]["total"], 1)
            rows = detail.unassigned_brands()
            self.assertEqual(rows[0]["xtrek"]["split"]["total"], dict(parents=0, variants=1))
            self.assertEqual(rows[0]["biketrek"]["split"]["total"], dict(parents=0, variants=2))
            self.assertEqual(rows[0]["biketrek"]["split"]["missing"], dict(parents=0, variants=1))
            for row in rows:
                for shop in unknown:
                    counts = row[shop].pop("split")
                    for kind in ("total", "linked"):
                        self.assertEqual(sum(counts[kind].values()), row[shop][kind])
            self.assertEqual(rows, [
                dict(name="Peak Sports", xtrek=dict(total=1, linked=1), biketrek=dict(total=2, linked=1)),
                dict(name="", xtrek=dict(total=1, linked=1), biketrek=dict(total=0, linked=0)),
                dict(name="Beta", xtrek=dict(total=0, linked=0), biketrek=dict(total=1, linked=0)),
            ])
            for shop in unknown:
                self.assertEqual(sum(r[shop]["total"] for r in rows), unknown[shop])
            reviewed = Breakdown()
            reviewed.brands['peak'] = 'Peak Sports'
            reviewed.preferred.update({'Peak Sports': 'receipt-test', 'Beta': 'receipt-test'})
            data, unknown = await shop_coverage(db, {'receipt-test'}, detail=reviewed)
            self.assertEqual(unknown, {'biketrek': 0, 'xtrek': 1})
            self.assertEqual(data['receipt-test']['biketrek']['total'], 3)
            self.assertEqual(data['receipt-test']['biketrek']['linked'], 1)
            self.assertEqual(len((await db.scalars(select(ProductSupplySource))).all()), 2)

    async def test_partial_bike_snapshot_and_hidden_atomer_variant_with_inactive_card(self):
        upgates_sync._cache_save("biketrek", [{"code": "PARENT", "product_id": 1, "variants_exists_yn": True}])
        raw = (
            "Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;EAN kód;Dodacia doba\n"
            "FAMILY;;1;0;Family;;overíme\n"
            "RECEIPT-A;1;2;0;Hidden;4006381333931;overíme\n"
        ).encode()
        async with self.sessions.begin() as db:
            db.add(AtomerAvailabilityAdminSource(id=1, complete=True, content=raw, source_sha256="a" * 64))
            db.add(SupplierProduct(supplier_id=self.supplier_id, supplier_sku="THREE", name="Item",
                                   ean="4006381333931"))
            product = await db.get(Product, self.product_id)
            product.is_active = False
            await db.flush()
            data, unknown = await shop_coverage(db, {"receipt-test"})
            atomer = data["receipt-test"]["xtrek"]
            self.assertEqual(atomer["source"], "atomer_admin")
            self.assertEqual((atomer["total"], atomer["linked"], atomer["missing"]), (1, 0, 1))
            self.assertEqual(unknown, {"biketrek": None, "xtrek": 0})
            self.assertEqual(data["receipt-test"]["biketrek"]["linked"], 0)

    async def test_native_leaves_and_atomer_coverage_exclude_parents_and_ambiguous_suppliers(self):
        upgates_sync._cache_save("biketrek", [
            {"code": "PARENT", "product_id": 1, "metas": [{"key": "supplier_name",
             "value": "Test receiving supplier"}], "variants": [{"code": "BIKE", "variant_id": 2},
             {"code": "MISSING", "variant_id": 3}]},
            {"code": "NO-SUPPLIER", "product_id": 4},
        ])
        async with self.sessions.begin() as db:
            db.add(SupplierProduct(supplier_id=self.supplier_id, supplier_sku="THREE", name="Item",
                                   ean="4006381333931/5901234123457"))
            db.add(SupplierProduct(supplier=Supplier(code="other", name="Other"),
                                   supplier_sku="FOUR", name="Other", ean="5901234123457"))
            source = [
                {"code": "PARENT"}, {"code": "RECEIPT-A", "parent_code": "PARENT"},
                {"code": "NO-CARD", "parent_code": "PARENT", "ean": "4006381333931"},
                {"code": "SHARED", "ean": "5901234123457"},
            ]
            as_of = datetime.now(timezone.utc)
            db.add(AtomerAvailabilityRun(id="test", status="ready", trigger="manual", request_hash="hash",
                                         warehouse_id=self.warehouse_id, source_fetched_at=as_of,
                                         document={"source": source, "coverage": {"kind": "buyers_only"}}))
            await db.flush()
            data, unknown = await shop_coverage(db, {"receipt-test", "other"})
            self.assertEqual(unknown, {"biketrek": 1, "xtrek": 1})
            for shop in ("biketrek", "xtrek"):
                counts = data["receipt-test"][shop]
                self.assertEqual((counts["total"], counts["linked"], counts["missing"]), (2, 1, 1))
                self.assertIsNone(data["other"][shop]["total"])
            self.assertEqual(data["receipt-test"]["xtrek"]["source"], "atomer_buyers")
            self.assertEqual(data["receipt-test"]["xtrek"]["as_of"], as_of.isoformat())
            self.assertEqual(len((await db.scalars(select(ProductSupplySource))).all()), 2)
