from __future__ import annotations

import copy
import json
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from worker_sessions import memory_engine, worker_sessions

from anteroom.services import listing_persistence
from anteroom.database import Base
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import native_contract as contract
from anteroom.services import native_field_fill
from anteroom.services.native_field_fill import validated_values


def seed():
    listing = {"title": "Beige pants", "category_path": "Clothing > Women > Pants > Dress pants",
               "direct_category_ids": {"mercari": "12"}, "mercari_specifics": {}}
    form = {"category_id": "12", "fields": [
        {"path": "mercari_specifics.material", "label": "Material", "required": True,
         "selection_only": True, "options": ["Cotton", "Wool"], "option_values": {"Cotton": "cotton", "Wool": "wool"},
         "category_specific": True},
        {"path": "mercari_specifics.notes", "label": "Notes", "max_length": 10},
        {"path": "mercari_specifics.quantity", "label": "Quantity", "input_type": "number", "min_value": 1, "max_value": 5},
    ]}
    listing[contract.KEY] = contract.capture(listing, {"mercari": form}, ["mercari"])
    return listing


def ebay_tshirt():
    listing = {"title": "Chase Authentics XL Y2K Tony Stewart #20 NASCAR T-Shirt Black Straight Cut",
               "brand": "Chase Authentics", "condition": "Pre-Owned - Good",
               "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts & T-Shirts",
               "direct_category_ids": {"ebay": "15687"}, "ebay_specifics": {"condition": "3000"}}
    form = {"marketplace": "ebay", "native": True, "known": True, "page_labels": True, "category_id": "15687",
            "fields": [
                {"path": "ebay_specifics.condition", "label": "Item condition", "options": ["Pre-Owned - Good"],
                 "option_values": {"Pre-Owned - Good": "3000"}},
                {"path": "ebay_specifics.brand", "label": "Brand", "options": ["Chase Authentics"],
                 "option_values": {"Chase Authentics": "Chase Authentics"}},
                {"path": "ebay_specifics.style", "label": "Style", "category_specific": True, "options": ["Graphic Tee"],
                 "option_values": {"Graphic Tee": "Graphic Tee"}},
            ]}
    listing[contract.KEY] = contract.capture(listing, {"ebay": form}, ["ebay"])
    return listing


