"""Direct List checks that leave Send to Vendoo on its own categories and fields."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from anteroom.services.chrome_catalog import (
    apply_direct_ids,
    keep_direct_categories,
)
from anteroom.services.chrome_listing import (
    depop_requirements,
    mercari_requirements,
    poshmark_color_name,
    poshmark_requirements,
)
from anteroom.services.direct_preflight import Context
from anteroom.services.ebay_listings import requirements as ebay_requirements
from anteroom.services.etsy_listings import requirements as etsy_requirements




class ChromePreflightTest(unittest.TestCase):
    def test_depop_explicitly_cleared_clothing_size_blocks_list_despite_general_size(self):
        listing = {"size": "0", "direct_category_ids": {"depop": "womenswear_jeans"},
                   "depop_specifics": {"size": "", "nativeSizeId": "", "parcelSize": "Large"},
                   "seller_fields": ["depop_specifics.size", "depop_specifics.nativeSizeId"]}
        found = depop_requirements(listing, Context())
        size = next(item for item in found if item["field"] == "depop_specifics.size")
        self.assertTrue(size["blocking"])
        self.assertIn("clothing size", size["message"])
        self.assertNotIn("parcelSize", size["field"])
        del listing["depop_specifics"]["size"]
        self.assertTrue(any(item["field"] == "depop_specifics.size" and item["blocking"]
                            for item in depop_requirements(listing, Context())))
        listing["_native_forms"] = {"depop": {"fields": [{"path": "depop_specifics.nativeSizeId"}]}}
        self.assertTrue(any(item["field"] == "depop_specifics.nativeSizeId" and item["blocking"]
                            for item in depop_requirements(listing, Context())))
        del listing["depop_specifics"]["nativeSizeId"]
        self.assertFalse(any("clothing size" in item["message"]
                             for item in depop_requirements(listing, Context())))
        # A category whose native form has no Size row does not need one.
        listing["_native_forms"]["depop"]["fields"] = []
        catalog = {"categories": [{"id": "womenswear_jeans", "fields": [{"id": "quantity"}]}]}
        with patch("anteroom.services.depop_form.catalog", return_value=catalog):
            listing["depop_specifics"]["size"] = ""
            found = depop_requirements(listing, Context())
            self.assertFalse(any(item["field"] in {"depop_specifics.size", "depop_specifics.nativeSizeId"}
                                 or "clothing size" in item["message"] for item in found))

    def test_missing_categories_block_every_direct_marketplace(self):
        from anteroom.services.direct_preflight import blocking, gaps

        listing = {"title": "Vintage dress pants", "description": "Vintage dress pants", "price": 20,
                   "etsy_specifics": {"who_made": "Someone else", "what_is": "A finished product",
                                      "when_made": "Before 2007 (Vintage)"}}
        for market in ("ebay", "etsy", "poshmark", "mercari", "depop"):
            with self.subTest(market=market):
                found = blocking(gaps(listing, market, Context()))
                self.assertTrue(any("categor" in item["field"].lower() for item in found), found)

    def test_a_poshmark_breadcrumb_without_a_selected_category_is_incomplete(self):
        listing = {"marketplace_category_objects": {"poshmark": {"path": "Women > Pants"}}}
        self.assertTrue(any(item["field"] == "direct_category_ids.poshmark" and item["blocking"]
                            for item in poshmark_requirements(listing, Context())))

    def test_depop_worldwide_shipping_requires_a_native_fee_and_accepts_free_shipping(self):
        for price, valid in [(0, True), ("15.25", True), ("", False), (-1, False), (100, False), ("1.111", False)]:
            listing = {"direct_category_ids": {"depop": "menswear_tshirts"}, "depop_specifics": {
                "parcelSize": "Medium", "worldwideShipping": {"enabled": True, "price": price}}}
            fields = {row["field"] for row in depop_requirements(listing, Context())}
            self.assertEqual("depop_specifics.worldwideShipping.price" not in fields, valid)

    def test_poshmark_warns_about_unsupported_colors(self):
        gaps = poshmark_requirements({
            "title": "Tee", "description": "Soft cotton", "price": "18.00", "quantity": 2,
            "primaryColor": "Grey", "secondaryColor": "Lilac",
            "marketplace_category_ids": {"poshmark": "abc"},
        }, Context())
        by_message = {gap["message"]: gap["blocking"] for gap in gaps}
        self.assertFalse(any(gap["field"] == "price" for gap in gaps))
        self.assertNotIn("Poshmark lists a quantity of 1.", by_message)
        dropped = next(message for message in by_message if "left off" in message)
        self.assertIn("Lilac", dropped)
        self.assertNotIn("Grey", dropped)
        self.assertIs(by_message[dropped], False)
        self.assertEqual(poshmark_color_name("Beige"), "Tan")

    def test_a_missing_parcel_or_a_parent_category_holds_list_off(self):
        depop = depop_requirements({"direct_category_ids": {"depop": "menswear_tshirts"}}, Context())
        missing = next(gap for gap in depop if gap["field"] == "depop_specifics.parcelSize")
        self.assertTrue(missing["blocking"])
        self.assertIn("Medium (Under 1lb)", missing["message"])
        self.assertEqual(missing["label"], "Package size")
        titled = depop_requirements({
            "depop_specifics": {"parcelSize": "Under 1lb"},
            "direct_category_ids": {"depop": "menswear_tshirts"},
        }, Context())
        self.assertTrue(any("does not offer" in gap["message"] and gap["blocking"] for gap in titled))
        known = depop_requirements({
            "depop_specifics": {"parcelSize": "Medium"},
            "direct_category_ids": {"depop": "menswear_tshirts"},
        }, Context())
        self.assertFalse(any("does not offer" in gap["message"] for gap in known))
        from anteroom.services.chrome_catalog import KNOWN_PARCEL_IDS
        from anteroom.services.depop_form import catalog as depop_catalog

        self.assertLessEqual(set(depop_catalog()["us_parcel_ids"].values()), KNOWN_PARCEL_IDS)
        for parcel_id in depop_catalog()["us_parcel_ids"].values():
            native_id = depop_requirements({
                "depop_specifics": {"parcelSize": parcel_id},
                "direct_category_ids": {"depop": "menswear_tshirts"},
            }, Context())
            self.assertFalse(any("does not offer" in gap["message"] for gap in native_id), parcel_id)
        regional = depop_requirements({
            "depop_specifics": {"parcelSize": "evri_small"},
            "direct_category_ids": {"depop": "menswear_tshirts"},
            "_native_forms": {"depop": {"fields": [{
                "path": "depop_specifics.parcelSize",
                "options": ["Small"],
                "option_values": {"Small": "evri_small"},
            }]}},
        }, Context())
        self.assertFalse(any("does not offer" in gap["message"] for gap in regional))
        mercari = mercari_requirements({
            "description": "Soft cotton",
            "direct_category_ids": {"mercari": "1885"},
        }, Context())
        self.assertTrue(any(gap["blocking"] and "subcategories" in gap["message"] for gap in mercari))

    def test_depop_parcel_errors_use_offered_labels_and_weight_limits_not_wire_ids(self):
        listing = {
            "direct_category_ids": {"depop": "menswear_tshirts"},
            "depop_specifics": {"parcelSize": "under_1lb"},
            "_native_forms": {"depop": {"fields": [{
                "path": "depop_specifics.parcelSize",
                "options": ["Large", "Extra large"],
                "option_values": {"Large": "medium", "Extra large": "large"},
                "option_help": {"Large": "Under 2lb", "Extra large": "Under 10lb"},
            }]}},
        }
        parcel = next(
            gap for gap in depop_requirements(listing, Context())
            if gap["field"] == "depop_specifics.parcelSize"
        )
        self.assertEqual(parcel["label"], "Package size")
        self.assertNotIn("under_1lb", parcel["message"])
        self.assertIn("Medium (Under 1lb)", parcel["message"])
        self.assertIn("Large (Under 2lb)", parcel["message"])
        self.assertIn("Extra large (Under 10lb)", parcel["message"])
        self.assertIn("Choose one Depop offers", parcel["message"])

        # No matching choice: ask for a valid one instead of guessing a replacement.
        listing["depop_specifics"]["parcelSize"] = "spaceship"
        parcel = next(
            gap for gap in depop_requirements(listing, Context())
            if gap["field"] == "depop_specifics.parcelSize"
        )
        self.assertNotIn("spaceship", parcel["message"])
        self.assertIn("does not offer the saved package size", parcel["message"])
        self.assertIn("Choose one Depop offers", parcel["message"])
        self.assertEqual(listing["depop_specifics"]["parcelSize"], "spaceship")

    def test_validation_and_snapshot_preserve_depop_native_parcel_ids(self):
        from anteroom.services.validation import normalize_listing_dropdowns, validate_listing

        for parcel_id in ("under_4oz", "small", "under_12oz", "under_1lb", "medium", "large"):
            listing = {
                "title": "Cotton Tee",
                "description": "Soft vintage cotton T-shirt.",
                "price": 24,
                "condition": "Pre-Owned - Good",
                "depop_specifics": {
                    "parcelSize": parcel_id,
                    "style": ["Casual"],
                    "occasion": ["Casual"],
                    "source": ["Preloved"],
                    "age": ["Modern"],
                },
            }
            normalize_listing_dropdowns(listing)
            self.assertEqual(listing["depop_specifics"]["parcelSize"], parcel_id)
            result = validate_listing(listing, 1, require_photos=True)
            self.assertFalse(
                any(issue["field"] == "depop_specifics.parcelSize" for issue in result.errors + result.warnings),
                parcel_id,
            )

    def test_mercari_needs_its_shipping_answers_before_list_everywhere_tries(self):
        listing = {"description": "Light wash jeans", "direct_category_ids": {"mercari": "1931"}, "form": {"overrides": {}}}
        blocking = {gap["field"] for gap in mercari_requirements(listing, Context()) if gap["blocking"]}
        self.assertIn("mercari_specifics.shipsFrom", blocking)
        self.assertIn("mercari_specifics.package.fitsShoebox", blocking)
        self.assertIn("mercari_specifics.package.pounds", blocking)
        self.assertIn("mercari_specifics.shippingClassId", blocking)

        complete = {**listing, "weight_oz": 8, "mercari_specifics": {
            "shipsFrom": "70125", "shippingClassId": "2550", "package": {"fitsShoebox": "no"}}}
        self.assertFalse([gap for gap in mercari_requirements(complete, Context()) if gap["blocking"]])

        # A saved carrier default is a label too; the extension matches it to this package's tier.
        saved_label = {**listing, "weight_oz": 8, "mercari_specifics": {
            "shipsFrom": "70125", "package": {"fitsShoebox": "yes"}},
            "form": {"overrides": {}, "mercari_shipping_label": {"id": "2550", "label": "USPS Ground Advantage"}}}
        self.assertFalse([gap for gap in mercari_requirements(saved_label, Context()) if gap["blocking"]])

        # Ship on your own uses the seller's own label and needs none of the prepaid answers.
        own_label = {"description": "Light wash jeans", "direct_category_ids": {"mercari": "1931"},
                     "form": {"overrides": {}},
                     "mercari_specifics": {"shipsFrom": "70125", "shippingMethod": "SOYO"}}
        self.assertFalse([gap for gap in mercari_requirements(own_label, Context()) if gap["blocking"]])

    def test_mercari_ignores_a_mirrored_size_table_and_checks_native_sizes_in_chrome(self):
        listing = {"description": "Graphic tee", "marketplace_category_ids": {"mercari": "1934"},
                   "form": {"sizes": [{"id": 4, "name": "M"}]}}
        self.assertFalse(any(gap["field"] == "size" for gap in mercari_requirements(listing, Context())))
        listing["form"]["aspects"] = {"1934_Size": 4}
        self.assertFalse(any(gap["field"] == "size" for gap in mercari_requirements(listing, Context())))
        listing["form"] = {"sizes": []}
        self.assertFalse(any(gap["field"] == "size" for gap in mercari_requirements(listing, Context())))

    def test_modern_resale_is_not_ready_for_etsy(self):
        listing = {"title": "Graphic tee", "etsy_specifics": {
            "who_made": "Another company or person", "what_is": "A finished product", "when_made": "2020 - 2026 (Recently)",
        }}
        gaps = etsy_requirements(listing, Context())
        self.assertTrue(any(gap["field"] == "etsy_specifics.when_made" and gap["blocking"] for gap in gaps))

    def test_a_cached_required_ebay_aspect_holds_list_off(self):
        rows = [{"name": "Sleeve Length", "required": True, "mode": "selection", "multi": False, "max_length": None,
                 "values": [{"label": "Short"}]}]
        listing = {"title": "Tee", "description": "Soft cotton tee", "price": "12", "quantity": 1,
                   "weight_oz": 8, "direct_category_ids": {"ebay": "15687"}}
        with patch("anteroom.services.category_fields.load_rows", return_value=rows):
            gaps = ebay_requirements(listing, Context())
        self.assertTrue(any(gap["field"].endswith("Sleeve Length") and gap["blocking"] for gap in gaps))

    def test_a_cached_required_etsy_property_holds_list_off(self):
        rows = [{"id": 1, "name": "Sleeve length", "required": True, "multi": False, "max_values": 1,
                 "values": [{"id": 2, "label": "Short"}]}]
        listing = {"title": "Tee", "description": "Soft cotton tee", "price": "12", "quantity": 1,
                   "etsy_specifics": {"who_made": "I did", "what_is": "A finished product", "when_made": "1990s (Vintage)"},
                   "direct_category_ids": {"etsy": "482"}, "marketplace_category_ids": {"etsy": "111"}}
        with patch("anteroom.services.category_fields.load_rows", return_value=rows):
            gaps = etsy_requirements(listing, Context())
        self.assertTrue(any("Sleeve length" in gap["message"] and gap["blocking"] for gap in gaps))
        self.assertEqual(listing["marketplace_category_ids"]["etsy"], "111")


DEPT = "01008c10d97b4e1245005764"
SHIRTS = "07008c10d97b4e1245005764"
TEES = "a" * 24


class ChromeCatalogTest(unittest.TestCase):
    def test_chrome_ids_are_remembered_beside_vendoos(self):
        listing = {"marketplace_category_ids": {"poshmark": "stale", "depop": "old_leaf"}}
        self.assertTrue(apply_direct_ids(listing, {
            "poshmark": f"{DEPT}/{SHIRTS}/{TEES}", "depop": "menswear_tshirts",
        }))
        self.assertEqual(listing["marketplace_category_ids"], {"poshmark": "stale", "depop": "old_leaf"})
        self.assertEqual(listing["direct_category_ids"]["depop"], "menswear_tshirts")

    def test_an_editor_save_keeps_a_resolved_category(self):
        previous = {"direct_category_ids": {"ebay": "111", "poshmark": f"{DEPT}/{SHIRTS}/{TEES}"}, "title": "Tee"}
        incoming = {"direct_category_ids": {"ebay": "111"}, "title": "Tee"}
        keep_direct_categories(previous, incoming)
        self.assertEqual(incoming["direct_category_ids"]["poshmark"], f"{DEPT}/{SHIRTS}/{TEES}")
        self.assertEqual(incoming["direct_category_ids"]["ebay"], "111")


class MercariParentCategoryTest(unittest.TestCase):
    """Mercari lists a parent category with no size, so List holds it off."""

    def _gaps(self, **listing):
        listing.setdefault("mercari_specifics", {
            "shipsFrom": "70125", "shippingClassId": "2550", "package": {"fitsShoebox": "no", "pounds": 1},
        })
        return mercari_requirements({"description": "Windbreaker", **listing}, Context())

    def test_a_stored_parent_id_is_refused_and_its_subcategories_named(self):
        gaps = self._gaps(direct_category_ids={"mercari": "1881"})
        self.assertTrue(any(gap["blocking"] and "Boys 0-24 mos, Boys 2T-5T, Boys (4+)" in gap["message"] for gap in gaps), gaps)

    def test_vendoos_mercari_category_is_not_the_tabs(self):
        for listing in ({"marketplace_category_ids": {"mercari": "1931"},
                         "form": {"overrides": {"categoryV2": {"id": "1931", "isLeaf": True}}}},
                        {"marketplace_categories": {"mercari": "Kids > Boys coats & jackets > Boys (4+)"}}):
            gaps = self._gaps(**listing)
            self.assertTrue(any(gap["field"] == "direct_category_ids.mercari" and gap["message"] == "Mercari needs a category."
                                for gap in gaps), listing)

    def test_a_sized_leaf_no_longer_needs_vendoos_size_list(self):
        leaf = {"size": "XL (18/20)", "direct_category_ids": {"mercari": "1931"}}
        unread = self._gaps(**leaf, form={"overrides": {}})
        self.assertFalse(any(gap["blocking"] and gap["field"] == "mercari_specifics.size" for gap in unread))
        self.assertEqual(self._gaps(**leaf, form={"overrides": {}, "sizes": [{"id": 168}]}), [])
        self.assertEqual(self._gaps(direct_category_ids={"mercari": "1931"}, form={"overrides": {}}), [])


class DepopParcelGenerationTest(unittest.TestCase):
    def test_persist_generated_listing_keeps_depop_parcel_size_with_native_forms(self):
        import json

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from anteroom.database import Base
        from anteroom.repositories.queries import ConversationRepo
        from anteroom.services import depop_form, listing_generate, listing_persistence, native_contract

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            for extra in ({"depop_specifics": {"source": ["preloved"]}}, {}):
                conv = ConversationRepo(db).create(title="Tee")
                seed = {"direct_category_ids": {"depop": "menswear_tshirts"}}
                seed[native_contract.KEY] = native_contract.capture(seed, {"depop": depop_form.form(seed)}, ["depop"])
                listing_persistence.save_revision(db, conv.id, seed, source="native_schema")
                generated = {
                    "title": "Hind Performance S Vintage Tee",
                    "description": "Vintage tee.",
                    "brand": "Hind Performance",
                    "condition": "Good",
                    "size": "S",
                    "weight_oz": 8,
                    "price": 18,
                    "direct_category_ids": {"depop": "menswear_tshirts"},
                    **extra,
                }
                saved = listing_generate.persist_generated_listing(
                    db, conv.id, json.dumps(generated), provider_name="test", model_name="test", parsed=generated,
                )
                self.assertIsNotNone(saved)
                self.assertEqual((saved.get("depop_specifics") or {}).get("parcelSize"), "Small")
        finally:
            db.close()
            engine.dispose()
