"""Dress-shirt neck and numeric sizes across title, eBay, validation and cross-marketplace rules (#2663)."""
from __future__ import annotations

import copy
import json

import pytest
from sqlalchemy.orm import sessionmaker

from worker_sessions import worker_sessions

from anteroom.repositories.queries import ConversationRepo
from anteroom.services import listing_persistence, native_contract
from anteroom.services.ebay_fields import normalize_ebay_chest_size
from anteroom.services.listing_generate import (
    _replace_title_size,
    apply_send_readiness_fixes,
    dedupe_title_words,
    persist_generated_listing,
    sync_title_size,
)
from anteroom.services.validation import normalize_listing_dropdowns, validate_listing


def _listing(**overrides) -> dict:
    listing = {
        "title": "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt White Cotton",
        "description": (
            "Classic dress shirt.\n\n"
            "Flaws: none noted.\n\n"
            "Measurements: Pit to pit: 26\"; Length: 31\""
        ),
        "price": 32,
        "brand": "Tommy Hilfiger",
        "size": "16 1/2-34",
        "weight_lb": 0,
        "weight_oz": 9,
        "package_dimensions_in": "13x10x3",
        "department": "Men",
        "condition": "Pre-Owned - Good",
        "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > Dress Shirts",
        "ebay_specifics": {
            "Size": "16.5",
            "Department": "Men",
            "Type": "Button-Up",
            "Brand": "Tommy Hilfiger",
            "sizeType": "Regular",
            "season": "Summer",
        },
        "poshmark_specifics": {
            "originalPrice": 0,
            "inventoryRows": [{"sizeSetId": "", "sizeId": "Neck 16.5", "quantity": 1, "sku": ""}],
        },
        "mercari_specifics": {"nativeSizeId": "11"},
        "depop_specifics": {
            "size": "L",
            "source": "Preloved",
            "age": "Modern",
            "style": ["Casual"],
            "parcelSize": "Small",
            "occasion": ["Casual"],
        },
    }
    listing.update(overrides)
    return listing


def _size_mismatch_errors(result) -> list[dict[str, str]]:
    return [
        error for error in result.errors
        if error["field"] == "size" and "match" in error["message"].lower()
    ]


# --- Title normalization and generation --------------------------------------


def test_fractional_hyphenated_size_is_not_duplicated_in_title():
    title = "Tommy Hilfiger 16 1/2-34 1/2-34 Classic Dress Shirt White Cotton"
    assert dedupe_title_words(title, "Tommy Hilfiger") == (
        "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt White Cotton"
    )

    listing = {"title": title, "brand": "Tommy Hilfiger", "size": "16 1/2-34"}
    assert sync_title_size(listing) is True
    assert listing["title"] == "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt White Cotton"

    # Replacing a one-token model size with the full fractional tag size must
    # not keep the existing tail beside it.
    listing = {"title": "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt", "brand": "Tommy Hilfiger"}
    _replace_title_size(listing, "16", "16 1/2-34")
    assert listing["title"] == "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt"


def test_fractional_and_numeric_sizes_are_idempotent_in_readiness_fixes():
    for title, brand, size in (
        ("Tommy Hilfiger 16 1/2-34 1/2-34 Classic Dress Shirt White Cotton", "Tommy Hilfiger", "16 1/2-34"),
        ("Tommy Hilfiger 16 1/2-34 16 1/2-34 Classic Dress Shirt White Cotton", "Tommy Hilfiger", "16 1/2-34"),
        ("Juilliard 44 44 Classic Blazer Navy Wool", "Juilliard", "44"),
    ):
        listing = {"title": title, "brand": brand, "size": size, "price": 40}
        assert apply_send_readiness_fixes(listing) is True
        assert listing["title"].count(size) == 1, listing["title"]
        expected = "Classic Blazer Navy Wool" if size == "44" else "Classic Dress Shirt White Cotton"
        assert listing["title"] == f"{brand} {size} {expected}"
        before = listing["title"]
        apply_send_readiness_fixes(listing)
        assert listing["title"] == before


