"""Seller-only notes never reach buyer-visible listing fields (#2334)."""
from __future__ import annotations

from anteroom.models.listing_values import ValidationResult
from anteroom.services import native_contract, validation
from anteroom.services.buyer_text import clean_generated_buyer_text, internal_note_text


def _base_listing() -> dict:
    return {
        "title": "Cotton tee",
        "description": "Soft cotton tee.",
        "brand": "Hanes",
        "size": "M",
        "condition": "Pre-Owned - Good",
        "price": 18,
        "weight_lb": 0,
        "weight_oz": 8,
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
        "poshmark_specifics": {"originalPrice": 0},
    }


def _fields(result: ValidationResult) -> list[str]:
    return [issue["field"] for issue in result.errors]


def test_validation_flags_internal_note_in_poshmark_other_info_and_description():
    listing = _base_listing()
    listing["poshmark_specifics"]["sellerNotes"] = "Internal note: check the hem before listing"
    result = validation.validate_listing(listing)
    assert "poshmark_specifics.sellerNotes" in _fields(result)

    listing = _base_listing()
    listing["description"] = "Soft cotton tee.\nTODO ask seller about stain\nShips next day."
    result = validation.validate_listing(listing)
    assert "description" in _fields(result)

    listing = _base_listing()
    listing["description"] = "Soft cotton tee.\nPrivate: hold for Ana\nShips next day."
    result = validation.validate_listing(listing)
    assert "description" in _fields(result)

    listing = _base_listing()
    listing["poshmark_specifics"]["sellerNotes"] = "Smoke-free home, ships next day."
    result = validation.validate_listing(listing)
    assert "poshmark_specifics.sellerNotes" not in _fields(result)

    for safe_text in ("Decorative sign only. Not for public use.", "Seller Notes: Smoke-free home",
                      "Not for buyers under 18; adult sizes only."):
        listing = _base_listing()
        listing["description"] = safe_text
        result = validation.validate_listing(listing)
        assert "description" not in _fields(result), safe_text

    # A marketplace that is not selected cannot block scheduling to another one.
    listing = _base_listing()
    listing["poshmark_specifics"]["sellerNotes"] = "TODO ask seller"
    result = validation.validate_listing(listing, selected_marketplaces=["ebay"])
    assert "poshmark_specifics.sellerNotes" not in _fields(result)
    result = validation.validate_listing(listing, selected_marketplaces=["poshmark"])
    assert "poshmark_specifics.sellerNotes" in _fields(result)


def test_generation_drops_internal_notes_from_buyer_fields_and_keeps_buyer_copy():
    listing = {
        "title": "Cotton tee",
        "description": "Soft cotton tee.\nInternal note: check the right sleeve for a stain\nShips next day.",
        "poshmark_specifics": {
            "description": "Soft cotton tee.\nInternal note: measure before listing\nShips next day.",
            "sellerNotes": "Note to self: verify the tag before listing",
        },
    }
    seed = {"title": "Cotton tee"}
    native_contract.constrain_generated(listing, seed)
    assert "sellerNotes" not in listing["poshmark_specifics"]
    assert listing["poshmark_specifics"]["description"] == "Soft cotton tee.\nShips next day."
    assert listing["description"] == "Soft cotton tee.\nShips next day."

    kept = {
        "title": "Cotton tee",
        "description": "Soft cotton tee.",
        "poshmark_specifics": {"sellerNotes": "Smoke-free home"},
    }
    assert clean_generated_buyer_text(kept) is False
    assert kept["poshmark_specifics"]["sellerNotes"] == "Smoke-free home"
    assert internal_note_text("Smoke-free home") is None
