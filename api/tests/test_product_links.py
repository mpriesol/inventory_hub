"""Bounded identities and authenticated link-only API; no real shop or database."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from inventory_hub.database import get_session
from inventory_hub.db_models import IdentifierType
from inventory_hub.db_models_ext import ShopProduct, ShopProductContent
from inventory_hub.product_link_models import ProductLinkPreview
from inventory_hub.product_link_types import (
    ProductLinkMatch, ProductLinksApplyRequest, ProductLinksCandidatesRequest, ProductLinksPreviewRequest,
    ProductLinksRefreshRequest,
)
from inventory_hub.routers import product_links as routes
from inventory_hub.services import product_links as service
from inventory_hub.services.product_identity import IdentityIndex
from inventory_hub.settings import settings


def preview_body(**changes):
    return {"request_id": str(uuid4()), "shop_code": "xtrek", "product_ids": [1, 2], **changes}


def apply_body(**changes):
    return {"preview_hash": "a" * 64, "product_ids": [1], "confirmed": True, **changes}


class ProductLinksInputTests(unittest.TestCase):
    def test_deleted_product_opt_in_is_strict_exclusive_and_independent_of_target_kind(self):
        for is_variant in (False, True):
            match = ProductLinkMatch(product_id=1, code='NEW', parent_code='PARENT' if is_variant else 'NEW',
                                     is_variant=is_variant, replace_deleted_product=True)
            self.assertTrue(match.replace_deleted_product)
            self.assertFalse(match.replace_deleted_variant)
        for flags in ({'replace_deleted_product': 'true'}, {'replace_deleted_product': 1},
                      {'replace_deleted_product': True, 'replace_deleted_variant': True}):
            with self.subTest(flags=flags), self.assertRaises(ValidationError):
                ProductLinkMatch(product_id=1, code='NEW', parent_code='NEW', is_variant=False, **flags)

    def test_deleted_variant_can_target_an_explicit_variant_under_another_parent(self):
        match = ProductLinkMatch(product_id=1, code='NEW-LEAF', parent_code='NEW-PARENT',
                                 is_variant=True, replace_deleted_variant=True)
        self.assertTrue(match.is_variant)
        self.assertEqual(match.parent_code, 'NEW-PARENT')

    def test_selection_is_bounded_distinct_and_uses_strict_database_ids(self):
        for ids in ([], [1, 1], [0], [-1], [True], ["1"], [1.0], list(range(1, 102))):
            with self.subTest(ids=ids), self.assertRaises(ValidationError):
                ProductLinksPreviewRequest(**preview_body(product_ids=ids))
            with self.subTest(scope="apply", ids=ids), self.assertRaises(ValidationError):
                ProductLinksApplyRequest(**apply_body(product_ids=ids))
            with self.subTest(scope="refresh", ids=ids), self.assertRaises(ValidationError):
                ProductLinksRefreshRequest(shop_code="xtrek", product_ids=ids)
        self.assertEqual(ProductLinksCandidatesRequest(shop_code="xtrek", product_ids=[1], query="exact-code").query,
                         "exact-code")
        with self.assertRaises(ValidationError):
            ProductLinksPreviewRequest(**preview_body(query="unreviewed search"))

    def test_refresh_cannot_choose_new_identity_or_mutate_prices_or_stock(self):
        for extra in ({"manual_matches": []}, {"external_id": "999"}, {"query": "OTHER"},
                      {"shop_price": "1.00"}, {"shop_stock": 100}, {"create_missing": True}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                ProductLinksRefreshRequest(shop_code="xtrek", product_ids=[1], **extra)

    def test_manual_match_is_exact_and_cannot_inject_price_stock_or_new_product(self):
        valid = {"product_id": 1, "code": "0001-M", "parent_code": "0001", "is_variant": True}
        match = ProductLinkMatch(**valid)
        self.assertEqual((match.code, match.parent_code), ("0001-M", "0001"))
        for code in ("", " leading", "trailing ", "A;B", "line\ncode", "bad\x00code", "bad\ud800code", "x" * 101):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                ProductLinkMatch(**{**valid, "code": code})
        for extra in ({"price": "9.99"}, {"qty_on_hand": "1"}, {"create_missing": True}, {"external_id": "injected"}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                ProductLinkMatch(**{**valid, **extra})
        for changes in ({"product_id": 3}, {"is_variant": "true"}, {"is_variant": False}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                ProductLinksPreviewRequest(**preview_body(manual_matches=[{**valid, **changes}]))
        with self.assertRaises(ValidationError):
            ProductLinksPreviewRequest(**preview_body(manual_matches=[valid, valid]))

    def test_apply_requires_literal_confirmation_and_valid_frozen_hash(self):
        for value in (False, 1, "true", None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                ProductLinksApplyRequest(**apply_body(confirmed=value))
        for value in ("", "a" * 63, "A" * 64, "g" * 64):
            with self.subTest(hash=value), self.assertRaises(ValidationError):
                ProductLinksApplyRequest(**apply_body(preview_hash=value))
        with self.assertRaises(ValidationError):
            ProductLinksApplyRequest(**apply_body(shop_code="biketrek"))

    def test_frozen_selection_expires_but_completed_exact_replay_remains_recoverable(self):
        at = datetime(2026, 10, 15, 12, tzinfo=timezone.utc)
        document = {"rows": [{"product_id": 1, "status": "ready"}, {"product_id": 2, "status": "not_found"}]}
        row = SimpleNamespace(document=document, preview_hash=service.digest(document), status="prepared",
                              expires_at=at + timedelta(minutes=30), result=None)
        payload = ProductLinksApplyRequest(**apply_body(preview_hash=row.preview_hash))
        with patch.object(service, "now", return_value=at):
            self.assertEqual(service._apply_selection(row, payload), [document["rows"][0]])
        with patch.object(service, "now", return_value=row.expires_at), self.assertRaises(service.LinkError) as expired:
            service._apply_selection(row, payload)
        self.assertEqual(expired.exception.code, "product_links_preview_expired")
        row.status, row.result = "completed", {"product_ids": [1]}
        with patch.object(service, "now", return_value=at + timedelta(days=2)):
            self.assertIsNone(service._apply_selection(row, payload))
        document["rows"][0]["product_id"] = 3
        with self.assertRaises(service.LinkError) as changed:
            service._apply_selection(row, payload)
        self.assertEqual(changed.exception.code, "product_links_preview_changed")


class ProductLinksIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.facts = {"product_id": 1, "sku": "LOCAL-CODE", "name": "Existing Hub title", "is_active": True,
                      "eans": ["5901234123457"], "attributes": [], "manual_eans": None}
        self.remote = {"code": "REMOTE-CODE", "parent_code": "REMOTE-CODE", "is_variant": False,
                       "external_id": "101", "parent_id": "101", "name": "Existing remote title",
                       "eans": ["5901234123457"], "attributes": []}

    async def rows(self, facts, choices, *, mappings=(), extra_products=(), extra_identifiers=(), replacements=None):
        products = [SimpleNamespace(id=item["product_id"], sku=item["sku"], is_active=item["is_active"])
                    for item in facts.values()]
        identifiers = [SimpleNamespace(product_id=item["product_id"], value=ean,
            identifier_type=IdentifierType.ean, supplier_id=None) for item in facts.values() for ean in item["eans"]]
        index = IdentityIndex(2, [*products, *extra_products], mappings, [*identifiers, *extra_identifiers])
        with patch.object(service, "load_identity_index", AsyncMock(return_value=index)):
            return await service._rows(SimpleNamespace(), SimpleNamespace(id=2), facts, choices, replacements)

    async def test_colour_separator_only_for_manual_same_article_size_and_colour_order(self):
        def attrs(color, size):
            return [dict(name="Farba", value=color), dict(name="Veľkosť", value=size)]

        local = dict(self.facts, sku="AB123-S", attributes=attrs("Jet Black Blue", "S"))
        for color, size, code, mode, accepted in (
                ("Jet Black / Blue", "S", "XY-AB123-S", "manual", True),
                ("Jet Black / Blue", "S", "XY-AB123-S", "validated_barcode", False),
                ("Jet Black / Blue", "M", "XY-AB123-S", "manual", False),
                ("Jet Black / Blue", "", "XY-AB123-S", "manual", False),
                ("Jet Black / Grey", "S", "XY-AB123-S", "manual", False),
                ("Blue / Jet Black", "S", "XY-AB123-S", "manual", False),
                ("Jet Black / Blue", "S", "XY-OTHER-AB123-S", "manual", False),
                ("Jet Black / Blue", "S", "XY-ABC123-S", "manual", False)):
            remote = dict(self.remote, code=code, is_variant=True, parent_code="PARENT",
                          parent_id="901", attributes=attrs(color, size))
            row, = await self.rows({1: local}, {1: (remote, mode, 1)})
            self.assertEqual(row['status'], 'ready' if accepted else 'conflict', row)
            self.assertEqual('variant_axes_conflict' in row['errors'], not accepted)

    async def test_replacement_requires_exact_nonempty_valid_barcode_sets(self):
        remote = {**self.remote, 'is_variant': True, 'parent_code': 'NEW-PARENT', 'parent_id': '800'}
        for is_variant in (False, True):
            old = {1: {'id': 7, 'is_variant': is_variant, 'external_variant_id': '88' if is_variant else None}}
            good = await self.rows({1: self.facts}, {1: (remote, 'manual', 1)}, replacements=old)
            self.assertEqual(good[0]['status'], 'ready')
            for local, target in (([], remote), (self.facts['eans'], {**remote, 'eans': []}),
                    (self.facts['eans'], {**remote, 'eans': ['4006381333931']}),
                    (self.facts['eans'], {**remote, 'eans': [*remote['eans'], '4006381333931']}),
                    (self.facts['eans'], {**remote, 'invalid_barcodes': ['invalid']})):
                with self.subTest(is_variant=is_variant, local=local, target=target):
                    result = await self.rows({1: {**self.facts, 'eans': local}},
                        {1: (target, 'manual', 1)}, replacements=old)
                    self.assertEqual(result[0]['status'], 'conflict')
                    self.assertIn('product_links_replacement_ean_mismatch', result[0]['errors'])

    def test_manual_variant_target_requires_exact_parent(self):
        remote = {**self.remote, 'is_variant': True, 'parent_code': 'ACTUAL', 'parent_id': '800'}
        selected = service._choice(self.facts, [remote],
            {'code': remote['code'], 'is_variant': True, 'parent_code': 'EXPECTED'})
        self.assertEqual(selected, (None, 'manual', 0))

    async def test_different_codes_require_actual_barcode_or_explicit_manual_choice(self):
        choice = service._choice(self.facts, [self.remote])
        self.assertEqual(choice[1:], ("validated_barcode", 1))
        rows = await self.rows({1: self.facts}, {1: choice})
        self.assertEqual((rows[0]["status"], rows[0]["match_by"]), ("ready", "validated_barcode"))
        remote = {**self.remote, "eans": [], "name": self.facts["name"]}
        self.assertIsNone(service._choice(self.facts, [remote])[0], "Matching titles are not identity evidence")
        manual = {key: remote[key] for key in ("code", "parent_code", "is_variant")}
        choice = service._choice(self.facts, [remote], manual)
        rows = await self.rows({1: self.facts}, {1: choice})
        self.assertEqual(rows[0]["status"], "ready")
        self.assertIn("barcode_missing", rows[0]["warnings"])

    async def test_raw_invalid_barcode_evidence_is_visible_without_becoming_an_identity_match(self):
        remote = {**self.remote, "eans": [], "raw_barcodes": ["5901234123458/legacy-note"],
                  "invalid_barcodes": ["5901234123458", "legacy-note"], "warnings": ["unverified_barcode"]}
        self.assertIsNone(service._choice(self.facts, [remote])[0])
        manual = {key: remote[key] for key in ("code", "parent_code", "is_variant")}
        rows = await self.rows({1: self.facts}, {1: service._choice(self.facts, [remote], manual)})
        self.assertEqual(rows[0]["status"], "ready")
        self.assertEqual(rows[0]["remote"]["raw_barcodes"], ["5901234123458/legacy-note"])
        self.assertEqual(rows[0]["remote"]["eans"], [])
        self.assertIn("unverified_barcode", rows[0]["warnings"])
        self.assertIn("barcode_missing", rows[0]["warnings"])

    async def test_cached_second_barcode_owner_blocks_automatic_choice_even_if_only_one_is_fresh(self):
        other = {**self.remote, "code": "SECOND-CODE", "parent_code": "SECOND-CODE",
                 "external_id": "202", "parent_id": "202"}
        choice = service._choice(self.facts, [self.remote], cached=[self.remote, other])
        self.assertEqual(choice, (None, "validated_barcode", 2))
        rows = await self.rows({1: self.facts}, {1: choice})
        self.assertEqual(rows[0]["status"], "conflict")
        self.assertIn("ambiguous_remote_match", rows[0]["errors"])
        manual = {key: self.remote[key] for key in ("code", "parent_code", "is_variant")}
        self.assertEqual(service._choice(self.facts, [self.remote], manual=manual, cached=[self.remote, other]),
                         (self.remote, "manual", 1))

    async def test_unsupported_local_code_returns_validation_error_before_remote_request(self):
        db = SimpleNamespace(get=AsyncMock(return_value=None), commit=AsyncMock())
        with patch.object(service, "_shop", AsyncMock(return_value=SimpleNamespace(id=2))), \
             patch.object(service, "_facts", AsyncMock(return_value={1: {**self.facts, "sku": "A;B"}})), \
             patch.object(service, "_cached", AsyncMock(return_value=([], False))), \
             patch.object(service.source, "discover", AsyncMock()) as discover:
            with self.assertRaises(service.LinkError) as error:
                await service.preview(db, ProductLinksPreviewRequest(**preview_body(product_ids=[1])))
            self.assertEqual((error.exception.code, error.exception.status), ("product_links_unsupported_code", 422))
            discover.assert_not_awaited()
            db.commit.assert_not_awaited()

    async def test_manual_matching_does_not_override_foreign_sku_or_barcode_owner(self):
        other = SimpleNamespace(id=2, sku="REMOTE-CODE", is_active=True)
        rows = await self.rows({1: self.facts}, {1: (self.remote, "manual", 1)}, extra_products=[other])
        self.assertEqual(rows[0]["status"], "conflict")
        self.assertIn("assigned_product_changed", rows[0]["errors"])
        remote = {**self.remote, "eans": ["4006381333931"]}
        identifier = SimpleNamespace(product_id=2, value="4006381333931", identifier_type=IdentifierType.ean, supplier_id=None)
        rows = await self.rows({1: self.facts}, {1: (remote, "manual", 1)},
            extra_products=[SimpleNamespace(id=2, sku="UNRELATED", is_active=True)], extra_identifiers=[identifier])
        self.assertEqual(rows[0]["status"], "conflict")

    async def test_cleared_editor_ean_is_unknown_but_foreign_barcode_owner_still_blocks(self):
        facts = {**self.facts, "eans": [], "manual_eans": []}
        owner = SimpleNamespace(id=2, sku="OTHER-PRODUCT", is_active=True)
        identifier = SimpleNamespace(product_id=2, value=self.remote["eans"][0],
                                     identifier_type=IdentifierType.ean, supplier_id=None)
        for mode, code in (("shared_sku", facts["sku"]), ("manual", self.remote["code"])):
            with self.subTest(mode=mode):
                remote = {**self.remote, "code": code, "parent_code": code}
                manual = {key: remote[key] for key in ("code", "parent_code", "is_variant")} if mode == "manual" else None
                choice = service._choice(facts, [remote], manual=manual)
                self.assertEqual(choice[1:], (mode, 1))
                rows = await self.rows({1: facts}, {1: choice})
                self.assertEqual(rows[0]["status"], "ready")
                self.assertIn("barcode_missing", rows[0]["warnings"])
                self.assertNotIn("manual_barcode_conflict", rows[0]["errors"])
                rows = await self.rows({1: facts}, {1: choice},
                                       extra_products=[owner], extra_identifiers=[identifier])
                self.assertEqual(rows[0]["status"], "conflict")
                self.assertIn("assigned_product_changed", rows[0]["errors"])

    async def test_translated_variant_axes_agree_but_size_or_manual_ean_conflict_blocks(self):
        facts = {**self.facts, "attributes": [{"name": "Farba", "value": "Čierna"}, {"name": "Veľkosť", "value": "M"}]}
        remote = {**self.remote, "is_variant": True, "parent_code": "FAMILY", "parent_id": "800",
            "attributes": [{"name": "Color", "value": "Black"}, {"name": "Size", "value": "M"}]}
        rows = await self.rows({1: facts}, {1: (remote, "manual", 1)})
        self.assertEqual(rows[0]["status"], "ready")
        self.assertNotIn("variant_axes_missing", rows[0]["warnings"])
        remote["attributes"][1]["value"] = "L"
        rows = await self.rows({1: facts}, {1: (remote, "manual", 1)})
        self.assertIn("variant_axes_conflict", rows[0]["errors"])
        rows = await self.rows({1: {**self.facts, "manual_eans": ["4006381333931"]}},
                               {1: (self.remote, "manual", 1)})
        self.assertIn("manual_barcode_conflict", rows[0]["errors"])

    async def test_two_cards_cannot_select_same_remote_leaf(self):
        other = {**self.facts, "product_id": 2, "sku": "OTHER-LOCAL", "eans": []}
        rows = await self.rows({1: self.facts, 2: other}, {1: (self.remote, "manual", 1), 2: (self.remote, "manual", 1)})
        self.assertTrue(all(row["status"] == "conflict" for row in rows))
        self.assertTrue(all("remote_target_selected_twice" in row["errors"] for row in rows))

    async def test_existing_variant_parent_or_listing_state_cannot_be_silently_replaced(self):
        remote = {**self.remote, "parent_code": "NEW-PARENT", "is_variant": True}
        mapping = SimpleNamespace(id=7, product_id=1, shop_id=2, native_id="101", external_product_id="800", external_variant_id="101", external_code="REMOTE-CODE",
            parent_code="OLD-PARENT", is_variant=True, is_listed=True)
        rows = await self.rows({1: self.facts}, {1: (remote, "manual", 1)}, mappings=[mapping])
        self.assertEqual(rows[0]["status"], "conflict")
        self.assertIn("existing_mapping_differs", rows[0]["errors"])
        mapping.parent_code, mapping.is_listed = "NEW-PARENT", False
        rows = await self.rows({1: self.facts}, {1: (remote, "manual", 1)}, mappings=[mapping])
        self.assertEqual(rows[0]["status"], "conflict")


class ProductLinksReplacementPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_request_hashes_replay_without_added_false_flags(self):
        for old_flag in (False, True):
            manual = {'product_id': 1, 'code': 'NEW', 'parent_code': 'NEW', 'is_variant': False}
            if old_flag:
                manual['replace_deleted_variant'] = True
            raw = preview_body(product_ids=[1], manual_matches=[manual], query='')
            saved = SimpleNamespace(request_hash=service.digest(raw))
            db = SimpleNamespace(get=AsyncMock(return_value=saved))
            with patch.object(service, 'public', return_value={'legacy': True}), \
                 patch.object(service.source, 'discover', AsyncMock()) as discover:
                self.assertEqual(await service.preview(db, ProductLinksPreviewRequest(**raw)), {'legacy': True})
                discover.assert_not_awaited()
                changed = deepcopy(raw)
                changed['manual_matches'][0].pop('replace_deleted_variant', None)
                changed['manual_matches'][0]['replace_deleted_product'] = True
                with self.assertRaisesRegex(service.LinkError, 'product_links_request_changed'):
                    await service.preview(db, ProductLinksPreviewRequest(**changed))

    async def test_mixed_original_kinds_share_one_deletion_read_budget(self):
        old_variant = {'id': 7, 'is_variant': True}
        old_product = {'id': 8, 'is_variant': False}
        with patch.object(service.source, 'verify_deleted_variants', AsyncMock(return_value={
                'requests': 2, 'existing_mapping_ids': [7]})) as variants, \
             patch.object(service.source, 'verify_deleted_products', AsyncMock(return_value={
                'requests': 2, 'existing_mapping_ids': [8]})) as products:
            result = await service._verify_replacement_absence('xtrek', [old_product, old_variant], 'fingerprint',
                                                               max_requests=5, collect_conflicts=True)
            self.assertEqual(result, {'requests': 4, 'existing_mapping_ids': [7, 8]})
            self.assertEqual(variants.await_args.args[1], [old_variant])
            self.assertEqual(products.await_args.args[1], [old_product])
            self.assertEqual(variants.await_args.kwargs, {'max_requests': 5, 'collect_conflicts': True})
            self.assertEqual(products.await_args.kwargs, {'max_requests': 3, 'collect_conflicts': True})

    async def preview_same_codes(self, *, parent_id='801', variant_id='902', old_exists=False,
                                 eans=('5901234123457',), in_use=False):
        facts = {'product_id': 1, 'sku': 'HUB-LEAF', 'name': 'Retained card', 'is_active': True,
                 'eans': ['5901234123457'], 'attributes': [], 'manual_eans': None}
        mapping = SimpleNamespace(id=7, product_id=1, shop_id=2, is_listed=True, is_variant=True,
            external_code='SHOP-LEAF', parent_code='SHOP-PARENT', external_product_id='800',
            external_variant_id='901', native_id='901')
        remote = {'code': 'SHOP-LEAF', 'parent_code': 'SHOP-PARENT', 'is_variant': True,
                  'parent_id': parent_id, 'external_id': variant_id, 'name': 'Recreated variant',
                  'eans': list(eans), 'attributes': []}
        index = IdentityIndex(2, [SimpleNamespace(id=1, sku=facts['sku'], is_active=True)], [mapping],
            [SimpleNamespace(product_id=1, value=facts['eans'][0], identifier_type=IdentifierType.ean,
                             supplier_id=None)])
        db = SimpleNamespace(get=AsyncMock(return_value=None), execute=AsyncMock(),
            scalars=AsyncMock(return_value=[mapping]), scalar=AsyncMock(return_value=None),
            commit=AsyncMock(), flush=AsyncMock(), add=Mock())
        deletion = AsyncMock(return_value={'fingerprint': 'a' * 64, 'requests': 2,
                                           'existing_mapping_ids': [7] if old_exists else []})
        guard = AsyncMock(side_effect=service.LinkError('product_links_replacement_in_use') if in_use else None)
        with patch.object(service, '_shop', AsyncMock(return_value=SimpleNamespace(id=2, code='xtrek'))), \
             patch.object(service, '_facts', AsyncMock(return_value={1: facts})), \
             patch.object(service, '_cached', AsyncMock(return_value=([], False))), \
             patch.object(service, 'load_identity_index', AsyncMock(return_value=index)), \
             patch.object(service, '_require_mapping_write_available', guard), \
             patch.object(service.source, 'discover', AsyncMock(return_value={
                 'fingerprint': 'a' * 64, 'leaves': [remote], 'requests': 3})), \
             patch.object(service.source, 'verify_deleted_variants', deletion):
            result = await service.preview(db, ProductLinksPreviewRequest(**preview_body(
                product_ids=[1], manual_matches=[{'product_id': 1, 'code': remote['code'],
                    'parent_code': remote['parent_code'], 'is_variant': True, 'replace_deleted_variant': True}])))
        return result['rows'][0], deletion, guard

    async def test_same_codes_with_changed_native_identity_require_guarded_replacement(self):
        for parent_id, variant_id in (('801', '902'), ('800', '902'), ('801', '901')):
            with self.subTest(parent_id=parent_id, variant_id=variant_id):
                row, deletion, guard = await self.preview_same_codes(parent_id=parent_id, variant_id=variant_id)
                self.assertEqual(row['status'], 'ready')
                self.assertEqual(row['previous_mapping']['external_product_id'], '800')
                self.assertEqual(row['previous_mapping']['external_variant_id'], '901')
                deletion.assert_awaited_once()
                self.assertEqual(deletion.await_args.args[1], [row['previous_mapping']])
                self.assertTrue(deletion.await_args.kwargs['collect_conflicts'])
                self.assertEqual(guard.await_count, 2)

    async def test_exact_current_native_identity_is_already_linked_without_deletion_check(self):
        row, deletion, guard = await self.preview_same_codes(parent_id='800', variant_id='901', in_use=True)
        self.assertEqual(row['status'], 'already_linked')
        self.assertNotIn('previous_mapping', row)
        deletion.assert_not_awaited()
        guard.assert_not_awaited()

    async def test_recreated_same_codes_keep_live_old_variant_and_ean_guards(self):
        for changes, expected in (({'old_exists': True}, 'product_links_variant_still_exists'),
                ({'eans': ()}, 'product_links_replacement_ean_mismatch'),
                ({'in_use': True}, 'product_links_replacement_in_use')):
            with self.subTest(changes=changes):
                row, deletion, guard = await self.preview_same_codes(**changes)
                self.assertEqual(row['status'], 'conflict')
                self.assertIn(expected, row['errors'])
                if changes.get('in_use'):
                    deletion.assert_not_awaited()


class ProductLinksReplacementMetadataTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.facts = {'product_id': 1, 'sku': 'HUB-LEAF', 'name': 'Retained card', 'is_active': True,
                      'eans': ['5901234123457'], 'attributes': [], 'manual_eans': None}
        self.mapping = ShopProduct(id=7, product_id=1, shop_id=2, is_listed=True, is_variant=True,
            external_code='SHOP-LEAF', parent_code='SHOP-PARENT', external_product_id='800',
            external_variant_id='901', shop_price='29.99', shop_stock='3')
        self.remote = {'code': 'SHOP-LEAF', 'parent_code': 'SHOP-PARENT', 'is_variant': True,
                       'parent_id': '801', 'external_id': '902', 'name': 'Recreated variant',
                       'eans': self.facts['eans'], 'attributes': []}
        self.previous = service._mapping(self.mapping)
        self.vault = {'code': 'SHOP-PARENT', 'product_id': 800, 'variants_exists_yn': True,
            'prices': [{'price_with_vat': '29.99'}], 'stock': 3,
            'descriptions': [{'language': 'sk', 'title': 'Previous family'}],
            'variants': [{'code': 'SHOP-LEAF', 'variant_id': 901, 'ean': self.facts['eans']},
                         {'code': 'UNSELECTED-SIBLING', 'variant_id': 903}],
            '_hub_link_metadata': {'variant:901': {**service.remote_identity(self.remote),
                'external_id': '901', 'parent_id': '800', 'name': 'Previous leaf'}}}
        self.pulled_at = datetime(2026, 9, 1, tzinfo=timezone.utc)
        self.content = ShopProductContent(id=8, shop_id=2, external_code='SHOP-PARENT',
                                          data=deepcopy(self.vault), pulled_at=self.pulled_at)
        self.checked = {'product_id': 1, 'sku': 'HUB-LEAF', 'remote': self.remote,
            'local_eans': self.facts['eans'], 'match_by': 'manual', 'status': 'ready',
            'local_hash': service._facts_hash(self.facts), 'previous_mapping': self.previous}
        document = {'shop_code': 'xtrek', 'fingerprint': 'a' * 64, 'rows': [self.checked]}
        self.preview = ProductLinkPreview(id=str(uuid4()), shop_id=2, status='prepared', document=document,
            preview_hash=service.digest(document), expires_at=service.now() + timedelta(minutes=30))
        self.payload = ProductLinksApplyRequest(**apply_body(preview_hash=self.preview.preview_hash))
        self.db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(side_effect=[self.preview, self.content]),
                                  get=AsyncMock(return_value=self.mapping), commit=AsyncMock(), flush=AsyncMock())

    async def apply(self):
        observed = {'fingerprint': 'a' * 64, 'leaves': [deepcopy(self.remote)], 'requests': 1}
        with patch.object(service.source, 'verify', AsyncMock(return_value=observed)), \
             patch.object(service.source, 'verify_deleted_variants', AsyncMock(return_value={'requests': 2})), \
             patch.object(service.source, 'current_fingerprint', AsyncMock(return_value='a' * 64)), \
             patch.object(service, '_shop', AsyncMock(return_value=SimpleNamespace(id=2))), \
             patch.object(service, '_facts', AsyncMock(return_value={1: self.facts})), \
             patch.object(service, '_replacement_mappings', AsyncMock(return_value={1: self.previous})), \
             patch.object(service, '_rows', AsyncMock(return_value=[self.checked])):
            return await service._apply_prepared(self.db, self.preview.id, self.payload, self.preview)

    async def test_verified_recreated_parent_transitions_its_old_vault_with_atomic_audit(self):
        result = await self.apply()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual((self.mapping.id, self.mapping.product_id, self.mapping.external_product_id,
                          self.mapping.external_variant_id), (7, 1, '801', '902'))
        self.assertIsNone(self.mapping.shop_price)
        self.assertIsNone(self.mapping.shop_stock)
        self.assertEqual(set(self.content.data), {'_hub_link_metadata'})
        self.assertEqual(set(self.content.data['_hub_link_metadata']), {'variant:902'})
        self.assertEqual(self.content.data['_hub_link_metadata']['variant:902']['parent_id'], '801')
        self.assertEqual(self.content.pulled_at, self.pulled_at)
        archive = self.preview.result['_content_archives'][0]
        self.assertEqual(archive['data'], self.vault)
        self.assertEqual(archive['pulled_at'], self.pulled_at.isoformat())
        self.assertEqual((archive['previous_parent_id'], archive['parent_id']), ('800', '801'))
        self.assertNotIn('_content_archives', result['result'])
        self.assertEqual(service.public(self.preview), result)

        db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=self.content))
        self.assertEqual(await service._cache_metadata(db, 2, [self.remote]), [])
        self.assertEqual(self.preview.result['_content_archives'][0]['data'], self.vault)

    async def test_parent_transition_requires_each_selected_leafs_exact_previous_mapping(self):
        for changes in (None, {'external_product_id': '799'}, {'parent_code': 'OTHER-PARENT'},
                        {'is_listed': False}, {'is_variant': False}):
            with self.subTest(changes=changes):
                db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=self.content))
                replacements = {} if changes is None else {
                    'variant:902': {**self.previous, **changes}}
                with self.assertRaisesRegex(service.LinkError, 'product_links_identity_changed'):
                    await service._cache_metadata(db, 2, [self.remote], replacements=replacements)
                self.assertEqual(self.content.data, self.vault)
                self.assertEqual(self.content.pulled_at, self.pulled_at)

        sibling = {**self.remote, 'code': 'UNREVIEWED-LEAF', 'external_id': '904'}
        db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=self.content))
        with self.assertRaisesRegex(service.LinkError, 'product_links_identity_changed'):
            await service._cache_metadata(db, 2, [self.remote, sibling],
                                          replacements={'variant:902': self.previous})
        self.assertEqual(self.content.data, self.vault)

    async def test_unrelated_cached_parent_or_metadata_is_never_retired(self):
        for changes in ({'product_id': 799}, {'code': 'UNRELATED'},
                        {'_hub_link_metadata': {'variant:901': {'parent_id': '799'}}}):
            with self.subTest(changes=changes):
                self.content.data = {**deepcopy(self.vault), **changes}
                before = deepcopy(self.content.data)
                db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=self.content))
                with self.assertRaisesRegex(service.LinkError, 'product_links_identity_changed'):
                    await service._cache_metadata(db, 2, [self.remote],
                                                  replacements={'variant:902': self.previous})
                self.assertEqual(self.content.data, before)

    async def test_same_parent_vault_is_not_retired_when_only_variant_id_changes(self):
        remote = {**self.remote, 'parent_id': '800'}
        db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=self.content))
        self.assertEqual(await service._cache_metadata(db, 2, [remote],
                                                      replacements={'variant:902': self.previous}), [])
        self.assertEqual({key: value for key, value in self.content.data.items() if key != '_hub_link_metadata'},
                         {key: value for key, value in self.vault.items() if key != '_hub_link_metadata'})
        self.assertEqual(set(self.content.data['_hub_link_metadata']), {'variant:901', 'variant:902'})
        self.assertEqual(self.content.pulled_at, self.pulled_at)


class ProductLinksFailureFenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        at = datetime(2026, 10, 15, 12, tzinfo=timezone.utc)
        document = {"rows": [{"product_id": 1, "status": "ready"}, {"product_id": 2, "status": "not_found"}]}
        self.row = SimpleNamespace(document=document, preview_hash=service.digest(document), status="prepared",
                                   expires_at=at + timedelta(days=1), result=None)
        self.payload = ProductLinksApplyRequest(**apply_body(preview_hash=self.row.preview_hash))
        self.db = SimpleNamespace(get=AsyncMock(return_value=self.row), rollback=AsyncMock(),
            execute=AsyncMock(), scalar=AsyncMock(return_value=self.row), commit=AsyncMock())

    async def test_bad_hash_or_subset_never_expires_another_valid_operation(self):
        for changes in ({"preview_hash": "b" * 64}, {"product_ids": [2]}, {"product_ids": [3]}):
            payload = self.payload.model_copy(update=changes)
            with self.subTest(changes=changes), patch.object(service, "_apply_prepared", AsyncMock()) as prepared, \
                 patch.object(service, "_fence_failed_apply", AsyncMock()) as fence:
                with self.assertRaises(service.LinkError) as error:
                    await service.apply(self.db, str(uuid4()), payload)
                self.assertFalse(getattr(error.exception, "known_unapplied", False))
                prepared.assert_not_awaited()
                fence.assert_not_awaited()
        self.db.commit.assert_not_awaited()

    async def test_unknown_apply_outcome_never_claims_durable_nonapplication(self):
        with patch.object(service, "_apply_prepared", AsyncMock(side_effect=TimeoutError("simulated uncertain commit"))), \
             patch.object(service, "_fence_failed_apply", AsyncMock()) as fence:
            with self.assertRaises(TimeoutError):
                await service.apply(self.db, str(uuid4()), self.payload)
            fence.assert_not_awaited()

    async def test_failed_fence_commit_cannot_mark_error_known_unapplied(self):
        error = service.LinkError("product_links_remote_changed")
        self.db.commit.side_effect = RuntimeError("simulated fence commit failure")
        with self.assertRaises(RuntimeError):
            await service._fence_failed_apply(self.db, str(uuid4()), self.payload, error)
        self.assertFalse(getattr(error, "known_unapplied", False))
        self.db.rollback.assert_awaited_once()
        self.db.commit.assert_awaited_once()

    async def test_known_unapplied_marker_is_set_only_after_fence_commit_returns(self):
        error = service.LinkError("product_links_remote_changed")
        async def commit():
            self.assertFalse(getattr(error, "known_unapplied", False))
            self.assertLessEqual(self.row.expires_at, service.now())
        self.db.commit.side_effect = commit
        with self.assertRaises(service.LinkError) as raised:
            await service._fence_failed_apply(self.db, str(uuid4()), self.payload, error)
        self.assertIs(raised.exception, error)
        self.assertIs(error.known_unapplied, True)
        self.db.commit.assert_awaited_once()


class ProductLinksRouteTests(unittest.TestCase):
    def setUp(self):
        self.db_calls = []
        async def session():
            self.db_calls.append(True)
            yield SimpleNamespace()
        app = FastAPI()
        app.include_router(routes.router)
        app.dependency_overrides[get_session] = session
        self.app = app
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        token = "synthetic-product-links-operator-" + "x" * 24
        patcher = patch.object(settings, "AI_CONTENT_ACCESS_TOKEN", SecretStr(token))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.headers = {"Authorization": "Bearer " + token}
        identifier = str(uuid4())
        self.requests = [
            ("POST", "/product-links/candidates", {"shop_code": "xtrek", "product_ids": [1]}, "candidates"),
            ("POST", "/product-links/preview", preview_body(), "preview"),
            ("POST", "/product-links/refresh", {"shop_code": "xtrek", "product_ids": [1]}, "refresh"),
            ("GET", "/product-links/" + identifier, None, "get"),
            ("POST", "/product-links/" + identifier + "/apply", apply_body(), "apply"),
        ]

    def test_operator_auth_precedes_database_and_remote_access_for_every_route(self):
        with ExitStack() as stack:
            operations = [stack.enter_context(patch.object(service, name, AsyncMock())) for *_, name in self.requests]
            for method, path, body, _ in self.requests:
                response = self.client.request(method, path, json=body)
                self.assertEqual(response.status_code, 401, response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(self.db_calls, [])
            for operation in operations:
                operation.assert_not_awaited()

    def test_authenticated_routes_delegate_once_without_caching(self):
        for method, path, body, name in self.requests:
            with self.subTest(path=path), patch.object(service, name, AsyncMock(return_value={"ok": True})) as operation:
                response = self.client.request(method, path, json=body, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")
                operation.assert_awaited_once()
                if name in ("preview", "apply"):
                    self.assertEqual(operation.await_args.kwargs["actor"], {"source": "operator_token"})

    def test_cookie_session_writes_require_same_origin_before_database_or_service(self):
        @self.app.middleware("http")
        async def cookie_principal(request, call_next):
            request.state.hub_user = {"id": 7, "role": "operator"}
            request.state.hub_bearer = False
            return await call_next(request)

        rejected = [
            {},
            {"Origin": "http://testserver"},
            {"Origin": "https://foreign.example", "X-Hub-Request": "1"},
            {"Origin": "http://testserver", "X-Hub-Request": "1", "Sec-Fetch-Site": "cross-site"},
        ]
        for method, path, body, name in self.requests:
            if method != "POST":
                continue
            with self.subTest(path=path), patch.object(service, name, AsyncMock(return_value={"ok": True})) as operation:
                calls_before = len(self.db_calls)
                for headers in rejected:
                    response = self.client.post(path, json=body, headers=headers)
                    self.assertEqual(response.status_code, 403, response.text)
                    self.assertEqual(response.json()["detail"]["code"], "hub_origin_rejected")
                    self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(len(self.db_calls), calls_before)
                operation.assert_not_awaited()
                response = self.client.post(path, json=body, headers={"Origin": "http://testserver",
                    "X-Hub-Request": "1", "Sec-Fetch-Site": "same-origin"})
                self.assertEqual(response.status_code, 200, response.text)
                operation.assert_awaited_once()
                if name in ("preview", "apply"):
                    self.assertEqual(operation.await_args.kwargs["actor"], {"user_id": 7})

    def test_invalid_payload_and_service_errors_do_not_echo_sensitive_input(self):
        response = self.client.post("/product-links/preview", headers=self.headers,
            json=preview_body(unexpected_secret="do-not-echo-this-value"))
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("do-not-echo-this-value", response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        with patch.object(service, "preview", AsyncMock(side_effect=service.LinkError("product_links_changed"))):
            response = self.client.post("/product-links/preview", headers=self.headers, json=preview_body())
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"]["code"], "product_links_changed")
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_apply_error_exposes_known_unapplied_only_with_durable_service_marker(self):
        path = "/product-links/" + str(uuid4()) + "/apply"
        for known in (False, True):
            error = service.LinkError("product_links_remote_changed")
            if known:
                error.known_unapplied = True
            with self.subTest(known=known), patch.object(service, "apply", AsyncMock(side_effect=error)):
                response = self.client.post(path, headers=self.headers, json=apply_body())
                self.assertEqual(response.status_code, 409)
                detail = response.json()["detail"]
                self.assertEqual(detail["code"], "product_links_remote_changed")
                if known:
                    self.assertIs(detail.get("known_unapplied"), True)
                else:
                    self.assertNotIn("known_unapplied", detail)