class NativeContractTest(unittest.TestCase):
    def test_editor_shows_the_same_inherited_size_type_that_validation_accepts(self):
        listing = ebay_tshirt()
        listing["sizeType"] = "Regular"
        row = {"path": "ebay_specifics.Size Type", "label": "Size Type", "required": True,
               "selection_only": True, "options": ["Regular", "Big & Tall"]}
        form = {"category_id": "15687", "page_labels": True, "fields": [row]}
        listing[contract.KEY] = contract.capture(listing, {"ebay": form}, ["ebay"])
        rendered = contract.editor_form(listing, "ebay")
        self.assertEqual(rendered["fields"][0]["value"], "Regular")
        listing["ebay_specifics"]["Size Type"] = ""
        self.assertEqual(contract.editor_form(listing, "ebay")["fields"][0]["value"], "")
        self.assertTrue(any(gap["field"] == row["path"] for gap in contract.gaps(listing, "ebay")))
        listing["seller_fields"] = ["ebay_specifics.Size Type"]
        self.assertEqual(contract.editor_form(listing, "ebay")["fields"][0]["value"], "")
        self.assertTrue(any(gap["field"] == row["path"] for gap in contract.gaps(listing, "ebay")))

    def test_validate_route_keeps_native_size_before_checking_it(self):
        from anteroom.routes.listings import validate

        listing = {"brand": "Hanes", "size": "XL", "ebay_specifics": {"Size": "XL"}}
        form = {"category_id": "15687", "fields": [{"path": "ebay_specifics.Size", "label": "Size",
                 "required": True, "selection_only": True, "options": ["XL"]}]}
        listing[contract.KEY] = contract.capture(listing, {"ebay": form}, ["ebay"])
        listing[contract.EVIDENCE_KEY] = {"ebay_specifics.Size": {"value": "XL", "quote": "Size XL"}}
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        try:
            with sessionmaker(bind=engine)() as db:
                conv = ConversationRepo(db).create(title="Tee")
                listing_persistence.save_revision(db, conv.id, listing, source="native_schema")
                result = validate(conv.id, db)
                self.assertFalse(any(error["field"] == "ebay_specifics.Size" for error in result.errors))
        finally:
            engine.dispose()

    def test_price_edit_preserves_other_native_marketplace_answers(self):
        from anteroom.services.listing_editor import prepared_listing

        listing = {"price": 20, "size": "XL", "brand": "Hanes",
                   "ebay_specifics": {"Size": "XL", "Department": "Men"},
                   "depop_specifics": {"size": "XL"},
                   contract.KEY: {"ebay": {}, "depop": {}}}
        submitted = copy.deepcopy(listing)
        submitted["poshmark_specifics"] = {"poshmarkPrice": 21}
        updated = prepared_listing(listing, submitted)
        self.assertEqual(updated["ebay_specifics"], listing["ebay_specifics"])
        self.assertEqual(updated["depop_specifics"], listing["depop_specifics"])

    def test_choosing_the_general_answer_on_the_ebay_form_counts_as_the_sellers_answer(self):
        from anteroom.services.listing_editor import prepared_listing

        listing = ebay_tshirt()
        row = {"path": "ebay_specifics.Department", "label": "Department", "required": True,
               "category_specific": True, "selection_only": True, "options": ["Men", "Unisex Adults"],
               "option_values": {"Men": "Men", "Unisex Adults": "Unisex Adults"}}
        listing[contract.KEY]["ebay"]["fields"].append(row)
        listing["ebay_specifics"]["Department"] = "Unisex Adults"
        listing[contract.EVIDENCE_KEY] = {"ebay_specifics.Department": {"value": "Unisex Adults", "quote": "department: Unisex"}}
        # The seller set General's department, then picks the same answer on the eBay form.
        listing["department"] = "Men"
        listing["seller_fields"] = ["department"]
        submitted = copy.deepcopy(listing)
        submitted["ebay_specifics"]["Department"] = "Men"
        updated = prepared_listing(listing, submitted)
        self.assertEqual(updated["ebay_specifics"]["Department"], "Men")
        self.assertFalse(any(gap["field"] == "ebay_specifics.Department" for gap in contract.gaps(updated, "ebay")),
                         contract.gaps(updated, "ebay"))

    def test_unrelated_edit_does_not_invent_etsy_fields_for_an_ineligible_item(self):
        from anteroom.services.listing_editor import prepared_listing

        listing = seed()
        listing["etsy_specifics"] = {"who_made": "Another company or person", "when_made": "2020 - 2026 (Recently)"}
        submitted = copy.deepcopy(listing)
        submitted.setdefault("poshmark_specifics", {})["poshmarkPrice"] = 25
        updated = prepared_listing(listing, submitted)
        self.assertEqual(updated["etsy_specifics"], listing["etsy_specifics"])

    def test_unrelated_edit_does_not_autofill_an_eligible_etsy_form(self):
        from anteroom.services.validation import validate_listing
        from anteroom.services.listing_editor import prepared_listing

        listing = seed()
        listing["etsy_specifics"] = {"who_made": "Another company or person", "what_is": "A finished product",
                                    "when_made": "2000 - 2006 (Vintage)"}
        submitted = copy.deepcopy(listing)
        submitted.setdefault("poshmark_specifics", {})["poshmarkPrice"] = 25
        updated = prepared_listing(listing, submitted)
        validation = validate_listing(updated, require_photos=False, selected_marketplaces=["etsy"])
        self.assertEqual(updated["etsy_specifics"], listing["etsy_specifics"])
        self.assertFalse(any(issue["field"].startswith("etsy_specifics.") for issue in validation.errors), validation.errors)

    def test_unrelated_edit_does_not_lock_auto_copied_depop_measurements(self):
        import anteroom.models  # noqa: F401 - register all metadata tables
        from anteroom.services.listing_editor import save_listing_edit

        listing = ebay_tshirt()
        listing["price"] = 25
        listing["description"] = 'Measurements: Pit to pit: 22", Length: 31"'
        listing["direct_category_ids"]["depop"] = "menswear_tshirts"
        listing["depop_specifics"] = {"description": listing["description"]}
        depop_form = {
            "category_id": "menswear_tshirts",
            "page_labels": True,
            "fields": [{"path": "depop_specifics.description", "label": "Description", "required": True}],
        }
        listing[contract.KEY]["depop"] = contract.capture(listing, {"depop": depop_form}, ["depop"])["depop"]

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        try:
            with sessionmaker(bind=engine)() as db:
                conv = ConversationRepo(db).create(title="Tee")
                conv.notes = '{"garment":"top","measurements":{"top":{"pitToPit":"22","length":"31"}}}'
                db.commit()
                listing_persistence.save_revision(db, conv.id, listing, source="native_schema")

                submitted = copy.deepcopy(listing)
                submitted["price"] = 30
                submitted["ebay_specifics"]["Style"] = "Graphic Tee"
                result = save_listing_edit(conv.id, submitted, db)
                saved = result["listing"]

                self.assertNotIn("depop_specifics.measurements", saved.get("seller_fields") or [])
                self.assertEqual(
                    [(row["id"], row["value"]) for row in saved["depop_specifics"]["measurements"]["values"]],
                    [("pit_to_pit", "22"), ("length", "31")],
                )
                depop_gaps = [gap for gap in contract.gaps(saved, "depop") if gap["field"].startswith("depop_specifics.measurements")]
                self.assertEqual(depop_gaps, [])
                validation_issues = result["validation"]["errors"] + result["validation"]["warnings"]
                self.assertFalse(
                    any(issue["field"].startswith("depop_specifics.measurements") for issue in validation_issues),
                    validation_issues,
                )

                explicit = copy.deepcopy(saved)
                explicit["depop_specifics"]["measurements"]["values"][0]["value"] = "23"
                explicit_result = save_listing_edit(conv.id, explicit, db)
                explicit_saved = explicit_result["listing"]
                self.assertIn("depop_specifics.measurements", explicit_saved.get("seller_fields") or [])
                self.assertEqual(explicit_saved["depop_specifics"]["measurements"]["values"][0]["value"], "23")
        finally:
            engine.dispose()

    def test_marketplace_price_override_belongs_to_the_native_price_row(self):
        listing = {"price": 20, "poshmark_specifics": {"poshmarkPrice": 21}}
        form = {"category_id": "shirts", "fields": [{"path": "price", "label": "Listing Price", "required": True}]}
        listing[contract.KEY] = contract.capture(listing, {"poshmark": form}, ["poshmark"])
        self.assertEqual(contract.gaps(listing, "poshmark"), [])

    def test_copy_generation_receives_the_chosen_native_category_without_its_siblings(self):
        from anteroom.services import mercari_form

        listing = {"direct_category_ids": {"mercari": "275"}}
        contracts = contract.capture(listing, {"mercari": mercari_form.form(listing)}, ["mercari"])
        before = copy.deepcopy(contracts)
        text = contract.prompt(contracts)
        projected = json.loads(text[text.index("{"):])
        category = next(row for row in projected["mercari"]["fields"] if row["path"] == "direct_category_ids.mercari")
        self.assertEqual(category["options"], ["Women > Maternity > Sweaters"])
        self.assertEqual(category["option_values"], {"Women > Maternity > Sweaters": "275"})
        self.assertLess(len(text), 20000)
        self.assertEqual(contracts, before)

    def test_general_brand_depop_does_not_list_is_its_other_brand(self):
        from anteroom.services import depop_form

        listing = {"brand": "Miami Style"}
        listing[contract.KEY] = contract.capture(listing, {"depop": depop_form.form(listing)}, ["depop"])
        # Posting sends a brand Depop does not list as Other (depop-native.js),
        # so the form shows that and the draft is not blocked on it.
        self.assertFalse(any(gap["field"] == "depop_specifics.brand" for gap in contract.gaps(listing, "depop")))
        field = next(row for row in contract.editor_form(listing, "depop")["fields"]
                     if row["path"] == "depop_specifics.brand")
        self.assertEqual(field["value"], "Other")
        self.assertEqual(listing["brand"], "Miami Style")

    def test_large_brand_catalog_stays_in_editor_and_is_searchable_in_prompt(self):
        from anteroom.services import depop_form

        for brand in ("nike", "", "Not a native brand"):
            listing = {"brand": brand}
            contracts = contract.capture(listing, {"depop": depop_form.form(listing)}, ["depop"])
            before = copy.deepcopy(contracts)
            text = contract.prompt(contracts)
            projected = json.loads(text[text.index("{"):])
            field = next(row for row in projected["depop"]["fields"] if row["path"] == "depop_specifics.brand")
            self.assertNotIn("options", field)
            self.assertEqual(field["options_lookup"]["count"], 21697)
            self.assertEqual(contracts, before)
            self.assertLess(len(json.dumps(field)), 500)
            stored_row = next(row for row in contracts["depop"]["fields"]
                              if row["path"] == "depop_specifics.brand")
            self.assertNotIn("options", stored_row)
            self.assertEqual(stored_row["choice_list"]["name"], "depop-brands")
            editor = contract.editor_form({**listing, contract.KEY: contracts}, "depop")
            self.assertIsNotNone(editor)
            self.assertEqual(len(next(row for row in editor["fields"]
                                      if row["path"] == "depop_specifics.brand")["options"]), 21697)

    def test_large_aspect_catalog_is_narrowed_without_changing_validation(self):
        labels = [f"Player {i}" for i in range(5000)] + ["Tony Stewart"]
        row = {"path": "ebay_specifics.player", "label": "Player", "options": labels,
               "option_values": {label: str(i) for i, label in enumerate(labels)},
               "value_constraints": {label: [{"parentName": "Sport", "parentValue": "Racing"}]
                                     for label in labels}, "selection_only": True}
        contracts = {"ebay": {"inputs": {}, "fields": [row]}}
        before = copy.deepcopy(contracts)
        text = contract.prompt(contracts)
        field = json.loads(text[text.index("{"):])["ebay"]["fields"][0]
        self.assertNotIn("options", field)
        self.assertNotIn("option_values", field)
        self.assertNotIn("value_constraints", field)
        self.assertEqual(field["options_lookup"]["count"], 5001)
        self.assertLess(len(text), 12000)
        self.assertEqual(contracts, before)
        self.assertIsNone(contract.value_error(row, "Player 4999"))

    def test_marketplace_overrides_do_not_make_the_saved_form_stale(self):
        from anteroom.services.seller_overrides import apply_marketplace_overrides

        listing = ebay_tshirt()
        listing.update(brand="General brand", condition="Pre-Owned - Good")
        listing["ebay_specifics"].update(brand="Chase Authentics", condition="3000")
        fields = listing[contract.KEY]["ebay"]["fields"]
        captured = contract.inputs(listing, "ebay", fields)
        prepared = copy.deepcopy(listing)
        apply_marketplace_overrides(prepared, "ebay")
        self.assertEqual(prepared["brand"], "Chase Authentics")
        self.assertEqual(captured, contract.inputs(prepared, "ebay", fields))
        listing["ebay_specifics"]["condition"] = "4000"
        self.assertNotEqual(captured, contract.inputs(listing, "ebay", fields))

    def test_general_condition_normalization_does_not_make_the_saved_form_stale(self):
        listing = ebay_tshirt()
        listing["ebay_specifics"].pop("condition", None)
        listing["condition"] = "Good"
        fields = listing[contract.KEY]["ebay"]["fields"]
        captured = contract.inputs(listing, "ebay", fields)
        listing["condition"] = "Pre-Owned - Good"
        self.assertEqual(captured, contract.inputs(listing, "ebay", fields))

    def test_preparing_the_shared_category_does_not_make_the_saved_form_stale(self):
        from anteroom.services.registry import map_vendoo_category_path

        listing = ebay_tshirt()
        prepared = copy.deepcopy(listing)
        prepared["category_path"] = map_vendoo_category_path(prepared["category_path"], prepared)
        self.assertNotEqual(prepared["category_path"], listing["category_path"])
        self.assertEqual(contract.gaps(prepared, "ebay"), [])
        self.assertIsNotNone(contract.editor_form(prepared, "ebay"))

    def test_a_form_saved_with_another_spelling_of_no_answer_still_opens(self):
        # One writer stores the unset choice as "", another leaves the key out,
        # and an unset boolean arrives as False. None is a choice the seller made.
        for spelling in ("", None, False):
            with self.subTest(spelling=spelling):
                listing = ebay_tshirt()
                inputs = listing[contract.KEY]["ebay"]["inputs"]
                inputs["ebay_specifics.Size Type"] = spelling
                listing["ebay_specifics"].pop("sizeType", None)
                self.assertTrue(contract.inputs_match(
                    listing, "ebay", listing[contract.KEY]["ebay"]["fields"], inputs))
                self.assertEqual(contract.gaps(listing, "ebay"), [])

    def test_a_changed_answer_still_makes_a_no_answer_form_stale(self):
        listing = ebay_tshirt()
        listing[contract.KEY]["ebay"]["inputs"]["ebay_specifics.Size Type"] = ""
        listing["sizeType"] = "Petite"
        listing[contract.KEY]["ebay"]["fields"].append(
            {"path": "ebay_specifics.Size Type", "label": "Size Type", "required": True,
             "options": ["Regular", "Petite"], "option_values": {"Regular": "Regular", "Petite": "Petite"}})
        self.assertFalse(contract.inputs_match(
            listing, "ebay", listing[contract.KEY]["ebay"]["fields"], listing[contract.KEY]["ebay"]["inputs"]))

    def test_a_form_recorded_with_the_raw_category_path_still_opens(self):
        from anteroom.services.registry import map_vendoo_category_path

        listing = ebay_tshirt()
        raw = listing["category_path"]
        listing[contract.KEY]["ebay"]["inputs"]["category_path"] = raw
        listing["category_path"] = map_vendoo_category_path(raw, listing)
        self.assertEqual(contract.gaps(listing, "ebay"), [])
        self.assertIsNotNone(contract.editor_form(listing, "ebay"))

    def test_a_form_recorded_with_general_brand_and_condition_still_opens(self):
        listing = ebay_tshirt()
        # Before posting compared marketplace overrides, the contract stored the
        # General answers even though the eBay form carried its own condition id.
        listing[contract.KEY]["ebay"]["inputs"]["brand"] = listing["brand"]
        listing[contract.KEY]["ebay"]["inputs"]["condition"] = listing["condition"]
        self.assertEqual(contract.gaps(listing, "ebay"), [])
        self.assertIsNotNone(contract.editor_form(listing, "ebay"))

    def test_ebay_condition_label_and_id_are_the_same_controlling_choice(self):
        listing = ebay_tshirt()
        listing["ebay_specifics"].pop("condition")
        self.assertEqual(contract.gaps(listing, "ebay"), [])
        self.assertEqual(contract.changed_inputs(listing, "ebay", listing[contract.KEY]["ebay"]["fields"],
                                                 listing[contract.KEY]["ebay"]["inputs"]), set())
        self.assertIsNotNone(contract.editor_form(listing, "ebay"))
        listing["condition"] = "Pre-Owned - Excellent"
        self.assertIsNone(contract.editor_form(listing, "ebay"))

    def test_a_changed_condition_still_makes_a_legacy_form_stale(self):
        listing = ebay_tshirt()
        listing[contract.KEY]["ebay"]["inputs"]["condition"] = listing["condition"]
        listing["condition"] = "Pre-Owned - Excellent"
        listing["ebay_specifics"]["condition"] = "4000"
        self.assertIn("changed", contract.gaps(listing, "ebay")[0]["message"])
        self.assertIsNone(contract.editor_form(listing, "ebay"))

    def test_editing_condition_on_depop_poshmark_mercari_does_not_require_form_reload(self):
        cases = [
            (
                "depop",
                "menswear/tops/tshirts",
                "used_good",
                "used_fair",
                [
                    {"path": "depop_specifics.condition", "label": "Condition", "required": True,
                     "selection_only": True, "options": ["Used - Good", "Used - Fair"],
                     "option_values": {"Used - Good": "used_good", "Used - Fair": "used_fair"}},
                ],
                "menswear/tops/hoodies",
            ),
            (
                "poshmark",
                "000e8975d97b4e80ef00a955/00168975d97b4e80ef00a955",
                "not_nwt",
                "nwt",
                [
                    {"path": "poshmark_specifics.condition", "label": "Condition", "required": True,
                     "selection_only": True, "options": ["Pre-owned", "New With Tags"],
                     "option_values": {"Pre-owned": "not_nwt", "New With Tags": "nwt"}},
                ],
                "000e8975d97b4e80ef00a955/00248975d97b4e80ef00a955",
            ),
            (
                "mercari",
                "303",
                "3",
                "4",
                [
                    {"path": "mercari_specifics.condition", "label": "Condition", "required": True,
                     "selection_only": True, "options": ["Good", "Fair"],
                     "option_values": {"Good": "3", "Fair": "4"}},
                    {"path": "mercari_specifics.package", "label": "Package", "input_type": "note"},
                ],
                "304",
            ),
        ]
        for market, category_id, initial_cond, edited_cond, fields, other_category_id in cases:
            with self.subTest(market=market):
                listing = {
                    "title": "Vintage Tee",
                    "condition": "Pre-Owned - Good",
                    "category_path": "Men > Shirts > T-Shirts",
                    "direct_category_ids": {market: category_id},
                    f"{market}_specifics": {"condition": initial_cond},
                }
                if market == "mercari":
                    listing["weight_oz"] = 8
                    listing["mercari_specifics"]["package"] = {"pounds": 0, "ounces": 8, "fitsShoebox": "yes"}
                form = {"category_id": category_id, "page_labels": True, "fields": fields}
                listing[contract.KEY] = contract.capture(listing, {market: form}, [market])

                edited = copy.deepcopy(listing)
                edited["condition"] = "Pre-Owned - Fair"
                edited[f"{market}_specifics"]["condition"] = edited_cond

                self.assertTrue(contract.inputs_match(edited, market, fields, listing[contract.KEY][market]["inputs"]))
                self.assertEqual(
                    contract.changed_inputs(edited, market, fields, listing[contract.KEY][market]["inputs"]),
                    set(),
                )
                self.assertEqual(contract.gaps(edited, market), [])
                self.assertIsNotNone(contract.editor_form(edited, market))

                # Legacy contracts saved before #3041 recorded "condition" in inputs.
                legacy_inputs = {**listing[contract.KEY][market]["inputs"], "condition": initial_cond}
                self.assertTrue(contract.inputs_match(edited, market, fields, legacy_inputs))
                self.assertEqual(contract.changed_inputs(edited, market, fields, legacy_inputs), set())

                # Changing category must still require reloading the form.
                category_changed = copy.deepcopy(edited)
                category_changed["direct_category_ids"][market] = other_category_id
                self.assertFalse(
                    contract.inputs_match(category_changed, market, fields, listing[contract.KEY][market]["inputs"])
                )
                self.assertIn("Reload its fields before listing", contract.gaps(category_changed, market)[0]["message"])

                if market == "mercari":
                    heavier = copy.deepcopy(edited)
                    heavier["weight_lb"] = 2
                    self.assertFalse(
                        contract.inputs_match(heavier, market, fields, listing[contract.KEY][market]["inputs"])
                    )
                    self.assertIn("Reload its fields before listing", contract.gaps(heavier, market)[0]["message"])

                    different_pkg = copy.deepcopy(edited)
                    different_pkg["mercari_specifics"]["package"]["fitsShoebox"] = "no"
                    self.assertFalse(
                        contract.inputs_match(different_pkg, market, fields, listing[contract.KEY][market]["inputs"])
                    )
                    self.assertIn("Reload its fields before listing", contract.gaps(different_pkg, market)[0]["message"])

    def test_depop_condition_label_to_slug_normalization_does_not_require_form_reload(self):
        fields = [
            {"path": "depop_specifics.condition", "label": "Condition", "required": True,
             "selection_only": True, "options": ["Used - Good", "Used - Fair"],
             "option_values": {"Used - Good": "used_good", "Used - Fair": "used_fair"}},
        ]
        listing = {
            "title": "Vintage Tee",
            "condition": "Pre-Owned - Good",
            "category_path": "Men > Shirts > T-Shirts",
            "direct_category_ids": {"depop": "menswear/tops/tshirts"},
            "depop_specifics": {"condition": "Used - Good"},
        }
        form = {"category_id": "menswear/tops/tshirts", "page_labels": True, "fields": fields}
        listing[contract.KEY] = contract.capture(listing, {"depop": form}, ["depop"])
        # Simulate a legacy saved contract that stored the human label in inputs.
        listing[contract.KEY]["depop"]["inputs"]["condition"] = "Used - Good"

        normalized = copy.deepcopy(listing)
        normalized["depop_specifics"]["condition"] = "used_good"
        self.assertTrue(contract.inputs_match(normalized, "depop", fields, listing[contract.KEY]["depop"]["inputs"]))
        self.assertEqual(
            contract.changed_inputs(normalized, "depop", fields, listing[contract.KEY]["depop"]["inputs"]),
            set(),
        )
        self.assertEqual(contract.gaps(normalized, "depop"), [])
        self.assertIsNotNone(contract.editor_form(normalized, "depop"))

    def test_preparing_the_shared_category_does_not_clear_its_answers(self):
        from anteroom.services.registry import map_vendoo_category_path

        previous = ebay_tshirt()
        previous["ebay_specifics"]["style"] = "Graphic Tee"
        updated = copy.deepcopy(previous)
        updated["category_path"] = map_vendoo_category_path(updated["category_path"], updated)
        contract.invalidate_dependents(previous, updated)
        self.assertEqual(updated["ebay_specifics"]["style"], "Graphic Tee")

    def test_validation_only_contract_is_not_rendered_as_a_complete_editor(self):
        listing = seed()
        listing[contract.KEY]["mercari"].pop("page_labels")
        self.assertIsNone(contract.editor_form(listing, "mercari"))

    def test_editor_metadata_is_preserved_without_bloating_the_generation_prompt(self):
        listing = seed()
        form = {"category_id": "12", "page_labels": True, "fields": [{
            "path": "mercari_specifics.material", "label": "Material", "section": "Product info",
            "width": "half", "options": ["Cotton"], "option_values": {"Cotton": "cotton"},
            "cascade": [{"label": "editor-only category tree"}],
        }]}
        listing[contract.KEY] = contract.capture(listing, {"mercari": form}, ["mercari"])
        listing["mercari_specifics"]["material"] = "cotton"
        rendered = contract.editor_form(listing, "mercari")
        self.assertEqual(rendered["fields"][0]["section"], "Product info")
        self.assertTrue(rendered["page_labels"])
        rendered["fields"][0]["options"].append("Wool")
        self.assertEqual(listing[contract.KEY]["mercari"]["fields"][0]["options"], ["Cotton"])
        self.assertNotIn("editor-only category tree", contract.prompt(listing[contract.KEY]))
        self.assertIn("Cotton", contract.prompt(listing[contract.KEY]))

    def test_generated_unknown_fields_and_invalid_choices_do_not_survive(self):
        original = seed()
        generated = {**copy.deepcopy(original), "direct_category_ids": {"mercari": "invented"},
                     "mercari_specifics": {"material": "Leather", "inventedField": "yes", "notes": "too long for notes"}}
        contract.constrain_generated(generated, original)
        self.assertEqual(generated["direct_category_ids"], {"mercari": "12"})
        self.assertEqual(generated["mercari_specifics"], {})
        self.assertTrue(any(item["field"] == "mercari_specifics.material" for item in contract.gaps(generated, "mercari")))

    def test_a_valid_id_and_bounded_number_survive(self):
        listing = seed()
        listing["mercari_specifics"] = {"material": "cotton", "quantity": 2}
        listing[contract.EVIDENCE_KEY] = {"mercari_specifics.material": {"value": "cotton", "quote": "100% cotton"}}
        self.assertEqual(contract.gaps(listing, "mercari"), [])
        listing["mercari_specifics"]["quantity"] = "NaN"
        self.assertTrue(any("finite" in item["message"] for item in contract.gaps(listing, "mercari")))

    def test_resolving_vendoo_ids_does_not_invalidate_an_unchanged_native_category(self):
        listing = seed()
        listing["mercari_specifics"]["material"] = "cotton"
        listing[contract.EVIDENCE_KEY] = {"mercari_specifics.material": {"value": "cotton", "quote": "100% cotton"}}
        listing["marketplace_category_ids"] = {"mercari": "a-different-vendoo-category"}
        self.assertEqual(contract.gaps(listing, "mercari"), [])

    def test_a_valid_required_answer_without_recorded_evidence_is_not_flagged(self):
        # The seller reviews the filled form themselves; a valid answer is not
        # flagged just because no photo quote was stored for it.
        listing = seed()
        listing["mercari_specifics"]["material"] = "cotton"
        self.assertEqual(contract.gaps(listing, "mercari"), [])
        listing[contract.EVIDENCE_KEY] = {"mercari_specifics.material": {"value": "wool", "quote": "100% wool"}}
        self.assertEqual(contract.gaps(listing, "mercari"), [])

    def test_optional_answers_do_not_repeat_evidence_reminders(self):
        listing = seed()
        listing["mercari_specifics"]["material"] = "cotton"
        listing[contract.KEY]["mercari"]["fields"][0]["required"] = False
        self.assertEqual(contract.gaps(listing, "mercari"), [])
        listing["mercari_specifics"]["material"] = "not an allowed material"
        self.assertTrue(contract.gaps(listing, "mercari"))

    def test_an_aspect_stored_under_another_spelling_answers_its_row(self):
        listing = ebay_tshirt()
        # The listing JSON keeps the aspect lowercase; the form names the row Style.
        row = next(row for row in listing[contract.KEY]["ebay"]["fields"] if row["path"] == "ebay_specifics.style")
        row["path"] = "ebay_specifics.Style"
        row["required"] = True
        listing[contract.KEY]["ebay"]["inputs"] = contract.inputs(
            listing, "ebay", listing[contract.KEY]["ebay"]["fields"])
        listing["ebay_specifics"]["style"] = "Graphic Tee"
        listing[contract.EVIDENCE_KEY] = {"ebay_specifics.style": {"value": "Graphic Tee", "quote": "graphic tee"}}
        self.assertEqual(contract.gaps(listing, "ebay"), [])

    def test_a_required_aspect_general_already_answers_is_not_reported_empty(self):
        listing = {"title": "Beige pants", "brand": "Anne Klein", "size": "M", "department": "Women",
                   "condition": "Pre-Owned - Good", "direct_category_ids": {"ebay": "63863"},
                   "ebay_specifics": {"condition": "3000"}}
        form = {"marketplace": "ebay", "native": True, "known": True, "page_labels": True, "category_id": "63863",
                "fields": [
                    {"path": "ebay_specifics.condition", "label": "Item condition", "options": ["Pre-Owned - Good"],
                     "option_values": {"Pre-Owned - Good": "3000"}},
                    {"path": "ebay_specifics.Brand", "label": "Brand", "required": True,
                     "options": ["Anne Klein"], "option_values": {"Anne Klein": "Anne Klein"}},
                    {"path": "ebay_specifics.Size", "label": "Size", "required": True,
                     "selection_only": True, "options": ["S", "M", "L"],
                     "option_values": {"S": "S", "M": "M", "L": "L"}},
                    {"path": "ebay_specifics.Department", "label": "Department", "required": True,
                     "options": ["Women"], "option_values": {"Women": "Women"}},
                ]}
        listing[contract.KEY] = contract.capture(listing, {"ebay": form}, ["ebay"])
        # eBay's posting path fills these aspects from the listing's own fields.
        self.assertEqual(contract.gaps(listing, "ebay"), [])

    def test_a_start_bid_is_not_required_for_a_fixed_price_listing(self):
        row = {"path": "ebay_specifics.auctionStartPrice", "required": True}
        fixed = {"ebay_specifics": {"listingFormat": "FIXED_PRICE"}}
        auction = {"ebay_specifics": {"listingFormat": "AUCTION"}}
        self.assertFalse(contract.required_for_this_listing(row, fixed, row["path"]))
        self.assertTrue(contract.required_for_this_listing(row, auction, row["path"]))

    def test_a_missing_account_policy_is_noted_not_refused(self):
        listing = ebay_tshirt()
        listing[contract.KEY]["ebay"]["fields"].append(
            {"path": "ebay_specifics.returnPolicyId", "label": "Return policy", "required": True})
        listing["ebay_specifics"].pop("returnPolicyId", None)
        found = [item for item in contract.gaps(listing, "ebay") if item["field"] == "ebay_specifics.returnPolicyId"]
        self.assertTrue(found)
        self.assertFalse(found[0]["blocking"])

    def test_a_field_the_form_no_longer_has_is_noted_not_refused(self):
        listing = ebay_tshirt()
        listing["ebay_specifics"]["obsoleteAspect"] = "Something"
        found = contract.gaps(listing, "ebay")
        self.assertTrue(found)
        self.assertTrue(all(not item["blocking"] for item in found))

    def test_a_missing_form_blocks_instead_of_using_reference_fields(self):
        listing = seed()
        listing[contract.KEY] = contract.capture(listing, {}, ["mercari"])
        self.assertTrue(contract.gaps(listing, "mercari")[0]["blocking"])
        listing["mercari_specifics"]["material"] = "cotton"
        contract.constrain_generated(listing, listing)
        # A form that could not be loaded is unknown, not one without this
        # field: an answer already saved is kept (b2d0b9f27f87 lost every
        # Mercari answer this way), and the form is reported as needing a
        # reload. A new, unchecked answer is dropped
        # (test_unavailable_form_keeps_answers).
        self.assertEqual(listing["mercari_specifics"]["material"], "cotton")
        self.assertTrue(contract.gaps(listing, "mercari")[0]["blocking"])

    def test_category_changes_clear_carried_answers_and_block_stale_choices(self):
        previous = seed()
        previous["mercari_specifics"]["material"] = "cotton"
        updated = copy.deepcopy(previous)
        updated["direct_category_ids"]["mercari"] = "13"
        contract.invalidate_dependents(previous, updated)
        self.assertNotIn("material", updated["mercari_specifics"])
        self.assertIn("changed", contract.gaps(updated, "mercari")[0]["message"])

    def test_generated_ebay_size_aliases_are_saved_at_the_native_paths(self):
        listing = {"ebay_specifics": {"sizeType": "Regular", "size": "36", "waistSize": "36 in"}}
        form = {"fields": [
            {"path": "ebay_specifics.Size Type", "options": ["Regular"], "selection_only": True},
            {"path": "ebay_specifics.Size", "options": ["36"], "selection_only": True},
            {"path": "ebay_specifics.Waist Size", "options": ["36 in"], "selection_only": True},
        ]}
        listing[contract.KEY] = contract.capture(listing, {"ebay": form}, ["ebay"])
        contract.constrain_generated(listing, copy.deepcopy(listing))
        self.assertEqual(listing["ebay_specifics"], {"Size Type": "Regular", "Size": "36", "Waist Size": "36 in"})

    def test_a_size_the_form_spells_with_inches_survives_as_that_choice(self):
        listing = {"title": "Wrangler jeans", "brand": "Wrangler", "size": "36",
                   "direct_category_ids": {"depop": "menswear_jeans"}, "depop_specifics": {"size": "36"}}
        form = {"category_id": "menswear_jeans", "fields": [
            {"path": "depop_specifics.size", "label": "Size", "required": True, "selection_only": True,
             "options": ['26"', '36"', '38"'], "category_specific": True}]}
        listing[contract.KEY] = contract.capture(listing, {"depop": form}, ["depop"])
        original = copy.deepcopy(listing)
        contract.constrain_generated(listing, original)
        self.assertEqual(listing["depop_specifics"]["size"], '36"')
        wrong = copy.deepcopy(original)
        wrong["depop_specifics"] = {"size": "Huge"}
        contract.constrain_generated(wrong, original)
        self.assertEqual(wrong["depop_specifics"], {})

    def test_quote_must_come_from_original_evidence_not_the_generated_listing(self):
        rows = {row["path"]: row for row in seed()[contract.KEY]["mercari"]["fields"]}
        path = "mercari_specifics.material"
        self.assertEqual(validated_values({"fields": {path: {"value": "Wool", "evidence": "100% wool"}}}, rows,
                                         evidence="Tag reads 100% cotton."), {})
        self.assertEqual(validated_values({"fields": {path: "Cotton"}}, rows, evidence="100% cotton"), {})
        accepted = validated_values({"fields": {path: {"value": "Cotton", "evidence": "100% cotton"}}}, rows,
                                    evidence="Tag reads 100% cotton.")
        self.assertEqual(accepted[path][0], "cotton")

    def test_unrelated_edit_preserves_answers_while_category_snapshot_is_stale(self):
        previous = seed()
        previous["direct_category_ids"]["mercari"] = "13"
        previous["mercari_specifics"]["material"] = "cotton"
        updated = copy.deepcopy(previous)
        updated["title"] = "Updated pants title"
        contract.invalidate_dependents(previous, updated)
        self.assertEqual(updated["mercari_specifics"]["material"], "cotton")
        # The stale schema still blocks sending until it is actually refreshed.
        self.assertIn("changed", contract.gaps(updated, "mercari")[0]["message"])

    def test_returning_to_snapshot_category_clears_previous_category_answers(self):
        previous = seed()
        previous["direct_category_ids"]["mercari"] = "13"
        previous["mercari_specifics"]["material"] = "cotton"
        updated = copy.deepcopy(previous)
        updated["direct_category_ids"]["mercari"] = "12"
        contract.invalidate_dependents(previous, updated)
        self.assertNotIn("material", updated["mercari_specifics"])

    def test_prompt_contains_only_the_captured_paths_and_choices(self):
        text = contract.prompt(seed()[contract.KEY])
        self.assertIn("mercari_specifics.material", text)
        self.assertIn("Cotton", text)
        self.assertNotIn("inventedField", text)

    def test_mercari_boolean_package_weights_match_shipping_calculation(self):
        from anteroom.services import mercari_form

        for key in ("pounds", "ounces"):
            for value in (True, False):
                with self.subTest(key=key, value=value):
                    saved = {"weight_oz": 12, "mercari_specifics": {"package": {key: value}}}
                    numeric = copy.deepcopy(saved)
                    numeric["mercari_specifics"]["package"] = {"pounds": 0, "ounces": 0, key: int(value)}
                    removed = {"weight_oz": 12, "mercari_specifics": {"package": {}}}
                    self.assertEqual(mercari_form.package(saved)[0], mercari_form.package(numeric)[0])
                    self.assertNotEqual(mercari_form.package(saved)[0], mercari_form.package(removed)[0])
                    for left, right in ((saved, numeric), (numeric, saved)):
                        self.assertTrue(contract.inputs_match(right, "mercari", [], contract.inputs(left, "mercari", [])))
                    for left, right in ((saved, removed), (removed, saved)):
                        self.assertFalse(contract.inputs_match(right, "mercari", [], contract.inputs(left, "mercari", [])))

    def test_mercari_zero_weight_and_package_casing_stay_fresh_across_preparation(self):
        from anteroom.services import job_snapshot, mercari_form

        raw = {
            "title": "Hind Performance S Vintage Tee",
            "description": "Vintage long sleeve tee.",
            "brand": "Hind Performance",
            "condition": "Good",
            "size": "S",
            "weight_oz": 8,
            "price": 18,
            "category_path": "Men > Shirts > T-Shirts",
            "direct_category_ids": {"mercari": "303"},
            "mercari_specifics": {"shippingMethod": "MERCARI", "shipsFrom": "70115",
                                  "package": {"pounds": "", "ounces": 8, "fitsShoebox": "Yes"}},
        }
        prepared = copy.deepcopy(raw)
        job_snapshot.ensure_listing_defaults(prepared)
        prepared["mercari_specifics"]["package"] = {"pounds": 0, "ounces": "8", "fitsShoebox": "yes", "skipDimensions": False}
        fields = mercari_form.form(prepared)["fields"]
        stored = contract.capture(raw, {"mercari": {"category_id": "303", "fields": fields, "page_labels": True}}, ["mercari"])
        self.assertTrue(contract.inputs_match(prepared, "mercari", fields, stored["mercari"]["inputs"]))
        self.assertEqual(contract.changed_inputs(prepared, "mercari", fields, stored["mercari"]["inputs"]), set())

        heavier = copy.deepcopy(prepared)
        heavier["weight_lb"] = 1
        self.assertFalse(contract.inputs_match(heavier, "mercari", fields, stored["mercari"]["inputs"]))
        self.assertEqual(contract.changed_inputs(heavier, "mercari", fields, stored["mercari"]["inputs"]), {"weight_lb"})

        different_box = copy.deepcopy(prepared)
        different_box["mercari_specifics"]["package"]["fitsShoebox"] = "no"
        self.assertFalse(contract.inputs_match(different_box, "mercari", fields, stored["mercari"]["inputs"]))

        # An explicit 0 package weight or dimension overrides General fallback in
        # mercari_form.package(), so removing that zero override must mark the form stale.
        for zero_pkg in ({"ounces": 0}, {"pounds": 0}, {"length": 0}):
            with_zero = copy.deepcopy(raw)
            with_zero["mercari_specifics"]["package"] = zero_pkg
            without_zero = copy.deepcopy(raw)
            without_zero["mercari_specifics"]["package"] = {}
            zero_stored = contract.capture(
                with_zero, {"mercari": {"category_id": "303", "fields": fields, "page_labels": True}}, ["mercari"],
            )
            self.assertFalse(
                contract.inputs_match(without_zero, "mercari", fields, zero_stored["mercari"]["inputs"]),
                zero_pkg,
            )


