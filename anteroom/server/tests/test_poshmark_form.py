from __future__ import annotations

import copy
import unittest

from anteroom.models.schema import VALID_CONDITIONS
from anteroom.services import direct_preflight, native_contract, poshmark_form


class PoshmarkFormTest(unittest.TestCase):
    def test_hidden_optional_controls_do_not_block_a_listing(self):
        rows = {row["path"]: row for row in poshmark_form.form({})["fields"]}
        self.assertFalse(rows["poshmark_specifics.smartSell.minimumPrice"]["required"])
        self.assertFalse(rows["poshmark_specifics.makeAvailableAt"]["required"])
        rows = {row["path"]: row for row in poshmark_form.form({"poshmark_specifics": {
            "smartSell": {"enabled": True}, "availability": "coming_soon"}})["fields"]}
        self.assertTrue(rows["poshmark_specifics.smartSell.minimumPrice"]["required"])
        self.assertTrue(rows["poshmark_specifics.makeAvailableAt"]["required"])

    def test_condition_follows_general_until_the_seller_picks_one(self):
        # AM TEES XL (draft 0b945d2660ec): General "Pre-Owned - Good", no Poshmark condition of its own.
        listing = {"condition": "Pre-Owned - Good", "price": 20}
        before = copy.deepcopy(listing)
        row = next(row for row in poshmark_form.form(listing)["fields"] if row["path"] == "poshmark_specifics.condition")
        self.assertEqual(row["value"], "ug")
        self.assertIsNone(native_contract.value_error(row, row["value"]))
        self.assertEqual(listing, before)
        self.assertFalse(any(gap["field"] == "poshmark_specifics.condition"
                             for gap in direct_preflight._empty_form_rows(listing, "poshmark")))
        for own in ("uln", ""):
            listing = {"condition": "New With Tags/Box", "poshmark_specifics": {"condition": own}}
            row = next(row for row in poshmark_form.form(listing)["fields"] if row["path"] == "poshmark_specifics.condition")
            self.assertEqual(row["value"], own)

    def test_followed_condition_has_no_contract_gap_and_preserves_explicit_clear(self):
        listing = {"title": "Vintage Tee", "condition": "Pre-Owned - Good", "price": 20}
        listing[native_contract.KEY] = native_contract.capture(
            listing, {"poshmark": poshmark_form.form(listing)}, ["poshmark"],
        )
        self.assertFalse(any(gap["field"] == "poshmark_specifics.condition"
                             for gap in native_contract.gaps(listing, "poshmark")))

        cleared = copy.deepcopy(listing)
        cleared["poshmark_specifics"] = {"condition": ""}
        cleared[native_contract.KEY] = native_contract.capture(
            cleared, {"poshmark": poshmark_form.form(cleared)}, ["poshmark"],
        )
        self.assertTrue(any(gap["field"] == "poshmark_specifics.condition" and gap.get("blocking")
                            for gap in native_contract.gaps(cleared, "poshmark")))

    def test_every_general_condition_is_one_of_poshmarks_and_none_is_invented(self):
        expected = {"New With Tags/Box": "nwt", "New Without Tags/Box": "uln", "New With Imperfections": "ug",
                    "Pre-Owned - Excellent": "uln", "Pre-Owned - Good": "ug", "Pre-Owned - Fair": "uf",
                    "Poor (Major flaws)": "uf"}
        self.assertEqual(set(expected), set(VALID_CONDITIONS))
        for general, code in expected.items():
            row = next(row for row in poshmark_form.form({"condition": general})["fields"]
                       if row["path"] == "poshmark_specifics.condition")
            self.assertEqual(row["value"], code, general)
        for missing in ({}, {"condition": ""}, {"condition": "something unreadable"}):
            row = next(row for row in poshmark_form.form(missing)["fields"]
                       if row["path"] == "poshmark_specifics.condition")
            self.assertEqual(row["value"], "", missing)

    def test_general_size_is_matched_only_to_a_verified_size_in_the_selected_group(self):
        catalog = poshmark_form.catalog()
        category = next(iter(catalog["inventory_groups"]))
        standard = next(group for group in catalog["inventory_groups"][category] if group["label"] == "Standard")
        size = standard["systems"]["us"][0]
        listing = {"direct_category_ids": {"poshmark": category}, "size": size["label"]}
        inventory = next(row for row in poshmark_form.form(listing)["fields"] if row.get("input_type") == "inventory")
        self.assertEqual(inventory["value"][0]["sizeSetId"], standard["id"])
        self.assertEqual(inventory["value"][0]["sizeId"], size["id"])
        self.assertIsNone(native_contract.value_error(inventory, inventory["value"]))
        listing["size"] = "not a marketplace size"
        inventory = next(row for row in poshmark_form.form(listing)["fields"] if row.get("input_type") == "inventory")
        self.assertIsNotNone(native_contract.value_error(inventory, inventory["value"]))

    def test_existing_inventory_keeps_multi_item_mode_and_string_quantity_is_accepted(self):
        inventory = [{"sizeSetId": "one", "sizeId": "M", "quantity": 1},
                     {"sizeSetId": "two", "sizeId": "L", "quantity": 1}]
        listing = {"quantity": 1, "poshmark_specifics": {"inventoryRows": inventory}}
        rows = {row["path"]: row for row in poshmark_form.form(listing)["fields"]}
        self.assertEqual(rows["poshmark_specifics.multiItem"]["value"], "true")
        self.assertEqual(rows["poshmark_specifics.inventoryRows"]["value"], inventory)
        rows = {row["path"]: row for row in poshmark_form.form({"quantity": "2"})["fields"]}
        self.assertEqual(rows["poshmark_specifics.multiItem"]["value"], "true")

    def test_all_native_categories_and_size_groups_are_available_locally(self):
        catalog = poshmark_form.catalog()
        self.assertEqual(len(catalog["inventory_groups"]), 114)
        categories = next(row for row in catalog["fields"] if row["path"] == "direct_category_ids.poshmark")
        self.assertEqual(len(categories["options"]), 747)
        for category, groups in catalog["inventory_groups"].items():
            with self.subTest(category=category):
                result = poshmark_form.form({"direct_category_ids": {"poshmark": category}})
                inventory = next(row for row in result["fields"] if row.get("input_type") == "inventory")
                self.assertEqual(inventory["inventory_groups"], groups)

    def test_seller_values_and_earnings_are_current(self):
        listing = {"title": "General", "description": "Details", "brand": "Nike", "price": 20,
                   "poshmark_specifics": {"title": "Own title", "description": "", "styleTags": [], "smartSell": {"enabled": False}}}
        before = copy.deepcopy(listing)
        rows = {row["path"]: row for row in poshmark_form.form(listing)["fields"]}
        self.assertEqual(rows["poshmark_specifics.title"]["value"], "Own title")
        self.assertEqual(rows["poshmark_specifics.description"]["value"], "")
        self.assertEqual(rows["poshmark_specifics.brand"]["value"], "Nike")
        self.assertEqual(rows["poshmark_specifics.styleTags"]["value"], [])
        self.assertEqual(rows["poshmark_specifics.smartSell.enabled"]["value"], False)
        self.assertEqual(rows["poshmark_specifics.earnings"]["value"], "$16.00")
        self.assertEqual(listing, before)

    def test_account_discounts_are_not_invented(self):
        rows = {row["path"]: row for row in poshmark_form.form({})["fields"]}
        self.assertEqual(rows["poshmark_specifics.shippingDiscountId"]["options"], [])
        self.assertIn("account-specific", rows["poshmark_specifics.shippingDiscountId"]["help"])
        listing = {"price": 20, "poshmark_specifics": {"shippingDiscountId": "seller-option"},
                   "_native_forms": {"poshmark": {"fields": [{"path": "poshmark_specifics.shippingDiscountId",
                       "options": ["Seller discount"], "option_values": {"Seller discount": "seller-option"},
                       "option_amounts": {"seller-option": 2}}]}}}
        rows = {row["path"]: row for row in poshmark_form.form(listing)["fields"]}
        self.assertEqual(rows["poshmark_specifics.shippingDiscountId"]["options"], ["Seller discount"])
        self.assertEqual(rows["poshmark_specifics.earnings"]["value"], "$14.00")

    def test_inventory_is_checked_locally_before_publication(self):
        row = {"input_type": "inventory", "required": True, "inventory_system": "us", "inventory_groups": [
            {"id": "standard", "sizes": [{"id": "M"}]}, {"id": "custom", "sizes": []}]}
        valid = [{"sizeSetId": "standard", "sizeId": "M", "quantity": 1}]
        self.assertIsNone(native_contract.value_error(row, valid))
        for invalid in [[], valid + valid,
                        [{"sizeSetId": "wrong", "sizeId": "M", "quantity": 1}],
                        [{"sizeSetId": "standard", "sizeId": "XS", "quantity": 1}],
                        [{"sizeSetId": "standard", "sizeId": "M", "quantity": 0}]]:
            self.assertIsNotNone(native_contract.value_error(row, invalid))

    def test_empty_or_missing_inventory_rows_fails_gaps_and_validation(self):
        from anteroom.services.validation import validate_listing

        catalog = poshmark_form.catalog()
        category = next(iter(catalog["inventory_groups"]))
        standard = next(group for group in catalog["inventory_groups"][category] if group["label"] == "Standard")
        size = standard["systems"]["us"][0]

        def with_contract(base: dict) -> dict:
            item = copy.deepcopy(base)
            item[native_contract.KEY] = native_contract.capture(
                item, {"poshmark": poshmark_form.form(item)}, ["poshmark"],
            )
            return item

        base = {
            "title": "Eileen Fisher Linen Top",
            "description": "Soft linen top in great shape.",
            "condition": "Pre-Owned - Good",
            "price": 45,
            "direct_category_ids": {"poshmark": category},
        }

        # Empty placeholder inventoryRows with no fallback size fails gaps() and validate_listing().
        empty_row_listing = with_contract({
            **base,
            "poshmark_specifics": {
                "inventoryRows": [{"sizeSetId": "", "sizeId": "", "quantity": 1, "sku": ""}],
            },
        })
        gaps = native_contract.gaps(empty_row_listing, "poshmark")
        self.assertTrue(any(g["field"] == "poshmark_specifics.inventoryRows" and g.get("blocking") for g in gaps), gaps)
        result = validate_listing(empty_row_listing, selected_marketplaces=["poshmark"])
        self.assertTrue(any(e["field"] == "poshmark_specifics.inventoryRows" for e in result.errors), result.errors)

        # Missing inventoryRows with no fallback size (and with an unmatchable General size) also fails.
        for extra in ({}, {"size": "not a marketplace size"}):
            missing_listing = with_contract({**base, **extra})
            gaps = native_contract.gaps(missing_listing, "poshmark")
            self.assertTrue(
                any(g["field"] == "poshmark_specifics.inventoryRows" and g.get("blocking") for g in gaps),
                (extra, gaps),
            )
            result = validate_listing(missing_listing, selected_marketplaces=["poshmark"])
            self.assertTrue(
                any(e["field"] == "poshmark_specifics.inventoryRows" for e in result.errors),
                (extra, result.errors),
            )

        # Missing inventoryRows with a matching fallback General size or nativeSizeId passes.
        for extra in ({"size": size["label"]}, {"poshmark_specifics": {"nativeSizeId": size["id"]}}):
            fallback_listing = with_contract({**base, **extra})
            gaps = native_contract.gaps(fallback_listing, "poshmark")
            self.assertFalse(any(g["field"] == "poshmark_specifics.inventoryRows" for g in gaps), (extra, gaps))

        # Populated inventoryRows with a valid sizeId passes.
        valid_listing = with_contract({
            **base,
            "poshmark_specifics": {
                "inventoryRows": [{"sizeSetId": standard["id"], "sizeId": size["id"], "quantity": 1, "sku": ""}],
            },
        })
        gaps = native_contract.gaps(valid_listing, "poshmark")
        self.assertFalse(any(g["field"] == "poshmark_specifics.inventoryRows" for g in gaps), gaps)
        result = validate_listing(valid_listing, selected_marketplaces=["poshmark"])
        self.assertFalse(any(e["field"] == "poshmark_specifics.inventoryRows" for e in result.errors), result.errors)

        # Optional inventoryRows (required: False) or category with no size groups is unaffected.
        optional_listing = copy.deepcopy(empty_row_listing)
        for field in optional_listing[native_contract.KEY]["poshmark"]["fields"]:
            if field.get("path") == "poshmark_specifics.inventoryRows":
                field["required"] = False
        self.assertFalse(any(
            g["field"] == "poshmark_specifics.inventoryRows"
            for g in native_contract.gaps(optional_listing, "poshmark")
        ))

        no_groups_listing = copy.deepcopy(empty_row_listing)
        for field in no_groups_listing[native_contract.KEY]["poshmark"]["fields"]:
            if field.get("path") == "poshmark_specifics.inventoryRows":
                field["inventory_groups"] = []
        self.assertFalse(any(
            g["field"] == "poshmark_specifics.inventoryRows"
            for g in native_contract.gaps(no_groups_listing, "poshmark")
        ))

    def test_mcp_form_result_flags_empty_inventory_rows_as_missing_required(self):
        from anteroom.services.mcp_catalog_tools import _form_result

        catalog = poshmark_form.catalog()
        category = next(iter(catalog["inventory_groups"]))
        standard = next(group for group in catalog["inventory_groups"][category] if group["label"] == "Standard")
        size = standard["systems"]["us"][0]

        base = {"title": "Eileen Fisher Linen Top", "price": 45, "condition": "Pre-Owned - Good",
                "direct_category_ids": {"poshmark": category}}
        missing = _form_result({}, poshmark_form.form(base))
        self.assertIn("poshmark_specifics.inventoryRows", missing["missing_required"])

        placeholder = _form_result({}, poshmark_form.form({
            **base,
            "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "", "quantity": 1, "sku": ""}]},
        }))
        self.assertIn("poshmark_specifics.inventoryRows", placeholder["missing_required"])

        populated = _form_result({}, poshmark_form.form({
            **base,
            "poshmark_specifics": {"inventoryRows": [
                {"sizeSetId": standard["id"], "sizeId": size["id"], "quantity": 1, "sku": ""},
            ]},
        }))
        self.assertNotIn("poshmark_specifics.inventoryRows", populated["missing_required"])
