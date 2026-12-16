"""Regression tests for #2332: pants drafts never carry shirt-only fields."""
from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anteroom.database import Base, load_models
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import listing_generate, native_contract
from anteroom.services.ebay_fields import ensure_ebay_category_optionals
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


def _memory_db():
    load_models()
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def test_persist_generated_pants_draft_drops_top_fields_and_fills_type():
    engine, db = _memory_db()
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
        engine.dispose()
