"""Regression tests for #2804: draft generation sizing, Depop parcel weight, brand matching, and copy/flaw cleanup."""

from __future__ import annotations

import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anteroom.database import Base, load_models
from anteroom.providers.photo_analysis import FLAW_REVIEW_RULES, PHOTO_ANALYSIS_SYSTEM
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import depop_form, listing_generate, listing_persistence, mercari_form, native_contract
from anteroom.services.listing_carryover import flaw_items, list_flaws_in_description


def _memory_db():
    load_models()
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def test_mens_bottoms_normalizes_with_capitalized_ebay_department_and_full_category_path():
    listing = {
        "title": "Lee 31 x 30 Classic Regular Fit Jeans Blue Denim Straight",
        "size": "31 x 30",
        "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Jeans",
        "ebay_specifics": {"Department": "Men", "Type": "Jeans"},
    }
    assert listing_generate.normalize_mens_bottoms_size(listing) is True
    assert listing["size"] == "31 x 30"
    assert listing["ebay_specifics"]["inseam"] == "30"


def test_mercari_match_size_id_handles_waist_inches_and_refuses_disjoint_kids_range():
    # Men's jeans (328) lists "31 in." (id "22"); bare waist "31" must match it.
    assert mercari_form.match_size_id({"size": "31", "mercari_specifics": {}}, "328") == "22"
    # Boys' polos (1934) lists "M (8)" (103), "L (10-12)" (104), "XL (14-16)" (105).
    # Tag "M(12/14)" has disjoint numeric range from "M (8)" so it must NOT match "103".
    assert mercari_form.match_size_id({"size": "M(12/14)", "mercari_specifics": {}}, "1934") != "103"


def test_follow_native_size_rows_populates_mercari_jeans_even_when_model_left_native_size_blank():
    seed = {
        "direct_category_ids": {"mercari": "328"},
        "size": "31",
    }
    seed[native_contract.KEY] = native_contract.capture(
        seed, {"mercari": mercari_form.form(seed)}, ["mercari"],
    )
    listing = {
        "size": "31",
        "_generation_size": {"value": "31", "source": "tag"},
        "direct_category_ids": {"mercari": "328"},
        "mercari_specifics": {"nativeSizeId": "", "brand": "Lee"},
    }
    listing_generate._follow_native_size_rows(listing, seed, "31")
    assert listing["mercari_specifics"]["nativeSizeId"] == "22"


def test_persist_generated_listing_weight_wins_over_model_depop_parcel_size():
    engine, db = _memory_db()
    try:
        conv = ConversationRepo(db).create(title="Lee Jeans")
        seed = {"direct_category_ids": {"depop": "menswear_jeans"}}
        seed[native_contract.KEY] = native_contract.capture(seed, {"depop": depop_form.form(seed)}, ["depop"])
        listing_persistence.save_revision(db, conv.id, seed, source="native_schema")
        generated = {
            "title": "Lee 31 x 30 Classic Regular Fit Jeans Blue Denim Straight",
            "description": "Classic denim jeans.\n\nMeasurements: Waist: 15\"; Inseam: 29.5\"",
            "brand": "Lee",
            "condition": "Pre-Owned - Good",
            "size": "31 x 30",
            "weight_lb": 1,
            "weight_oz": 8,
            "price": 28,
            "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Jeans",
            "direct_category_ids": {"depop": "menswear_jeans"},
            "ebay_specifics": {"Department": "Men", "Type": "Jeans"},
            "depop_specifics": {"parcelSize": "under_1lb", "source": ["preloved"]},
        }
        saved = listing_generate.persist_generated_listing(
            db, conv.id, json.dumps(generated), provider_name="test", model_name="test", parsed=generated,
        )
        assert saved is not None
        # 1 lb 8 oz = 24 oz -> Depop Large ("medium"), never the model's wrong "under_1lb".
        assert (saved.get("depop_specifics") or {}).get("parcelSize") in {"Large", "medium"}
    finally:
        db.close()
        engine.dispose()


def test_polo_by_ralph_lauren_resolves_on_mercari_and_depop():
    brand, no_brand = mercari_form.resolve_brand({"brand": "Polo by Ralph Lauren"})
    assert brand == "Polo Ralph Lauren"
    assert no_brand is False
    assert depop_form.listed_brand("Polo by Ralph Lauren") == "Polo Ralph Lauren"


def test_flaw_items_deduplicates_identical_bullets():
    desc = (
        "Classic striped polo.\n\n"
        "Flaws:\n"
        "- Small stain near the lower front\n"
        "- Small stain on the lower back\n"
        "- Small stain near the lower front.\n"
        "See photos for details.\n\n"
        "Measurements: Pit to pit: 18.5\"; Length: 28\""
    )
    assert flaw_items("Small stain near the lower front; Small stain on the lower back; small stain near the lower front") == [
        "Small stain near the lower front",
        "Small stain on the lower back",
    ]
    cleaned = list_flaws_in_description(desc)
    assert cleaned.count("Small stain near the lower front") == 1
    assert "Small stain on the lower back" in cleaned