def test_generation_keeps_fractional_title_and_corrects_chest_size(migrated_engine):
    engine = migrated_engine
    with worker_sessions(engine):
        db = sessionmaker(bind=engine)()
        try:
            conv = ConversationRepo(db).create(title="Dress shirt")
            ConversationRepo(db).write_notes(conv.id, json.dumps({
                "size": "16 1/2-34",
                "garment": "top",
                "measurements": {"top": {"pitToPit": "26", "length": "31"}},
            }))
            saved = persist_generated_listing(db, conv.id, "", parsed={
                "title": "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt White Cotton",
                "description": "Classic dress shirt.",
                "brand": "Tommy Hilfiger",
                "size": "16",
                "price": 32,
                "condition": "Pre-Owned - Good",
                "department": "Men",
                "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > Dress Shirts",
                "ebay_specifics": {"Chest Size": "26 in", "Size": "16.5", "Brand": "Tommy Hilfiger",
                                   "Department": "Men", "Type": "Button-Up"},
            })
            assert saved is not None
            assert saved["size"] == "16 1/2-34"
            assert saved["title"] == "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt White Cotton"
            assert saved["description"].find("Pit to pit: 26") >= 0
            assert saved["ebay_specifics"]["Chest Size"] == "52 in"
        finally:
            db.close()


# --- eBay Chest Size ----------------------------------------------------------


def test_any_saved_revision_corrects_chest_size_before_storing(migrated_engine):
    engine = migrated_engine
    with worker_sessions(engine):
        db = sessionmaker(bind=engine)()
        try:
            conv = ConversationRepo(db).create(title="Dress shirt")
            revision = listing_persistence.save_revision(db, conv.id, _listing(
                ebay_specifics={"Chest Size": "26 in"},
            ), source="user_form")
            assert revision.listing_json["ebay_specifics"]["Chest Size"] == "52 in"
        finally:
            db.close()


def test_ebay_chest_size_doubles_pit_to_pit_and_omits_out_of_range():
    listing = _listing(ebay_specifics={"Chest Size": "26 in"})
    assert normalize_ebay_chest_size(listing) is True
    assert listing["ebay_specifics"]["Chest Size"] == "52 in"

    # Already full chest: keep it instead of doubling a second time.
    full = _listing(ebay_specifics={"Chest Size": "52 in"})
    assert normalize_ebay_chest_size(full) is False
    assert full["ebay_specifics"]["Chest Size"] == "52 in"

    # 10" flat -> 20", outside eBay's Chest Size dropdown range: omit it.
    too_small = _listing(
        description='Classic dress shirt.\n\nMeasurements: Pit to pit: 10"; Length: 25"',
        ebay_specifics={"Chest Size": "10 in"},
    )
    assert normalize_ebay_chest_size(too_small) is True
    assert "Chest Size" not in too_small["ebay_specifics"]

    readiness = _listing(ebay_specifics={"Chest Size": "26 in"})
    assert apply_send_readiness_fixes(readiness) is True
    assert readiness["ebay_specifics"]["Chest Size"] == "52 in"


def test_ebay_chest_size_respects_the_native_form_choices():
    listing = _listing(ebay_specifics={"Chest Size": "26 in"})
    listing[native_contract.KEY] = {"ebay": {"fields": [{
        "path": "ebay_specifics.Chest Size",
        "label": "Chest Size",
        "options": ["36 in", "48 in", "52 in"],
        "option_values": {"36 in": "36 in", "48 in": "48 in", "52 in": "52 in"},
    }]}}
    assert normalize_ebay_chest_size(listing) is True
    assert listing["ebay_specifics"]["Chest Size"] == "52 in"
    normalize_listing_dropdowns(listing)
    assert listing["ebay_specifics"]["Chest Size"] == "52 in"
    assert normalize_listing_dropdowns(listing) is False

    outside = _listing(
        description='Classic dress shirt.\n\nMeasurements: Pit to pit: 20"; Length: 31"',
        ebay_specifics={"Chest Size": "20 in"},
    )
    outside[native_contract.KEY] = {"ebay": {"fields": [{
        "path": "ebay_specifics.Chest Size",
        "label": "Chest Size",
        "options": ["36 in", "48 in", "52 in"],
    }]}}
    assert normalize_ebay_chest_size(outside) is True
    assert "Chest Size" not in outside["ebay_specifics"]


