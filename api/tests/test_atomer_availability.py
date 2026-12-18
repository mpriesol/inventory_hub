"""Exact Atomer source/CSV boundaries without a network or stock writer."""

import csv
import io
import unittest
from xml.etree.ElementTree import Element, SubElement, tostring
from pydantic import ValidationError
from inventory_hub.atomer_availability_types import Override, ExportInput
from inventory_hub.services import atomer_availability as service
from inventory_hub.services import atomer_availability_source as source


def buyers(*rows):
    root = Element("PRODUCTS")
    for values in rows:
        node = SubElement(root, "PRODUCT")
        defaults = {
            "PRODUCT_ID": "RECEIPT-A",
            "PARENT_ID": "",
            "PRODUCT_NAME": "Test product",
            "EAN": "",
            "VISIBILITY": "1",
            "AVAILABILITY": "overíme",
            "MAIN_IMAGE": "https://example.invalid/test.jpg",
        }
        for key, value in {**defaults, **values}.items():
            SubElement(node, key).text = value
    return tostring(root, encoding="utf-8")


def projection(pid=1, quantity="2", **extra):
    return dict(
        product_id=pid,
        sku="RECEIPT-A",
        quantity=quantity,
        offer={},
        reason=None,
        **extra
    )


class AtomerAvailabilitySourceTests(unittest.TestCase):
    def test_manufacturer_survives_buyers_and_admin_for_readiness(self):
        _, items = source.parse_buyers(buyers({"MANUFACTURER": "Snow Lab"}))
        self.assertEqual(items["RECEIPT-A"]["brand"], "Snow Lab")
        self.assertFalse(items["RECEIPT-A"]["northfinder_brand"])
        raw = ("Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;Výrobca;Dodacia doba\n"
               "RECEIPT-A;;1;1;Test product;Snow Lab;overíme\n").encode()
        rows = source.apply_admin(items, raw, True)
        self.assertEqual(rows["RECEIPT-A"]["brand"], "Snow Lab")

    def test_catalog_codes_and_parent_codes_remain_exact_in_delta_csv(self):
        _, catalog = source.parse_buyers(
            buyers({"PRODUCT_ID": "0000123", "PARENT_ID": "0000-FAMILY"})
        )
        rows = source.assemble(catalog, {"0000123": projection()})
        output = list(
            csv.reader(
                io.StringIO(service.csv_bytes(rows).decode("utf-8-sig")), delimiter=";"
            )
        )
        self.assertEqual(output[1], ["0000123", "0000-FAMILY", "1", "SKLADOM"])
        self.assertEqual(
            len(output), 2
        )  # Missing parent is context, never an invented update.
        self.assertEqual(
            next(r for r in rows if r["kind"] == "parent")["current_visibility"], None
        )

    def test_opening_fiscal_counts_keep_distinct_codes_and_exact_units(self):
        from types import SimpleNamespace
        from inventory_hub.services.atomer_catalog_opening import attach_fiscal_observations
        stock = SimpleNamespace(document={"rows": [
            dict(code="OLD", product_id=7, quantity="1", unit="pcs", status="unchanged"),
            dict(code="A", product_id=8, quantity="3", unit="pcs", status="blocked"),
            dict(code="B", product_id=8, quantity="2", unit="pcs", status="blocked"),
            dict(code="Z", product_id=None, quantity="0", unit="pcs", status="blocked"),
        ]}, results={})
        rows = [dict(code=code, product_id=pid) for code, pid in [("NEW", 7), ("A", 8), ("B", 8), ("OTHER", 8), ("Z", None)]]
        cards = {"7": [dict(code="NEW")]}
        attach_fiscal_observations(stock, rows, cards)
        self.assertEqual([r.get("fiscal_quantity") for r in rows], ["1", "3", "2", None, "0"])
        self.assertEqual(cards["7"][0]["fiscal_quantity"], "1")

    def test_opening_waits_for_real_supplier_or_manual_changes(self):
        from inventory_hub.services.atomer_catalog_opening import apply_entries, inputs
        old = {**projection(quantity="0"), "offer": {"fresh": True, "available": True, "label": "do 5 dní"}}
        saved = {"A": {"ean": "", "inputs": inputs(old)}}
        for patch, held in [
            (dict(offer={"fresh": False}), True),
            (dict(availability_override={"revision": 12}), True),
            (dict(offer={"fresh": True, "available": False, "label": "overíme"}), False),
            (dict(availability_override={"label": "na objednávku"}), False),
            (dict(last_movement_id=2), False),
        ]:
            values = {"A": {**old, **patch}}
            apply_entries(saved, {"A": {}}, values)
            self.assertEqual(bool(values["A"].get("opening_held")), held)

    def test_unknown_stock_does_not_erase_existing_skladom_or_reveal_hidden(self):
        _, catalog = source.parse_buyers(
            buyers({"AVAILABILITY": "SKLADOM", "VISIBILITY": "0"})
        )
        row = source.assemble(catalog, {"RECEIPT-A": projection(quantity=None)})[0]
        self.assertEqual(
            (row["status"], row["proposed_visibility"], row["proposed_availability"]),
            ("blocked", False, "SKLADOM"),
        )
        self.assertIn("stock_unconfirmed", row["reasons"])
        self.assertEqual(
            len(
                list(
                    csv.reader(
                        io.StringIO(service.csv_bytes([row]).decode("utf-8-sig")),
                        delimiter=";",
                    )
                )
            ),
            1,
        )

    def test_known_zero_uses_fresh_supplier_but_never_hides_or_reveals_item(self):
        _, catalog = source.parse_buyers(buyers({"VISIBILITY": "0"}))
        state = projection(quantity="0")
        state["offer"] = {"fresh": True, "available": True, "label": "2 až 4 dni"}
        row = source.assemble(catalog, {"RECEIPT-A": state})[0]
        self.assertEqual(
            (row["proposed_visibility"], row["proposed_availability"]),
            (False, "2 až 4 dni"),
        )
        state["offer"]["fresh"] = False
        row = source.assemble(catalog, {"RECEIPT-A": state})[0]
        self.assertEqual(
            (row["proposed_visibility"], row["proposed_availability"]),
            (False, "overíme"),
        )

    def test_only_dedicated_basic_credentials_can_read_one_exact_daily_route(self):
        from unittest.mock import AsyncMock, patch
        from types import SimpleNamespace
        from pydantic import SecretStr
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from inventory_hub.database import get_session
        from inventory_hub.routers import auth, atomer_availability as routes
        from inventory_hub.services import atomer_daily_feed as feed
        from inventory_hub.settings import settings
        import hashlib

        app = FastAPI()
        auth.install(app)
        app.include_router(routes.feed_router)
        app.include_router(routes.router)
        async def database():
            yield SimpleNamespace()
        app.dependency_overrides[get_session] = database
        returned = (b"scoped feed", "atomer-northfinder-dostupnost.csv", "f" * 64)
        with TestClient(app) as client, patch.object(settings, "USE_POSTGRES", False), \
                patch.object(settings, "AI_CONTENT_ACCESS_TOKEN", SecretStr("synthetic-operator-" + "a" * 40)), \
                patch.object(feed, "download", AsyncMock(return_value=returned)) as download:
            for path in (feed.FEED_PATH, feed.FEED_PATH + "/extra", "/atomer-availability/options"):
                self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.get(feed.FEED_PATH, headers={"Authorization": "Bearer synthetic"}).status_code, 401)
            self.assertEqual(client.get(feed.FEED_PATH, auth=("different", "x"*64)).status_code, 401)
            self.assertEqual(client.get(feed.FEED_PATH, auth=("northfinder", "short")).status_code, 401)
            download.assert_not_awaited()
            credential = "x"*64
            response = client.get(feed.FEED_PATH, auth=("northfinder", credential))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, returned[0])
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(download.await_args.args[1], hashlib.sha256(credential.encode()).hexdigest())
            for path in ("/atomer-availability/options", "/atomer-availability/runs", "/shops", "/atomer-feeds"):
                self.assertEqual(client.get(path, auth=("northfinder", credential)).status_code, 401)
            self.assertEqual(client.post("/atomer-availability/northfinder-feed/access",
                auth=("northfinder", credential), json={"expected_revision": 0, "enabled": True}).status_code, 401)

    def test_receipt_quantities_reject_duplicate_stock_identity_and_unconfirmed_or_blocked_rows(self):
        _, catalog = source.parse_buyers(buyers(
            {"PRODUCT_ID": "A"}, {"PRODUCT_ID": "B"}, {"PRODUCT_ID": "C"}, {"PRODUCT_ID": "D"}))
        rows = source.assemble(catalog, {"A": projection(), "B": projection(),
                                        "C": projection(pid=2, quantity=None), "D": projection(pid=3, quantity="0")})
        # Excluding a code cannot make the same card safe to publish under another code.
        next(r for r in rows if r["code"] == "A")["include_in_export"] = False
        result = {r["code"]: r for r in service.receipt_quantity_rows(rows)}
        self.assertEqual([result[c]["receipt_quantity_reason"] for c in ("A", "B")], ["product_multiple_atomer_codes"] * 2)
        self.assertEqual(result["C"]["receipt_quantity_reason"], "stock_unconfirmed")
        self.assertEqual(result["D"]["receipt_quantity_status"], "eligible")

    def test_fresh_northfinder_supplier_visibility_reveals_known_parent_and_respects_manual_override(self):
        _, catalog = source.parse_buyers(buyers({"PRODUCT_ID": "F", "VISIBILITY": "0"},
                                                {"PRODUCT_ID": "A", "PARENT_ID": "F", "VISIBILITY": "0"}))
        offer = {"source": "northfinder", "fresh": True, "available": True, "label": "overíme",
                 "suggested_visibility": True}
        values = {"A": {**projection(quantity="0"), "offer": offer}}
        rows = source.assemble(catalog, values)
        for output in (rows, service.edited_rows(rows, [])):
            self.assertTrue(all(r["proposed_visibility"] is True for r in output))
        self.assertEqual(source.desired_values(catalog["A"], "0", offer, {"visible": False}), (False, "overíme", None))
        visible = {**catalog["A"], "current_visibility": True}
        unavailable = {**offer, "available": False, "suggested_visibility": False}
        self.assertEqual(source.desired_values(visible, "0", unavailable), (False, "overíme", None))
        self.assertEqual(source.desired_values(visible, "1", unavailable), (True, "SKLADOM", None))
        self.assertEqual(source.desired_values(visible, "0", {**unavailable, "fresh": False}),
                         (True, visible["current_availability"], "supplier_evidence_unknown"))
        self.assertNotEqual(service.projection_hash(values), service.projection_hash({
            "A": {**projection(quantity="0"), "offer": {**offer, "suggested_visibility": False}}}))

    def test_hidden_stocked_variant_reveals_verified_parent(self):
        _, catalog = source.parse_buyers(
            buyers(
                {"PRODUCT_ID": "FAMILY", "VISIBILITY": "0"},
                {"PRODUCT_ID": "CHILD", "PARENT_ID": "FAMILY", "VISIBILITY": "0"},
            )
        )
        rows = source.assemble(catalog, {"CHILD": projection()})
        self.assertEqual(
            {r["code"]: r["proposed_visibility"] for r in rows},
            {"FAMILY": True, "CHILD": True},
        )
        self.assertEqual({r["status"] for r in rows}, {"changed"})
        self.assertEqual(
            len(
                list(
                    csv.reader(
                        io.StringIO(service.csv_bytes(rows).decode("utf-8-sig")),
                        delimiter=";",
                    )
                )
            ),
            3,
        )

    def test_hidden_variant_does_not_claim_parent_visibility_without_evidence(self):
        _, catalog = source.parse_buyers(
            buyers({"PRODUCT_ID": "CHILD", "PARENT_ID": "MISSING", "VISIBILITY": "0"})
        )
        rows = source.assemble(catalog, {"CHILD": projection()})
        child = next(r for r in rows if r["code"] == "CHILD")
        self.assertEqual(child["status"], "blocked")
        self.assertIn("parent_state_unknown", child["reasons"])
        with self.assertRaises(source.ExportError):
            service.edited_rows(rows, [Override(code="CHILD", visibility=True)])

    def test_duplicate_source_identity_cannot_be_manually_exported(self):
        _, catalog = source.parse_buyers(
            buyers(
                {"PRODUCT_ID": "FAMILY", "VISIBILITY": "0"},
                {"PRODUCT_ID": "FAMILY", "VISIBILITY": "1"},
                {"PRODUCT_ID": "CHILD", "PARENT_ID": "FAMILY", "VISIBILITY": "0"},
            )
        )
        rows = source.assemble(catalog, {"CHILD": projection()})
        with self.assertRaises(source.ExportError):
            service.edited_rows(rows, [Override(code="FAMILY", visibility=True)])

    def test_self_parent_remains_one_blocked_row_and_cannot_be_exported(self):
        _, catalog = source.parse_buyers(
            buyers({"PRODUCT_ID": "SELF", "PARENT_ID": "SELF"})
        )
        self.assertIn("source_parent_invalid", catalog["SELF"]["reasons"])
        rows = source.assemble(catalog, {"SELF": projection()})
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0]["code"], rows[0]["parent_code"], rows[0]["status"]),
            ("SELF", "SELF", "blocked"),
        )
        self.assertIn("source_parent_invalid", rows[0]["reasons"])
        self.assertEqual(
            len(
                list(
                    csv.reader(
                        io.StringIO(service.csv_bytes(rows).decode("utf-8-sig")),
                        delimiter=";",
                    )
                )
            ),
            1,
        )
        with self.assertRaises(source.ExportError):
            service.edited_rows(rows, [Override(code="SELF", visibility=True)])

    def test_manual_overrides_are_local_and_preserve_source_state(self):
        _, catalog = source.parse_buyers(buyers({"VISIBILITY": "0"}))
        rows = source.assemble(catalog, {"RECEIPT-A": projection()})
        edited = service.edited_rows(
            rows,
            [
                Override(
                    code="RECEIPT-A", visibility=False, availability="Na predobjednanie"
                )
            ],
        )
        self.assertEqual(rows[0]["proposed_availability"], "SKLADOM")
        self.assertTrue(rows[0]["proposed_visibility"])
        self.assertFalse(edited[0]["proposed_visibility"])
        self.assertEqual(edited[0]["current_availability"], "overíme")
        self.assertEqual(edited[0]["proposed_availability"], "Na predobjednanie")
        self.assertTrue(edited[0]["manual_override"])

    def test_source_invalid_xml_dtd_and_duplicate_fields_are_rejected(self):
        for raw in (
            b'<!DOCTYPE PRODUCTS [<!ENTITY e SYSTEM "file:///private">]><PRODUCTS/>',
            b"<SHOP><SHOPITEM/></SHOP>",
            b"<PRODUCTS><PRODUCT><PRODUCT_ID>A</PRODUCT_ID><PRODUCT_ID>B</PRODUCT_ID></PRODUCT></PRODUCTS>",
            b"<PRODUCTS>",
        ):
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                source.parse_buyers(raw)

    def test_invalid_source_codes_are_preserved_and_isolated_from_valid_rows(self):
        _, catalog = source.parse_buyers(
            buyers(
                {"PRODUCT_ID": " PADDED "},
                {"PRODUCT_ID": "CONTROL\tCODE"},
                {"PRODUCT_ID": "VALID"},
            )
        )
        self.assertIn(" PADDED ", catalog)
        self.assertNotIn("PADDED", catalog)
        self.assertIn("source_identity_invalid", catalog[" PADDED "]["reasons"])
        self.assertIn("source_identity_invalid", catalog["CONTROL\tCODE"]["reasons"])
        rows = source.assemble(catalog, {code: projection() for code in catalog})
        output = list(
            csv.reader(
                io.StringIO(service.csv_bytes(rows).decode("utf-8-sig")), delimiter=";"
            )
        )
        self.assertEqual([r[0] for r in output[1:]], ["VALID"])

    def test_input_rejects_unknown_fields_controls_and_duplicate_override_codes(self):
        for kwargs in (
            {"code": "A", "availability": "\nSKLADOM"},
            {"code": "A", "availability": " overíme"},
            {"code": "A", "availability": ""},
            {"code": "A", "visibility": 1},
            {"code": "A", "stock": 7},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                Override(**kwargs)
        with self.assertRaises(ValidationError):
            ExportInput(expected_revision=1, overrides=[{"code": "A"}, {"code": "A"}])

    def test_admin_export_supplies_hidden_items_but_rejects_missing_parent_when_complete(
        self,
    ):
        raw = (
            "Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;EAN kód;Dodacia doba;Obrázky\n"
            "FAMILY;;1;0;Family;;overíme;\n"
            "CHILD;FAMILY;2;0;Child;;do 5 dní;\n"
        ).encode()
        catalog = source.apply_admin({}, raw, True)
        self.assertEqual(set(catalog), {"FAMILY", "CHILD"})
        self.assertFalse(catalog["CHILD"]["current_visibility"])
        self.assertEqual(catalog["CHILD"]["current_availability"], "do 5 dní")
        incomplete = raw.replace(
            b"FAMILY;;1;0;Family;;over", b"OTHER;;1;0;Family;;over"
        )
        with self.assertRaises(source.ExportError):
            source.apply_admin({}, incomplete, True)

    def test_native_parent_reference_groups_by_catalog_but_csv_preserves_import_reference(
        self,
    ):
        raw = (
            "Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;EAN kód;Dodacia doba;Obrázky\n"
            "FAMILY;;1;0;Family;;overíme;\n"
            "CHILD;1;2;0;Child;;do 5 dní;\n"
        ).encode()
        catalog = source.apply_admin({}, raw, True)
        self.assertEqual(catalog["CHILD"]["parent_code"], "FAMILY")
        self.assertEqual(catalog["CHILD"]["export_parent_code"], "1")
        rows = source.assemble(catalog, {"CHILD": projection()})
        child = next(row for row in rows if row["code"] == "CHILD")
        self.assertEqual(child["parent_name"], "Family")
        output = list(
            csv.reader(
                io.StringIO(service.csv_bytes(rows).decode("utf-8-sig")), delimiter=";"
            )
        )
        self.assertIn(["CHILD", "1", "1", "SKLADOM"], output)
        self.assertIn(["FAMILY", "", "1", "overíme"], output)

    def test_complete_admin_rejects_quarantined_identity_instead_of_claiming_complete_coverage(
        self,
    ):
        raw = (
            "Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;EAN kód;Dodacia doba;Obrázky\n"
            "VALID;;1;1;Valid;;overíme;\n"
            "BAD\x01CODE;;2;1;Invalid;;overíme;\n"
        ).encode()
        self.assertEqual(source.parse_admin(raw).quarantined, ["2"])
        with self.assertRaisesRegex(source.ExportError, "admin_incomplete"):
            source.apply_admin({}, raw, True)

    def test_blank_catalog_parents_never_become_exportable_internal_ids(self):
        raw = (
            "Kat. číslo;Kat. číslo rodiča;Interné číslo;Viditeľný;Názov tovaru;EAN kód;Dodacia doba;Obrázky\n"
            ";;1;0;No catalog A;;overíme;\n"
            ";;2;0;No catalog B;;overíme;\n"
            "CHILD;1;3;0;Child;;do 5 dní;\n"
        ).encode()
        catalog = source.apply_admin({}, raw, True)
        for code in ("1", "2"):
            self.assertIn("source_identity_invalid", catalog[code]["reasons"])
        rows = source.assemble(catalog, {"CHILD": projection()})
        output = list(
            csv.reader(
                io.StringIO(service.csv_bytes(rows).decode("utf-8-sig")), delimiter=";"
            )
        )
        self.assertEqual(len(output), 1)
        for code in ("1", "2"):
            with self.assertRaises(source.ExportError):
                service.edited_rows(rows, [Override(code=code, visibility=True)])


    def test_missing_or_stale_supplier_preserves_current_label_but_allows_explicit_choice(self):
        _, catalog = source.parse_buyers(buyers({"AVAILABILITY": "do 3 dní"}))
        for offer in ({}, {"fresh": False, "available": True, "label": "do 5 dní"},
                      {"fresh": True, "available": None, "reason": "supplier_quantity_unknown"}):
            state = projection(quantity="0")
            state["offer"] = offer
            row = source.assemble(catalog, {"RECEIPT-A": state})[0]
            self.assertEqual((row["status"], row["proposed_availability"]), ("unchanged", "do 3 dní"))
            self.assertEqual(row["warnings"], ["supplier_evidence_unknown"])
            edited = service.edited_rows([row], [Override(code=row["code"], availability="overíme")])[0]
            self.assertEqual(edited["status"], "changed")
            self.assertEqual(edited["warnings"], [])

    def test_generic_manual_override_can_set_false_and_preserves_unknown_quantity(self):
        _, catalog = source.parse_buyers(buyers({}))
        row = source.assemble(catalog, {"RECEIPT-A": projection(quantity=None,
            availability_override={"label": "Na predobjednanie", "visible": False, "revision": 4})})[0]
        self.assertIsNone(row["qty_available"])
        self.assertFalse(row["proposed_visibility"])
        self.assertEqual(row["proposed_availability"], "Na predobjednanie")
        self.assertTrue(row["manual_override"])
        unconfirmed = source.assemble(catalog, {"RECEIPT-A": projection(quantity=None,
            availability_override={"revision": 4})})[0]
        self.assertEqual(unconfirmed["status"], "blocked")
        self.assertFalse(unconfirmed["manual_override"])

    def test_excluding_export_does_not_hide_item_or_override_parent_manual_choice(self):
        _, catalog = source.parse_buyers(buyers(
            {"PRODUCT_ID": "FAMILY", "VISIBILITY": "0"},
            {"PRODUCT_ID": "CHILD", "PARENT_ID": "FAMILY", "VISIBILITY": "0"}))
        rows = source.assemble(catalog, {"CHILD": projection()})
        rows = service.edited_rows(rows, [Override(code="FAMILY", visibility=False)])
        rows = service.edited_rows(rows, [Override(code="CHILD", include_in_export=False)])
        self.assertFalse(next(r for r in rows if r["code"] == "FAMILY")["proposed_visibility"])
        self.assertTrue(next(r for r in rows if r["code"] == "CHILD")["proposed_visibility"])
        output = list(csv.reader(io.StringIO(service.csv_bytes(rows).decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(output), 1)

    def test_manual_business_values_do_not_turn_unconfirmed_stock_into_physical_stock(self):
        _, catalog = source.parse_buyers(buyers({"AVAILABILITY": "do 5 dní"}))
        rows = source.assemble(catalog, {"RECEIPT-A": projection(quantity=None)})
        include_only = service.edited_rows(rows, [Override(code="RECEIPT-A", include_in_export=True)])
        self.assertEqual(include_only[0]["status"], "blocked")
        manual = service.edited_rows(rows, [Override(code="RECEIPT-A", availability="Na predobjednanie")])
        self.assertEqual(manual[0]["status"], "changed")
        self.assertIsNone(manual[0]["qty_available"])
        self.assertEqual(manual[0]["warnings"], ["stock_unconfirmed_manual"])
        self.assertEqual(manual[0]["reasons"], [])


    def test_manual_reveal_cannot_bypass_missing_parent_state(self):
        _, catalog = source.parse_buyers(buyers({"PRODUCT_ID": "CHILD", "PARENT_ID": "MISSING", "VISIBILITY": "0"}))
        for quantity in ("0", None):
            rows = source.assemble(catalog, {"CHILD": projection(quantity=quantity)})
            with self.assertRaisesRegex(source.ExportError, "override_blocked"):
                service.edited_rows(rows, [Override(code="CHILD", visibility=True)])
            allowed = service.edited_rows(rows, [Override(code="CHILD", availability="do 5 dní")])
            self.assertFalse(next(r for r in allowed if r["code"] == "CHILD")["proposed_visibility"])