def test_persist_generated_listing_replaces_see_photos_measurements_in_marketplace_descriptions():
    engine, db = _memory_db()
    try:
        conv = ConversationRepo(db).create(title="Larry Mahan Shirt")
        seed = {"direct_category_ids": {"poshmark": "01008c10d97b4e1245005764/07008c10d97b4e1245005764/30009813d97b4e3995005764"}}
        seed[native_contract.KEY] = native_contract.capture(
            seed, {"poshmark": {"fields": [
                {"path": "poshmark_specifics.title", "label": "Title", "input_type": "text"},
                {"path": "poshmark_specifics.description", "label": "Description", "input_type": "textarea"},
            ]}}, ["poshmark"],
        )
        listing_persistence.save_revision(db, conv.id, seed, source="native_schema")
        generated = {
            "title": "Larry Mahan XL Western Western Snap Shirt Grey Paisley Cotton",
            "description": (
                "Larry Mahan men's western snap shirt.\n\n"
                "Measurements: Pit to pit: 24\"; Length: 30.5\"; Sleeve: 24\""
            ),
            "brand": "Larry Mahan",
            "condition": "Pre-Owned - Good",
            "size": "XL",
            "weight_oz": 12,
            "price": 34,
            "poshmark_specifics": {
                "title": "Larry Mahan XL Western Western Snap Shirt Grey Paisley Cotton",
                "description": "Larry Mahan men's western snap shirt.\n\nMeasurements: See photos",
            },
        }
        saved = listing_generate.persist_generated_listing(
            db, conv.id, json.dumps(generated), provider_name="test", model_name="test", parsed=generated,
        )
        assert saved is not None
        assert saved["title"] == "Larry Mahan XL Western Snap Shirt Grey Paisley Cotton"
        assert saved["poshmark_specifics"]["title"] == "Larry Mahan XL Western Snap Shirt Grey Paisley Cotton"
        assert 'Pit to pit: 24"' in saved["poshmark_specifics"]["description"]
        assert "See photos" not in saved["poshmark_specifics"]["description"]
    finally:
        db.close()
        engine.dispose()


def test_title_deduplication_preserves_repeated_brand_names_and_drops_trailing_duplicates():
    wrangler = {
        "brand": "Wrangler",
        "title": "Wrangler M Western Snap Button-Down Shirt Burgundy Western",
        "description": "Classic western shirt.\n\nMeasurements: Pit to pit: 20\"",
    }
    listing_generate.apply_send_readiness_fixes(wrangler)
    assert wrangler["title"] == "Wrangler M Western Snap Button-Down Shirt Burgundy"

    miumiu = {
        "brand": "Miu Miu",
        "title": "Miu Miu S Vintage Wool Cardigan Black",
        "description": "Wool cardigan.\n\nMeasurements: Pit to pit: 18\"",
    }
    listing_generate.apply_send_readiness_fixes(miumiu)
    assert miumiu["title"] == "Miu Miu S Vintage Wool Cardigan Black"


def test_photo_analysis_prompt_covers_missing_buttons_handwritten_tags_and_multi_photo_flaws():
    combined = (PHOTO_ANALYSIS_SYSTEM + "\n" + FLAW_REVIEW_RULES).lower()
    assert "missing button" in combined
    assert "handwritten" in combined
    assert "close-up" in combined or "detail" in combined


def test_persist_generated_mens_jeans_populates_all_marketplace_sizes_and_depop_weight():
    engine, db = _memory_db()
    try:
        conv = ConversationRepo(db).create(title="Lee Jeans")
        seed = {
            "direct_category_ids": {"ebay": "11483", "mercari": "328", "depop": "menswear_jeans"},
        }
        ebay_form = {"fields": [
            {"path": "ebay_specifics.Size", "label": "Size", "selection_only": True, "required": True, "options": ["30", "31", "32"]},
            {"path": "ebay_specifics.Department", "label": "Department", "selection_only": True, "options": ["Men", "Women"]},
            {"path": "ebay_specifics.Type", "label": "Type", "options": ["Jeans"]},
            {"path": "ebay_specifics.Inseam", "label": "Inseam", "options": ["29 in", "30 in", "32 in"]},
        ]}
        seed[native_contract.KEY] = native_contract.capture(
            seed,
            {"ebay": ebay_form, "mercari": mercari_form.form(seed), "depop": depop_form.form(seed)},
            ["ebay", "mercari", "depop"],
        )
        listing_persistence.save_revision(db, conv.id, seed, source="native_schema")
        analysis = (
            "Photo analysis:\n"
            "- size: 31 x 30 (source: tag)\n"
            "- measurements: Waist: 15\"; Inseam: 29.5\"\n"
        )
        generated = {
            "title": "Lee 31 x 30 Classic Regular Fit Jeans Blue Denim Straight",
            "description": "Classic denim jeans.\n\nMeasurements: Waist: 15\"; Inseam: 29.5\"",
            "brand": "Lee",
            "condition": "Pre-Owned - Good",
            "size": "31 x 30",
            "weight_lb": 1,
            "weight_oz": 8,
            "price": 28,
            "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Jeans",
            "direct_category_ids": {"ebay": "11483", "mercari": "328", "depop": "menswear_jeans"},
            "ebay_specifics": {"Department": "Men", "Type": "Jeans", "Size": ""},
            "mercari_specifics": {"nativeSizeId": "", "brand": "Lee"},
            "depop_specifics": {"size": "", "parcelSize": "under_1lb", "source": ["preloved"]},
        }
        saved = listing_generate.persist_generated_listing(
            db, conv.id, json.dumps(generated), provider_name="test", model_name="test",
            parsed=generated, analysis=analysis,
        )
        assert saved is not None
        assert saved["size"] == "31 x 30"
        assert saved["ebay_specifics"]["Size"] == "31"
        assert saved["mercari_specifics"]["nativeSizeId"] == "22"
        assert saved["depop_specifics"]["size"] == '31"'
        assert saved["depop_specifics"]["parcelSize"] in {"Large", "medium"}
    finally:
        db.close()
        engine.dispose()


