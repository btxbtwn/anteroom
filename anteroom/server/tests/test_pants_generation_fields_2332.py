"""Regression tests for #2332: pants drafts never carry shirt-only fields."""
from __future__ import annotations

import json
import re

import pytest
from sqlalchemy.orm import sessionmaker

from anteroom.repositories.queries import ConversationRepo
from anteroom.services import listing_generate, native_contract
from anteroom.services.ebay_fields import (
    ebay_optional_blank,
    ebay_optional_raw,
    ensure_ebay_category_optionals,
)
from anteroom.services.garment_fields import apply_category_field_guard, is_bottoms_listing
from anteroom.services.validation import normalize_listing_dropdowns, validate_listing

TOP_ONLY = {"neckline", "sleevelength", "sleevetype", "collarstyle"}


def _fold(key: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key or "").casefold())


def _top_keys(block: dict) -> set[str]:
    found = {_fold(key) for key in block if _fold(key) in TOP_ONLY}
    nested = block.get("category_specifics")
    if isinstance(nested, dict):
        found |= {_fold(key) for key in nested if _fold(key) in TOP_ONLY}
    return found


def _pants_draft() -> dict:
    return {
        "title": "Jules & Leopold PS Pull-On Pants Black",
        "description": (
            "Soft pull-on knit pants.\n\n"
            "Measurements: Waist: 15\"; Inseam: 28\""
        ),
        "price": 28,
        "brand": "Jules & Leopold",
        "size": "PS",
        "weight_lb": 0,
        "weight_oz": 10,
        "package_dimensions_in": "13x10x3",
        "department": "Women",
        "condition": "Pre-Owned - Good",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Pants",
        "ebay_specifics": {
            "type": "",
            "department": "Women",
            "sizeType": "Petites",
            "size": "PS",
            "brand": "Jules & Leopold",
            "neckline": "Crew Neck",
            "sleeveLength": "Short Sleeve",
            "category_specifics": {
                "sleeveType": "Set-In",
                "closure": "Pull-On",
            },
        },
        "etsy_specifics": {
            "who_made": "Another company or person",
            "what_is": "A finished product",
            "when_made": "2020 - 2026 (Recently)",
            "category_specifics": {
                "Neckline": "Crew",
                "Sleeve length": "Short sleeve",
                "Closure": "Pull-on",
            },
        },
    }


def test_normalize_pants_draft_drops_top_fields_and_sets_ebay_type():
    listing = _pants_draft()

    assert normalize_listing_dropdowns(listing) is True

    ebay = listing["ebay_specifics"]
    etsy = listing["etsy_specifics"]
    assert ebay["type"] == "Pants"
    assert "category_specifics" not in ebay
    assert _top_keys(ebay) == set()
    # Bottom fields and shared optionals survive.
    assert ebay["closure"] == "Pull-On"
    assert {key.casefold(): value for key, value in etsy["category_specifics"].items()} == {"closure": "Pull-on"}
    assert _top_keys(etsy) == set()


@pytest.mark.parametrize("nested_type", ["Jeggings", "Capris"])
def test_nested_ebay_type_survives_guard_and_normalization(nested_type):
    listing = _pants_draft()
    listing["ebay_specifics"] = {
        "type": "",
        "category_specifics": {"Type": nested_type},
    }

    normalize_listing_dropdowns(listing)
    assert ebay_optional_raw(listing["ebay_specifics"], "type") == nested_type

    ensured = _pants_draft()
    ensured["ebay_specifics"] = {
        "type": "",
        "category_specifics": {"Type": nested_type},
    }
    ensure_ebay_category_optionals(ensured)
    assert ebay_optional_raw(ensured["ebay_specifics"], "type") == nested_type


def test_validate_pants_draft_keeps_nested_ebay_type():
    listing = _pants_draft()
    listing["ebay_specifics"] = {
        "type": "",
        "category_specifics": {"Type": "Jeggings"},
    }

    validate_listing(listing, 1, require_photos=False, selected_marketplaces=["ebay"])

    assert ebay_optional_raw(listing["ebay_specifics"], "type") == "Jeggings"


def test_ensure_ebay_category_optionals_does_not_infer_shirt_fields_on_pants():
    listing = {
        "title": "Jules & Leopold PS Pull-On Pants Black",
        "description": "Pull-on knit pants with pockets; shown with a short sleeve tee.",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Pants",
        "department": "Women",
        "ebay_specifics": {
            "department": "Women",
            "type": "",
            "neckline": "Crew Neck",
            "sleeveLength": "Short Sleeve",
            "sleeveType": "Set-In",
        },
    }

    assert ensure_ebay_category_optionals(listing) is True

    ebay = listing["ebay_specifics"]
    assert ebay["type"] == "Pants"
    assert _top_keys(ebay) == set()
    assert ebay["handmade"] == "No"