# --- Required marketplace sizes ----------------------------------------------


def test_chest_size_respects_seller_locks_and_existing_full_chest_choices():
    locked = _listing(
        seller_fields=["ebay_specifics.Chest Size"],
        ebay_specifics={"Chest Size": "48 in"},
    )
    assert normalize_ebay_chest_size(locked) is False
    assert locked["ebay_specifics"]["Chest Size"] == "48 in"

    explicit = _listing(ebay_specifics={"Chest Size": "48 in"})
    assert normalize_ebay_chest_size(explicit) is False
    assert explicit["ebay_specifics"]["Chest Size"] == "48 in"

    fractional = _listing(
        description='Classic dress shirt.\n\nMeasurements: Pit to pit: 26 1/2"; Length: 31"',
        ebay_specifics={"Chest Size": "52 in"},
    )
    assert normalize_ebay_chest_size(fractional) is False
    assert fractional["ebay_specifics"]["Chest Size"] == "52 in"

    absent = _listing(ebay_specifics={
        "Size": "16.5", "Department": "Men", "Type": "Button-Up", "Brand": "Tommy Hilfiger",
    })
    assert normalize_ebay_chest_size(absent) is True
    assert absent["ebay_specifics"]["Chest Size"] == "52 in"


def test_locked_chest_size_survives_save_and_generation(migrated_engine):
    engine = migrated_engine
    with worker_sessions(engine):
        db = sessionmaker(bind=engine)()
        try:
            conv = ConversationRepo(db).create(title="Dress shirt")
            saved = listing_persistence.save_revision(db, conv.id, _listing(
                seller_fields=["ebay_specifics.Chest Size"],
                ebay_specifics={"Chest Size": "48 in"},
            ), source="user_form")
            assert saved.listing_json["ebay_specifics"]["Chest Size"] == "48 in"

            locked = _listing(
                title="Tommy Hilfiger 16 1/2-34 Classic Dress Shirt White Cotton",
                description='Classic dress shirt.\n\nMeasurements: Pit to pit: 26 1/2"; Length: 31"',
                ebay_specifics={"Chest Size": "52 in", "Size": "16.5", "Brand": "Tommy Hilfiger",
                                "Department": "Men", "Type": "Button-Up"},
                seller_fields=["ebay_specifics.Chest Size"],
            )
            listing_persistence.save_revision(db, conv.id, locked, source="user_form")
            ConversationRepo(db).write_notes(conv.id, json.dumps({
                "size": "16 1/2-34", "garment": "top",
                "measurements": {"top": {"pitToPit": "26.5", "length": "31"}},
            }))
            generated = persist_generated_listing(db, conv.id, "", parsed={
                "title": "Tommy Hilfiger 16 1/2-34 Classic Dress Shirt White Cotton",
                "description": "Classic dress shirt.",
                "brand": "Tommy Hilfiger",
                "size": "16 1/2-34",
                "price": 32,
                "condition": "Pre-Owned - Good",
                "department": "Men",
                "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > Dress Shirts",
                "ebay_specifics": {"Chest Size": "26 in", "Size": "16.5", "Brand": "Tommy Hilfiger",
                                   "Department": "Men", "Type": "Button-Up"},
            })
            assert generated is not None
            assert generated["ebay_specifics"]["Chest Size"] == "52 in"
        finally:
            db.close()


