"""H6 rehearsal with isolated inventory, real approvals and local shop observations."""
import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

import test_stocktakes_db as counts
from inventory_hub.db_models import Product, Shop
from inventory_hub.db_models_ext import ShopProduct, StockBalance, StockMovement
from inventory_hub.fifo_models import FifoLayer
from inventory_hub.product_editor_types import ProductCardCreateRequest
from inventory_hub.routers.upgates_sync import register_observed_products
from inventory_hub.services import product_editor, stock_tracking, stocktake_acceptance as acceptance
from inventory_hub.services import stocktakes, stocktake_recovery as recovery
from inventory_hub.services.identifiers import ProductIdentifierService
from inventory_hub.services.new_card_tracking import add_new_cards
from inventory_hub.settings import settings
from inventory_hub.stock_publication_models import StockPublicationHold


def card(code, item_type="stock"):
    return ProductCardCreateRequest(request_id=uuid4(), name="Local test", item_type=item_type,
        sku_identity={"brand": "Topeak", "source_code": code, "code_kind": "manufacturer",
            "source_ref": "Synthetic manufacturer label for this concrete unit", "leaf_confirmed": True})


@unittest.skipUnless(counts.fixture.TEST_URL, "Requires isolated localhost *_catalog_test")
class NewCardTrackingTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = counts.StocktakeTests.asyncSetUp
    asyncTearDown = counts.StocktakeTests.asyncTearDown
    restore_preview = counts.StocktakeTests.restore_preview
    post = counts.StocktakeTests.post
    post_count = counts.StocktakeTests.post_count
    make_session = counts.fixture.ReceivingDatabaseTests.make_session
    finalize = counts.fixture.ReceivingDatabaseTests.finalize

    def enable(self, warehouse="receipt-test"):
        return patch.multiple(settings, NEW_CARD_ZERO_STOCKTAKE_ID=self.id, NEW_CARD_ZERO_WAREHOUSE=warehouse)

    async def approve(self, *, first_only=False):
        async with self.sessions.begin() as db:
            await stocktakes.create(db, self.start, "user:1")
            await stocktakes.apply(db, self.id, stocktakes.Edit(action="edit", key=f"p:{self.product_id}",
                version=0, quantity=5, request_id=uuid4()), "user:1")
            for _ in range(2):
                await stocktakes.apply(db, self.id, stocktakes.Scan(action="scan", code="4006381333931",
                    request_id=uuid4()), "user:1")
            await stocktakes.apply(db, self.id, stocktakes.Close(action="close", revision=3, request_id=uuid4()), "user:1")
            proposal = await acceptance.review(db, self.id, acceptance.Review(request_id=uuid4()), "user:1")
            self.assertFalse(proposal["plan"]["exceptions"])
            body = acceptance.Accept(preview_id=proposal["id"], preview_hash=proposal["preview_hash"], confirmed=True)
            await acceptance.accept(db, self.id, body, "user:1", first=True)
        if not first_only:
            async with self.sessions.begin() as db:
                await acceptance.accept(db, self.id, body, "user:2")
        return body

    async def assert_zero(self, db, product_id):
        row = await product_editor.detail(db, product_id, "receipt-test")
        self.assertTrue(row["stock"]["known"])
        self.assertEqual(Decimal(row["stock"]["qty_on_hand"]), 0)
        self.assertEqual(Decimal(row["stock"]["qty_available"]), 0)
        balance = (await db.scalars(select(StockBalance).where(StockBalance.product_id == product_id))).one()
        self.assertEqual(balance.warehouse_id, self.warehouse_id)
        self.assertIsNone(balance.last_purchase_price)
        self.assertIsNone(balance.last_purchase_at)
        for model in (StockMovement, FifoLayer):
            self.assertIsNone(await db.scalar(select(model.id).where(model.product_id == product_id)))
        return await stock_tracking.get(db, product_id, self.warehouse_id)

    async def test_only_new_physical_card_starts_once_and_only_after_enable(self):
        accepted = await self.approve()
        async with self.sessions.begin() as db:
            before = await product_editor.create_card(db, card("PRE-CUTOVER"), commit=False)
            old_id = before["results"][0]["product_id"]
        with self.enable():
            async with self.sessions.begin() as db:
                payload = card("NEW-CARD")
                row = await product_editor.create_card(db, payload, commit=False)
                new_id = row["results"][0]["product_id"]
                service = await product_editor.create_card(db, card("LABOUR", "service"), commit=False)
                service_id = service["results"][0]["product_id"]
            async with self.sessions.begin() as db:
                self.assertEqual(await product_editor.create_card(db, payload, commit=False), row)
                tracking = await self.assert_zero(db, new_id)
                self.assertEqual((tracking.source_type, tracking.source_id), ("new_card_zero", str(accepted.preview_id)))
                for pid in (service_id, old_id):
                    self.assertIsNone(await stock_tracking.get(db, pid, self.warehouse_id))
                    self.assertIsNone(await db.scalar(select(StockBalance).where(StockBalance.product_id == pid)))
                with self.assertRaises(ValueError):
                    await add_new_cards(db, [await db.get(Product, old_id)])

    async def test_two_shops_and_extra_ean_leave_two_pieces_and_only_new_leaf_gets_zero(self):
        await self.approve()
        async with self.sessions.begin() as db:
            original = await db.scalar(select(Product.id).where(Product.sku == "UNCHECKED"))
            before = await recovery.state(db, original, self.warehouse_id)
            await ProductIdentifierService(db).add_identifier(original, "9780201379624")
        family = {"code": "GROUP", "product_id": 301, "descriptions": [{"language": "sk", "title": "Test"}],
                  "variants": [{"code": "UNCHECKED", "ean": "4006381333931", "variant_id": 401, "stock": 99},
                               {"code": "LEAF", "ean": "96385074", "variant_id": 402, "stock": 22}]}
        with self.enable():
            for shop_code in ("biketrek", "xtrek"):
                async with self.sessions.begin() as db:
                    shop = await db.scalar(select(Shop).where(Shop.code == shop_code))
                    result = await register_observed_products(db, shop, [family], selected_leaves=None, import_all=True)
                    self.assertFalse(result["conflicts"])
                    self.assertEqual(result["created_variants"], int(shop_code == "biketrek"))
                    self.assertEqual(await recovery.state(db, original, self.warehouse_id), before)
                    leaf = await db.scalar(select(Product.id).where(Product.sku == "LEAF"))
                    await self.assert_zero(db, leaf)
            async with self.sessions.begin() as db:
                self.assertIsNone(await db.scalar(select(Product.id).where(Product.sku == "GROUP")))
                mappings = select(func.count()).select_from(ShopProduct).where(ShopProduct.product_id == original)
                self.assertEqual(await db.scalar(mappings), 2)
                balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == original))
                self.assertEqual(balance.qty_on_hand, 2)

    async def test_first_receipt_adds_quantity_once_and_preserves_tracking_start(self):
        await self.approve()
        with self.enable():
            async with self.sessions.begin() as db:
                row = await product_editor.create_card(db, card("FIRST-RECEIPT"), commit=False)
                pid = row["results"][0]["product_id"]
                initial = await self.assert_zero(db, pid)
            receipt = await self.make_session([{"product_id": pid, "received_qty": Decimal(2), "unit_price": Decimal(5)}])
            self.assertEqual(await self.finalize(receipt), await self.finalize(receipt))
            async with self.sessions.begin() as db:
                tracking = await stock_tracking.get(db, pid, self.warehouse_id)
                self.assertEqual(tracking.started_at, initial.started_at)
                balance = (await db.scalars(select(StockBalance).where(StockBalance.product_id == pid))).one()
                self.assertEqual((balance.qty_on_hand, balance.total_value), (2, 10))
                moves = select(func.count()).select_from(StockMovement).where(StockMovement.product_id == pid)
                self.assertEqual(await db.scalar(moves), 1)

    async def test_native_sets_and_incomplete_variant_parents_cannot_become_physical_cards(self):
        await self.approve()
        with self.enable():
            async with self.sessions.begin() as db:
                shop = await db.scalar(select(Shop).where(Shop.code == "biketrek"))
                rows = [{"code": "BUNDLE", "product_id": 11, "set_yn": True},
                        {"code": "PARENT", "product_id": 12, "variants_exists_yn": True},
                        {"code": "SINGLE", "product_id": 13, "variants_exists_yn": False, "stock": 55}]
                result = await register_observed_products(db, shop, rows, selected_leaves=None, import_all=True)
                self.assertEqual({row["code"] for row in result["conflicts"]}, {"BUNDLE", "PARENT"})
                self.assertIsNone(await db.scalar(select(Product.id).where(Product.sku.in_(["BUNDLE", "PARENT"]))))
                await self.assert_zero(db, await db.scalar(select(Product.id).where(Product.sku == "SINGLE")))

    async def blocked(self, code="new_card_cutover_invalid"):
        async with self.sessions.begin() as db:
            with self.assertRaises(HTTPException) as error:
                await add_new_cards(db, [Product(sku="BLOCKED", name="Test")])
            self.assertEqual(error.exception.detail["code"], code)
            self.assertIsNone(await db.scalar(select(Product.id).where(Product.sku == "BLOCKED")))

    async def test_only_full_accepted_unrestored_inventory_at_matching_warehouse_can_start_tracking(self):
        body = await self.approve(first_only=True)
        with self.enable():
            await self.blocked()
        async with self.sessions.begin() as db:
            await acceptance.accept(db, self.id, body, "user:2")
        with self.enable("other"):
            await self.blocked()
        with self.enable(""):
            await self.blocked()
        restore, _ = await self.restore_preview()
        async with self.sessions.begin() as db:
            await recovery.confirm_restore(db, self.id, restore, "user:1")
        with self.enable():
            await self.blocked()

    async def test_item_scope_is_insufficient_even_after_two_approvals(self):
        await self.post_count({self.product_id: 5})
        with self.enable():
            await self.blocked()

    async def test_warehouse_hold_rolls_back_even_when_importer_handles_error(self):
        await self.approve()
        async with self.sessions.begin() as db:
            shop_id = await db.scalar(select(Shop.id).where(Shop.code == "biketrek"))
            db.add(StockPublicationHold(id=str(uuid4()), shop_id=shop_id, warehouse_id=self.warehouse_id, assertions={}))
        with self.enable():
            await self.blocked("stock_publication_warehouse_held")