def test_ensure_ebay_category_optionals_still_fills_a_top():
    listing = {
        "title": "Notations XL Floral Blouse Black",
        "description": "Short sleeve crew neck blouse.",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
        "department": "Women",
        "ebay_specifics": {"department": "Women", "type": "Blouse"},
    }

    ensure_ebay_category_optionals(listing)

    ebay = listing["ebay_specifics"]
    assert ebay["neckline"] == "Crew Neck"
    assert ebay["sleeveLength"] == "Short Sleeve"
    assert ebay["type"] == "Blouse"


@pytest.mark.parametrize(
    ("title", "category_path"),
    [
        ("Women's Top with Cargo Pockets", ""),
        ("Women's Button-Up Shirt in Khaki", "Clothing, Shoes & Accessories > Women > Women's Clothing"),
        ("Women's Corduroy Shirt", "Clothing, Shoes & Accessories > Women > Women's Clothing"),
        ("Women's Capri Top", "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops"),
        (
            "Sleepwear Set",
            "Clothing, Shoes & Accessories > Women > Women's Clothing > "
            "Sleepwear & Robes > Tops & Bottoms",
        ),
        (
            "Pants Suit",
            "Clothing, Shoes & Accessories > Women > Women's Clothing > "
            "Suits & Blazers > Pants Suits",
        ),
    ],
)
def test_tops_and_ambiguous_categories_keep_top_fields(title, category_path):
    listing = {
        "title": title,
        "description": "Soft knit top.",
        "department": "Women",
        "ebay_specifics": {
            "type": "Blouse",
            "department": "Women",
            "neckline": "Crew Neck",
            "sleeveLength": "Short Sleeve",
            "collarStyle": "Collarless",
        },
    }
    if category_path:
        listing["category_path"] = category_path

    assert is_bottoms_listing(listing) is False
    assert apply_category_field_guard(listing) is False
    normalize_listing_dropdowns(listing)

    ebay = listing["ebay_specifics"]
    assert ebay["type"] == "Blouse"
    assert ebay["neckline"] == "Crew Neck"
    assert ebay["sleeveLength"] == "Short Sleeve"
    assert ebay["collarStyle"] == "Collarless"


def test_category_names_bottom_even_when_title_names_top():
    listing = {
        "title": "Women's Top with Cargo Pockets",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Pants",
        "ebay_specifics": {
            "type": "",
            "neckline": "Crew Neck",
            "sleeveLength": "Short Sleeve",
        },
    }

    normalize_listing_dropdowns(listing)

    assert listing["ebay_specifics"]["type"] == "Pants"
    assert _top_keys(listing["ebay_specifics"]) == set()


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        ("Pants", "Pants"),
        ("Jeans", "Jeans"),
        ("Shorts", "Shorts"),
        ("Skirts", "Skirt"),
    ],
)
def test_pants_draft_ebay_type_follows_the_known_category(category, expected):
    listing = _pants_draft()
    listing["category_path"] = f"Clothing, Shoes & Accessories > Women > Women's Clothing > {category}"
    listing["title"] = f"Jules & Leopold PS {category}"

    normalize_listing_dropdowns(listing)

    assert listing["ebay_specifics"]["type"] == expected


def test_ebay_type_comes_from_category_not_title():
    listing = _pants_draft()
    listing["category_path"] = "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans"
    listing["title"] = "Levi's 501 Straight Leg Pants Blue"
    listing["ebay_specifics"]["type"] = ""

    normalize_listing_dropdowns(listing)

    assert listing["ebay_specifics"]["type"] == "Jeans"


def _ebay_type_contract(options: list[str]) -> dict:
    return {
        "ebay": {
            "category_id": "11483",
            "page_labels": True,
            "fields": [{
                "path": "ebay_specifics.Type",
                "label": "Type",
                "input_type": "select",
                "selection_only": True,
                "category_specific": True,
                "options": list(options),
                "option_values": {option: option for option in options},
            }],
            "inputs": {},
        },
    }


def test_constrain_generated_uses_category_type_when_form_allows_it():
    listing = {
        "title": "Levi's 501 Straight Leg Pants Blue",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
        "ebay_specifics": {},
    }
    seed = {
        "title": listing["title"],
        "category_path": listing["category_path"],
        "_native_forms": _ebay_type_contract(["Jeans"]),
    }

    native_contract.constrain_generated(listing, seed)

    assert ebay_optional_raw(listing["ebay_specifics"], "type") == "Jeans"


def test_constrain_generated_keeps_nested_ebay_type_offered_by_captured_form():
    listing = {
        "title": "Levi's 501 Straight Leg Jeans Blue",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
        "ebay_specifics": {"category_specifics": {"Type": "Jeggings"}},
    }
    seed = {
        "title": listing["title"],
        "category_path": listing["category_path"],
        "_native_forms": _ebay_type_contract(["Jeggings", "Pants"]),
    }

    native_contract.constrain_generated(listing, seed)

    assert ebay_optional_raw(listing["ebay_specifics"], "type") == "Jeggings"