def test_chest_size_parses_mixed_fraction_and_ignores_full_chest_labels():
    for written in ("26 1/2", "26-1/2"):
        fractional = _listing(
            description=f'Classic dress shirt.\n\nMeasurements: Pit to pit: {written}"; Length: 31"',
            ebay_specifics={"Chest Size": f"{written} in"},
        )
        fractional[native_contract.KEY] = {"ebay": {"fields": [{
            "path": "ebay_specifics.Chest Size", "label": "Chest Size",
            "options": ["52 in", "53 in"],
            "option_values": {"52 in": "52 in", "53 in": "53 in"},
        }]}}
        assert normalize_ebay_chest_size(fractional) is True
        assert fractional["ebay_specifics"]["Chest Size"] == "53 in"

    omitted = _listing(
        description='Classic dress shirt.\n\nMeasurements: Pit to pit: 15 1/2"; Length: 28"',
        ebay_specifics={"Chest Size": "15 1/2 in"},
    )
    assert normalize_ebay_chest_size(omitted) is True
    assert "Chest Size" not in omitted["ebay_specifics"]

    structured = _listing(
        description="Classic dress shirt.",
        ebay_specifics={"Chest Size": "26 1/2 in"},
        measurements={"top": {"pitToPit": "26 1/2"}},
    )
    structured[native_contract.KEY] = {"ebay": {"fields": [{
        "path": "ebay_specifics.Chest Size", "label": "Chest Size",
        "options": ["52 in", "53 in"],
    }]}}
    assert normalize_ebay_chest_size(structured) is True
    assert structured["ebay_specifics"]["Chest Size"] == "53 in"

    for label in ("Chest", "Bust"):
        full = _listing(
            description=f'Classic dress shirt.\n\nMeasurements: {label}: 52 in; Length: 31"',
            ebay_specifics={"Chest Size": "52 in"},
        )
        assert normalize_ebay_chest_size(full) is False
        assert full["ebay_specifics"]["Chest Size"] == "52 in"

    width = _listing(
        description='Classic dress shirt.\n\nMeasurements: Chest Width: 26"; Length: 31"',
        ebay_specifics={"Chest Size": "26 in"},
    )
    assert normalize_ebay_chest_size(width) is True
    assert width["ebay_specifics"]["Chest Size"] == "52 in"


@pytest.mark.parametrize("general_size,title", [
    pytest.param("16 1/2-34", "Tommy Hilfiger 16.5 34 Classic Dress Shirt White Cotton", id="16 1/2-34-Tommy Hilfiger 16.5 34 Classic Dress Shirt White Cotton-16.5"),
    pytest.param("44", "Juilliard 44 Classic Dress Shirt Navy Cotton", id="44-Juilliard 44 Classic Dress Shirt Navy Cotton-44"),
])
def test_blank_required_marketplace_sizes_block_send(general_size, title):
    listing = _listing(
        title=title,
        size=general_size,
        ebay_specifics={"Size": "", "Department": "Men", "Type": "Button-Up", "Brand": "Tommy Hilfiger"},
        poshmark_specifics={"inventoryRows": []},
        mercari_specifics={"nativeSizeId": ""},
        depop_specifics={"size": ""},
    )
    result = validate_listing(listing, 1, selected_marketplaces=["ebay", "poshmark", "mercari", "depop"])

    assert not result.can_send
    fields = {error["field"] for error in result.errors}
    assert {"ebay_specifics.Size", "poshmark_specifics.inventoryRows",
            "mercari_specifics.nativeSizeId", "depop_specifics.size"} <= fields


def test_required_size_fields_only_apply_to_selected_marketplaces():
    listing = _listing(
        ebay_specifics={"Size": "16.5", "Department": "Men", "Type": "Button-Up", "Brand": "Tommy Hilfiger"},
        depop_specifics={"size": ""},
    )
    result = validate_listing(copy.deepcopy(listing), 1, selected_marketplaces=["ebay"])
    assert result.can_send, result.errors
    assert not any(error["field"] == "depop_specifics.size" for error in result.errors)


