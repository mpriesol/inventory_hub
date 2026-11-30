"""PostgreSQL regression tests for local Atomer exports and retry recovery."""

from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import asyncio
import csv
import hashlib
import io
import unittest

import asyncpg
from sqlalchemy import func, select
import test_receiving_db as fixture
from test_atomer_availability import buyers
from inventory_hub import config_io
from inventory_hub.atomer_availability_models import (
    AtomerAvailabilitySettings as Settings,
    AtomerAvailabilityRun as Run,
    AtomerAvailabilityAdminSource as AdminSource,
)
from inventory_hub.atomer_availability_types import (
    Configure,
    RunInput,
    ExportInput,
    Override,
    EditInput,
    RowFilter,
    ReceiptQuantityInput,
)
from inventory_hub.db_models import ProductIdentifier, IdentifierType
from inventory_hub.db_models_ext import StockBalance, StockMovement
from inventory_hub.services import atomer_availability as service
from inventory_hub.services import atomer_availability_worker as worker


@unittest.skipUnless(
    fixture.TEST_URL,
    "Set CATALOG_TEST_DATABASE_URL to an isolated localhost *_catalog_test DB",
)
class AtomerAvailabilityDatabaseTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixture.ReceivingDatabaseTests.asyncTearDown
    make_session = fixture.ReceivingDatabaseTests.make_session
    finalize = fixture.ReceivingDatabaseTests.finalize

    async def asyncSetUp(self):
        await fixture.ReceivingDatabaseTests.asyncSetUp(self)
        conn = await asyncpg.connect(fixture.TEST_URL)
        try:
            await conn.execute(f'SET search_path TO "{self.schema}"')
            await conn.execute(
                (
                    Path(__file__).resolve().parents[2]
                    / "infra/db-init/055_atomer_availability.sql"
                ).read_text()
            )
            root = Path(__file__).resolve().parents[2] / "infra/db-init"
            for filename in ("015_stock_sync.sql", "025_stock_native.sql", "026_stock_delta.sql",
                             "036_stock_sync_dirty.sql", "057_setting_catalogs.sql", "063_stock_sync_supplier_scope.sql", "064_atomer_feed_access.sql", "067_atomer_inventory.sql"):
                await conn.execute((root / filename).read_text())
        finally:
            await conn.close()
        config_io.save_shop(
            "xtrek",
            {
                "upgates_full_export_url_csv": "https://upgates.example.invalid/existing.csv",
                "atomer_availability": {
                    "export_url": "https://atomer.example.invalid/buyers.xml"
                },
            },
        )

    async def configure(self, payload=None):
        payload = payload or Configure(
            request_id=uuid4(),
            expected_revision=0,
            enabled=True,
            warehouse_code="receipt-test",
        )
        async with self.sessions() as db:
            result = await service.configure(db, payload)
            await db.commit()
            return result

    async def queue(self, payload=None):
        payload = payload or RunInput(request_id=uuid4(), warehouse_code="receipt-test")
        async with self.sessions() as db:
            result = await service.enqueue(db, payload)
            await db.commit()
            return result

    async def stock(self):
        receipt = await self.make_session(
            [
                {
                    "product_id": self.product_id,
                    "ordered_qty": D(5),
                    "received_qty": D(5),
                    "unit_price": D(7),
                }
            ]
        )
        await self.finalize(receipt)
        async with self.sessions() as db:
            balance = await db.scalar(
                select(StockBalance).where(StockBalance.product_id == self.product_id)
            )
            balance.qty_reserved, balance.qty_quarantined = D(2), D(1)
            await db.commit()

    async def ready(self, raw=None):
        queued = await self.queue()
        async with self.sessions() as db:
            run = await db.get(Run, queued["id"])
            await service.prepare(
                db,
                run,
                {"export_url": raw or buyers({})},
                service.now(),
                service.digest(service.source_config()),
            )
            await db.commit()
            return service.dto(run)

    async def snapshot(self):
        async with self.sessions() as db:
            balance = await db.scalar(
                select(StockBalance).where(StockBalance.product_id == self.product_id)
            )
            return (
                (
                    str(balance.qty_on_hand),
                    str(balance.qty_reserved),
                    str(balance.qty_quarantined),
                    str(balance.total_value),
                    await db.scalar(select(func.count()).select_from(StockMovement)),
                )
                if balance
                else None
            )

    async def test_legacy_preview_explains_real_csv_fields_and_filters_each_issue(self):
        await self.stock()
        prior = await self.ready()
        current = await self.ready()
        async with self.sessions() as db:
            old, run = await db.get(Run, prior['id']), await db.get(Run, current['id'])
            row = next(r for r in run.document['rows'] if r.get('product_id') == self.product_id)
            exported_at = run.source_fetched_at - timedelta(minutes=10)
            old.status, old.completed_at, old.export_hash = 'exported', exported_at, 'd' * 64
            exported = dict(row, current_visibility=True, proposed_visibility=False,
                            current_availability='overíme', proposed_availability='SKLADOM', status='changed', reasons=[])
            old.document = {**old.document, 'rows': [exported]}
            saved = dict(exported, proposed_availability='do 5 dní', current_visibility=False,
                         unconfirmed_export_at=exported_at.isoformat())
            run.document = {**run.document, 'delivery_check': 1, 'rows': [
                saved, dict(exported, code='BROKEN', status='blocked', reasons=['source_duplicate_code']),
                dict(exported, code='FEED', status='unchanged', warnings=['supplier_evidence_unknown']),
            ]}
            await db.commit()
            page = await service.get_run(db, run.id, view='unconfirmed')
            self.assertEqual(page['rows'][0]['unconfirmed_fields'], {'availability': 'SKLADOM'})
            self.assertEqual((page['summary']['pending_linked'], page['summary']['pending_visibility']), (1, 0))
            for view, code in [('source_issues', 'BROKEN'), ('supplier_issues', 'FEED')]:
                page = await service.get_run(db, run.id, view=view)
                self.assertEqual([r['code'] for r in page['rows'] if r['matches_filter']], [code])

    async def test_audited_zero_does_not_publish_unexplained_positive_or_override_quantity(self):
        from inventory_hub.services import stock_adjustments, availability_catalog
        from inventory_hub.stock_adjustment_types import StockAdjustmentApply, StockAdjustmentPreview
        root = Path(__file__).resolve().parents[2] / "infra/db-init"
        conn = await asyncpg.connect(fixture.TEST_URL)
        try:
            await conn.execute(f'SET search_path TO "{self.schema}"')
            await conn.execute((root / "017_stock_adjustments.sql").read_text())
        finally:
            await conn.close()
        async with self.sessions() as db:
            preview = await stock_adjustments.preview(db, StockAdjustmentPreview(request_id=uuid4(), sku="RECEIPT-A",
                warehouse_code="receipt-test", counted_quantity="0", counted_at=service.now(),
                source_reference="Initial count", operator_name="Test", reason="Physical count"))
            await stock_adjustments.apply(db, preview["id"], StockAdjustmentApply(preview_hash=preview["preview_hash"],
                 confirmed=True, quantities_verified=True, costs_documented=True))
            await db.commit()
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.product_id))
            balance.qty_on_hand = D(4)  # Simulate an unverified legacy edit with no post-cutover movement.
            await db.commit()
        async with self.sessions() as db:
            for expected, has_override in (("overíme", False), ("do 5 dní", True)):
                if has_override:
                    await availability_catalog.apply_product_overrides(db, [{"product_id": self.product_id,
                        "expected_revision": 0, "label": expected}], request_id=str(uuid4()), actor="user:7")
                    await db.commit()
                run = await db.get(Run, (await self.ready())["id"])
                row = service.receipt_quantity_rows(run.document["rows"])[0]
                self.assertEqual(row["proposed_availability"], expected)
                self.assertIsNone(row["qty_available"])
                self.assertEqual(row["receipt_quantity_status"], "blocked")
                self.assertEqual(row["receipt_quantity_reason"], "stock_unconfirmed")

    async def test_buyers_daily_updates_verified_visible_variant_without_parent_record(self):
        from inventory_hub.db_models import Product
        from inventory_hub.services import atomer_daily_feed as feed
        await self.configure()
        await self.stock()
        async with self.sessions() as db:
            (await db.get(Product, self.product_id)).brand = "Northfinder"
            await db.commit()

        async def preview(visible, *siblings):
            ready = await self.ready(buyers({"PRODUCT_ID": "RECEIPT-A", "PARENT_ID": "00042-FAMILY",
                "MANUFACTURER": "Northfinder", "AVAILABILITY": "overíme", "VISIBILITY": visible}, *siblings))
            async with self.sessions() as db:
                run = await db.get(Run, ready["id"])
                return await feed.daily_snapshot(db, run.document["rows"])

        output = await preview("1")
        self.assertEqual(list(csv.reader(io.StringIO(output["csv"]), delimiter=";")), [
            ["Katalógové číslo", "Katalógové číslo rodiča", "Viditeľnosť", "Dodacia doba"],
            ["RECEIPT-A", "00042-FAMILY", "1", "SKLADOM"]])
        self.assertIsNone(await preview("0"))  # No proof the parent can be revealed.
        self.assertIsNone(await preview("1", {"PRODUCT_ID": "OTHER", "PARENT_ID": "00042-FAMILY",
                                              "MANUFACTURER": "Another manufacturer"}))
        self.assertIsNone(await preview("1", {"PRODUCT_ID": "00042-FAMILY"}, {"PRODUCT_ID": "00042-FAMILY"}))

    async def test_restricted_daily_availability_reader_brand_parent_credential_and_latest_attempt(self):
        from inventory_hub.atomer_availability_types import FeedAccessInput
        from inventory_hub.db_models import Product
        from inventory_hub.services import atomer_daily_feed as feed
        await self.configure()
        await self.stock()
        async with self.sessions() as db:
            first = await feed.configure_access(db, FeedAccessInput(expected_revision=0, enabled=True), "user:1")
            token = hashlib.sha256(first["password"].encode()).hexdigest()
            opts = await service.options(db)
            self.assertEqual(first["username"], "northfinder")
            self.assertNotIn(first["password"], str(opts))
            self.assertNotIn(token, str(opts))
            self.assertTrue(opts["northfinder_feed_access"]["enabled"])
            with self.assertRaisesRegex(service.ExportError, "settings_changed"):
                await feed.configure_access(db, FeedAccessInput(expected_revision=0, enabled=True), "user:2")
            # Keep the configured scheduled reader fresh for this isolated test.
            (await db.get(Settings, 1)).next_run_at = service.now() + timedelta(days=1)
            (await db.get(Product, self.product_id)).brand = "Northfinder"
            await db.commit()

        catalog = buyers({"PRODUCT_ID": "PARENT", "MANUFACTURER": "NORTHFINDER", "VISIBILITY": "0"},
            {"PRODUCT_ID": "RECEIPT-A", "PARENT_ID": "PARENT", "MANUFACTURER": "Northfinder"},
            {"PRODUCT_ID": "FOREIGN", "MANUFACTURER": "Another brand"})
        async with self.sessions() as db:
            queued = await service.enqueue(db, RunInput(request_id=uuid4()), trigger="daily")
            run = await db.get(Run, queued["id"])
            await service.prepare(db, run, {"export_url": catalog}, service.now(), service.digest(service.source_config()))
            await service.export(db, run.id, ExportInput(expected_revision=run.revision))
            await db.commit()
            content, _, sha = await feed.download(db, token)
            cells = list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
            self.assertEqual([r[0] for r in cells], ["Katalógové číslo", "PARENT", "RECEIPT-A"])
            self.assertEqual(len(cells[0]), 4)
            self.assertEqual(hashlib.sha256(content).hexdigest(), sha)
            self.assertNotIn("FOREIGN", content.decode())
            self.assertNotIn("Počet kusov", content.decode())
            for foreign in (None, False):
                mixed_rows = [dict(r) for r in run.document["rows"]]
                parent = next(r for r in mixed_rows if r["code"] == "PARENT")
                parent["northfinder_brand"] = foreign
                mixed_rows.append({**parent, "kind": "variant", "code": "OTHER", "parent_code": "PARENT",
                                   "product_id": self.product_id, "northfinder_brand": False})
                self.assertIsNone(await feed.daily_snapshot(db, mixed_rows))
            foreign_card = Product(sku="SYNTHETIC-FOREIGN", name="Another brand", brand="Another")
            db.add(foreign_card)
            await db.flush()
            contradictory = list(run.document["rows"]) + [
                {**next(r for r in run.document["rows"] if r["code"] == "RECEIPT-A"),
                 "code": "AMBIGUOUS-CHILD", "product_id": foreign_card.id}]
            self.assertIsNone(await feed.daily_snapshot(db, contradictory))
            fetched = run.source_fetched_at
            run.source_fetched_at = service.now() - timedelta(days=1, seconds=1)
            await db.flush()
            with self.assertRaisesRegex(service.ExportError, "not_current"):
                await feed.download(db, token)
            run.source_fetched_at = fetched
            await db.flush()
            # Receipt/manual histories cannot replace the most recent daily run.
            await service.enqueue(db, RunInput(request_id=uuid4()), trigger="manual")
            self.assertEqual((await feed.download(db, token))[0], content)
            newer = await service.enqueue(db, RunInput(request_id=uuid4()), trigger="daily")
            with self.assertRaisesRegex(service.ExportError, "not_current"):
                await feed.download(db, token)
            (await db.get(Run, newer["id"])).status = "failed"
            await db.flush()
            with self.assertRaisesRegex(service.ExportError, "not_current"):
                await feed.download(db, token)
            new_auth = await feed.configure_access(db, FeedAccessInput(expected_revision=1, enabled=True), "user:2")
            with self.assertRaisesRegex(service.ExportError, "access_required"):
                await feed.download(db, token)
            self.assertNotEqual(new_auth["password"], first["password"])
            disabled = await feed.configure_access(db, FeedAccessInput(expected_revision=2, enabled=False), "user:2")
            self.assertFalse(disabled["enabled"])
            self.assertNotIn("password", disabled)
            with self.assertRaisesRegex(service.ExportError, "access_required"):
                await feed.download(db, hashlib.sha256(new_auth["password"].encode()).hexdigest())

    async def test_outbound_queue_is_scoped_replayable_and_rechecks_physical_stock(self):
        from sqlalchemy import text
        from inventory_hub.db_models import Product
        from inventory_hub.services import xtrek_delivery as delivery

        root = Path(__file__).resolve().parents[2] / "infra/db-init"
        async with self.sessions() as db:
            connection = await db.connection()
            raw_connection = await connection.get_raw_connection()
            await raw_connection.driver_connection.execute((root / "071_xtrek_delivery.sql").read_text())
            product = await db.get(Product, self.product_id)
            product.brand = "Northfinder"
            await db.commit()
        await self.configure()
        await self.stock()
        ready = await self.ready(buyers(
            {"PRODUCT_ID": "RECEIPT-A", "MANUFACTURER": "Northfinder", "AVAILABILITY": "overíme", "VISIBILITY": "1"},
            {"PRODUCT_ID": "OTHER", "MANUFACTURER": "Other", "AVAILABILITY": "overíme", "VISIBILITY": "1"}))
        async with self.sessions() as db:
            self.assertFalse((await delivery.settings(db))["daily"])
            with patch.object(delivery, "require_login"):
                result = await delivery.queue_catalog(db, ready["id"], "fixture", revision=ready["revision"])
                self.assertEqual(result["counts"], {"queued": 1})
                self.assertEqual(await delivery.queue_catalog(db, ready["id"], "fixture"), result)
            record = (await db.execute(text("SELECT target,payload FROM xtrek_deliveries"))).one()
            self.assertEqual(record.target, "RECEIPT-A")
            self.assertEqual(record.payload["after"], {"availability": "SKLADOM"})
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.product_id))
            balance.qty_reserved += 1
            await db.flush()
            self.assertEqual(await delivery.claim(db), {"skip": True})
            result = await delivery.catalog_status(db, ready["id"])
            self.assertEqual(result["issues"][0]["error"], "hub_changed")
            self.assertIsNone(await delivery.claim(db))

    async def test_receipt_quantity_download_tracks_two_receipts_and_intervening_reservation(self):
        from inventory_hub.mixed_receiving_types import BatchCreate, BatchFinalize, BatchManualScan
        from inventory_hub.services import mixed_receiving

        root = Path(__file__).resolve().parents[2] / "infra/db-init"
        conn = await asyncpg.connect(fixture.TEST_URL)
        try:
            await conn.execute(f'SET search_path TO "{self.schema}"')
            for filename in ("054_mixed_receiving.sql", "056_receiving_manual.sql"):
                await conn.execute((root / filename).read_text())
        finally:
            await conn.close()
        await self.configure()

        @asynccontextmanager
        async def context():
            async with self.sessions.begin() as db:
                yield db

        ean = "5901234123457"
        async with self.sessions.begin() as db:
            db.add(ProductIdentifier(product_id=self.product_id, identifier_type=IdentifierType.ean, value=ean))

        async def receive(qty, saved=False):
            async with self.sessions() as db:
                batch = await mixed_receiving.create(db, BatchCreate(request_id=uuid4(), warehouse_code="receipt-test"))
                batch_id = batch["id"]
                scan = await mixed_receiving.manual_scan(db, batch_id, BatchManualScan(
                    request_id=uuid4(), code="RECEIPT-A", qty=qty, reason="Physical delivery without invoice",
                    unit_cost="10", cost_status="known", confirmed_without_invoice=True))
                await mixed_receiving.finalize(db, batch_id, BatchFinalize(request_id=uuid4(),
                    preview_hash=scan["summary"]["preview_hash"], confirmed=True))
                request = RunInput(request_id=uuid4(), receiving_batch_id=batch_id, use_saved_source=saved)
                with patch("inventory_hub.services.atomer_order_exports.enqueue_for_receipt_if_enabled") as check:
                    run_id = (await service.enqueue(db, request, actor="user:8"))["id"]
                    replay = await service.enqueue(db, request, actor="user:8")
                    self.assertEqual(replay["id"], run_id)
                    if saved:
                        check.assert_not_awaited()
                    else:
                        check.assert_awaited_once_with(db, receipt_run_id=run_id, actor="user:8")
                if not saved:
                    run = await db.get(Run, run_id)
                    await service.prepare(db, run, {"export_url": buyers(
                        {"PRODUCT_ID": "PARENT-001"},
                        {"PRODUCT_ID": "XTREK-A", "PARENT_ID": "PARENT-001", "EAN": ean,
                         "AVAILABILITY": "SKLADOM", "COUNT_ON_STOCK": "999"})},
                        service.now(), service.digest(service.source_config()))
                await db.commit()
            if saved:
                with patch.object(worker, "get_session_context", context), patch.object(service, "fetch_source") as fetch:
                    await worker.process(run_id)
                    await worker.process(run_id)
                    fetch.assert_not_called()
            async with self.sessions() as db:
                return await service.get_run(db, run_id, view="receipt")

        first = await receive(3)
        async with self.sessions() as db:
            self.assertEqual(first["summary"]["quantity_exportable"], 1)
            self.assertEqual(first["summary"]["changed"], 0)
            self.assertEqual([row["code"] for row in first["rows"]], ["XTREK-A"])
            request = ReceiptQuantityInput(expected_revision=first["revision"], orders_reconciled=True, sales_paused=True)
            with self.assertRaisesRegex(service.ExportError, "confirmation_required"):
                await service.receipt_quantities(db, first["id"], request.model_copy(update={"orders_reconciled": False}))
            output, filename, checksum = await service.receipt_quantities(db, first["id"], request)
            self.assertEqual(hashlib.sha256(output).hexdigest(), checksum)
            self.assertIn(first["receiving_batch_id"], filename)
            self.assertEqual(list(csv.reader(io.StringIO(output.decode("utf-8-sig")), delimiter=";")), [
                ["Katalógové číslo", "Katalógové číslo rodiča", "Počet kusov"], ["XTREK-A", "PARENT-001", "3"]])
            self.assertEqual((await service.receipt_quantities(db, first["id"], request))[0], output)
            balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == self.product_id))
            balance.qty_reserved += D(1)
            await db.commit()
        async with self.sessions() as db:
            with self.assertRaisesRegex(service.ExportError, "stock_changed"):
                await service.receipt_quantities(db, first["id"], request)

        second = await receive(2, saved=True)
        self.assertTrue(second["uses_saved_source"])
        self.assertEqual(second["source_fetched_at"], first["source_fetched_at"])
        async with self.sessions() as db:
            self.assertEqual((await service.options(db))["saved_source_at"], first["source_fetched_at"])
            request = request.model_copy(update={"expected_revision": second["revision"]})
            output, _, _ = await service.receipt_quantities(db, second["id"], request)
            self.assertEqual(list(csv.reader(io.StringIO(output.decode("utf-8-sig")), delimiter=";"))[1],
                             ["XTREK-A", "PARENT-001", "4"])
            await service.edit(db, second["id"], EditInput(request_id=uuid4(), expected_revision=second["revision"],
                selection={"codes": ["XTREK-A"]}, changes={"include_in_export": False}))
            with self.assertRaisesRegex(service.ExportError, "preview_changed"):
                await service.receipt_quantities(db, second["id"], request)
            with self.assertRaisesRegex(service.ExportError, "quantities_unavailable"):
                await service.receipt_quantities(db, second["id"],
                    request.model_copy(update={"expected_revision": second["revision"] + 1}))

        unrelated = await self.ready()
        async with self.sessions() as db:
            with self.assertRaisesRegex(service.ExportError, "quantities_unavailable"):
                await service.receipt_quantities(db, unrelated["id"],
                    request.model_copy(update={"expected_revision": unrelated["revision"]}))

    async def test_configure_replay_cas_and_secret_namespace_preserve_upgates(self):
        request = Configure(
            request_id=uuid4(),
            expected_revision=0,
            enabled=True,
            warehouse_code="receipt-test",
            feed_url="https://atomer.example.invalid/changed.xml",
        )
        first = await self.configure(request)
        replay = await self.configure(request)
        self.assertEqual(first["revision"], 1)
        self.assertEqual(replay["revision"], 1)
        self.assertTrue(first["source_configured"])
        self.assertNotIn("changed.xml", str(first))
        self.assertEqual(
            config_io.load_shop("xtrek")["upgates_full_export_url_csv"],
            "https://upgates.example.invalid/existing.csv",
        )
        with self.assertRaisesRegex(service.ExportError, "request_conflict"):
            await self.configure(request.model_copy(update={"enabled": False}))
        with self.assertRaisesRegex(service.ExportError, "settings_changed"):
            await self.configure(request.model_copy(update={"request_id": uuid4()}))
        async with self.sessions() as db:
            self.assertTrue((await db.get(Settings, 1)).enabled)
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(StockMovement)), 0
            )

    async def test_enqueue_uuid_returns_same_run_and_rejects_different_scope(self):
        request = RunInput(request_id=uuid4(), warehouse_code="receipt-test")
        first = await self.queue(request)
        self.assertEqual(await self.queue(request), first)
        self.assertEqual(first["id"], str(request.request_id))
        with self.assertRaisesRegex(service.ExportError, "request_conflict"):
            await self.queue(
                request.model_copy(update={"product_ids": [self.product_id]})
            )
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(Run)), 1)

    async def test_confirmed_stock_minus_reserves_and_quarantine_exports_without_stock_changes(
        self,
    ):
        await self.stock()
        before = await self.snapshot()
        ready = await self.ready()
        async with self.sessions() as db:
            detail = await service.get_run(db, ready["id"])
            self.assertEqual(D(detail["rows"][0]["qty_available"]), D(2))
            result = await service.export(
                db, ready["id"], ExportInput(expected_revision=ready["revision"])
            )
            await db.commit()
        self.assertEqual(result["status"], "exported")
        self.assertEqual(await self.snapshot(), before)
        async with self.sessions() as db:
            content, name, _ = await service.download(db, ready["id"])
        rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(rows[1], ["RECEIPT-A", "", "1", "SKLADOM"])
        self.assertEqual(len(rows), 2)
        self.assertTrue(name.endswith(".csv"))

    async def test_export_override_retry_is_immutable_and_does_not_leak_to_next_run(
        self,
    ):
        await self.stock()
        ready = await self.ready()
        request = ExportInput(
            expected_revision=ready["revision"],
            overrides=[
                Override(
                    code="RECEIPT-A", visibility=False, availability="Na predobjednanie"
                )
            ],
        )
        before = await self.snapshot()

        async def do_export(payload):
            async with self.sessions() as db:
                result = await service.export(db, ready["id"], payload)
                await db.commit()
                return result

        first, replay = await asyncio.gather(do_export(request), do_export(request))
        self.assertEqual(first, replay)
        with self.assertRaisesRegex(service.ExportError, "immutable"):
            await do_export(ExportInput(expected_revision=ready["revision"]))
        self.assertEqual(await self.snapshot(), before)
        fresh = await self.ready()
        async with self.sessions() as db:
            old = await service.get_run(db, ready["id"])
            new = await service.get_run(db, fresh["id"])
        self.assertEqual(old["rows"][0]["proposed_availability"], "Na predobjednanie")
        self.assertFalse(old["rows"][0]["proposed_visibility"])
        self.assertEqual(new["rows"][0]["proposed_availability"], "SKLADOM")
        self.assertTrue(new["rows"][0]["proposed_visibility"])

    async def test_stock_change_after_preview_requires_new_review(self):
        await self.stock()
        ready = await self.ready()
        async with self.sessions() as db:
            balance = await db.scalar(
                select(StockBalance).where(StockBalance.product_id == self.product_id)
            )
            balance.qty_reserved = D(3)
            await db.commit()
        with self.assertRaisesRegex(service.ExportError, "stock_changed"):
            async with self.sessions() as db:
                await service.export(
                    db, ready["id"], ExportInput(expected_revision=ready["revision"])
                )
        async with self.sessions() as db:
            run = await db.get(Run, ready["id"])
            self.assertEqual(run.status, "ready")
            self.assertIsNone(run.csv_content)

    async def test_local_catalog_opening_replays_keeps_native_promises_and_releases_after_movement(self):
        from inventory_hub.services import atomer_catalog_opening as opening
        from inventory_hub.services.atomer_availability_source import ExportError

        await self.configure()
        await self.stock()
        before_stock = await self.snapshot()
        admin = (
            "Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;EAN kód;Dodacia doba\n"
            "RECEIPT-A;;1;0;Hidden item;;do 5 dní\n"
            "UNLINKED;;2;1;Independent catalogue item;;na vyžiadanie\n"
        ).encode()
        async with self.sessions() as db:
            await service.upload_admin(db, admin, True)
            await db.commit()
        historical = await self.ready()
        async with self.sessions() as db:
            await service.export(db, historical["id"], ExportInput(expected_revision=historical["revision"]))
            await db.commit()
        source = await self.ready()
        self.assertEqual(source["summary"]["changed"], 1)
        async with self.sessions() as db:
            saved = await opening.adopt(db, source["id"], source["revision"], "test")
            await db.commit()
        self.assertEqual(saved["opening"]["labels"], 2)
        self.assertEqual(saved["summary"]["changed"], 0)
        async with self.sessions() as db:
            self.assertEqual((await opening.adopt(db, source["id"], source["revision"], "test"))["id"], saved["id"])
            self.assertEqual((await opening.product(db, self.product_id, "receipt-test"))["items"], [
                dict(code="RECEIPT-A", availability="do 5 dní", visible=False)])
            record = await db.get(Run, saved["id"])
            self.assertEqual(record.document["entries"]["UNLINKED"]["availability"], "na vyžiadanie")
            self.assertIsNone(record.csv_content)
            with self.assertRaisesRegex(ExportError, "preview_changed"):
                await service.export(db, saved["id"], ExportInput(expected_revision=1))
            with self.assertRaisesRegex(ExportError, "stock_changed"):
                await service.export(db, source["id"], ExportInput(expected_revision=source["revision"]))
        self.assertEqual(await self.snapshot(), before_stock)
        again = await self.ready()
        self.assertEqual(again["summary"]["changed"], 0)
        self.assertEqual(again["summary"]["unconfirmed"], 0)
        async with self.sessions() as db:
            with self.assertRaisesRegex(ExportError, "already_saved"):
                await opening.adopt(db, again["id"], again["revision"], "test")
        await self.stock()
        later = await self.ready()
        async with self.sessions() as db:
            detail = await service.get_run(db, later["id"])
            changed = next(r for r in detail["rows"] if r["code"] == "RECEIPT-A")
            self.assertEqual((changed["status"], changed["proposed_availability"]), ("changed", "SKLADOM"))
            self.assertEqual(detail["summary"]["unconfirmed"], 0)

    async def test_every_preview_compares_fresh_source_not_last_csv(self):
        await self.stock()
        first = await self.ready()
        async with self.sessions() as db:
            await service.export(
                db, first["id"], ExportInput(expected_revision=first["revision"])
            )
            await db.commit()
        unchanged_source = await self.ready()
        fresh_source = await self.ready(buyers({"AVAILABILITY": "SKLADOM"}))
        self.assertEqual(unchanged_source["summary"]["changed"], 1)
        self.assertEqual(fresh_source["summary"]["changed"], 0)

    async def test_retention_preserves_last_success_and_only_discards_older_csv_bytes(
        self,
    ):
        old_id, new_id, failed_id = map(str, (uuid4(), uuid4(), uuid4()))
        async with self.sessions() as db:
            db.add(
                Run(
                    id=old_id,
                    request_hash="a" * 64,
                    warehouse_id=self.warehouse_id,
                    trigger="daily",
                    status="exported",
                    completed_at=service.now() - timedelta(days=20),
                    created_at=service.now() - timedelta(days=20),
                    document={
                        "evidence": "keep",
                        "source": [{"code": "OLD"}],
                        "rows": [
                            {"code": "DELTA", "status": "changed"},
                            {"code": "SAME", "status": "unchanged"},
                        ],
                        "summary": {"changed": 1},
                        "overrides": [{"code": "DELTA", "visibility": False}],
                    },
                    csv_content=b"old",
                    csv_sha256=hashlib.sha256(b"old").hexdigest(),
                )
            )
            db.add(
                Run(
                    id=failed_id,
                    request_hash="b" * 64,
                    warehouse_id=self.warehouse_id,
                    trigger="daily",
                    status="failed",
                    completed_at=service.now(),
                    document={},
                )
            )
            await db.commit()
            await service.prune(db)
            await db.commit()
        async with self.sessions() as db:
            retained = await db.get(Run, old_id)
            self.assertEqual(retained.csv_content, b"old")
            self.assertEqual(retained.document["source"], [{"code": "OLD"}])
            db.add(
                Run(
                    id=new_id,
                    request_hash="c" * 64,
                    warehouse_id=self.warehouse_id,
                    trigger="daily",
                    status="exported",
                    completed_at=service.now(),
                    document={
                        "source": [{"code": "LATEST"}],
                        "rows": [{"code": "SAME", "status": "unchanged"}],
                    },
                    csv_content=b"new",
                    csv_sha256=hashlib.sha256(b"new").hexdigest(),
                )
            )
            await db.commit()
            await service.prune(db)
            await db.commit()
        async with self.sessions() as db:
            old = await db.get(Run, old_id)
            new = await db.get(Run, new_id)
            self.assertIsNone(old.csv_content)
            self.assertNotIn("source", old.document)
            self.assertEqual(
                old.document["rows"], [{"code": "DELTA", "status": "changed"}]
            )
            self.assertEqual(old.document["evidence"], "keep")
            self.assertEqual(old.document["summary"], {"changed": 1})
            self.assertEqual(
                old.document["overrides"], [{"code": "DELTA", "visibility": False}]
            )
            self.assertTrue(old.document["archived"])
            self.assertEqual(
                old.document["warnings"].count("history_details_compacted"), 1
            )
            self.assertEqual(new.document["source"], [{"code": "LATEST"}])
            self.assertEqual(
                new.document["rows"], [{"code": "SAME", "status": "unchanged"}]
            )
            self.assertEqual(new.csv_content, b"new")
            with self.assertRaisesRegex(service.ExportError, "download_missing"):
                await service.download(db, old_id)

    async def test_daily_worker_restarts_fetching_safely_and_finishes_one_export(self):
        await self.stock()
        await self.configure()
        async with self.sessions() as db:
            result = await service.enqueue(
                db, RunInput(request_id=uuid4()), trigger="daily"
            )
            run = await db.get(Run, result["id"])
            run.status = "fetching"
            await db.commit()

        @asynccontextmanager
        async def context():
            async with self.sessions() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

        before = await self.snapshot()
        with patch.object(worker, "get_session_context", context), patch.object(
            service, "fetch_source", return_value={"export_url": buyers({})}
        ) as fetch:
            await worker.process(result["id"])
            await worker.process(result["id"])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(await self.snapshot(), before)
        async with self.sessions() as db:
            run = await db.get(Run, result["id"])
            self.assertEqual(run.status, "exported")
            self.assertIsNotNone(run.csv_content)
            self.assertEqual(await db.scalar(select(func.count()).select_from(Run)), 1)

    async def test_conflicting_ean_blocks_known_sku_without_creating_second_card(self):
        await self.stock()
        async with self.sessions() as db:
            db.add(
                ProductIdentifier(
                    product_id=self.product_id,
                    identifier_type=IdentifierType.ean,
                    value="4006381333931",
                    is_primary=True,
                )
            )
            await db.commit()
        before = await self.snapshot()
        ready = await self.ready(buyers({"EAN": "5901234123457"}))
        async with self.sessions() as db:
            detail = await service.get_run(db, ready["id"])
            self.assertEqual(detail["rows"][0]["status"], "blocked")
            self.assertIn("identity_conflict", detail["rows"][0]["reasons"])
            result = await service.export(
                db, ready["id"], ExportInput(expected_revision=ready["revision"])
            )
            await db.commit()
            content, _, _ = await service.download(db, ready["id"])
        self.assertEqual(
            len(
                list(
                    csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";")
                )
            ),
            1,
        )
        self.assertEqual(await self.snapshot(), before)

    async def test_expired_preview_cannot_export_and_corrupt_download_is_refused(self):
        await self.stock()
        ready = await self.ready()
        async with self.sessions() as db:
            run = await db.get(Run, ready["id"])
            run.source_fetched_at = service.now() - timedelta(minutes=31)
            await db.commit()
        async with self.sessions() as db:
            with self.assertRaisesRegex(service.ExportError, "preview_expired"):
                await service.export(
                    db, ready["id"], ExportInput(expected_revision=ready["revision"])
                )
        fresh = await self.ready()
        async with self.sessions() as db:
            await service.export(
                db, fresh["id"], ExportInput(expected_revision=fresh["revision"])
            )
            await db.commit()
            run = await db.get(Run, fresh["id"])
            run.csv_content = b"damaged"
            await db.commit()
        async with self.sessions() as db:
            with self.assertRaisesRegex(service.ExportError, "download_invalid"):
                await service.download(db, fresh["id"])

    async def test_admin_snapshot_age_controls_coverage_and_fresh_remote_takes_precedence(
        self,
    ):
        await self.stock()
        raw = (
            "Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;EAN kód;Dodacia doba;Obrázky\n"
            "RECEIPT-A;;1;0;Hidden item;;do 5 dní;\n"
        ).encode()
        async with self.sessions() as db:
            imported = await service.upload_admin(db, raw, True)
            replay = await service.upload_admin(db, raw, True)
            self.assertEqual(imported, replay)
            await db.commit()
        fresh = await self.ready()
        self.assertEqual(fresh["coverage"]["kind"], "admin_complete")
        self.assertEqual(fresh["coverage"]["hidden_rows"], 1)
        self.assertNotIn("hidden_catalog_coverage_unverified", fresh["warnings"])
        async with self.sessions() as db:
            uploaded = await db.get(AdminSource, 1)
            uploaded.imported_at = service.now() - timedelta(days=2)
            await db.commit()
        stale = await self.ready()
        self.assertEqual(stale["coverage"]["kind"], "buyers_only")
        self.assertIn("admin_upload_stale", stale["warnings"])
        self.assertIn("hidden_catalog_coverage_unverified", stale["warnings"])
        async with self.sessions() as db:
            detail = await service.get_run(db, stale["id"])
            self.assertTrue(detail["rows"][0]["current_visibility"])
            self.assertEqual(detail["rows"][0]["current_availability"], "overíme")
        await self.configure(
            Configure(
                request_id=uuid4(),
                expected_revision=0,
                enabled=True,
                warehouse_code="receipt-test",
                admin_complete=True,
            )
        )
        queued = await self.queue()
        async with self.sessions() as db:
            run = await db.get(Run, queued["id"])
            await service.prepare(
                db,
                run,
                {"export_url": buyers({}), "admin_export_url": raw},
                service.now(),
                service.digest(service.source_config()),
            )
            await db.commit()
            self.assertEqual(run.document["coverage"]["kind"], "admin_complete")
            self.assertNotIn("admin_upload_stale", run.document["warnings"])
            self.assertFalse(run.document["rows"][0]["current_visibility"])

    async def test_changed_source_config_invalidates_download_in_flight_and_preview(
        self,
    ):
        await self.stock()
        ready = await self.ready()
        queued = await self.queue()
        old_hash = service.digest(service.source_config())
        config_io.save_shop(
            "xtrek",
            {
                "atomer_availability": {
                    "export_url": "https://atomer.example.invalid/new-source.xml"
                }
            },
        )
        async with self.sessions() as db:
            run = await db.get(Run, queued["id"])
            with self.assertRaisesRegex(service.ExportError, "source_changed"):
                await service.prepare(
                    db, run, {"export_url": buyers({})}, service.now(), old_hash
                )
        async with self.sessions() as db:
            with self.assertRaisesRegex(service.ExportError, "source_changed"):
                await service.export(
                    db, ready["id"], ExportInput(expected_revision=ready["revision"])
                )
        async with self.sessions() as db:
            self.assertEqual((await db.get(Run, queued["id"])).status, "queued")
            exported = await db.get(Run, ready["id"])
            self.assertEqual(exported.status, "ready")
            self.assertIsNone(exported.csv_content)

    async def test_preview_filters_before_paging_keeps_parents_and_full_summary(self):
        queued = await self.queue()
        rows = [
            {"code": "P", "kind": "parent", "parent_code": "", "status": "context"},
            {
                "code": "P-CHANGED",
                "kind": "variant",
                "parent_code": "P",
                "status": "changed",
            },
            {
                "code": "P-BLOCKED",
                "kind": "variant",
                "parent_code": "P",
                "status": "blocked",
            },
            {
                "code": "P-SAME",
                "kind": "variant",
                "parent_code": "P",
                "status": "unchanged",
            },
            {
                "code": "UNMATCHED",
                "kind": "standalone",
                "parent_code": "",
                "status": "unmatched",
            },
            {"code": "Z", "kind": "parent", "parent_code": "", "status": "changed"},
        ]
        rows[3]["current_availability"] = "Source option outside filter"
        expected_summary = service.summarize(rows)
        async with self.sessions() as db:
            run = await db.get(Run, queued["id"])
            run.document = {"rows": rows, "summary": expected_summary}
            await db.commit()
        async with self.sessions() as db:
            all_rows = await service.get_run(db, queued["id"])
            changes = await service.get_run(db, queued["id"], view="changes")
            page = await service.get_run(
                db, queued["id"], offset=1, limit=1, view="changes"
            )
            issues = await service.get_run(db, queued["id"], view="issues")
            self.assertEqual((all_rows["view"], all_rows["total"]), ("all", 6))
            self.assertEqual(
                [r["code"] for r in changes["rows"]], ["P", "P-CHANGED", "Z"]
            )
            self.assertEqual(
                (page["view"], page["offset"], page["total"]), ("changes", 1, 3)
            )
            self.assertEqual([r["code"] for r in page["rows"]], ["P-CHANGED"])
            self.assertEqual(
                [r["code"] for r in issues["rows"]], ["P", "P-BLOCKED", "UNMATCHED"]
            )
            for result in (changes, page, issues):
                self.assertEqual(result["summary"], expected_summary)
                self.assertIn(
                    "Source option outside filter", result["filter_options"]["availability"]
                )
            run = await db.get(Run, queued["id"])
            self.assertEqual(run.document["rows"], rows)
            self.assertIsNone(run.csv_content)

    async def test_history_includes_latest_download_beyond_thirty_newer_failures(self):
        latest_id = str(uuid4())
        async with self.sessions() as db:
            db.add(
                Run(
                    id=latest_id,
                    request_hash="a" * 64,
                    warehouse_id=self.warehouse_id,
                    trigger="daily",
                    status="exported",
                    completed_at=service.now() - timedelta(days=40),
                    created_at=service.now() - timedelta(days=40),
                    document={},
                    csv_content=b"latest",
                    csv_sha256=hashlib.sha256(b"latest").hexdigest(),
                )
            )
            for age in range(31):
                db.add(
                    Run(
                        id=str(uuid4()),
                        request_hash="b" * 64,
                        warehouse_id=self.warehouse_id,
                        trigger="daily",
                        status="failed",
                        created_at=service.now() - timedelta(days=age),
                        document={},
                    )
                )
            await db.commit()
            history = await service.list_runs(db)
            self.assertEqual(len(history["items"]), 31)
            retained = [item for item in history["items"] if item["download_available"]]
            self.assertEqual([item["id"] for item in retained], [latest_id])
            self.assertEqual((await service.download(db, latest_id))[0], b"latest")

    async def test_new_receipt_export_preserves_global_and_other_receipt_history(self):
        global_id, old_receipt_id, new_receipt_id = (str(uuid4()) for _ in range(3))
        async with self.sessions() as db:
            for run_id, age, batch_id, products in (
                (global_id, 40, None, None),
                (old_receipt_id, 35, str(uuid4()), [self.product_id]),
                (new_receipt_id, 1, str(uuid4()), [self.product_id]),
            ):
                content = run_id.encode()
                db.add(
                    Run(
                        id=run_id,
                        request_hash="c" * 64,
                        warehouse_id=self.warehouse_id,
                        trigger="manual" if batch_id else "daily",
                        status="exported",
                        receiving_batch_id=batch_id,
                        product_ids=products,
                        created_at=service.now() - timedelta(days=age),
                        completed_at=service.now() - timedelta(days=age),
                        document={"source": [{"code": run_id}], "rows": []},
                        csv_content=content,
                        csv_sha256=hashlib.sha256(content).hexdigest(),
                    )
                )
            for age in range(31):
                db.add(
                    Run(
                        id=str(uuid4()),
                        request_hash="d" * 64,
                        warehouse_id=self.warehouse_id,
                        trigger="daily",
                        status="failed",
                        created_at=service.now() - timedelta(hours=age),
                        document={},
                    )
                )
            await db.commit()
            await service.prune(db)
            await db.commit()
        async with self.sessions() as db:
            for run_id in (global_id, old_receipt_id, new_receipt_id):
                run = await db.get(Run, run_id)
                self.assertEqual(run.csv_content, run_id.encode())
                self.assertEqual(run.document["source"], [{"code": run_id}])
                self.assertNotIn("archived", run.document)
            history = await service.list_runs(db)
            downloadable = {
                item["id"] for item in history["items"] if item["download_available"]
            }
            self.assertIn(global_id, downloadable)
            self.assertIn(new_receipt_id, downloadable)


    async def test_whole_filtered_edit_crosses_5000_rows_and_replays_after_later_edits(self):
        await self.stock()
        ready = await self.ready()
        async with self.sessions() as db:
            run = await db.get(Run, ready["id"])
            template = run.document["rows"][0]
            rows = [dict(template, code=f"ROW-{i:05}", name="Červená bunda") for i in range(5002)]
            rows.append(dict(template, code="OTHER", name="Modrá bunda"))
            run.document = {**run.document, "rows": rows, "summary": service.summarize(rows)}
            await db.commit()
        request = EditInput(request_id=uuid4(), expected_revision=ready["revision"],
            selection={"all_filtered": True, "filter": {"search": "cervena"}, "excluded_codes": ["ROW-00001"]},
            changes={"visibility": False, "include_in_export": False})
        async with self.sessions() as db:
            first = await service.edit(db, ready["id"], request, actor="user:7")
            await db.commit()
        self.assertEqual(first["updated"], 5001)
        async with self.sessions() as db:
            detail = await service.get_run(db, ready["id"], offset=4900, limit=100,
                filters=RowFilter(search="cervena", include_in_export=False), sort="code", direction="desc")
            self.assertEqual((detail["total"], detail["selectable_total"]), (5001, 5001))
            self.assertTrue(all(r["proposed_visibility"] is False for r in detail["rows"]))
            second = await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=first["revision"],
                selection={"codes": ["OTHER"]}, changes={"availability": "Na predobjednanie"}))
            await db.commit()
        async with self.sessions() as db:
            self.assertEqual(await service.edit(db, ready["id"], request), first)
            self.assertEqual(await service.get_edit(db, ready["id"], str(request.request_id)), first)
            self.assertEqual((await service.get_run(db, ready["id"]))["revision"], second["revision"])
        changed = request.model_copy(update={"changes": request.changes.model_copy(update={"visibility": True})})
        with self.assertRaisesRegex(service.ExportError, "request_conflict"):
            async with self.sessions() as db:
                await service.edit(db, ready["id"], changed)

    async def test_persistent_manual_values_apply_on_export_and_next_preview_without_stock_changes(self):
        from inventory_hub.services import availability_catalog
        await self.stock()
        ready = await self.ready()
        before = await self.snapshot()
        request = EditInput(request_id=uuid4(), expected_revision=ready["revision"],
            selection={"codes": ["RECEIPT-A"]}, changes={"availability": "Na predobjednanie", "visibility": False,
                                                               "apply_to_every_export": True})
        async with self.sessions() as db:
            edited = await service.edit(db, ready["id"], request)
            await db.commit()
        async with self.sessions() as db:
            self.assertEqual(await availability_catalog.get_product_overrides(db, [self.product_id]), {})
            exported = await service.export(db, ready["id"], ExportInput(expected_revision=edited["revision"]), actor="user:7")
            await db.commit()
        async with self.sessions() as db:
            saved = (await availability_catalog.get_product_overrides(db, [self.product_id]))[self.product_id]
            self.assertEqual(saved["label"], "Na predobjednanie")
            self.assertIs(saved["visible"], False)
            self.assertEqual(saved["actor"], "user:7")
            self.assertEqual(saved["source"], "manual")
            replay = await service.export(db, ready["id"], ExportInput(expected_revision=edited["revision"]))
            self.assertEqual(replay, exported)
        fresh = await self.ready()
        async with self.sessions() as db:
            row = (await service.get_run(db, fresh["id"]))["rows"][0]
            self.assertEqual(row["proposed_availability"], "Na predobjednanie")
            self.assertIs(row["proposed_visibility"], False)
            self.assertTrue(row["manual_override"])
            self.assertFalse(row["apply_to_every_export"])
        self.assertEqual(await self.snapshot(), before)

    async def test_excluded_row_never_persists_and_invalid_label_is_rejected(self):
        from inventory_hub.services import availability_catalog
        await self.stock()
        ready = await self.ready()
        with self.assertRaisesRegex(service.ExportError, "availability_value_missing"):
            async with self.sessions() as db:
                await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=ready["revision"],
                    selection={"codes": ["RECEIPT-A"]}, changes={"availability": "Not registered"}))
        async with self.sessions() as db:
            edit = await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=ready["revision"],
                selection={"codes": ["RECEIPT-A"]}, changes={"visibility": False, "include_in_export": False,
                                                         "apply_to_every_export": True}))
            await db.commit()
        async with self.sessions() as db:
            await service.export(db, ready["id"], ExportInput(expected_revision=edit["revision"]))
            await db.commit()
        async with self.sessions() as db:
            self.assertEqual(await availability_catalog.get_product_overrides(db, [self.product_id]), {})
            content, _, _ = await service.download(db, ready["id"])
            self.assertEqual(len(list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))), 1)

    async def test_daily_preview_rejects_manual_edits_and_technical_conflict_stays_blocked(self):
        await self.stock()
        ready = await self.ready()
        async with self.sessions() as db:
            run = await db.get(Run, ready["id"])
            run.trigger = "daily"
            await db.commit()
        with self.assertRaisesRegex(service.ExportError, "preview_changed"):
            async with self.sessions() as db:
                await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=ready["revision"],
                    selection={"all_filtered": True}, changes={"visibility": False}))
        with self.assertRaisesRegex(service.ExportError, "preview_changed"):
            async with self.sessions() as db:
                await service.export(db, ready["id"], ExportInput(expected_revision=ready["revision"],
                    overrides=[Override(code="RECEIPT-A", visibility=False)]))
        async with self.sessions() as db:
            run = await db.get(Run, ready["id"])
            run.trigger = "manual"
            row = {**run.document["rows"][0], "status": "blocked", "reasons": ["identity_conflict"]}
            run.document = {**run.document, "rows": [row]}
            await db.commit()
        async with self.sessions() as db:
            result = await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=ready["revision"],
                selection={"all_filtered": True}, changes={"availability": "SKLADOM", "visibility": True}))
            self.assertEqual((result["updated"], result["skipped"]), (0, 1))
            await db.commit()
            row = (await service.get_run(db, ready["id"]))["rows"][0]
            self.assertEqual(row["reasons"], ["identity_conflict"])
            self.assertFalse(row["editable"])

    async def test_unconfirmed_stock_accepts_explicit_label_without_creating_balance(self):
        ready = await self.ready()
        self.assertIsNone(await self.snapshot())
        async with self.sessions() as db:
            row = (await service.get_run(db, ready["id"]))["rows"][0]
            self.assertTrue(row["editable"])
            self.assertEqual(row["reasons"], ["stock_unconfirmed"])
            edited = await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=ready["revision"],
                selection={"codes": ["RECEIPT-A"]}, changes={"availability": "Na predobjednanie"}))
            await db.commit()
        async with self.sessions() as db:
            await service.export(db, ready["id"], ExportInput(expected_revision=edited["revision"]))
            await db.commit()
            row = (await service.get_run(db, ready["id"]))["rows"][0]
            self.assertIsNone(row["qty_available"])
            self.assertEqual(row["proposed_availability"], "Na predobjednanie")
        self.assertIsNone(await self.snapshot())

    async def test_intervening_card_override_invalidates_persistent_preview(self):
        from inventory_hub.services import availability_catalog
        await self.stock()
        ready = await self.ready()
        async with self.sessions() as db:
            edit = await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=ready["revision"],
                selection={"codes": ["RECEIPT-A"]}, changes={"availability": "Na predobjednanie", "apply_to_every_export": True}))
            await db.commit()
        async with self.sessions() as db:
            await availability_catalog.apply_product_overrides(db, [{"product_id": self.product_id,
                "expected_revision": 0, "label": "do 5 dní"}], request_id=str(uuid4()), actor="user:8")
            await db.commit()
        with self.assertRaisesRegex(service.ExportError, "stock_changed"):
            async with self.sessions() as db:
                await service.export(db, ready["id"], ExportInput(expected_revision=edit["revision"]))
        async with self.sessions() as db:
            saved = (await availability_catalog.get_product_overrides(db, [self.product_id]))[self.product_id]
            self.assertEqual(saved["label"], "do 5 dní")
            self.assertIsNone((await db.get(Run, ready["id"])).csv_content)


    async def test_parent_exclusion_allows_availability_only_change_to_already_visible_child(self):
        await self.stock()
        ready = await self.ready(buyers({"PRODUCT_ID": "FAMILY", "VISIBILITY": "0"},
                                      {"PRODUCT_ID": "RECEIPT-A", "PARENT_ID": "FAMILY", "VISIBILITY": "1"}))
        async with self.sessions() as db:
            edit = await service.edit(db, ready["id"], EditInput(request_id=uuid4(), expected_revision=ready["revision"],
                selection={"codes": ["FAMILY"]}, changes={"include_in_export": False}))
            await db.commit()
        async with self.sessions() as db:
            await service.export(db, ready["id"], ExportInput(expected_revision=edit["revision"]))
            await db.commit()
            content, _, _ = await service.download(db, ready["id"])
        rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1], ["RECEIPT-A", "FAMILY", "1", "SKLADOM"])