class EbayItemFieldTest(unittest.TestCase):
    def test_ebay_aspects_named_like_sale_fields_are_item_fields(self):
        def aspect(name, **extra):
            return {"path": f"ebay_specifics.{name}", "label": name, "category_specific": True, **extra}

        for name in ("Book Title", "Format", "Unit Quantity", "Number of Items in Package", "Card Condition",
                     "Game Title", "Movie/TV Title", "Release Title", "Zipper Type", "Restored", "Rise"):
            with self.subTest(name=name):
                self.assertTrue(contract.item_field(aspect(name), "ebay"))
        # General owns Brand; sale settings and policies are never aspects.
        self.assertFalse(contract.item_field(aspect("Brand"), "ebay"))
        self.assertFalse(contract.item_field(aspect("Format", locked=True), "ebay"))
        for name in ("listingFormat", "fulfillmentPolicyId", "paymentPolicyId", "returnPolicyId",
                     "merchantLocationKey", "quantity", "bestOfferEnabled"):
            with self.subTest(name=name):
                self.assertFalse(contract.item_field({"path": f"ebay_specifics.{name}", "label": name}, "ebay"))
        # Other marketplaces keep reading names: their rows say nothing about aspects.
        self.assertFalse(contract.item_field(
            {"path": "mercari_specifics.format", "label": "Format", "category_specific": True}, "mercari"))
        # Pre-flight's own check is unchanged.
        self.assertTrue(contract.is_sale_field("ebay_specifics.Format"))


class EbayFormatRepairTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = memory_engine()
        Base.metadata.create_all(self.engine)
        self.enterContext(worker_sessions(self.engine))
        self.db = sessionmaker(bind=self.engine)()
        self.conv = ConversationRepo(self.db).create(title="Book")

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    async def test_missing_required_ebay_format_triggers_repair(self):
        path = "ebay_specifics.Format"
        form = {"category_id": "261186", "fields": [
            {"path": "ebay_specifics.Book Title", "label": "Book Title", "required": True, "selection_only": False,
             "options": [], "category_specific": True, "max_length": 65},
            {"path": path, "label": "Format", "required": True, "selection_only": True,
             "options": ["Hardcover", "Paperback"], "category_specific": True},
        ]}
        listing = {"title": "Dune paperback", "direct_category_ids": {"ebay": "261186"}}
        listing[contract.KEY] = contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        evidence = "Cover reads Dune. Paperback edition."
        replies = [json.dumps({"fields": {"ebay_specifics.Book Title": {"value": "Dune", "evidence": "reads Dune"}}}),
                   json.dumps({"fields": {path: {"value": "Paperback", "evidence": "Paperback edition"}}})]
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=replies)) as ask:
            saved = await native_field_fill.fill_native_fields(self.conv.id, object(), evidence=evidence)
        self.assertIn(f"- {path} | Format | required |", ask.call_args_list[0].args[1][1]["content"])
        self.assertEqual(ask.await_count, 2)
        repair = ask.call_args_list[1].args[1][1]["content"]
        self.assertIn(f"- {path} | Format | required |", repair)
        self.assertNotIn("- ebay_specifics.Book Title |", repair)
        self.assertEqual(saved["ebay_specifics"]["Book Title"], "Dune")
        self.assertEqual(saved["ebay_specifics"]["Format"], "Paperback")
        self.assertEqual(contract.gaps(saved, "ebay"), [])


class NativeContractRevisionTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.conv = ConversationRepo(self.db).create(title="Pants")
        self.repo = ListingRepo(self.db)
        listing_persistence.save_revision(self.repo.db, self.conv.id, seed(), "native_schema")

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_later_model_repairs_cannot_reintroduce_unlisted_fields_or_spoof_the_contract(self):
        result = listing_persistence.save_revision(self.repo.db, self.conv.id, {"title": "Pants", contract.KEY: {},
            "mercari_specifics": {"material": "Leather", "unknown": "guess"}}, "generation_finalize")
        self.assertEqual(result.listing_json[contract.KEY], seed()[contract.KEY])
        self.assertEqual(result.listing_json["mercari_specifics"], {})

    def test_a_model_cannot_declare_its_guess_seller_verified(self):
        result = listing_persistence.save_revision(self.repo.db, self.conv.id, {
            "mercari_specifics": {"material": "cotton"}, "seller_fields": ["mercari_specifics.material"],
            contract.EVIDENCE_KEY: {"mercari_specifics.material": {"value": "cotton", "quote": "invented"}},
        }, "generation_finalize")
        self.assertNotIn("seller_fields", result.listing_json)

    def test_seller_category_edit_keeps_a_blocker_until_its_form_is_reloaded(self):
        listing = seed()
        listing["direct_category_ids"]["mercari"] = "13"
        result = listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "user_form")
        self.assertIn("changed", contract.gaps(result.listing_json, "mercari")[0]["message"])

    def test_initial_generation_uses_native_fields_instead_of_generic_field_prompts(self):
        from anteroom.services.chat_prompts import listing_generation_messages

        with patch("anteroom.services.chat_prompts.learned_fields_prompt") as learned, \
                patch("anteroom.services.chat_prompts._item_form_prompt") as generic:
            messages = listing_generation_messages("Canonical prose rules", "", "Tag reads 100% cotton", self.db,
                                                    self.conv.id, native_forms=seed()[contract.KEY])
        learned.assert_not_called()
        generic.assert_not_called()
        text = messages[0]["content"]
        self.assertEqual(text.count("--- Authoritative native marketplace forms ---"), 1)
        self.assertIn("mercari_specifics.material", text)
        self.assertIn("Canonical prose rules", text)

    def test_save_revision_compacts_legacy_uncompressed_native_forms(self):
        from anteroom.services import depop_form

        brands = depop_form.brand_choices()
        self.assertGreater(len(brands["options"]), 1000)
        ebay_brands = [f"Brand {i}" for i in range(200)] + ["Nike"]
        legacy_forms = {
            "depop": {
                "category_id": "mens_tshirts",
                "category_path": "Menswear > Tops > T-shirts",
                "fields": [
                    {
                        "path": "depop_specifics.brand",
                        "label": "Brand",
                        "type": "select",
                        "required": False,
                        "multi": False,
                        **brands,
                    },
                ],
            },
            "ebay": {
                "category_id": "15687",
                "page_labels": True,
                "fields": [
                    {
                        "path": "ebay_specifics.Brand",
                        "label": "Brand",
                        "selection_only": True,
                        "options": ebay_brands,
                        "option_values": {name: name for name in ebay_brands},
                    },
                    {
                        "path": "ebay_specifics.condition",
                        "label": "Condition",
                        "selection_only": True,
                        "options": ["Pre-Owned - Good"],
                        "option_values": {"Pre-Owned - Good": "3000"},
                    },
                ],
            },
        }
        current = self.repo.get_current(self.conv.id)
        rev = self.repo.get_revision(current.current_revision_id)
        rev.listing_json = {"title": "Vintage Tee", "price": 20, contract.KEY: legacy_forms}
        self.db.commit()
        saved = listing_persistence.save_revision(self.repo.db, self.conv.id, {"title": "Vintage Tee Updated", "price": 22}, "user_form")
        stored_row = saved.listing_json[contract.KEY]["depop"]["fields"][0]
        self.assertEqual(stored_row.get("choice_list", {}).get("name"), "depop-brands")
        self.assertNotIn("options", stored_row)
        self.assertNotIn("option_values", stored_row)
        ebay_by_path = {row["path"]: row for row in saved.listing_json[contract.KEY]["ebay"]["fields"]}
        self.assertNotIn("option_values", ebay_by_path["ebay_specifics.Brand"])
        self.assertEqual(ebay_by_path["ebay_specifics.condition"]["option_values"], {"Pre-Owned - Good": "3000"})

    def test_capture_stores_shared_lists_by_reference_and_omits_identity_option_values(self):
        from anteroom.services import depop_form, mercari_form, poshmark_form
        from anteroom.services.option_lookup import OptionCatalog

        listing = {
            "title": "Nike tee",
            "brand": "Nike",
            "condition": "Pre-Owned - Good",
            "direct_category_ids": {"mercari": "275", "depop": "menswear_jeans", "ebay": "15687"},
            "ebay_specifics": {"condition": "3000"},
        }
        ebay_brands = [f"Brand {i}" for i in range(200)] + ["Nike"]
        ebay_form = {
            "marketplace": "ebay",
            "native": True,
            "known": True,
            "page_labels": True,
            "category_id": "15687",
            "fields": [
                {
                    "path": "ebay_specifics.condition",
                    "label": "Item condition",
                    "selection_only": True,
                    "options": ["Pre-Owned - Good"],
                    "option_values": {"Pre-Owned - Good": "3000"},
                },
                {
                    "path": "ebay_specifics.Brand",
                    "label": "Brand",
                    "selection_only": True,
                    "options": ebay_brands,
                    "option_values": {name: name for name in ebay_brands},
                },
            ],
        }
        forms = {
            "mercari": mercari_form.form(listing),
            "depop": depop_form.form(listing),
            "poshmark": poshmark_form.form(listing),
            "ebay": ebay_form,
        }
        contracts = contract.capture(listing, forms, ("mercari", "depop", "poshmark", "ebay"))
        listing[contract.KEY] = contracts
        for market, path, list_name in (
            ("mercari", "mercari_specifics.brand", "mercari-brands"),
            ("mercari", "direct_category_ids.mercari", "mercari-categories"),
            ("depop", "depop_specifics.brand", "depop-brands"),
            ("depop", "direct_category_ids.depop", "depop-categories"),
            ("poshmark", "direct_category_ids.poshmark", "poshmark-categories"),
        ):
            stored = next(row for row in contracts[market]["fields"] if row["path"] == path)
            self.assertEqual(stored["choice_list"]["name"], list_name)
            self.assertNotIn("options", stored)
            self.assertNotIn("option_values", stored)
        ebay_by_path = {row["path"]: row for row in contracts["ebay"]["fields"]}
        self.assertNotIn("option_values", ebay_by_path["ebay_specifics.Brand"])
        self.assertEqual(ebay_by_path["ebay_specifics.condition"]["option_values"], {"Pre-Owned - Good": "3000"})
        stored_brand = next(row for row in contracts["mercari"]["fields"] if row["path"] == "mercari_specifics.brand")
        self.assertIsNone(contract.value_error(stored_brand, "Nike"))
        self.assertEqual(contract.value_error(stored_brand, "Definitely Not A Real Brand XYZ123"), contract.NOT_AN_OPTION)
        catalog = OptionCatalog(contracts)
        self.assertTrue(catalog.needed)
        found = catalog.search({"marketplace": "mercari", "field": "mercari_specifics.brand", "query": "Nike", "offset": 0})
        self.assertTrue(any(item["label"] == "Nike" for item in found["results"]))
        self.assertNotIn("choice_list", contract.prompt(contracts))
        from anteroom.services import choice_lists
        shared_ebay = choice_lists.share(ebay_form)
        shared_brand = next(row for row in shared_ebay["fields"] if row["path"] == "ebay_specifics.Brand")
        self.assertEqual(shared_brand["option_values"], {name: name for name in ebay_brands})

    def test_job_repo_strips_native_forms_and_keeps_approved_photos(self):
        from anteroom.repositories.queries import JobRepo

        rev = listing_persistence.save_revision(self.db, self.conv.id, seed(), "user_form")
        snapshot = {
            "title": "Vintage Tee",
            "_approved_photos": [{"id": "p1", "filename": "a.jpg"}],
            contract.KEY: seed()[contract.KEY],
        }
        jobs = JobRepo(self.db)
        job = jobs.create(self.conv.id, rev.id, snapshot)
        self.assertNotIn(contract.KEY, job.listing_snapshot)
        self.assertEqual(job.listing_snapshot["_approved_photos"], [{"id": "p1", "filename": "a.jpg"}])
        source = jobs.photo_source(job.id)
        self.assertEqual(source.conversation_id, self.conv.id)
        self.assertEqual(source.approved_photos, [{"id": "p1", "filename": "a.jpg"}])
        self.assertTrue(source.has_approved_photos)
        # Original caller dict is not mutated.
        self.assertIn(contract.KEY, snapshot)