def test_required_size_validation_interacts_with_native_forms_and_unrelated_forms():
    native = _listing(depop_specifics={"size": "", "source": "Preloved", "age": "Modern",
                                       "style": ["Casual"], "parcelSize": "Small", "occasion": ["Casual"]})
    form = {"category_id": "menswear_tops", "fields": [{
        "path": "depop_specifics.size", "label": "Size", "required": True,
        "selection_only": True, "options": ["S", "M", "L"], "category_specific": True,
    }]}
    native[native_contract.KEY] = native_contract.capture(native, {"depop": form}, ["depop"])
    result = validate_listing(native, 1, selected_marketplaces=["depop"])
    assert not result.can_send
    assert any(error["field"] == "depop_specifics.size" for error in result.errors)

    # A captured form without a size row is not a reason to require one.
    unrelated = _listing(depop_specifics={})
    unrelated[native_contract.KEY] = {"depop": {"fields": [{
        "path": "depop_specifics.source", "label": "Source", "required": False, "options": ["Preloved"],
    }]}}
    result = validate_listing(unrelated, 1, selected_marketplaces=["depop"])
    assert not any(error["field"] == "depop_specifics.size" for error in result.errors)


def test_legacy_shared_general_size_passes_required_size_checks():
    poshmark = _listing(
        title="Tommy Hilfiger M Classic Dress Shirt White Cotton",
        size="M",
        poshmark_specifics={"originalPrice": 0},
    )
    result = validate_listing(poshmark, 1, selected_marketplaces=["poshmark"])
    assert result.can_send, result.errors

    depop = _listing(
        title="Tommy Hilfiger M Classic Dress Shirt White Cotton",
        size="M",
        depop_specifics={"source": "Preloved", "age": "Modern", "style": ["Casual"],
                         "parcelSize": "Small", "occasion": ["Casual"]},
    )
    result = validate_listing(depop, 1, selected_marketplaces=["depop"])
    assert result.can_send, result.errors

    ebay = _listing(
        title="Tommy Hilfiger M Classic Dress Shirt White Cotton",
        size="M",
        ebay_specifics={"condition": "3000", "Type": "Button-Up", "Department": "Men", "Brand": "Tommy Hilfiger"},
    )
    result = validate_listing(ebay, 1, selected_marketplaces=["ebay"])
    assert not any(error["field"] == "ebay_specifics.Size" for error in result.errors), result.errors


def test_captured_contracts_defer_to_native_gaps_shared_answers():
    depop = _listing(
        title="Tommy Hilfiger L Classic Dress Shirt White Cotton",
        size="L",
        depop_specifics={"source": "Preloved", "age": "Modern", "style": ["Casual"],
                         "parcelSize": "Small", "occasion": ["Casual"]},
    )
    depop_form = {"category_id": "menswear_tops", "fields": [{
        "path": "depop_specifics.size", "label": "Size", "required": True,
        "selection_only": True, "options": ["S", "M", "L"], "category_specific": True,
    }]}
    depop[native_contract.KEY] = native_contract.capture(depop, {"depop": depop_form}, ["depop"])
    result = validate_listing(depop, 1, selected_marketplaces=["depop"])
    assert not any(error["field"] == "depop_specifics.size" for error in result.errors), result.errors

    ebay = _listing(
        title="Tommy Hilfiger M Classic Dress Shirt White Cotton",
        size="M",
        ebay_specifics={"condition": "3000", "Type": "Button-Up", "Department": "Men", "Brand": "Tommy Hilfiger"},
    )
    ebay_form = {"category_id": "57990", "fields": [{
        "path": "ebay_specifics.Size", "label": "Size", "required": True,
        "selection_only": True, "options": ["S", "M", "L"],
        "option_values": {"S": "S", "M": "M", "L": "L"},
    }]}
    ebay[native_contract.KEY] = native_contract.capture(ebay, {"ebay": ebay_form}, ["ebay"])
    result = validate_listing(ebay, 1, selected_marketplaces=["ebay"])
    assert not any(error["field"] == "ebay_specifics.Size" for error in result.errors), result.errors