def test_validate_with_native_form_flattens_nested_ebay_type():
    listing = _pants_draft()
    listing["ebay_specifics"] = {"category_specifics": {"Type": "Jeggings"}}
    listing["_native_forms"] = _ebay_type_contract(["Jeggings", "Pants"])

    validate_listing(listing, 1, require_photos=False, selected_marketplaces=["ebay"])

    assert "category_specifics" not in listing["ebay_specifics"]
    assert ebay_optional_raw(listing["ebay_specifics"], "type") == "Jeggings"


def test_constrain_generated_does_not_write_a_type_the_form_rejects():
    listing = {
        "title": "Jules & Leopold PS Pull-On Pants Black",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Pants",
        "ebay_specifics": {},
    }
    seed = {
        "title": listing["title"],
        "category_path": listing["category_path"],
        "_native_forms": _ebay_type_contract(["Jeans"]),
    }

    native_contract.constrain_generated(listing, seed)

    assert ebay_optional_blank(ebay_optional_raw(listing["ebay_specifics"], "type"))


def test_constrain_generated_preserves_seller_locked_top_field_on_pants():
    listing = _pants_draft()
    listing["ebay_specifics"]["neckline"] = "Crew Neck"
    listing["seller_fields"] = ["ebay_specifics.neckline"]
    seed = {
        "title": listing["title"],
        "category_path": listing["category_path"],
        "ebay_specifics": {"neckline": "Crew Neck"},
        "seller_fields": ["ebay_specifics.neckline"],
    }

    native_contract.constrain_generated(listing, seed)

    ebay = listing["ebay_specifics"]
    assert ebay["neckline"] == "Crew Neck"
    assert "ebay_specifics.neckline" in listing["seller_fields"]
    assert "sleeveLength" not in ebay
    assert ebay["type"] == "Pants"


def test_validate_pants_draft_has_no_top_field_warnings_and_type_is_filled():
    listing = _pants_draft()
    listing["etsy_specifics"] = {
        "who_made": "Another company or person",
        "what_is": "A finished product",
        "when_made": "2020 - 2026 (Recently)",
        "category_specifics": {"Neckline": "Crew", "Sleeve length": "Short sleeve"},
    }

    result = validate_listing(
        listing, 1, require_photos=False, selected_marketplaces=["ebay"],
    )

    assert listing["ebay_specifics"]["type"] == "Pants"
    assert _top_keys(listing["ebay_specifics"]) == set()
    assert _top_keys(listing["etsy_specifics"]) == set()
    top_fields = {
        "ebay_specifics.neckline",
        "ebay_specifics.sleeveLength",
        "ebay_specifics.sleeveType",
        "etsy_specifics.neckline",
        "etsy_specifics.sleeveLength",
    }
    issues = {item["field"] for item in [*result.errors, *result.warnings]}
    assert not any(field in top_fields for field in issues)


def test_constrain_generated_without_native_forms_drops_pants_top_fields():
    listing = _pants_draft()
    # No captured forms, like a hosted or copied draft.
    native_contract.constrain_generated(listing, {})

    assert listing["ebay_specifics"]["type"] == "Pants"
    assert _top_keys(listing["ebay_specifics"]) == set()
    assert _top_keys(listing["etsy_specifics"]) == set()


def test_persist_generated_pants_draft_drops_top_fields_and_fills_type(migrated_engine):
    db = sessionmaker(bind=migrated_engine)()
    try:
        conv = ConversationRepo(db).create(title="Jules & Leopold Pants")
        generated = _pants_draft()
        saved = listing_generate.persist_generated_listing(
            db, conv.id, json.dumps(generated), provider_name="test", model_name="test", parsed=generated,
        )
        assert saved is not None
        ebay = saved["ebay_specifics"]
        etsy = saved["etsy_specifics"]
        assert ebay["type"] == "Pants"
        assert _top_keys(ebay) == set()
        assert _top_keys(etsy) == set()
        assert {key.casefold(): value for key, value in etsy["category_specifics"].items()} == {"closure": "Pull-on"}
    finally:
        db.close()


def test_title_fallback_classifies_jeggings_as_bottoms():
    listing = {
        "title": "Women's Jeggings",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing",
        "department": "Women",
        "ebay_specifics": {
            "type": "",
            "department": "Women",
            "neckline": "Crew Neck",
            "sleeveLength": "Short Sleeve",
        },
        "etsy_specifics": {
            "category_specifics": {
                "Neckline": "Crew",
                "Sleeve length": "Short sleeve",
            },
        },
    }

    assert is_bottoms_listing(listing) is True

    normalize_listing_dropdowns(listing)

    assert listing["ebay_specifics"]["type"] == "Jeans"
    assert _top_keys(listing["ebay_specifics"]) == set()
    assert _top_keys(listing["etsy_specifics"]) == set()
