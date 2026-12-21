"""Counts require a complete local catalogue and explicit active ownership."""
from datetime import datetime, timezone
import unittest

from sqlalchemy import select

import test_catalog_db as fixture
from inventory_hub.db_models import (
    FeedRunStatus, Product, Supplier, SupplierFeed, SupplierFeedRun, SupplierProduct,
)
from inventory_hub.db_models_ext import ProductSupplySource
from inventory_hub.services.supplier_catalog_coverage import catalog_coverage


@unittest.skipUnless(fixture.TEST_URL, "Dedicated localhost *_catalog_test database required")
class SupplierCatalogCoverageTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.CatalogDatabaseTests.asyncSetUp
    asyncTearDown = fixture.CatalogDatabaseTests.asyncTearDown
    write_feed = fixture.CatalogDatabaseTests.write_feed
    refresh = fixture.CatalogDatabaseTests.refresh

    async def test_distinct_cards_and_active_offer_links_with_last_success_after_failure(self):
        run = await self.refresh()
        async with self.sessions.begin() as db:
            feed = await db.scalar(select(SupplierFeed))
            feed.last_run_status = FeedRunStatus.failed
            db.add(SupplierFeedRun(feed_id=feed.id, run_number=2, status=FeedRunStatus.failed))
            card = Product(sku="EXISTING", name="One card")
            db.add(card)
            await db.flush()
            offers = list(await db.scalars(select(SupplierProduct).order_by(SupplierProduct.id)))
            for offer in offers:
                db.add(ProductSupplySource(product_id=card.id, supplier_product_id=offer.id,
                                           is_active=offer != offers[-1]))
            await db.flush()
            data = await catalog_coverage(db, {"paul-lange", "unknown"})
            self.assertEqual(data["paul-lange"]["cards"], 1)
            self.assertEqual(data["paul-lange"]["feed"], {
                "source": "catalog", "total": 3, "linked": 2, "missing": 1,
                "as_of": run["fetched_at"].isoformat()})
            self.assertIsNone(data["unknown"]["feed"]["total"])
            self.assertIsNone(data["paul-lange"]["b2b"]["missing"])

    async def test_stock_only_extras_b2b_and_retained_or_unmatched_rows(self):
        async with self.sessions.begin() as db:
            for code, total in (("zookee", 2), ("ariga", 1), ("husky", 2)):
                supplier = Supplier(code=code, name=code)
                feed = SupplierFeed(supplier=supplier, code="products", name="Listing",
                                    feed_type="products", mapping_config={"catalog_parser": code})
                run = SupplierFeedRun(feed=feed, run_number=1, status=FeedRunStatus.completed,
                                      items_fetched=total, error_details={"husky_b2b_count": 3} if code == "husky" else {})
                db.add(run)
                await db.flush()
                feed.last_run_id = run.id
                feed.last_run_at = datetime.now(timezone.utc)
                db.add(SupplierProduct(supplier=supplier, supplier_sku="001", name="Variant",
                                       source_feed=feed, last_seen_run_id=run.id))
                if code == "zookee":
                    db.add(SupplierProduct(supplier=supplier, supplier_sku="002", name="Stock only",
                                           source_feed=feed, last_seen_run_id=run.id,
                                           attributes={"catalog": {"warnings": ["stock_feed_only"]}}))
                if code == "husky":
                    db.add(SupplierProduct(supplier=supplier, supplier_sku="003", name="Retained row",
                                           source_feed=feed, last_seen_run_id=None))
            await db.flush()
            data = await catalog_coverage(db, {"zookee", "ariga", "husky"})
            self.assertEqual(data["zookee"]["feed"]["total"], 1)
            self.assertEqual(data["zookee"]["feed"]["missing"], 1)
            self.assertIsNone(data["ariga"]["feed"]["total"])
            self.assertEqual(data["ariga"]["b2b"]["missing"], 1)
            self.assertEqual(data["husky"]["feed"]["source"], "catalog_partial")
            self.assertIsNone(data["husky"]["feed"]["missing"])
            self.assertEqual(data["husky"]["b2b"]["total"], 3)
            self.assertIsNone(data["husky"]["b2b"]["missing"])

    async def test_stock_in_product_feed_and_gaps_keep_brand_and_leading_zeroes(self):
        from inventory_hub.services.supplier_readiness_detail import Breakdown, gap_page
        from inventory_hub.services.supplier_readiness import _availability
        async with self.sessions.begin() as db:
            supplier = Supplier(code="both-feeds", name="Combined")
            feed = SupplierFeed(supplier=supplier, code="products", name="Listing", feed_type="products")
            run = SupplierFeedRun(feed=feed, run_number=1, status=FeedRunStatus.completed, items_fetched=2)
            db.add(run)
            await db.flush()
            feed.last_run_id, feed.last_run_at = run.id, datetime.now(timezone.utc)
            for sku, brand, qty in (("0042", "Small", 0), ("ABC", "Big", None)):
                db.add(SupplierProduct(supplier=supplier, supplier_sku=sku, name="Variant", brand=brand,
                                       source_feed=feed, stock_qty=qty, last_seen_run_id=run.id))
            await db.flush()
            detail = Breakdown()
            data = await catalog_coverage(db, {"both-feeds"}, detail=detail)
            self.assertEqual(data["both-feeds"]["feed"]["missing"], 2)
            self.assertEqual(_availability("both-feeds", None, None, detail)["source"], "products")
            page = await gap_page(db, detail.gaps, "both-feeds", "feed", "Small", 0)
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["items"][0]["code"], "0042")
            self.assertEqual((await gap_page(db, detail.gaps, "both-feeds", "feed", None, 2))["items"], [])

    async def test_report_splits_the_complete_feed_before_filtering_or_linking(self):
        from inventory_hub.services.supplier_readiness_detail import Breakdown

        await self.refresh()
        async with self.sessions.begin() as db:
            offers = list(await db.scalars(select(SupplierProduct).order_by(SupplierProduct.id)))
            for index, offer in enumerate(offers):
                offer.supplier_group_code = 'family' if index < 2 else 'singleton'
                offer.attributes = {"catalog": {"variant_relationship": "explicit"}}
                offer.brand = 'A' if index == 0 else 'B'
            # A family retained from a different run must not turn a single
            # current SKU into a variant, even when the group code is reused.
            feed = await db.scalar(select(SupplierFeed))
            other = SupplierFeedRun(feed=feed, run_number=2, status=FeedRunStatus.completed, items_fetched=2)
            db.add(other)
            await db.flush()
            for sku in ("other-1", "other-2"):
                db.add(SupplierProduct(supplier_id=feed.supplier_id, supplier_sku=sku, name="Other",
                                       source_feed=feed, last_seen_run_id=other.id, supplier_group_code="singleton",
                                       attributes={"catalog": {"variant_relationship": "explicit"}}))
            card = Product(sku="EXISTING", name="One card")
            db.add(card)
            await db.flush()
            db.add(ProductSupplySource(product_id=card.id, supplier_product_id=offers[0].id))
            await db.flush()
            detail = Breakdown()
            coverage = (await catalog_coverage(db, {"paul-lange"}, detail=detail))["paul-lange"]
            detail.card('paul-lange', 'A', card.id, True)
            self.assertEqual(detail.variant_cards, {card.id})
            unavailable = dict(total=None, linked=None, missing=None, source='unavailable')
            coverage.update(xtrek=unavailable.copy(), biketrek=unavailable.copy())
            brands = detail.rows('paul-lange', coverage)
            self.assertEqual(coverage['feed']['families'], 1)
            self.assertEqual(coverage['feed']['split'], dict(
                total=dict(parents=1, variants=2), linked=dict(parents=0, variants=1),
                missing=dict(parents=1, variants=1)))
            self.assertEqual(brands[0]['coverage']['feed']['split']['total'], dict(parents=0, variants=1))
            self.assertEqual(brands[1]['coverage']['feed']['split']['missing'], dict(parents=1, variants=1))
            self.assertEqual(coverage['card_split']['linked'], dict(parents=0, variants=1))
            self.assertIsNone(coverage['b2b']['split']['total'])
            coverage['feed'].update(total=4, missing=None, source='catalog_partial')
            check = Breakdown()
            check.record('x', 'A', 'feed', 3, 1, (), variants=2, linked_variants=1)
            check.rows('x', coverage)
            self.assertEqual(coverage['feed']['split'], dict(
                total=None, missing=None, linked=dict(parents=0, variants=1)))
