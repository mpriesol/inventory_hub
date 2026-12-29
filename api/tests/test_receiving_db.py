from receiving_source_fixture import verified_receipt
"""Receiving ledger regressions in a guarded, disposable localhost PostgreSQL schema."""
from current_schema_fixture import apply_current_core_schema
import asyncio
import json
import os
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from inventory_hub.db_models import Product, Supplier, Warehouse, ReceivingStatus, ProductIdentifier, IdentifierType
from inventory_hub import config_io
from inventory_hub.db_models_ext import ReceivingLine, ReceivingSession, StockBalance, StockMovement, ScanEvent
from inventory_hub.routers import receiving_db as receiving
from inventory_hub.services.identifiers import ProductIdentifierService, IdentifierConflict
from inventory_hub.receiving_scan_models import ReceivingScanRequest
from inventory_hub.services.stock_balances import lock_stock_balances
from inventory_hub.database import get_session

TEST_URL = os.environ.get("CATALOG_TEST_DATABASE_URL", "")
D = Decimal


class ReceivingInputTests(unittest.TestCase):
    def test_box_inputs_require_distinct_valid_gtins_and_whole_units(self):
        from inventory_hub.services.supplier_packs import PackInput
        values = dict(box_gtin="10012345678902", piece_gtin="4006381333931", pieces=10)
        self.assertEqual(PackInput(**values).pieces, 10)
        for change in ({"pieces": 0}, {"pieces": 1.5}, {"pieces": True}, {"box_gtin": None},
                       {"box_gtin": "04006381333931"}, {"box_gtin": "10012345678903"},
                       {"piece_gtin": "0000000000000"}, {"piece_gtin": "BAD"}):
            with self.assertRaises(ValidationError):
                PackInput(**{**values, **change})

    def test_scan_operation_id_code_and_line_selection_validation(self):
        for data in ({"code": ""}, {"code": "   "}, {"code": "A" * 101},
                     {"code": "EAN", "request_id": "not-a-uuid"},
                     {"code": "EAN", "line_id": 0}, {"code": "EAN", "scanned_by": ""}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                receiving.ScanRequest(**data)
        request_id = uuid4()
        self.assertEqual(receiving.ScanRequest(code="EAN", request_id=str(request_id)).request_id, request_id)
        self.assertIsNone(receiving.ScanRequest(code="EAN").request_id)

    def test_invalid_quantities_are_rejected_before_database_writes(self):
        for value in ("0", "-1", "NaN", "Infinity", "0.0001"):
            with self.subTest(scan=value), self.assertRaises(ValidationError):
                receiving.ScanRequest(code="EAN", qty=value)
        for value in ("-1", "NaN", "Infinity", "0.0001"):
            with self.subTest(set_qty=value), self.assertRaises(ValidationError):
                receiving.SetQtyRequest(line_index=0, received_qty=value)
        self.assertEqual(receiving.SetQtyRequest(line_index=0, received_qty="0").received_qty, D("0"))


class ReceivingLifecycleEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_inactive_receipts_reject_direct_quantity_and_finalize_requests(self):
        app = FastAPI()
        app.include_router(receiving.router)
        db = AsyncMock()

        async def database():
            yield db

        app.dependency_overrides[get_session] = database
        mutations = {
            "set-qty": {"line_index": 0, "received_qty": "5"},
            "accept-all": {"only_pending": False},
            "reset-all": {},
            "scan": {"code": "ITEM"},
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for status in (ReceivingStatus.paused, ReceivingStatus.cancelled, ReceivingStatus.completed):
                receipt = SimpleNamespace(status=status)
                with patch.object(receiving, "_get_session_for_supplier", AsyncMock(return_value=receipt)):
                    for operation, payload in mutations.items():
                        with self.subTest(status=status, operation=operation):
                            response = await client.post(
                                f"/suppliers/receipt-test/receiving/sessions/1/{operation}", json=payload)
                            self.assertEqual(response.status_code, 400, response.text)
                            self.assertEqual(receipt.status, status)
                    if status != ReceivingStatus.completed:
                        response = await client.post(
                            "/suppliers/receipt-test/receiving/sessions/1/finalize", json={"force": True})
                        self.assertEqual(response.status_code, 400, response.text)
        db.add.assert_not_called()
        db.execute.assert_not_called()
        db.commit.assert_not_called()

    async def test_partial_receipt_needs_explicit_confirmation_before_any_writes(self):
        receipt = SimpleNamespace(status=ReceivingStatus.in_progress, lines=[SimpleNamespace(
            line_number=1, status="partial", ordered_qty=D("2"), received_qty=D("1"))])
        db = AsyncMock()
        with patch.object(receiving, "_get_session_for_supplier", AsyncMock(return_value=receipt)):
            with self.assertRaises(HTTPException) as error:
                await receiving.finalize_session("receipt-test", 1, receiving.FinalizeRequest(), db)
        self.assertEqual(error.exception.status_code, 400)
        self.assertIn("force=true", error.exception.detail)
        db.add.assert_not_called()
        db.execute.assert_not_called()
        db.commit.assert_not_called()


class ReceivingInvoicePathTests(unittest.IsolatedAsyncioTestCase):
    async def test_invoice_reference_rejects_paths_and_wrong_supplier_before_database_access(self):
        invalid = ("../private", "/tmp/private", r"C:\private", r"..\private",
                   "%2e%2e%2fprivate", "%252e%252e%252fprivate", "file%2fname",
                   "receipt-test:../private", "other-supplier:invoice", "receipt-test:",
                   ".", "..", "name\x00", "name\n")
        db = AsyncMock()
        for invoice_id in invalid:
            with self.subTest(invoice_id=invoice_id), self.assertRaises(HTTPException) as error:
                await receiving.create_session("receipt-test", receiving.CreateSessionRequest(invoice_id=invoice_id), db)
            self.assertEqual(error.exception.status_code, 400)
        db.execute.assert_not_called()
        db.add.assert_not_called()

    async def test_real_invoice_stems_and_matching_supplier_prefix_remain_supported(self):
        with TemporaryDirectory() as folder, patch.object(receiving.settings, "INVENTORY_DATA_ROOT", Path(folder)):
            directory = Path(folder) / "suppliers" / "receipt-test" / "invoices" / "csv"
            directory.mkdir(parents=True)
            for name in ("2_26_00683", "Invoice 2026-10.14", "Faktúra_001"):
                path = directory / f"{name}.csv"
                path.write_text("SCM;QTY;PRICE\nITEM;1;5\n")
                for invoice_id in (name, f"receipt-test:{name}"):
                    with self.subTest(invoice_id=invoice_id):
                        number = receiving._invoice_no_from_id(invoice_id, "receipt-test")
                        self.assertEqual(receiving._invoice_csv_path("receipt-test", number), path.resolve())
            with self.assertRaises(HTTPException) as error:
                receiving._invoice_csv_path("receipt-test", "missing")
            self.assertEqual(error.exception.status_code, 404)

    async def test_invoice_file_and_directory_symlinks_are_rejected_before_database_access(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "data"
            directory = root / "suppliers" / "receipt-test" / "invoices" / "csv"
            directory.mkdir(parents=True)
            outside = Path(folder) / "private.csv"
            outside.write_text("SCM;QTY;PRICE\nPRIVATE;1;5\n")
            linked = directory / "invoice.csv"
            linked.symlink_to(outside)
            db = AsyncMock()
            with patch.object(receiving.settings, "INVENTORY_DATA_ROOT", root):
                with self.assertRaises(HTTPException) as error:
                    await receiving.create_session("receipt-test",
                        receiving.CreateSessionRequest(invoice_id="invoice"), db)
                self.assertEqual(error.exception.status_code, 404)
                linked.unlink()
                directory.rmdir()
                directory.symlink_to(Path(folder), target_is_directory=True)
                with self.assertRaises(HTTPException) as error:
                    await receiving.create_session("receipt-test",
                        receiving.CreateSessionRequest(invoice_id="private"), db)
                self.assertEqual(error.exception.status_code, 404)
            db.execute.assert_not_called()
            db.add.assert_not_called()


@unittest.skipUnless(TEST_URL, "Set CATALOG_TEST_DATABASE_URL to an isolated localhost *_catalog_test DB")
class ReceivingDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        parsed = urlsplit(TEST_URL)
        if parsed.hostname not in ("localhost", "127.0.0.1") or not parsed.path.endswith("_catalog_test"):
            raise RuntimeError("Receiving tests require a dedicated localhost *_catalog_test database")
        self.schema = "receiving_test_" + uuid4().hex
        connection = await asyncpg.connect(TEST_URL)
        try:
            await connection.execute(f'CREATE SCHEMA "{self.schema}"')
            await connection.execute(f'SET search_path TO "{self.schema}"')
            root = Path(__file__).resolve().parents[2] / "infra" / "db-init"
            await connection.execute((root / "001_schema.sql").read_text())
            await connection.execute((root / "019_stock_tracking.sql").read_text())
            # 002 checks enum names across all schemas, so create this schema's
            # enum explicitly when other isolated test schemas already exist.
            await connection.execute("CREATE TYPE payment_status AS ENUM ('unpaid', 'partial', 'paid')")
            await connection.execute((root / "002_invoice_management.sql").read_text())
            await connection.execute((root / "007_order_stock.sql").read_text())
            await connection.execute((root / "010_stock_publication.sql").read_text())
            await connection.execute((root / "011_fifo.sql").read_text())
            await connection.execute((root / "012_product_editor.sql").read_text())
            await connection.execute((root / "013_receiving_scan_requests.sql").read_text())
            await connection.execute((root / "014_supplier_availability.sql").read_text())
            await connection.execute((root / "029_sku_policy.sql").read_text())
            await connection.execute((root / "059_sku_brand_management.sql").read_text())
            await apply_current_core_schema(connection)
            for name in ("003_uploaded_invoices.sql", "033_invoice_archive.sql", "051_invoice_processing.sql",
                         "052_receiving_operations.sql", "060_invoice_workflows.sql", "062_invoice_document_facts.sql",
                         "084_invoice_related_files.sql"):
                await connection.execute((root / name).read_text())
        finally:
            await connection.close()
        self.engine = create_async_engine(
            TEST_URL.replace("postgresql://", "postgresql+asyncpg://", 1),
            poolclass=NullPool, connect_args={"server_settings": {"search_path": self.schema}},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)
        self.index_patch = patch.object(receiving, "_update_invoice_status", return_value=True)
        self.index = self.index_patch.start()
        self.prefix_patch = patch.object(receiving, "_product_code_prefix", return_value="TEST-")
        self.prefix_patch.start()
        self.config_folder = TemporaryDirectory()
        self.config_patch = patch.object(config_io, "DATA_ROOT", Path(self.config_folder.name))
        self.config_patch.start()
        config_path = config_io.supplier_path("receipt-test")
        config_path.parent.mkdir(parents=True)
        config_path.write_text(json.dumps({"product_code_prefix": "TEST-"}))
        async with self.sessions() as db:
            supplier = Supplier(code="receipt-test", name="Test receiving supplier")
            warehouse = Warehouse(code="receipt-test", name="Test warehouse")
            product = Product(sku="RECEIPT-A", name="Test product")
            db.add_all([supplier, warehouse, product])
            await db.commit()
            self.supplier_id, self.warehouse_id, self.product_id = supplier.id, warehouse.id, product.id

    async def asyncTearDown(self):
        self.config_patch.stop()
        self.config_folder.cleanup()
        self.prefix_patch.stop()
        self.index_patch.stop()
        await self.engine.dispose()
        connection = await asyncpg.connect(TEST_URL)
        try:
            # Only the random schema created by this test, in the guarded DB.
            await connection.execute(f'DROP SCHEMA "{self.schema}" CASCADE')
        finally:
            await connection.close()

    async def make_session(self, rows=None, supplier_id=None):
        if rows is None:
            rows = [{"product_id": self.product_id, "received_qty": D("2"), "unit_price": D("5")}]
        async with self.sessions() as db:
            receipt = ReceivingSession(
                supplier_id=supplier_id or self.supplier_id, warehouse_id=self.warehouse_id,
                invoice_number="TEST-" + uuid4().hex, status=ReceivingStatus.in_progress,
                total_lines=len(rows), session_data={"keep": "existing metadata"},
            )
            db.add(receipt)
            await db.flush()
            for i, row in enumerate(rows, 1):
                values = {"ordered_qty": D("2"), "received_qty": D("0"), **row}
                db.add(ReceivingLine(
                    session_id=receipt.id, line_number=i,
                    status=receiving._status_for(values["received_qty"], values["ordered_qty"]), **values,
                ))
            await verified_receipt(db, receipt)
            await db.commit()
            return receipt.id

    async def finalize(self, session_id, supplier_code="receipt-test", force=False):
        async with self.sessions() as db:
            try:
                return await receiving.finalize_session(supplier_code, session_id, receiving.FinalizeRequest(force=force), db)
            except Exception:
                await db.rollback()
                raise

    async def counts(self, session_id):
        async with self.sessions() as db:
            receipt = await db.get(ReceivingSession, session_id)
            count = (await db.execute(select(func.count()).where(
                StockMovement.reference_type == "receiving_session", StockMovement.reference_id == str(session_id)
            ))).scalar_one()
            return receipt.status, count

    async def test_split_direct_orders_posts_only_the_physical_part(self):
        session_id = await self.make_session([{"ordered_qty": D("5"), "received_qty": D("2"),
            "product_id": self.product_id, "unit_price": D("5")}])
        async with self.sessions() as db:
            line_id = await db.scalar(select(ReceivingLine.id).where(ReceivingLine.session_id == session_id))
            stale = receiving.FinalizeRequest(force=True, direct_to_orders={line_id: "4"})
            with self.assertRaises(HTTPException):
                await receiving.finalize_session("receipt-test", session_id, stale, db)
            await db.rollback()
            split = receiving.FinalizeRequest(force=True, direct_to_orders={line_id: "3"})
            result = await receiving.finalize_session("receipt-test", session_id, split, db)
            self.assertEqual(D(result["direct_to_orders"][str(line_id)]), 3)
            self.assertEqual(result["total_received"], 2)
            self.assertEqual(result, await receiving.finalize_session("receipt-test", session_id, split, db))
            with self.assertRaises(HTTPException):
                await receiving.finalize_session("receipt-test", session_id, stale, db)
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.completed, 1))

    async def test_split_keeps_missing_goods_open_and_replays_without_posting_twice(self):
        session_id = await self.make_session([{"ordered_qty": D("5"), "received_qty": D("2"),
            "product_id": self.product_id, "unit_price": D("5")}])
        async with self.sessions() as db:
            line_id = await db.scalar(select(ReceivingLine.id).where(ReceivingLine.session_id == session_id))
            plan = receiving.FinalizeRequest(force=True, direct_to_orders={line_id: "1"}, open_remainder={line_id: "2"})
            result = await receiving.finalize_session("receipt-test", session_id, plan, db)
            self.assertEqual(D(result["open_remainder"][str(line_id)]), 2)
            self.assertEqual(result, await receiving.finalize_session("receipt-test", session_id, plan, db))
            summary = await receiving.get_session_summary("receipt-test", session_id, db)
            self.assertTrue(summary["mixed_continuation"])
            self.assertEqual(D(summary["direct_to_orders"][str(line_id)]), 1)
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.in_progress, 1))

    async def test_retry_returns_exact_committed_result_and_repairs_index(self):
        session_id = await self.make_session()
        self.index.side_effect = OSError("test index unavailable")
        with self.assertLogs(receiving.logger, level="WARNING"):
            result = await self.finalize(session_id)
        self.index.side_effect = None
        replay = await self.finalize(session_id)
        self.assertEqual(replay, result)
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.completed, 1))
        self.assertEqual(self.index.call_count, 2)
        async with self.sessions() as db:
            receipt = await db.get(ReceivingSession, session_id)
            self.assertEqual(receipt.session_data["keep"], "existing metadata")

    async def test_shared_balance_lock_distinguishes_existing_zero_from_new_and_rolled_back_rows(self):
        async with self.sessions() as db:
            product = Product(sku="RECEIPT-NEW-BALANCE", name="Product without stock balance")
            db.add(product)
            db.add(StockBalance(product_id=self.product_id, warehouse_id=self.warehouse_id))
            await db.commit()
            product_ids = {self.product_id, product.id}
            new_product_id = product.id

        async with self.sessions() as db:
            balances, created = await lock_stock_balances(db, product_ids, self.warehouse_id)
            self.assertEqual(set(balances), product_ids)
            self.assertEqual(created, {new_product_id})
            self.assertEqual(balances[self.product_id].qty_on_hand, D("0"))
            await db.rollback()

        async with self.sessions() as db:
            _, created = await lock_stock_balances(db, product_ids, self.warehouse_id)
            self.assertEqual(created, {new_product_id})
            await db.commit()

        async with self.sessions() as db:
            _, created = await lock_stock_balances(db, product_ids, self.warehouse_id)
            self.assertEqual(created, set())

    async def test_explicit_purchase_pack_conversion_keeps_invoice_values_and_replays_one_receipt(self):
        from inventory_hub.fifo_models import FifoLayer
        session_id = await self.make_session()
        async with self.sessions() as db:
            result = await receiving.set_line_unit("receipt-test", session_id, 0,
                receiving.SetUnitRequest(purchase_unit="pack", purchase_to_stock_factor="10"), db)
            await db.commit()
        self.assertEqual(D(result["line"]["stock_quantity"]), D("20"))
        self.assertEqual(D(result["line"]["stock_unit_cost"]), D("0.5"))
        result = await self.finalize(session_id)
        self.assertEqual(await self.finalize(session_id), result)
        self.assertEqual(result["movements_created"], 1)
        async with self.sessions() as db:
            line = await db.scalar(select(ReceivingLine).where(ReceivingLine.session_id == session_id))
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.product_id))
            layer = await db.scalar(select(FifoLayer).where(FifoLayer.product_id == self.product_id))
            self.assertEqual((line.received_qty, line.unit_price), (D("2"), D("5")))
            self.assertEqual((balance.qty_on_hand, balance.total_value), (D("20"), D("10")))
            self.assertEqual((layer.quantity_original, layer.unit_cost), (D("20"), D("0.5")))
            with self.assertRaises(HTTPException):
                await receiving.set_line_unit("receipt-test", session_id, 0,
                    receiving.SetUnitRequest(purchase_unit="pack", purchase_to_stock_factor="20"), db)

    async def test_conversion_target_change_blocks_finalization_without_stock(self):
        session_id = await self.make_session()
        async with self.sessions() as db:
            await receiving.set_line_unit("receipt-test", session_id, 0,
                receiving.SetUnitRequest(purchase_unit="pack", purchase_to_stock_factor="10"), db)
            await db.commit()
        async with self.sessions() as db:
            product = await db.get(Product, self.product_id)
            product.stock_unit = "pair"
            await db.commit()
        with self.assertRaises(HTTPException) as error:
            await self.finalize(session_id)
        self.assertEqual(error.exception.detail["code"], "receiving_unit_changed")
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.in_progress, 0))

    async def test_explicit_service_receipt_finishes_without_inventory_cost_or_stock(self):
        async with self.sessions() as db:
            product = await db.get(Product, self.product_id)
            product.item_type = "service"
            await db.commit()
        session_id = await self.make_session([{"product_id": self.product_id, "received_qty": D("2"), "unit_price": None}])
        result = await self.finalize(session_id)
        self.assertEqual(result["movements_created"], 0)
        self.assertEqual(result["skipped_lines"][0]["reason"], "service_outside_stock")
        self.assertEqual(await self.finalize(session_id), result)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(StockBalance)
                .where(StockBalance.product_id == self.product_id)), 0)
            from inventory_hub.services.stock_balances import StockItemRequiredError
            with self.assertRaisesRegex(StockItemRequiredError, "stock_item_required"):
                await lock_stock_balances(db, {self.product_id}, self.warehouse_id)
        from sqlalchemy.exc import IntegrityError
        async with self.sessions() as db:
            with self.assertRaises(IntegrityError):
                async with db.begin_nested():
                    db.add(StockBalance(product_id=self.product_id, warehouse_id=self.warehouse_id))
                    await db.flush()

    async def run_held_receipts(self, first_id, second_id):
        entered, release = asyncio.Event(), asyncio.Event()
        original = receiving._write_stock_for_line

        async def held(db, session, *args, **kwargs):
            result = await original(db, session, *args, **kwargs)
            if session.id == first_id and not entered.is_set():
                entered.set()
                await asyncio.wait_for(release.wait(), 5)
            return result

        with patch.object(receiving, "_write_stock_for_line", held):
            first = asyncio.create_task(self.finalize(first_id))
            await asyncio.wait_for(entered.wait(), 5)
            second = asyncio.create_task(self.finalize(second_id))
            try:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(second), 0.1)
            finally:
                release.set()
            return await asyncio.wait_for(asyncio.gather(first, second), 5)

    async def test_simultaneous_finalize_receives_once(self):
        session_id = await self.make_session()
        first, second = await self.run_held_receipts(session_id, session_id)
        self.assertEqual(first, second)
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.completed, 1))

    async def test_concurrent_receipts_create_one_balance_without_lost_stock(self):
        first_id = await self.make_session()
        second_id = await self.make_session([
            {"product_id": self.product_id, "received_qty": D("3"), "unit_price": D("10")}
        ])
        await self.run_held_receipts(first_id, second_id)
        async with self.sessions() as db:
            balance = (await db.execute(select(StockBalance).where(
                StockBalance.product_id == self.product_id, StockBalance.warehouse_id == self.warehouse_id,
            ))).scalar_one()
            self.assertEqual(balance.qty_on_hand, D("5"))
            self.assertEqual(balance.avg_cost, D("8"))
            self.assertEqual(balance.total_value, D("40"))

    async def test_existing_balance_concurrent_receipts_preserve_quantity_and_value(self):
        async with self.sessions() as db:
            from stock_tracking_fixture import confirmed_inventory
            db.add(confirmed_inventory(self.product_id, self.warehouse_id))
            db.add(StockBalance(product_id=self.product_id, warehouse_id=self.warehouse_id,
                                qty_on_hand=D("2"), avg_cost=D("5"), total_value=D("10")))
            await db.commit()
        first_id, second_id = await self.make_session(), await self.make_session()
        await self.run_held_receipts(first_id, second_id)
        async with self.sessions() as db:
            balance = (await db.execute(select(StockBalance).where(
                StockBalance.product_id == self.product_id, StockBalance.warehouse_id == self.warehouse_id,
            ))).scalar_one()
            self.assertEqual((balance.qty_on_hand, balance.avg_cost, balance.total_value), (D("6"), D("5"), D("30")))

    async def test_reverse_product_order_receipts_complete_without_deadlock(self):
        async with self.sessions() as db:
            product = Product(sku="RECEIPT-B", name="Test second product")
            db.add(product)
            await db.commit()
            second_product_id = product.id
        rows = [{"product_id": product_id, "received_qty": D("2"), "unit_price": D("5")}
                for product_id in (self.product_id, second_product_id)]
        first_id = await self.make_session(rows)
        second_id = await self.make_session(list(reversed(rows)))
        await asyncio.wait_for(asyncio.gather(self.finalize(first_id), self.finalize(second_id)), 5)
        async with self.sessions() as db:
            balances = (await db.execute(select(StockBalance).where(
                StockBalance.warehouse_id == self.warehouse_id,
            ))).scalars().all()
            self.assertEqual(len(balances), 2)
            self.assertTrue(all(balance.qty_on_hand == D("4") for balance in balances))

    async def test_simultaneous_scans_keep_both_increments(self):
        session_id = await self.make_session([
            {"product_id": self.product_id, "supplier_sku": "scan-item", "unit_price": D("5")}
        ])
        entered, release = asyncio.Event(), asyncio.Event()
        original = receiving._count_unexpected

        async def held(db, receipt_id):
            result = await original(db, receipt_id)
            if not entered.is_set():
                entered.set()
                await asyncio.wait_for(release.wait(), 5)
            return result

        async def scan():
            async with self.sessions() as db:
                result = await receiving.scan_code("receipt-test", session_id, receiving.ScanRequest(code="scan-item"), db)
                await db.commit()
                return result

        with patch.object(receiving, "_count_unexpected", held):
            first = asyncio.create_task(scan())
            await asyncio.wait_for(entered.wait(), 5)
            second = asyncio.create_task(scan())
            try:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(second), 0.1)
            finally:
                release.set()
            await asyncio.wait_for(asyncio.gather(first, second), 5)
        async with self.sessions() as db:
            line = (await db.execute(select(ReceivingLine).where(ReceivingLine.session_id == session_id))).scalar_one()
            self.assertEqual(line.received_qty, D("2"))

    async def test_unknown_cost_or_identity_blocks_entire_receipt_even_forced(self):
        for invalid in ({"product_id": self.product_id, "unit_price": None}, {"unit_price": D("5")}):
            with self.subTest(invalid=invalid):
                session_id = await self.make_session([
                    {"product_id": self.product_id, "received_qty": D("2"), "unit_price": D("5")},
                    {"received_qty": D("2"), **invalid},
                ])
                with self.assertRaises(HTTPException) as error:
                    await self.finalize(session_id, force=True)
                self.assertEqual(error.exception.status_code, 409)
                self.assertEqual(await self.counts(session_id), (ReceivingStatus.in_progress, 0))
        self.index.assert_not_called()

    async def test_new_ean_without_supplier_code_is_not_a_generated_product(self):
        session_id = await self.make_session([{"ean": "4006381333931", "received_qty": D("1"), "unit_price": D("5")}])
        with self.assertRaises(HTTPException) as error:
            await self.finalize(session_id, force=True)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(error.exception.detail["code"], "receiving_product_preparation_required")
        self.assertEqual(error.exception.detail["action"], "prepare_products")
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.in_progress, 0))
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(Product).where(Product.sku == "TEST-EAN-4006381333931")))

    async def test_receiving_links_supplier_source_without_changing_existing_canonical_sku(self):
        from inventory_hub.db_models_ext import ProductSupplySource
        from inventory_hub.db_models import SupplierProduct
        session_id = await self.make_session([{"product_id": self.product_id, "supplier_sku": "001234",
            "received_qty": D("1"), "unit_price": D("5")}])
        await self.finalize(session_id, force=True)
        async with self.sessions() as db:
            source = await db.scalar(select(SupplierProduct).where(SupplierProduct.supplier_id == self.supplier_id,
                SupplierProduct.supplier_sku == "001234"))
            self.assertIsNotNone(await db.scalar(select(ProductSupplySource).where(
                ProductSupplySource.supplier_product_id == source.id, ProductSupplySource.product_id == self.product_id)))
            self.assertEqual((await db.get(Product, self.product_id)).sku, "RECEIPT-A")

    async def test_unknown_supplier_code_requires_prepared_card_before_any_stock_write(self):
        session_id = await self.make_session([
            {"product_id": self.product_id, "received_qty": D("2"), "unit_price": D("5")},
            {"supplier_sku": "000124", "received_qty": D("2"), "unit_price": D("7")},
        ])
        with self.assertRaises(HTTPException) as error:
            await self.finalize(session_id)
        self.assertEqual(error.exception.detail["code"], "receiving_product_preparation_required")
        self.assertEqual(error.exception.detail["line_number"], 2)
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.in_progress, 0))
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(Product.id).where(Product.sku == "TEST-000124")))
            lines = list(await db.scalars(select(ReceivingLine).where(ReceivingLine.session_id == session_id)))
            self.assertEqual([line.received_qty for line in lines], [D("2"), D("2")])
            self.assertEqual([line.unit_price for line in lines], [D("5"), D("7")])
        self.index.assert_not_called()

    async def test_zero_quantity_does_not_create_product_balance_or_movement(self):
        session_id = await self.make_session([{"received_qty": D("0"), "unit_price": None}])
        result = await self.finalize(session_id, force=True)
        self.assertFalse(result["stock_movements_created"])
        self.assertEqual(result["products_created"], 0)
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.completed, 0))
        async with self.sessions() as db:
            count = (await db.execute(select(func.count()).where(StockBalance.warehouse_id == self.warehouse_id))).scalar_one()
            self.assertEqual(count, 0)

    async def test_error_after_ledger_append_rolls_back_without_index_update(self):
        session_id = await self.make_session()
        original = receiving._write_stock_for_line

        async def fail_after_write(*args, **kwargs):
            await original(*args, **kwargs)
            raise RuntimeError("test failure before commit")

        with patch.object(receiving, "_write_stock_for_line", fail_after_write), self.assertRaises(RuntimeError):
            await self.finalize(session_id)
        self.assertEqual(await self.counts(session_id), (ReceivingStatus.in_progress, 0))
        self.index.assert_not_called()
        result = await self.finalize(session_id)
        self.assertEqual(result["movements_created"], 1)

    async def test_cross_supplier_concurrent_receipts_share_one_barcode_identity(self):
        config_path = config_io.supplier_path("receipt-other")
        config_path.parent.mkdir(parents=True)
        config_path.write_text(json.dumps({"product_code_prefix": "OTHER-"}))
        async with self.sessions() as db:
            supplier = Supplier(code="receipt-other", name="Other test supplier")
            db.add(supplier)
            await db.commit()
            supplier_id = supplier.id
        ean = "4006381333931"
        async with self.sessions() as db:
            # Card creation is a distinct reviewed step before receiving.
            await ProductIdentifierService(db).add_identifier(self.product_id, ean)
            await db.commit()
        first_id = await self.make_session([{"supplier_sku": "new-a", "ean": ean, "received_qty": D("2"), "unit_price": D("5")}])
        second_id = await self.make_session([{"supplier_sku": "new-b", "ean": ean, "received_qty": D("2"), "unit_price": D("5")}], supplier_id)
        # Different supplier aliases for the same unique verified barcode reuse
        # one physical product, as shop pulls and catalog imports already do.
        with patch.object(receiving, "_product_code_prefix", side_effect=lambda code: "OTHER-" if code == "receipt-other" else "TEST-"):
            results = await asyncio.wait_for(asyncio.gather(
                self.finalize(first_id), self.finalize(second_id, "receipt-other")), 10)
        self.assertEqual(sum(result["products_created"] for result in results), 0)
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(Product.id).where(Product.sku.in_(("TEST-new-a", "OTHER-new-b")))))
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.product_id))
            self.assertEqual(balance.qty_on_hand, D("4"))
            self.assertEqual(await db.scalar(select(func.count()).select_from(ProductIdentifier).where(
                ProductIdentifier.product_id == self.product_id,
                ProductIdentifier.identifier_type == IdentifierType.supplier_sku)), 2)

    async def scan(self, session_id, request):
        async with self.sessions() as db:
            try:
                result = await receiving.scan_code("receipt-test", session_id, request, db)
                await db.commit()
                return result
            except Exception:
                await db.rollback()
                raise

    async def register_box(self):
        from inventory_hub.services import supplier_packs as packs
        async with self.sessions() as db:
            await ProductIdentifierService(db).add_identifier(self.product_id, "4006381333931")
            await db.flush()
            data = packs.PackInput(box_gtin="5901234123457", box_code="BOX/10",
                                   piece_gtin="4006381333931", pieces=10)
            preview = await packs.register(db, self.supplier_id, data, "test")
            self.assertEqual(preview["product_id"], self.product_id)
            self.assertEqual(await packs.active(db, self.supplier_id), [])
            request = data.model_copy(update={"confirmed_product_id": self.product_id})
            row = await packs.register(db, self.supplier_id, request, "test")
            self.assertEqual((await packs.register(db, self.supplier_id, request, "test"))["id"], row["id"])
            self.assertIsNone(await packs.lookup_scan(db, self.supplier_id + 1, data.box_gtin))
            await db.commit()
            return row

    async def test_box_scan_on_piece_invoice_is_exact_and_idempotent(self):
        from inventory_hub.services import supplier_packs as packs
        box = await self.register_box()
        sid = await self.make_session([{"product_id": self.product_id, "ean": box["piece_gtin"],
            "ordered_qty": D("20"), "unit_price": D("5")}])
        request = receiving.ScanRequest(code="0" + box["box_gtin"], qty="2", request_id=uuid4())
        first = await self.scan(sid, request)
        self.assertEqual(first["line"]["received_qty"], 20)
        self.assertEqual(first["pack"]["stock_qty"], 20)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(StockMovement)), 0)
            await packs.disable(db, self.supplier_id, box["id"], "test")
            await db.commit()
        self.assertTrue((await self.scan(sid, request))["replayed"])
        self.assertEqual(await self.finalize(sid), await self.finalize(sid))
        async with self.sessions() as db:
            move = (await db.scalars(select(StockMovement))).one()
            self.assertEqual((move.quantity, move.unit_cost), (D(20), D(5)))
            event = (await db.scalars(select(ScanEvent))).one()
            self.assertEqual((event.scanned_code, event.quantity), (request.code, D(20)))

    async def test_box_invoice_needs_explicit_factor_and_never_adds_piece_alias(self):
        box = await self.register_box()
        sid = await self.make_session([{"product_id": self.product_id, "ean": box["box_gtin"],
            "supplier_sku": "BOX/10", "unit_price": D("50")}])
        request = receiving.ScanRequest(code=box["box_gtin"], qty="2", request_id=uuid4())
        with self.assertRaises(HTTPException):
            await self.scan(sid, request)
        async with self.sessions() as db:
            await receiving.set_line_unit("receipt-test", sid, 0,
                receiving.SetUnitRequest(purchase_unit="pack", purchase_to_stock_factor="10"), db)
            await db.commit()
        with self.assertRaises(HTTPException):
            await self.scan(sid, receiving.ScanRequest(code=box["piece_gtin"], request_id=uuid4()))
        result = await self.scan(sid, request)
        self.assertEqual(result["line"]["received_qty"], 2)
        self.assertEqual(D(result["line"]["stock_quantity"]), D(20))
        self.assertEqual(D(result["line"]["stock_unit_cost"]), D(5))
        self.assertEqual(await self.finalize(sid), await self.finalize(sid))
        async with self.sessions() as db:
            move = (await db.scalars(select(StockMovement))).one()
            self.assertEqual((move.quantity, move.unit_cost), (D(20), D(5)))
            self.assertIsNone(await db.scalar(select(ProductIdentifier.id).where(
                ProductIdentifier.value.in_([box["box_gtin"], "BOX/10"]))))
            self.assertIsNone(await db.scalar(select(StockMovement.id).where(StockMovement.quantity == D(200))))

    async def test_box_identity_conflicts_and_multiple_receipt_lines(self):
        from inventory_hub.services import supplier_packs as packs
        box = await self.register_box()
        sid = await self.make_session([{"product_id": self.product_id, "ean": box["piece_gtin"],
            "ordered_qty": D(10), "unit_price": price} for price in (D(1), D(2))])
        request = receiving.ScanRequest(code=box["box_gtin"], request_id=uuid4())
        with self.assertRaises(HTTPException) as error:
            await self.scan(sid, request)
        self.assertEqual(error.exception.detail["code"], "scan_line_ambiguous")
        selected = request.model_copy(update={"line_id": error.exception.detail["line_ids"][1]})
        self.assertEqual((await self.scan(sid, selected))["line"]["received_qty"], 10)
        async with self.sessions() as db:
            for change in ({"pieces": 12}, {"confirmed_product_id": self.product_id + 5}):
                with self.assertRaises(HTTPException):
                    await packs.register(db, self.supplier_id, packs.PackInput(
                        box_gtin=box["box_gtin"], piece_gtin=box["piece_gtin"],
                        **{"pieces": 10, "confirmed_product_id": self.product_id, **change}), "test")
            await ProductIdentifierService(db).add_identifier(self.product_id, box["box_gtin"])
            await db.commit()
        with self.assertRaises(HTTPException):
            await self.scan(sid, selected.model_copy(update={"request_id": uuid4()}))

    async def test_ten_physical_scans_and_retries_add_exactly_ten_then_finalize_once(self):
        ean = "4006381333931"
        session_id = await self.make_session([{"product_id": self.product_id, "ean": ean,
            "ordered_qty": D("10"), "unit_price": D("5")}])
        requests = [receiving.ScanRequest(code=ean, request_id=uuid4()) for _ in range(10)]
        for position, request in enumerate(requests, 1):
            result = await self.scan(session_id, request)
            self.assertEqual(result["line"]["received_qty"], position)
            self.assertFalse(result["replayed"])
            self.assertEqual(result["line"]["product_code"], "RECEIPT-A")
        first_retry = await self.scan(session_id, requests[0])
        self.assertEqual(first_retry["line"]["received_qty"], 1, "Replay returns the original committed result")
        self.assertTrue(first_retry["replayed"])
        result = await self.finalize(session_id)
        replay = await self.scan(session_id, requests[-1])
        self.assertTrue(replay["replayed"], "A successful old scan is recoverable after finalize")
        self.assertEqual(result, await self.finalize(session_id))
        async with self.sessions() as db:
            line = await db.scalar(select(ReceivingLine).where(ReceivingLine.session_id == session_id))
            self.assertEqual(line.received_qty, D("10"))
            self.assertEqual(await db.scalar(select(func.count()).select_from(ScanEvent).where(
                ScanEvent.receiving_session_id == session_id)), 10)
            self.assertEqual(await db.scalar(select(func.count()).select_from(ReceivingScanRequest).where(
                ReceivingScanRequest.session_id == session_id)), 10)
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.product_id))
            self.assertEqual(balance.qty_on_hand, D("10"))

    async def test_simultaneous_same_scan_uuid_adds_once_and_payload_reuse_conflicts(self):
        session_id = await self.make_session([{"product_id": self.product_id, "supplier_sku": "scan-item", "unit_price": D("5")}])
        request = receiving.ScanRequest(code="scan-item", request_id=uuid4())
        results = await asyncio.wait_for(asyncio.gather(self.scan(session_id, request), self.scan(session_id, request)), 5)
        self.assertEqual(sorted(result["replayed"] for result in results), [False, True])
        self.assertTrue(all(result["line"]["received_qty"] == 1 for result in results))
        for changed in ({"qty": "2"}, {"code": "other"}, {"scanned_by": "other"}):
            with self.subTest(changed=changed), self.assertRaises(HTTPException) as error:
                await self.scan(session_id, receiving.ScanRequest(**{**request.model_dump(), **changed}))
            self.assertEqual(error.exception.status_code, 409)
            self.assertEqual(error.exception.detail["code"], "scan_request_conflict")
        second_id = await self.make_session([{"product_id": self.product_id, "supplier_sku": "scan-item", "unit_price": D("5")}])
        with self.assertRaises(HTTPException) as error:
            await self.scan(second_id, request)
        self.assertEqual(error.exception.detail["code"], "scan_request_conflict")

    async def test_scan_retry_after_quantity_reset_does_not_reapply_old_operation(self):
        session_id = await self.make_session([{"product_id": self.product_id, "supplier_sku": "scan-item", "unit_price": D("5")}])
        request = receiving.ScanRequest(code="scan-item", request_id=uuid4())
        await self.scan(session_id, request)
        async with self.sessions() as db:
            await receiving.reset_all_items("receipt-test", session_id, db)
            await db.commit()
        self.assertTrue((await self.scan(session_id, request))["replayed"])
        async with self.sessions() as db:
            line = await db.scalar(select(ReceivingLine).where(ReceivingLine.session_id == session_id))
            self.assertEqual(line.received_qty, D("0"))

    async def test_successful_scan_replays_after_pause_or_cancel_but_new_scan_cannot_mutate(self):
        session_id = await self.make_session([{"product_id": self.product_id,
            "supplier_sku": "scan-item", "unit_price": D("5")}])
        request = receiving.ScanRequest(code="scan-item", request_id=uuid4())
        original = await self.scan(session_id, request)
        for status in (ReceivingStatus.paused, ReceivingStatus.cancelled):
            async with self.sessions() as db:
                (await db.get(ReceivingSession, session_id)).status = status
                await db.commit()
            self.assertEqual(await self.scan(session_id, request), {**original, "replayed": True})
            with self.assertRaises(HTTPException) as error:
                await self.scan(session_id, receiving.ScanRequest(code="scan-item", request_id=uuid4()))
            self.assertEqual(error.exception.status_code, 400)
            with self.assertRaises(HTTPException) as error:
                await self.finalize(session_id, force=True)
            self.assertEqual(error.exception.status_code, 400)
            self.assertEqual(await self.counts(session_id), (status, 0))
            async with self.sessions() as db:
                line = await db.scalar(select(ReceivingLine).where(ReceivingLine.session_id == session_id))
                self.assertEqual(line.received_qty, D("1"))
                self.assertEqual(await db.scalar(select(func.count()).select_from(ScanEvent).where(
                    ScanEvent.receiving_session_id == session_id)), 1)

    async def test_receipt_records_authenticated_actor_and_replay_preserves_original_actor(self):
        def authenticated(user_id):
            request = Request({"type": "http", "method": "POST", "headers": []})
            request.state.hub_user = {"id": user_id, "username": "test-operator"}
            return request

        session_id = await self.make_session([{"product_id": self.product_id,
            "supplier_sku": "scan-item", "unit_price": D("5")}])
        scan = receiving.ScanRequest(code="scan-item", request_id=uuid4(), scanned_by="untrusted-payload-name")
        async with self.sessions() as db:
            await receiving.scan_code("receipt-test", session_id, scan, db, authenticated(7))
            await db.commit()
        async with self.sessions() as db:
            replay = await receiving.scan_code("receipt-test", session_id, scan, db, authenticated(8))
            self.assertTrue(replay["replayed"])
            await receiving.set_line_quantity("receipt-test", session_id,
                receiving.SetQtyRequest(line_index=0, received_qty="2"), db, authenticated(8))
            await db.commit()
        async with self.sessions() as db:
            original = await receiving.finalize_session("receipt-test", session_id,
                receiving.FinalizeRequest(), db, authenticated(9))
        async with self.sessions() as db:
            replay = await receiving.finalize_session("receipt-test", session_id,
                receiving.FinalizeRequest(), db, authenticated(10))
            self.assertEqual(replay, original)
            events = (await db.scalars(select(ScanEvent).where(
                ScanEvent.receiving_session_id == session_id).order_by(ScanEvent.id))).all()
            self.assertEqual([event.scanned_by for event in events], ["user:7", "user:8"])
            movement = await db.scalar(select(StockMovement).where(
                StockMovement.reference_type == "receiving_session", StockMovement.reference_id == str(session_id)))
            self.assertEqual(movement.created_by, "user:9")

    async def test_unexpected_scan_is_idempotent_too(self):
        session_id = await self.make_session()
        request = receiving.ScanRequest(code="UNKNOWN-CODE", request_id=uuid4())
        result = await self.scan(session_id, request)
        replay = await self.scan(session_id, request)
        self.assertEqual(result["status"], "unexpected")
        self.assertEqual(result["summary"]["unexpected"], 1)
        self.assertEqual(replay, {**result, "replayed": True})

    async def test_ambiguous_invoice_rows_need_explicit_line_and_keep_costs_separate(self):
        ean = "4006381333931"
        session_id = await self.make_session([
            {"product_id": self.product_id, "ean": ean, "ordered_qty": D("1"), "unit_price": D("80")},
            {"product_id": self.product_id, "ean": ean, "ordered_qty": D("1"), "unit_price": D("90")},
        ])
        with self.assertRaises(HTTPException) as error:
            await self.scan(session_id, receiving.ScanRequest(code=ean, request_id=uuid4()))
        self.assertEqual(error.exception.detail["code"], "scan_line_ambiguous")
        for line_id in error.exception.detail["line_ids"]:
            await self.scan(session_id, receiving.ScanRequest(code=ean, request_id=uuid4(), line_id=line_id))
        with self.assertRaises(HTTPException) as error:
            await self.scan(session_id, receiving.ScanRequest(code="OTHER", request_id=uuid4(), line_id=line_id))
        self.assertEqual(error.exception.detail["code"], "scan_line_mismatch")
        await self.finalize(session_id)
        async with self.sessions() as db:
            movements = (await db.execute(select(StockMovement).where(
                StockMovement.reference_type == "receiving_session", StockMovement.reference_id == str(session_id)
            ).order_by(StockMovement.id))).scalars().all()
            self.assertEqual([(row.quantity, row.unit_cost) for row in movements], [(D("1"), D("80")), (D("1"), D("90"))])

    async def test_finalize_revalidates_preassigned_product_and_rolls_back_every_line(self):
        ean = "4006381333931"
        async with self.sessions() as db:
            other = Product(sku="TEST-collision", name="Other owner")
            db.add(other)
            await db.flush()
            await ProductIdentifierService(db).add_identifier(other.id, ean)
            await db.commit()
        for identity in ({"ean": ean}, {"supplier_sku": "collision"}):
            with self.subTest(identity=identity):
                session_id = await self.make_session([
                    {"product_id": self.product_id, "received_qty": D("2"), "unit_price": D("5")},
                    {"product_id": self.product_id, "received_qty": D("2"), "unit_price": D("5"), **identity},
                ])
                with self.assertRaises(HTTPException) as error:
                    await self.finalize(session_id)
                self.assertEqual(error.exception.detail["code"], "receiving_identity_conflict")
                self.assertEqual(await self.counts(session_id), (ReceivingStatus.in_progress, 0))

    async def test_compound_ean_receipt_matches_each_barcode_and_creates_individual_identifiers(self):
        eans = ("5901234123457", "4006381333931")
        session_id = await self.make_session([{"product_id": self.product_id,
            "supplier_sku": "compound", "ean": "/".join(eans), "unit_price": D("5")}])
        for ean in eans:
            await self.scan(session_id, receiving.ScanRequest(code=ean, request_id=uuid4()))
        result = await self.finalize(session_id)
        self.assertEqual(result["products_created"], 0)
        async with self.sessions() as db:
            values = await ProductIdentifierService(db).get_all_barcodes(self.product_id)
            self.assertEqual(set(values), set(eans))

    async def test_unverified_barcode_lookup_never_selects_first_owner(self):
        async with self.sessions() as db:
            other = Product(sku="SECOND-UNVERIFIED", name="Other product")
            db.add(other)
            await db.flush()
            identifiers = ProductIdentifierService(db)
            await identifiers.add_identifier(self.product_id, "12345")
            await identifiers.add_identifier(other.id, "12345")
            with self.assertRaises(IdentifierConflict) as error:
                await identifiers.find_product_by_barcode("12345")
            self.assertEqual(error.exception.product_ids, sorted([self.product_id, other.id]))
            with self.assertRaises(ValueError):
                await identifiers.find_product_by_identifier("ANY", IdentifierType.supplier_sku)


    async def test_scan_migration_is_repeatable_preserves_receipt_and_widens_compound_ean(self):
        session_id = await self.make_session([{"product_id": self.product_id, "ean": "5901234123457/4006381333931",
            "ordered_qty": D("2"), "unit_price": D("5")}])
        async with self.sessions() as db:
            before = (await db.execute(text("SELECT line_fingerprint, ean FROM receiving_lines WHERE session_id=:id"),
                {"id": session_id})).one()
        connection = await asyncpg.connect(TEST_URL)
        try:
            await connection.execute(f'SET search_path TO "{self.schema}"')
            root = Path(__file__).resolve().parents[2] / "infra" / "db-init"
            await connection.execute((root / "013_receiving_scan_requests.sql").read_text())
            maximum = await connection.fetchval("SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_schema=current_schema() AND table_name='receiving_lines' AND column_name='ean'")
            self.assertEqual(maximum, 255)
        finally:
            await connection.close()
        async with self.sessions() as db:
            after = (await db.execute(text("SELECT line_fingerprint, ean FROM receiving_lines WHERE session_id=:id"),
                {"id": session_id})).one()
            self.assertEqual(after, before)


    async def test_same_uuid_in_concurrent_different_sessions_is_a_conflict_not_two_scans(self):
        rows = [{"product_id": self.product_id, "supplier_sku": "scan-item", "unit_price": D("5")}]
        first_id, second_id = await self.make_session(rows), await self.make_session(rows)
        request = receiving.ScanRequest(code="scan-item", request_id=uuid4())
        results = await asyncio.wait_for(asyncio.gather(
            self.scan(first_id, request), self.scan(second_id, request), return_exceptions=True), 5)
        errors = [result for result in results if isinstance(result, Exception)]
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], HTTPException)
        self.assertEqual(errors[0].detail["code"], "scan_request_conflict")
        async with self.sessions() as db:
            total = await db.scalar(select(func.sum(ReceivingLine.received_qty)).where(
                ReceivingLine.session_id.in_((first_id, second_id))))
            self.assertEqual(total, D("1"))

    async def test_failed_scan_rolls_back_quantity_and_original_uuid_can_be_retried(self):
        session_id = await self.make_session([{"product_id": self.product_id, "supplier_sku": "scan-item", "unit_price": D("5")}])
        request = receiving.ScanRequest(code="scan-item", request_id=uuid4())
        with patch.object(receiving, "_count_unexpected", AsyncMock(side_effect=RuntimeError("test before commit"))):
            with self.assertRaises(RuntimeError):
                await self.scan(session_id, request)
        result = await self.scan(session_id, request)
        self.assertEqual(result["line"]["received_qty"], 1)
        self.assertFalse(result["replayed"])
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(ScanEvent).where(
                ScanEvent.receiving_session_id == session_id)), 1)

    async def test_receipt_accepts_another_registered_ean_for_the_same_assigned_product(self):
        first_ean, second_ean = "5901234123457", "4006381333931"
        async with self.sessions() as db:
            identifiers = ProductIdentifierService(db)
            await identifiers.add_identifier(self.product_id, first_ean)
            await identifiers.add_identifier(self.product_id, second_ean)
            await db.commit()
        session_id = await self.make_session([{"product_id": self.product_id, "ean": first_ean, "unit_price": D("5")}])
        result = await self.scan(session_id, receiving.ScanRequest(code=second_ean, request_id=uuid4()))
        self.assertEqual(result["line"]["product_id"], self.product_id)
        self.assertEqual(result["line"]["received_qty"], 1)


    async def test_manual_quantity_preserves_long_compound_ean_without_overflowing_scan_event(self):
        ean = "5901234123457"
        raw_ean = "/".join([ean, "4006381333931"] * 5)
        self.assertGreater(len(raw_ean), 100)
        session_id = await self.make_session([{"product_id": self.product_id, "ean": raw_ean,
            "ordered_qty": D("2"), "unit_price": D("5")}])
        async with self.sessions() as db:
            result = await receiving.set_line_quantity("receipt-test", session_id,
                receiving.SetQtyRequest(line_index=0, received_qty="2"), db)
            await db.commit()
            self.assertEqual(result["line"]["ean"], raw_ean)
            event = await db.scalar(select(ScanEvent).where(ScanEvent.receiving_session_id == session_id))
            self.assertEqual((event.scanned_code, event.match_method, event.quantity), (ean, "manual", D("2")))
            line = await db.get(ReceivingLine, event.receiving_line_id)
            self.assertEqual(line.ean, raw_ean)
        result = await self.finalize(session_id)
        self.assertEqual(result["total_received"], 2)
        self.assertEqual(result["movements_created"], 1)

    async def test_manual_quantity_uses_real_supplier_or_canonical_code_without_truncating_source(self):
        source = "/".join(["not-a-barcode"] * 12)
        for supplier_sku, expected_code in (("REAL-SUPPLIER-CODE", "REAL-SUPPLIER-CODE"), (None, "RECEIPT-A")):
            with self.subTest(supplier_sku=supplier_sku):
                session_id = await self.make_session([{"product_id": self.product_id, "ean": source,
                    "supplier_sku": supplier_sku, "unit_price": D("5")}])
                async with self.sessions() as db:
                    await receiving.set_line_quantity("receipt-test", session_id,
                        receiving.SetQtyRequest(line_index=0, received_qty="1"), db)
                    await db.commit()
                    event = await db.scalar(select(ScanEvent).where(ScanEvent.receiving_session_id == session_id))
                    self.assertEqual(event.scanned_code, expected_code)
                    line = await db.get(ReceivingLine, event.receiving_line_id)
                    self.assertEqual(line.ean, source)