def test_weightless_depop_listing_keeps_native_parcel_id_and_category_suggestion():
    engine, db = _memory_db()
    try:
        # 1. Weightless listing with explicit native parcel ID "under_4oz" keeps it (never overwritten by Medium).
        conv1 = ConversationRepo(db).create(title="Light Scarf")
        seed1 = {"direct_category_ids": {"depop": "menswear_coats"}}
        seed1[native_contract.KEY] = native_contract.capture(seed1, {"depop": depop_form.form(seed1)}, ["depop"])
        listing_persistence.save_revision(db, conv1.id, seed1, source="native_schema")
        generated1 = {
            "title": "Silk Pocket Square",
            "description": "Lightweight silk square.",
            "brand": "Pendleton",
            "condition": "Pre-Owned - Good",
            "size": "One Size",
            "price": 20,
            "direct_category_ids": {"depop": "menswear_coats"},
            "depop_specifics": {"parcelSize": "under_4oz", "source": ["preloved"]},
        }
        saved1 = listing_generate.persist_generated_listing(
            db, conv1.id, json.dumps(generated1), provider_name="test", model_name="test", parsed=generated1,
        )
        assert saved1 is not None
        assert (saved1.get("depop_specifics") or {}).get("parcelSize") == "under_4oz"

        # 2. Weightless listing with blank parcelSize uses Depop's category Suggested tier instead of hardcoded Medium.
        conv2 = ConversationRepo(db).create(title="Women Jeans")
        seed2 = {"direct_category_ids": {"depop": "womenswear_jeans"}}
        depop_jeans_form = depop_form.form(seed2)
        for row in depop_jeans_form.get("fields") or []:
            if row.get("path") == "depop_specifics.parcelSize":
                row["option_groups"] = {"Large": "Suggested"}
        seed2[native_contract.KEY] = native_contract.capture(seed2, {"depop": depop_jeans_form}, ["depop"])
        listing_persistence.save_revision(db, conv2.id, seed2, source="native_schema")
        generated2 = {
            "title": "Levi's 28 Straight Jeans",
            "description": "Blue denim jeans.",
            "brand": "Levi's",
            "condition": "Pre-Owned - Good",
            "size": "28",
            "price": 32,
            "direct_category_ids": {"depop": "womenswear_jeans"},
            "depop_specifics": {"source": ["preloved"]},
        }
        saved2 = listing_generate.persist_generated_listing(
            db, conv2.id, json.dumps(generated2), provider_name="test", model_name="test", parsed=generated2,
        )
        assert saved2 is not None
        assert (saved2.get("depop_specifics") or {}).get("parcelSize") == "Large"
    finally:
        db.close()
        engine.dispose()


def test_for_chrome_materializes_resolved_polo_by_ralph_lauren_brand():
    from anteroom.services.native_marketplaces import _for_chrome

    snapshot = {
        "brand": "Polo by Ralph Lauren",
        "size": "M",
        "price": 18,
        "mercari_specifics": {},
        "depop_specifics": {},
    }
    mercari_payload = _for_chrome(snapshot, "mercari")
    assert mercari_payload["mercari_specifics"]["brand"] == "Polo Ralph Lauren"
    depop_payload = _for_chrome(snapshot, "depop")
    assert depop_payload["depop_specifics"]["brand"] == "Polo Ralph Lauren"

    # Explicit noBrand on Mercari or blank brand clear must be respected.
    cleared = {
        "brand": "Polo by Ralph Lauren",
        "mercari_specifics": {"noBrand": True},
        "depop_specifics": {"brand": ""},
    }
    assert "brand" not in _for_chrome(cleared, "mercari")["mercari_specifics"]
    assert _for_chrome(cleared, "depop")["depop_specifics"]["brand"] == ""
