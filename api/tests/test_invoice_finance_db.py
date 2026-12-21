"""Settlement ledger replay, concurrent edits and signed documents in PostgreSQL."""
import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal as D
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from invoice_db_fixture import DATABASE_REQUIRED, TEST_URL, InvoiceDatabaseCase
from inventory_hub.adapters import vavrys_invoice
from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceLine, save_receiving_invoice
from inventory_hub.routers.receiving_db import _parse_invoice_csv
from inventory_hub.services import invoice_archive as archive
from inventory_hub.services import invoice_finance as finance
from inventory_hub.services import invoice_batch_payments, invoice_completeness, invoice_processing, invoice_upload, receiving_source


class StatementOcrTests(unittest.TestCase):
    def test_column_positions_preserve_cells_when_plain_text_gaps_collapse(self):
        heading = ("level", "page_num", "block_num", "par_num", "line_num", "left", "width", "text")
        lines = ["\t".join(heading)]
        for n, words in enumerate((
                [(0, "Number"), (160, "Due"), (199, "date"), (360, "Total")],
                [(0, "TEST-1"), (160, "2026-01-03"), (360, "19.50")]), 1):
            for left, word in words:
                lines.append(f"5\t1\t1\t1\t{n}\t{left}\t{len(word) * 10}\t{word}")
        result = invoice_completeness.align_ocr_columns("\n".join(lines), "unstructured")
        self.assertEqual(result.splitlines(), ["Number\tDue date\tTotal", "TEST-1\t2026-01-03\t19.50"])


