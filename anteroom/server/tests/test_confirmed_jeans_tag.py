from __future__ import annotations

import unittest

from anteroom.services.listing_editor import prepared_listing
from anteroom.services.validation import validate_listing

JEANS_BASE = {
    "title": "Women's Jeans 12M",
    "description": "Soft cotton denim jeans.",
    "price": "24",
    "quantity": 1,
    "weight_oz": 8,
    "condition": "Pre-Owned - Good",
    "brand": "Abercrombie",
    "sizeType": "Regular",
    "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
    "direct_category_ids": {"ebay": "11554"},
    "depop_specifics": {"size": "12"},
    "ebay_specifics": {"size": "12", "sizeType": "Regular", "waistSize": "30", "inseam": "28"},
    "form": {"overrides": {"brand": "Abercrombie"}, "specifics": {"conditionDescription": "Pre-owned, washed, no stains."}},
}


class ConfirmedJeansTagValidationTest(unittest.TestCase):
    def test_confirmed_womens_jeans_tag_requires_matching_general_size_without_converting_untagged_letters(self):
        listing = {**JEANS_BASE, "_generation_size": {"value": "12", "source": "tag"}}

        def size_errors(general_size: str) -> list[str]:
            candidate = {**listing, "size": general_size}
            result = validate_listing(candidate, require_photos=False, selected_marketplaces=["ebay"])
            return [error["message"] for error in result.errors if error["field"] in {"size", "ebay_specifics.size"}]

        self.assertEqual(size_errors("12"), [])
        for wrong_size in ("L", "XS", "4", "10"):
            self.assertIn("General size must match the confirmed jeans tag size 12.", size_errors(wrong_size))
        listing["ebay_specifics"] = {"size": "12P", "sizeType": "Petites"}
        self.assertEqual(size_errors("12"), [])
        listing.pop("_generation_size")
        self.assertEqual(size_errors("L"), [])  # Without tag evidence, don't convert letters to numbers.
        listing["ebay_specifics"] = {"size": "12", "sizeType": "Regular", "waistSize": "30", "inseam": "28"}
        self.assertEqual(size_errors("10"), ["Sizes do not match across marketplaces: General is 10, eBay is 12."])

    def test_seller_size_correction_clears_a_misread_jeans_tag(self):
        stored = {**JEANS_BASE, "size": "12", "_generation_size": {"value": "12", "source": "tag"}}
        unchanged = prepared_listing(stored, {**stored, "title": "Women's Jeans Blue"})
        self.assertEqual(unchanged["_generation_size"], {"value": "12", "source": "tag"})

        corrected = prepared_listing(stored, {**stored, "size": "14"})
        self.assertNotIn("_generation_size", corrected)
        result = validate_listing(corrected, require_photos=False, selected_marketplaces=["ebay"])
        self.assertNotIn(
            "General size must match the confirmed jeans tag size 12.",
            [error["message"] for error in result.errors],
        )

    def test_seller_first_explicit_size_from_blank_clears_stale_jeans_tag(self):
        stored_blank = {**JEANS_BASE, "size": "", "_generation_size": {"value": "12", "source": "tag"}}
        title_only = prepared_listing(stored_blank, {**stored_blank, "title": "Women's Jeans Blue"})
        self.assertEqual(title_only["_generation_size"], {"value": "12", "source": "tag"})

        filled = prepared_listing(stored_blank, {**stored_blank, "size": "14"})
        self.assertNotIn("_generation_size", filled)
        result = validate_listing(filled, require_photos=False, selected_marketplaces=["ebay"])
        self.assertNotIn(
            "General size must match the confirmed jeans tag size 12.",
            [error["message"] for error in result.errors],
        )