class EtsyNativeContractTest(unittest.TestCase):
    def _etsy_form(self, **extra):
        return {
            "marketplace": "etsy",
            "native": True,
            "known": True,
            "page_labels": True,
            "category_id": "482",
            "fields": [
                {"path": "direct_category_ids.etsy", "label": "Category", "required": True,
                 "selection_only": True, "options": ["Clothing > Men's Clothing > Shirts & Tees > T-shirts"],
                 "option_values": {"Clothing > Men's Clothing > Shirts & Tees > T-shirts": "482"}},
                {"path": "etsy_specifics.whoMade", "label": "Who made it?", "required": True,
                 "selection_only": True, "options": ["I did", "A member of my shop", "Another company or person"]},
                {"path": "etsy_specifics.whatIsIt", "label": "What is it?", "required": True,
                 "selection_only": True, "options": ["A finished product", "A supply or tool to make things"]},
                {"path": "etsy_specifics.whenMade", "label": "When was it made?", "required": True,
                 "selection_only": True, "options": ["2020 - 2026 (Recently)", "1990s (Vintage)"]},
                {"path": "etsy_specifics.renewalOption", "label": "Renewal options",
                 "selection_only": True, "options": ["Automatic", "Manual"]},
                {"path": "etsy_specifics.shipping_profile_id", "label": "Shipping option",
                 "locked": True, "value": "Not chosen yet"},
                {"path": "etsy_specifics.category_specifics.Clothing style", "label": "Clothing style",
                 "selection_only": True, "category_specific": True,
                 "options": ["Athletic", "Minimalist", "Streetwear"]},
                {"path": "etsy_specifics.category_specifics.Graphic", "label": "Graphic",
                 "selection_only": True, "category_specific": True,
                 "options": ["Brand & logo", "Nature", "Text"]},
                {"path": "etsy_specifics.category_specifics.Sleeve length", "label": "Sleeve length",
                 "selection_only": True, "category_specific": True,
                 "options": ["Short sleeve", "Long sleeve"]},
                {"path": "etsy_specifics.category_specifics.Primary color", "label": "Primary color",
                 "selection_only": True, "category_specific": True,
                 "options": ["Red", "Blue", "Black"]},
            ],
            **extra,
        }

    def test_etsy_constrain_generated_drops_unavailable_choices_and_folds_aliases(self):
        base = {
            "title": "Vintage 90s Speedway Graphic Tee",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {},
        }
        base[contract.KEY] = contract.capture(base, {"etsy": self._etsy_form()}, ["etsy"])
        generated = {
            **base,
            "etsy_specifics": {
                "who_made": "someone_else",
                "what_is": "0",
                "when_made": "1990s",
                "renewal_option": "manual",
                "clothingStyle": "Casual",
                "category_specifics": {
                    "Graphic": "Graphic Print",
                    "Sleeve length": "Short sleeve",
                },
            },
        }
        contract.constrain_generated(generated, base)
        etsy = generated["etsy_specifics"]
        self.assertEqual(etsy["whoMade"], "Another company or person")
        self.assertEqual(etsy["whatIsIt"], "A finished product")
        self.assertEqual(etsy["whenMade"], "1990s (Vintage)")
        self.assertEqual(etsy["renewalOption"], "Manual")
        self.assertNotIn("who_made", etsy)
        self.assertNotIn("what_is", etsy)
        self.assertNotIn("when_made", etsy)
        self.assertNotIn("clothingStyle", etsy)
        self.assertEqual(etsy["category_specifics"], {"Sleeve length": "Short sleeve"})

    def test_etsy_constrain_generated_keeps_styles_list_sends_without_a_form_row(self):
        # Etsy's form has no Styles row (unconfirmed on the page), but List
        # sends etsy_specifics.styles. A saved Etsy form must not drop them.
        base = {"title": "Tee", "direct_category_ids": {"etsy": "482"}, "etsy_specifics": {}}
        base[contract.KEY] = contract.capture(base, {"etsy": self._etsy_form()}, ["etsy"])
        generated = {**base, "etsy_specifics": {"styles": ["Boho", "Retro"], "whoMade": "I did",
                                                "madeUpKey": "Dropped"}}
        contract.constrain_generated(generated, base)
        self.assertEqual(generated["etsy_specifics"]["styles"], ["Boho", "Retro"])
        self.assertEqual(generated["etsy_specifics"]["whoMade"], "I did")
        self.assertNotIn("madeUpKey", generated["etsy_specifics"])

    def test_etsy_constrain_generated_drops_only_the_tags_etsy_would_refuse(self):
        # One generated tag over Etsy's 20 characters must not delete every tag.
        tags_row = {"path": "etsy_specifics.tags", "label": "Tags", "multi": True,
                    "max_values": 13, "max_length": 20}
        base = {"title": "Tee", "direct_category_ids": {"etsy": "482"}, "etsy_specifics": {}}
        form = self._etsy_form()
        form["fields"].append(tags_row)
        base[contract.KEY] = contract.capture(base, {"etsy": form}, ["etsy"])
        generated = {**base, "etsy_specifics": {
            "tags": ["vintage tee", "speedway racing shirt tee", "90s", "Vintage Tee"]}}
        contract.constrain_generated(generated, base)
        self.assertEqual(generated["etsy_specifics"]["tags"], ["vintage tee", "90s"])

    def test_etsy_row_values_and_gaps_resolve_legacy_aliases_without_a_double_dot(self):
        form = self._etsy_form()
        listing = {
            "title": "Vintage Tee",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {
                "who_made": "someone_else",
                "what_is": "0",
                "category_specifics": {"Sleeve length": "Short sleeve"},
            },
        }
        listing[contract.KEY] = contract.capture(listing, {"etsy": form}, ["etsy"])
        rows = {contract.path_of(row): row for row in form["fields"]}
        self.assertIn("A finished product", [
            contract._etsy_canonical_value("etsy_specifics.whatIsIt", rows["etsy_specifics.whatIsIt"], value)
            or value
            for value in contract._row_values(listing, "etsy", "etsy_specifics.whatIsIt", rows)
        ])
        self.assertIn("someone_else", contract._row_values(listing, "etsy", "etsy_specifics.whoMade", rows))
        with patch("anteroom.services.user_settings.get_listing_field_defaults", return_value={}):
            gap_fields = {item["field"] for item in contract.gaps(listing, "etsy")}
        self.assertNotIn("etsy_specifics.whatIsIt", gap_fields)
        self.assertNotIn("etsy_specifics.whoMade", gap_fields)

    def test_etsy_properties_unavailable_marks_contract_unavailable_and_preserves_seed(self):
        base = {
            "title": "Vintage 90s Graphic Tee",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {"whoMade": "Another company or person"},
        }
        contracts = contract.capture(base, {"etsy": self._etsy_form(properties_unavailable=True)}, ["etsy"])
        self.assertEqual(contracts["etsy"], {"unavailable": True})
        base[contract.KEY] = contracts
        generated = {
            **base,
            "etsy_specifics": {
                "whoMade": "Another company or person",
                "category_specifics": {"Clothing style": "Casual", "Graphic": "Graphic Print"},
            },
        }
        contract.constrain_generated(generated, base)
        self.assertEqual(generated["etsy_specifics"], {"whoMade": "Another company or person"})

    def test_etsy_defaults_color_matching_and_eligibility_in_validation_and_preflight(self):
        from anteroom.services import direct_preflight
        from anteroom.services.validation import validate_listing

        listing = {
            "title": "Speedway Graphic Tee",
            "description": "Maroon cotton graphic tee.",
            "price": 20,
            "quantity": 1,
            "primaryColor": "Maroon",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {
                "whoMade": "Another company or person",
                "whatIsIt": "A finished product",
                "whenMade": "2020 - 2026 (Recently)",
            },
        }
        listing[contract.KEY] = contract.capture(listing, {"etsy": self._etsy_form()}, ["etsy"])
        # Maroon is not in Etsy's ["Red", "Blue", "Black"] choices — must not cause a false gap.
        with patch("anteroom.services.user_settings.get_listing_field_defaults", return_value={}):
            self.assertEqual(contract.gaps(listing, "etsy"), [])
        # Modern resale item is ineligible for Etsy: validate_listing must not emit blocking Etsy errors.
        ineligible = copy.deepcopy(listing)
        ineligible["etsy_specifics"] = {"whenMade": "2020 - 2026 (Recently)"}
        validation = validate_listing(ineligible, require_photos=False, selected_marketplaces=["etsy"])
        self.assertFalse(any(err["field"].startswith("etsy_specifics") for err in validation.errors), validation.errors)
        self.assertTrue(any(warn["field"] == "etsy_specifics.when_made" for warn in validation.warnings))
        # Direct preflight for ineligible item reports only the eligibility notice, not missing form rows.
        ineligible["form"] = {"unresolved": [{"field": "etsy:Color", "value": ""}]}
        preflight_ineligible = direct_preflight.gaps(ineligible, "etsy")
        self.assertEqual([item["field"] for item in preflight_ineligible], ["etsy_specifics.when_made"])
        # Eligible vintage item with saved Settings defaults resolves whoMade/whatIsIt without gaps.
        vintage = copy.deepcopy(listing)
        vintage["etsy_specifics"] = {"whenMade": "1990s (Vintage)"}
        saved_defaults = {
            "etsy_specifics.whoMade": {"label": "Another company or person"},
            "etsy_specifics.whatIsIt": {"label": "A finished product"},
        }
        with patch("anteroom.services.user_settings.get_listing_field_defaults", return_value=saved_defaults):
            self.assertEqual(contract.gaps(vintage, "etsy"), [])
        # Eligible vintage item without defaults deduplicates who_made / whoMade in direct_preflight.
        with patch("anteroom.services.user_settings.get_listing_field_defaults", return_value={}):
            preflight_vintage = direct_preflight.gaps(vintage, "etsy")
        vintage["form"] = ineligible["form"]
        self.assertTrue(any(item["field"] == "etsy_specifics.category_specifics.Color" and item["required"]
                            for item in direct_preflight.gaps(vintage, "etsy")))
        who_gaps = [item for item in preflight_vintage if item["field"] in {"etsy_specifics.who_made", "etsy_specifics.whoMade"}]
        self.assertEqual(len(who_gaps), 1)