def test_captured_optional_and_group_less_size_rows_do_not_block():
    optional = _listing(poshmark_specifics={
        "inventoryRows": [{"sizeSetId": "", "sizeId": "", "quantity": 1, "sku": ""}],
    })
    form = {"category_id": "", "fields": [{
        "path": "poshmark_specifics.inventoryRows", "label": "Size",
        "required": False, "input_type": "inventory",
    }]}
    optional[native_contract.KEY] = native_contract.capture(optional, {"poshmark": form}, ["poshmark"])
    result = validate_listing(optional, 1, selected_marketplaces=["poshmark"])
    assert not any(error["field"] == "poshmark_specifics.inventoryRows" for error in result.errors), result.errors

    no_groups = _listing(poshmark_specifics={
        "inventoryRows": [{"sizeSetId": "", "sizeId": "", "quantity": 1, "sku": ""}],
    })
    form = {"category_id": "", "fields": [{
        "path": "poshmark_specifics.inventoryRows", "label": "Size",
        "required": True, "input_type": "inventory", "inventory_groups": [],
    }]}
    no_groups[native_contract.KEY] = native_contract.capture(no_groups, {"poshmark": form}, ["poshmark"])
    result = validate_listing(no_groups, 1, selected_marketplaces=["poshmark"])
    assert not any(error["field"] == "poshmark_specifics.inventoryRows" for error in result.errors), result.errors

    optional_ebay = _listing(ebay_specifics={
        "Size": "", "Type": "Button-Up", "Department": "Men", "Brand": "Tommy Hilfiger",
    })
    form = {"category_id": "57990", "fields": [{
        "path": "ebay_specifics.Size", "label": "Size", "required": False,
        "selection_only": True, "options": ["S", "M", "L"],
    }]}
    optional_ebay[native_contract.KEY] = native_contract.capture(optional_ebay, {"ebay": form}, ["ebay"])
    result = validate_listing(optional_ebay, 1, selected_marketplaces=["ebay"])
    assert not any(error["field"] == "ebay_specifics.Size" for error in result.errors), result.errors


# --- Cross-marketplace neck and letter sizes ---------------------------------


@pytest.mark.parametrize(("general", "ebay_size", "posh_size", "mercari_id", "depop"),
                         [("16", "16", "Neck 16", "11", "L"),
                          ("16.5", "16.5", "Neck 16.5", "11", "L"),
                          ("17", "17", "Neck 17", "12", "XL"),
                          ("17.5", "17.5", "Neck 17.5", "12", "XL")])
def test_mens_neck_sizes_are_compatible_with_letter_sizes(general, ebay_size, posh_size, mercari_id, depop):
    listing = _listing(
        title=f"Tommy Hilfiger {general} 34 Classic Dress Shirt White Cotton",
        size=general,
        ebay_specifics={"Size": ebay_size, "Department": "Men", "Type": "Button-Up", "Brand": "Tommy Hilfiger"},
        poshmark_specifics={"inventoryRows": [{"sizeSetId": "", "sizeId": posh_size, "quantity": 1, "sku": ""}]},
        mercari_specifics={"nativeSizeId": mercari_id},
        depop_specifics={"size": depop, "source": "Preloved", "age": "Modern",
                         "style": ["Casual"], "parcelSize": "Small", "occasion": ["Casual"]},
    )
    result = validate_listing(listing, 1, selected_marketplaces=["ebay", "poshmark", "mercari", "depop"])
    assert not _size_mismatch_errors(result), result.errors
    assert result.can_send, result.errors


def test_neck_and_letter_true_mismatch_is_still_flagged():
    listing = _listing(
        size="16",
        ebay_specifics={"Size": "16", "Department": "Men", "Type": "Button-Up", "Brand": "Tommy Hilfiger"},
        poshmark_specifics={"inventoryRows": [{"sizeSetId": "", "sizeId": "Neck 16", "quantity": 1, "sku": ""}]},
        mercari_specifics={"nativeSizeId": "9"},  # S (34-36)
        depop_specifics={"size": "L", "source": "Preloved", "age": "Modern",
                         "style": ["Casual"], "parcelSize": "Small", "occasion": ["Casual"]},
    )
    result = validate_listing(listing, 1, selected_marketplaces=["ebay", "poshmark", "mercari", "depop"])
    assert _size_mismatch_errors(result), result.errors
