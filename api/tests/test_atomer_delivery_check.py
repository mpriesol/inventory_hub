from datetime import datetime, timezone
from unittest import TestCase
from inventory_hub.services.atomer_delivery_check import compare


class DeliveryCheckTests(TestCase):
    def test_recovers_only_the_recorded_csv_and_its_actual_outstanding_fields(self):
        at = datetime.now(timezone.utc)
        old = dict(code="V", kind="variant", parent_code="P", product_id=3, ean="001", status="changed",
                   current_visibility=True, proposed_visibility=False, current_availability="A", proposed_availability="B")
        row = dict(old, current_visibility=False, proposed_availability="manually edited", unconfirmed_export_at=at.isoformat())
        unmarked = dict(old)
        compare([row, unmarked], [old], at, recorded_only=True)
        self.assertEqual(row["unconfirmed_fields"], {"availability": "B"})
        self.assertNotIn("unconfirmed_fields", unmarked)
        row = dict(old)
        compare([row], [old], at)
        self.assertEqual(row["unconfirmed_fields"], {"availability": "B", "visibility": False})

    def test_only_unobserved_exported_fields_for_the_same_variant(self):
        row = dict(code="V", kind="variant", parent_code="P", product_id=3, ean="001", status="changed",
                   current_visibility=False, proposed_visibility=True,
                   current_availability="A", proposed_availability="B")
        at = datetime.now(timezone.utc)
        for patch, expected in [
            ({}, True), ({"current_visibility": True}, True),
            ({"current_visibility": True, "current_availability": "B"}, False),
            ({"current_availability": "C", "proposed_visibility": False}, False),
            ({"parent_code": "Q"}, False), ({"product_id": 4}, False), ({"status": "blocked"}, False),
        ]:
            with self.subTest(patch):
                newer = {**row, **patch}
                compare([newer], [row], at)
                self.assertEqual(bool(newer.get("unconfirmed_export_at")), expected)
        for patch in [{"include_in_export": False}, {"status": "unchanged"}]:
            newer = dict(row)
            compare([newer], [{**row, **patch}], at)
            self.assertNotIn("unconfirmed_export_at", newer)