@unittest.skipUnless(TEST_URL, DATABASE_REQUIRED)
class InvoiceFinanceDatabaseTests(InvoiceDatabaseCase):
    async def invoice(self, *, gross="100.00", paid="0.00", currency="EUR", source_kind="supplier", **metadata):
        source = {"direction": "purchase", "source_kind": source_kind, "supplier_id": self.supplier_id,
                  "source_key": str(uuid4()), "metadata": {
                      "invoice_number": "FIN-" + uuid4().hex, "currency": currency,
                      "invoice_date": "2026-01-01", "due_date": "2026-01-15",
                      "total_with_vat": gross, "source_paid_amount": paid, **metadata}}
        async with self.sessions() as db:
            result = await archive.ingest_invoice(db, **source)
            await db.commit()
        return result["id"], source

    def request(self, amount="30.00", **changes):
        return finance.PaymentRequest.model_validate({
            "request_id": str(uuid4()), "expected_revision": 0, "amount": amount,
            "kind": "payment", "paid_at": "2026-01-10T12:30:00+01:00", "note": "Synthetic bank entry", **changes,
        })

    async def apply(self, invoice_id, request, *, reverse=None):
        async with self.sessions() as db:
            result = await finance.apply_payment(db, invoice_id, request, actor="fixture-operator",
                                                 reverses_payment_id=reverse)
            await db.commit()
            return result

    async def test_paired_offset_replay_reverse_and_atomic_overallocation(self):
        inv, _ = await self.invoice()
        credit, _ = await self.invoice(gross="-40", document_type="credit_note")
        request = finance.OffsetRequest(**self.request(amount="30.00").model_dump(),credit_id=credit,credit_revision=0)
        first = await self.apply(inv, request)
        self.assertEqual(await self.apply(inv, request), first)
        self.assertEqual(first["finance"]["outstanding_amount"], "70.00")
        self.assertEqual((await self.current(credit))["outstanding_amount"], "-10.00")
        too_much = request.model_copy(update={"request_id":uuid4(), "expected_revision":1,"credit_revision":1})
        with self.assertRaises(finance.FinanceError):
            await self.apply(inv, too_much)
        credit_leg = (await self.current(credit))["payments"][-1]
        self.assertEqual(credit_leg["offset_invoice_id"], inv)
        correction = finance.ReversalRequest(request_id=uuid4(),expected_revision=1,note="Correction")
        corrected = await self.apply(credit, correction, reverse=credit_leg["id"])
        self.assertEqual(await self.apply(credit, correction, reverse=credit_leg["id"]), corrected)
        self.assertEqual((await self.current(inv))["outstanding_amount"], "100.00")
        self.assertEqual(corrected["finance"]["outstanding_amount"], "-40.00")
        await self.assert_no_inventory_effects()

    async def test_historical_credit_offset_requires_explicit_prior_settlement(self):
        inv, _ = await self.invoice()
        credit, _ = await self.invoice(gross="-40", paid=None, document_type="credit_note")
        async with self.sessions() as db:
            self.assertEqual(await finance.offset_candidates(db, inv), [])
            candidates = await finance.offset_candidates(db, inv, include_unverified=True)
        self.assertEqual([(c["id"], c["available"], c["opening_required"]) for c in candidates], [(credit, None, True)])
        request = finance.OffsetRequest(**self.request(amount="30.00").model_dump(), credit_id=credit, credit_revision=0)
        with self.assertRaises(finance.FinanceError):
            await self.apply(inv, request)
        self.assertEqual((await self.current(inv))["payments"], [])
        confirmed = request.model_copy(update={"credit_opening_paid_amount": "-10"})
        saved = await self.apply(inv, confirmed)
        self.assertEqual(await self.apply(inv, confirmed), saved)
        self.assertEqual((await self.current(credit))["outstanding_amount"], "0.00")
        self.assertEqual(saved["finance"]["outstanding_amount"], "70.00")
        await self.assert_no_inventory_effects()

    async def test_missing_header_ingest_promotes_same_record_with_ledger(self):
        rows = invoice_completeness.parse("table.txt",
            b"Number;Issue date;Due date;Amount;Currency;Paid\nT-1;2026-01-01;2026-01-15;100.00;EUR;20.00", "archive-fixture")
        request = invoice_completeness.ChecklistRequest(date_from=date(2026,1,1),date_to=date(2026,1,31),
                                                        supplier_code="archive-fixture",rows=rows["rows"])
        async with self.sessions() as db:
            registered = await invoice_completeness.register_missing(db,request,"fixture")
            await db.commit()
            iid = registered["created"][0]["invoice_id"]
            replay = await invoice_completeness.register_missing(db,request,"fixture")
            self.assertEqual([r["invoice_id"] for r in replay["found"]], [iid])
            self.assertEqual(replay["created"], [])
        await self.apply(iid,self.request(amount="10"))
        async with self.sessions() as db:
            promoted = await archive.ingest_invoice(db,direction="purchase",supplier_id=self.supplier_id,source_kind="upload",
                source_key="source-1",metadata={"invoice_number":"T-1","invoice_date":"2026-01-01","due_date":"2026-01-15",
                "total_with_vat":"100","total_without_vat":"80","currency":"EUR"},
                files=[{"filename":"fixture.pdf","content":b"%PDF-example"}],
                lines=[{"line_number":1,"quantity":"1","product_name":"Fixture"}])
            await db.commit()
            self.assertEqual((promoted["id"],promoted["lines_count"],promoted["files_count"]), (iid,1,1))
            self.assertEqual(await db.scalar(text("SELECT original_filename FROM uploaded_invoices WHERE id=:id"),{"id":iid}),"fixture.pdf")
        self.assertEqual((await self.current(iid))["outstanding_amount"],"70.00")
        await self.assert_no_inventory_effects()

    async def test_checklist_assumes_unpaid_only_for_current_invoices_without_payment(self):
        # Already 2 January in Bratislava. Both ends of the date range are inclusive.
        instant = datetime(2026, 1, 1, 23, 30, tzinfo=timezone.utc)
        rows = invoice_completeness.parse("table.csv", (
            "Number;Issue date;Due date;Amount;Currency;Paid\n"
            "NEW;2026-01-02;2026-01-16;100.00;EUR;\n"
            "DUE;2025-12-20;2026-01-02;100.00;EUR;\n"
            "OLD;2025-12-20;2026-01-01;100.00;EUR;\n"
            "FUTURE;2026-01-03;2026-01-17;100.00;EUR;\n"
            "PARTIAL;2026-01-01;2026-01-15;100.00;EUR;20.00"
        ).encode(), "archive-fixture")
        request = invoice_completeness.ChecklistRequest(date_from=date(2025, 12, 1), date_to=date(2026, 1, 31),
                                                       supplier_code="archive-fixture", rows=rows["rows"])
        with patch.object(invoice_completeness, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: instant.astimezone(tz)
            async with self.sessions.begin() as db:
                report = await invoice_completeness.register_missing(db, request, "fixture")
                replay = await invoice_completeness.register_missing(db, request, "fixture")
        ids = {row["number"]: row["invoice_id"] for row in report["created"]}
        self.assertEqual(ids.keys(), {"NEW", "DUE", "OLD", "FUTURE", "PARTIAL"})
        self.assertEqual(replay["created"], [])
        self.assertEqual({row["number"]: row["invoice_id"] for row in replay["found"]}, ids)
        for number, expected in {
            "NEW": ("unpaid", "0.00", "100.00"), "DUE": ("unpaid", "0.00", "100.00"),
            "OLD": ("unknown", None, None), "FUTURE": ("unknown", None, None),
            "PARTIAL": ("partial", "20.00", "80.00"),
        }.items():
            with self.subTest(number=number):
                state = await self.current(ids[number])
                self.assertEqual((state["status"], state["paid_amount"], state["outstanding_amount"]), expected)
                self.assertEqual(state["payments"], [])
        await self.assert_no_inventory_effects()

    async def test_date_only_register_preserves_unknowns_and_adopts_original(self):
        rows = invoice_completeness.parse("table.csv", b"Number;Issue date;Type\nD-1;2026-01-03;dobropis", "archive-fixture")
        request = invoice_completeness.ChecklistRequest(date_from=date(2026,1,1), date_to=date(2026,1,31),
                                                       supplier_code="archive-fixture", rows=rows["rows"])
        row = request.rows[0]
        self.assertEqual(invoice_completeness.header_issue(row.model_copy(update={"paid":"0"})), "incomplete")
        self.assertEqual(invoice_completeness.header_issue(row.model_copy(update={"amount":"15"})), "incomplete")
        async with self.sessions() as db:
            report = await invoice_completeness.register_missing(db, request, "fixture")
            iid = report["created"][0]["invoice_id"]
            await db.commit()
            replay = await invoice_completeness.register_missing(db, request, "fixture")
            self.assertEqual([r["invoice_id"] for r in replay["found"]], [iid])
            initial = (await db.execute(text("SELECT currency,due_date,total_with_vat,source_paid_amount FROM uploaded_invoices WHERE id=:id"), {"id":iid})).one()
            self.assertEqual(tuple(initial), (None, None, None, None))
            promoted = await archive.ingest_invoice(db, direction="purchase", supplier_id=self.supplier_id,
                source_kind="upload", source_key="dated-original", metadata={"invoice_number":"D-1",
                "invoice_date":"2026-01-03", "due_date":"2026-01-20", "currency":"EUR",
                "document_type":"credit_note", "total_with_vat":"-15"},
                files=[{"filename":"fixture.pdf","content":b"%PDF-example"}])
            self.assertEqual(promoted["id"], iid)
            await db.commit()
        self.assertEqual((await self.current(iid))["gross_amount"], "-15.00")
        await self.assert_no_inventory_effects()

    async def current(self, invoice_id):
        async with self.sessions() as db:
            row = (await db.execute(text("SELECT * FROM uploaded_invoices WHERE id=:id"),
                                    {"id": invoice_id})).mappings().one()
            return await finance.detail(db, row)

    async def metadata(self, invoice_id, changes, revision):
        async with self.sessions() as db:
            result = await finance.update_metadata(db, invoice_id, changes, revision)
            await db.commit()
            return result

    async def expect_error(self, code, invoice_id, request, *, reverse=None):
        with self.assertRaises(finance.FinanceError) as error:
            await self.apply(invoice_id, request, reverse=reverse)
        self.assertEqual(error.exception.code, code)

    async def test_payment_with_unknown_date_is_settled_and_replayable(self):
        invoice_id, _ = await self.invoice()
        request = self.request(amount="100.00", method="cod_cash", paid_at=None)
        await self.apply(invoice_id, request)
        await self.apply(invoice_id, request)
        state = await self.current(invoice_id)
        self.assertEqual(state["status"], "paid")
        entries = [row for row in state["payments"] if row["kind"] == "payment"]
        self.assertEqual([(row["paid_at"], row["method"]) for row in entries], [(None, "cod_cash")])

    async def test_batch_records_only_verified_outstanding_and_preserves_replay(self):
        partial, _ = await self.invoice(gross="100.01", paid="30.00")
        settled, _ = await self.invoice(gross="80.00", paid="80.00")
        review, _ = await self.invoice(gross="12.00")
        await self.metadata(review, {"payment_needs_review": True}, 0)
        request = invoice_batch_payments.BatchPaymentRequest(request_id=uuid4(),
            invoice_ids=[settled, review, partial], paid_date=date(2026, 1, 10), method="transfer_tb")
        for attempt in range(2):
            async with self.sessions() as db:
                result = await invoice_batch_payments.apply(db, request, actor="fixture")
                await db.commit()
            self.assertEqual(result["paid"], [{"invoice_id": partial, "amount": "70.01", "currency": "EUR"}])
            self.assertEqual({row["reason"] for row in result["skipped"]}, {"paid", "needs_review"})
        self.assertEqual((await self.current(partial))["payments"][-1]["method"], "transfer_tb")
        self.assertEqual((await self.current(review))["status"], "unknown")
        self.assertIsNone((await self.current(review))["outstanding_amount"])
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments WHERE kind='payment'"), 1)
        await self.assert_no_inventory_effects()

    async def test_service_invoice_has_no_supplier_and_is_found_in_checklist(self):
        async with self.sessions() as db:
            result = await invoice_upload.upload(db, supplier_code=None, filename="service.txt",
                content=b"Synthetic service invoice", invoice_number="SERVICE-TEST", invoice_date="2026-01-12",
                due_date="2026-02-01", service_issuer="Fixture Landlord", service_total="800,25", service_currency="EUR")
        row = (await self.rows("SELECT supplier_id,is_service_invoice FROM uploaded_invoices"))[0]
        self.assertIsNone(row["supplier_id"])
        self.assertTrue(row["is_service_invoice"])
        self.assertEqual((await self.current(result["id"]))["outstanding_amount"], "800.25")
        # The production runner reapplies 033 after a service invoice exists.
        migrations = Path(__file__).resolve().parents[2] / "infra" / "db-init"
        async with self.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            for name in ("033_invoice_archive.sql", "060_invoice_workflows.sql"):
                await raw.driver_connection.execute((migrations / name).read_text())
        self.assertTrue(await self.scalar("SELECT is_service_invoice FROM uploaded_invoices WHERE id=:id",
                                          {"id": result["id"]}))
        parse = invoice_completeness.parse("checklist.csv",
            ("Vystaviteľ;Číslo faktúry;Suma;Mena\nFixture Landlord;SERVICE-TEST;800,25;EUR\n"
             "Other Landlord;SERVICE-TEST;800,25;EUR\nWrong;;4;EUR\n").encode())
        request = invoice_completeness.ChecklistRequest.model_validate(
            {"date_from": "2026-01-01", "date_to": "2026-01-31", "rows": parse["rows"]})
        async with self.sessions() as db:
            report = await invoice_completeness.compare(db, request)
        self.assertEqual([len(report[key]) for key in ("found", "missing", "review")], [1, 1, 1])
        self.assertEqual(report["found"][0]["invoice_id"], result["id"])
        self.assertEqual(await self.scalar("SELECT count(*) FROM uploaded_invoice_lines"), 0)
        await self.assert_no_inventory_effects()

    async def test_vavrys_printed_number_is_scoped_to_its_issuer(self):
        supplier_id = self.supplier_id
        documents = {f'%PDF-{country}'.encode(): vavrys_invoice.VavrysInvoice('12345', date(2026, 1, 1), date(2026, 1, 15),
            D('10.00'), D('0.00'), D('10.00'),
            (InvoiceLine(1, 'TEST-1', 'Fixture item', D(1), D('10.00'), D(0), D('10.00'), D('10.00')),),
            issuer_country=country) for country in ('CZ', 'SK')}
        sources = []
        with patch.object(vavrys_invoice, 'parse_invoice_pdf', side_effect=documents.__getitem__):
            for content, document in documents.items():
                generated = save_receiving_invoice(content, self.data_root, 'vavrys', parser=vavrys_invoice.parse_invoice_pdf)
                sources.append(receiving_source.load_source(self.data_root, 'vavrys', document.key,
                    self.data_root / generated['csv_path'], _parse_invoice_csv))
            async with self.sessions() as db:
                await db.execute(text("UPDATE suppliers SET code='vavrys' WHERE id=:id"), {'id': supplier_id})
                report = await archive.reconcile_supplier(db, {'supplier_code': 'vavrys'})
                self.assertEqual((report['created'], report['conflicts']), (2, []))
                self.assertEqual([source.document_number for source in sources], ['cz-12345', 'sk-12345'])
                self.assertNotEqual(sources[0].source_hash, sources[1].source_hash)
                self.assertEqual(sources[0].csv_hash, sources[1].csv_hash)
                receipt_id = await db.scalar(text("""INSERT INTO receiving_sessions
                    (supplier_id,warehouse_id,invoice_number,source_hash,session_data)
                    VALUES(:supplier,(SELECT id FROM warehouses WHERE is_default LIMIT 1),:number,:hash,
                        jsonb_build_object('receiving_source',CAST(:proof AS jsonb))) RETURNING id"""), {
                    'supplier': supplier_id, 'number': sources[0].document_number, 'hash': sources[0].source_hash,
                    'proof': archive._json(sources[0].snapshot())})
                await receiving_source.ensure_unique(db, supplier_id, sources[1], self.data_root)
                rows = (await db.execute(text("SELECT * FROM uploaded_invoices ORDER BY source_key"))).mappings().all()
                self.assertEqual([(row['invoice_number'], row['source_key']) for row in rows],
                    [('12345', 'cz-12345'), ('12345', 'sk-12345')])
                self.assertEqual([row['id'] for row in await invoice_processing._receipts(db, rows[0])], [receipt_id])
                self.assertEqual(await invoice_processing._receipts(db, rows[1]), [])
                index = [row for _, candidates in archive._index_entries(self.data_root, 'vavrys') for row in candidates]
                display = await invoice_processing.project_index(db, 'vavrys', index)
                self.assertEqual([item['archive_invoice_id'] for item in display], [row['id'] for row in rows])

    async def test_partial_payment_freezes_explicit_source_opening_and_keeps_exact_cents(self):
        invoice_id, _ = await self.invoice(gross="100.01", paid="20.00")
        result = await self.apply(invoice_id, self.request("30.01"))
        self.assertEqual((result["payment_revision"], result["finance"]["paid_amount"],
                          result["finance"]["outstanding_amount"], result["finance"]["status"]),
                         (1, "50.01", "50.00", "partial"))
        ledger = await self.rows("SELECT kind,amount,currency FROM invoice_payments ORDER BY id")
        self.assertEqual([tuple(row.values()) for row in ledger],
                         [("opening", D("20.00"), "EUR"), ("payment", D("30.01"), "EUR")])
        await self.assert_no_inventory_effects()

    async def test_unknown_legacy_paid_status_needs_explicit_opening_before_manual_payment(self):
        invoice_id, _ = await self.invoice(paid=None, source_payment_status="paid")
        current = await self.current(invoice_id)
        self.assertEqual((current["paid_amount"], current["outstanding_amount"], current["status"],
                          current["opening_required"]), (None, None, "unknown", True))
        await self.expect_error("invoice_payment_opening_required", invoice_id, self.request())
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments"), 0)
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payment_operations"), 0)
        result = await self.apply(invoice_id, self.request(opening_paid_amount="20.00"))
        self.assertEqual(result["finance"]["paid_amount"], "50.00")
        await self.expect_error("invoice_payment_opening_already_recorded", invoice_id,
                                self.request("10.00", expected_revision=1, opening_paid_amount="20.00"))

    async def test_source_refresh_cannot_change_the_manual_ledger_opening(self):
        invoice_id, source = await self.invoice(paid="20.00")
        first = await self.apply(invoice_id, self.request())
        source["metadata"].update(source_payment_status="paid", source_paid_amount="100.00")
        async with self.sessions() as db:
            replay = await archive.ingest_invoice(db, **source)
            await db.commit()
        self.assertTrue(replay["replayed"])
        current = await self.current(invoice_id)
        self.assertEqual((current["paid_amount"], current["outstanding_amount"], current["payment_revision"]),
                         ("50.00", "50.00", 1))
        self.assertEqual(current["payments"], first["finance"]["payments"])
        refund = await self.apply(invoice_id, self.request("10.00", kind="refund", expected_revision=1))
        self.assertEqual((refund["finance"]["paid_amount"], refund["finance"]["outstanding_amount"]), ("40.00", "60.00"))

    async def test_changed_source_opening_invalidates_stale_manual_payment_preview(self):
        invoice_id, source = await self.invoice()
        source["metadata"]["source_paid_amount"] = "20.00"
        async with self.sessions() as db:
            await archive.ingest_invoice(db, **source)
            await db.commit()
        await self.expect_error("invoice_payment_revision_changed", invoice_id, self.request())
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments"), 0)
        applied = await self.apply(invoice_id, self.request(expected_revision=1))
        self.assertEqual((applied["finance"]["paid_amount"], applied["payment_revision"]), ("50.00", 2))

    async def test_metadata_and_payments_share_revision_and_financial_basis_is_locked(self):
        invoice_id, _ = await self.invoice(source_kind="upload")
        updated = await self.metadata(invoice_id, {"notes": "Confirmed supplier reference"}, 0)
        self.assertEqual(updated["payment_revision"], 1)
        await self.expect_error("invoice_payment_revision_changed", invoice_id, self.request())
        await self.apply(invoice_id, self.request(expected_revision=1))
        for changes in ({"currency": "CZK"}, {"total_amount": D("90.00")}, {"vat_rate": D("19.00")}):
            with self.subTest(changes=changes), self.assertRaises(finance.FinanceError) as error:
                await self.metadata(invoice_id, changes, 2)
            self.assertEqual(error.exception.code, "invoice_payment_financial_basis_locked")
        self.assertEqual((await self.current(invoice_id))["payment_revision"], 2)
        self.assertEqual((await self.current(invoice_id))["paid_amount"], "30.00")

    async def test_supplier_and_shop_commercial_facts_stay_read_only_after_ingest(self):
        supplier_invoice, source = await self.invoice()
        source.update(direction="sale", source_kind="shop", supplier_id=None, shop_id=self.shop_id)
        async with self.sessions() as db:
            sale = await archive.ingest_invoice(db, **source)
            await db.commit()
        for invoice_id in (supplier_invoice, sale["id"]):
            for changes in ({"invoice_number": "REPLACED"}, {"currency": "CZK"}, {"total_amount": D("1")}):
                with self.subTest(invoice_id=invoice_id, changes=changes), self.assertRaises(finance.FinanceError) as error:
                    await self.metadata(invoice_id, changes, 0)
                self.assertEqual(error.exception.code, "invoice_source_facts_read_only")
            self.assertEqual((await self.current(invoice_id))["payment_revision"], 0)
        await self.assert_no_inventory_effects()

    async def test_request_replay_recovery_and_cross_invoice_payload_conflicts(self):
        invoice_id, _ = await self.invoice()
        other_id, _ = await self.invoice()
        request = self.request()
        first = await self.apply(invoice_id, request)
        await self.apply(invoice_id, self.request("10.00", expected_revision=1))
        replay = await self.apply(invoice_id, request)
        self.assertEqual(replay, first)
        async with self.sessions() as db:
            self.assertEqual(await finance.operation_result(db, invoice_id, request.request_id), first)
            with self.assertRaises(finance.FinanceError) as error:
                await finance.operation_result(db, other_id, request.request_id)
            self.assertEqual(error.exception.code, "invoice_payment_operation_not_found")
        for changed in (
            request.model_copy(update={"amount": "31.00"}),
            request.model_copy(update={"expected_revision": 2}),
        ):
            await self.expect_error("invoice_payment_request_conflict", invoice_id, changed)
        await self.expect_error("invoice_payment_request_conflict", other_id, request)
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payment_operations"), 2)
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments"), 3)
        self.assertEqual((await self.current(invoice_id))["paid_amount"], "40.00")

    async def test_concurrent_identical_request_records_only_one_payment(self):
        invoice_id, _ = await self.invoice()
        request = self.request()
        first, second = await asyncio.gather(self.apply(invoice_id, request), self.apply(invoice_id, request))
        self.assertEqual(first, second)
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments"), 2)
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payment_operations"), 1)

    async def test_concurrent_distinct_requests_from_same_revision_have_one_winner(self):
        invoice_id, _ = await self.invoice()
        outcomes = await asyncio.gather(self.apply(invoice_id, self.request("30.00")),
                                        self.apply(invoice_id, self.request("40.00")), return_exceptions=True)
        accepted = [item for item in outcomes if isinstance(item, dict)]
        rejected = [item for item in outcomes if isinstance(item, finance.FinanceError)]
        self.assertEqual((len(accepted), len(rejected)), (1, 1), outcomes)
        self.assertEqual(rejected[0].code, "invoice_payment_revision_changed")
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments"), 2)
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payment_operations"), 1)
        self.assertEqual((await self.current(invoice_id))["payment_revision"], 1)

    async def test_rolled_back_request_can_be_retried_without_partial_opening_or_receipt(self):
        invoice_id, _ = await self.invoice(paid="10.00")
        request = self.request()
        async with self.sessions() as db:
            await finance.apply_payment(db, invoice_id, request, actor="fixture-operator")
            await db.rollback()
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments"), 0)
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payment_operations"), 0)
        self.assertEqual((await self.current(invoice_id))["payment_revision"], 0)
        result = await self.apply(invoice_id, request)
        self.assertEqual(result["finance"]["paid_amount"], "40.00")

    async def test_refund_and_reversal_preserve_entries_and_cannot_invent_settlement(self):
        invoice_id, _ = await self.invoice()
        await self.expect_error("invoice_payment_amount_exceeds_balance", invoice_id,
                                self.request("1.00", kind="refund"))
        first = await self.apply(invoice_id, self.request("50.00"))
        payment_id = first["finance"]["payments"][-1]["id"]
        original = dict((await self.rows("SELECT * FROM invoice_payments WHERE id=:id", {"id": payment_id}))[0])
        refund = await self.apply(invoice_id, self.request("20.00", kind="refund", expected_revision=1))
        refund_id = refund["finance"]["payments"][-1]["id"]
        reversal = lambda revision: finance.ReversalRequest(request_id=uuid4(), expected_revision=revision,
                                                            note="Correct synthetic posting")
        await self.expect_error("invoice_payment_amount_exceeds_balance", invoice_id, reversal(2), reverse=payment_id)
        reversed_refund = await self.apply(invoice_id, reversal(2), reverse=refund_id)
        self.assertEqual(reversed_refund["finance"]["paid_amount"], "50.00")
        reversed_payment = await self.apply(invoice_id, reversal(3), reverse=payment_id)
        self.assertEqual((reversed_payment["finance"]["paid_amount"], reversed_payment["finance"]["status"]),
                         ("0.00", "unpaid"))
        self.assertEqual(dict((await self.rows("SELECT * FROM invoice_payments WHERE id=:id", {"id": payment_id}))[0]), original)
        await self.expect_error("invoice_payment_not_reversible", invoice_id, reversal(4), reverse=payment_id)
        opening_id = first["finance"]["payments"][0]["id"]
        await self.expect_error("invoice_payment_not_reversible", invoice_id, reversal(4), reverse=opening_id)
        await self.assert_no_inventory_effects()

    async def test_paid_unpaid_paid_corrections_append_settlements_without_rewriting_history(self):
        invoice_id, _ = await self.invoice()
        paid = await self.apply(invoice_id, self.request('100.00'))
        original_id = paid['finance']['payments'][-1]['id']
        original = dict((await self.rows('SELECT * FROM invoice_payments WHERE id=:id', {'id': original_id}))[0])
        self.assertEqual((paid['finance']['status'], paid['finance']['outstanding_amount']), ('paid', '0.00'))
        corrected = await self.apply(invoice_id, finance.ReversalRequest(request_id=uuid4(), expected_revision=1,
            note='Payment was recorded against the wrong invoice'), reverse=original_id)
        self.assertEqual((corrected['finance']['status'], corrected['finance']['paid_amount']), ('unpaid', '0.00'))
        repaid = await self.apply(invoice_id, self.request('100.00', expected_revision=2, note='Verified replacement bank entry'))
        self.assertEqual((repaid['finance']['status'], repaid['finance']['paid_amount']), ('paid', '100.00'))
        refunded = await self.apply(invoice_id, self.request('100.00', kind='refund', expected_revision=3, note='Actual full refund'))
        self.assertEqual((refunded['finance']['status'], refunded['finance']['paid_amount']), ('unpaid', '0.00'))
        self.assertEqual(dict((await self.rows('SELECT * FROM invoice_payments WHERE id=:id', {'id': original_id}))[0]), original)
        self.assertEqual(await self.scalar('SELECT count(*) FROM invoice_payments'), 5)
        self.assertEqual(await self.scalar('SELECT count(*) FROM invoice_payment_operations'), 4)
        await self.assert_no_inventory_effects()

    async def test_credit_note_settlement_is_signed_and_never_offsets_other_invoices(self):
        credit_id, _ = await self.invoice(gross="-100.00", document_type="credit_note")
        other_id, _ = await self.invoice()
        first = await self.apply(credit_id, self.request("40.00"))
        self.assertEqual((first["finance"]["paid_amount"], first["finance"]["outstanding_amount"]),
                         ("-40.00", "-60.00"))
        refund = await self.apply(credit_id, self.request("10.00", kind="refund", expected_revision=1))
        self.assertEqual((refund["finance"]["paid_amount"], refund["finance"]["outstanding_amount"]),
                         ("-30.00", "-70.00"))
        await self.expect_error("invoice_payment_amount_exceeds_balance", credit_id,
                                self.request("70.01", expected_revision=2))
        self.assertEqual((await self.current(other_id))["paid_amount"], "0.00")
        await self.assert_no_inventory_effects()

    async def test_positive_source_credit_totals_have_negative_finance_without_rewriting_issuer_facts(self):
        invoice_id, _ = await self.invoice(gross="100.00", paid="20.00", document_type="credit_note")
        before = await self.current(invoice_id)
        self.assertEqual((before["gross_amount"], before["paid_amount"], before["outstanding_amount"]),
                         ("-100.00", "-20.00", "-80.00"))
        result = await self.apply(invoice_id, self.request("30.00"))
        self.assertEqual((result["finance"]["paid_amount"], result["finance"]["outstanding_amount"]),
                         ("-50.00", "-50.00"))
        original = (await self.rows("SELECT total_with_vat,source_paid_amount FROM uploaded_invoices WHERE id=:id",
                                    {"id": invoice_id}))[0]
        self.assertEqual(dict(original), {"total_with_vat": D("100.00"), "source_paid_amount": D("20.00")})
        async with self.sessions() as db:
            totals = finance.summarize(await finance.financial_rows(db))
        self.assertEqual((totals["total_amount"], totals["unpaid_total"]), ("-100.00", "-50.00"))
        await self.assert_no_inventory_effects()

    async def test_database_prevents_ledger_update_and_delete(self):
        invoice_id, _ = await self.invoice()
        await self.apply(invoice_id, self.request())
        for sql in ("UPDATE invoice_payments SET amount=99 WHERE kind='payment'", "DELETE FROM invoice_payments"):
            async with self.sessions() as db:
                with self.assertRaises(DBAPIError) as error:
                    await db.execute(text(sql))
                self.assertIn("invoice_payment_immutable", str(error.exception))
        self.assertEqual((await self.current(invoice_id))["paid_amount"], "30.00")

    async def test_unknown_totals_and_currency_block_payment_without_rows(self):
        no_total, _ = await self.invoice(gross=None)
        no_currency, _ = await self.invoice(currency=None)
        await self.expect_error("invoice_total_unknown", no_total, self.request())
        await self.expect_error("invoice_currency_unknown", no_currency, self.request())
        self.assertEqual(await self.scalar("SELECT count(*) FROM invoice_payments"), 0)

    async def test_currency_reporting_separates_money_and_uses_remaining_balance(self):
        euro, _ = await self.invoice(gross="100.00", paid="20.00")
        await self.apply(euro, self.request("30.00"))
        await self.invoice(gross="200.00", paid="0.00", currency="CZK")
        await self.invoice(gross="-10.00", paid="0.00", document_type="credit_note")
        async with self.sessions() as db:
            result = finance.summarize(await finance.financial_rows(db), today=date(2026, 2, 1))
        self.assertEqual((result["currency"], result["total_amount"], result["unpaid_total"]), (None, None, None))
        groups = {row["currency"]: row for row in result["totals_by_currency"]}
        self.assertEqual((groups["EUR"]["total_amount"], groups["EUR"]["outstanding_amount"]), ("90.00", "40.00"))
        self.assertEqual((groups["CZK"]["total_amount"], groups["CZK"]["outstanding_amount"]), ("200.00", "200.00"))
        self.assertEqual({row["currency"] for row in result["monthly"]}, {"EUR", "CZK"})
        self.assertEqual({row["currency"] for row in result["aging"]}, {"EUR", "CZK"})
