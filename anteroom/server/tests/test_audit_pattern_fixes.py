"""Regression tests for recurring listing-audit bugs (#2660, #2961, #2962, #2963, #2964)."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.services import auto_relist, native_contract, price_drop
from anteroom.services.mcp_http import _tool_edit_listing
from anteroom.services.size_tag_read import SYSTEM as SIZE_TAG_SYSTEM
from anteroom.services.validation import validate_listing
from anteroom.services.vendoo_marketplace_fields import best_offer_error


def _base_listing(**overrides) -> dict:
    doc = {
        "title": "Test Item",
        "description": "Clean description.",
        "price": 25,
        "quantity": 1,
        "condition": "Pre-Owned - Good",
        "brand": "TestBrand",
        "department": "Women",
        "category_path": "Clothing > Women > Shorts",
        "size": "28",
        "primaryColor": "Blue",
        "ebay_specifics": {},
        "poshmark_specifics": {},
        "mercari_specifics": {},
        "depop_specifics": {},
        native_contract.KEY: {
            "ebay": {"fields": []},
            "poshmark": {"fields": []},
            "mercari": {"fields": []},
            "depop": {"fields": []},
        },
    }
    doc.update(overrides)
    return doc


def _size_mismatch_errors(result) -> list:
    return [issue for issue in result.errors if issue.get("field") == "size"]


def test_size_tag_prompt_and_skill_distinguish_bilingual_sp_from_petite():
    assert "S/P" in SIZE_TAG_SYSTEM
    assert "Regular S" in SIZE_TAG_SYSTEM
    skill_md = (Path(__file__).resolve().parents[3] / "skills" / "list-this" / "SKILL.md").read_text()
    assert "S/P" in skill_md
    assert "Regular Small" in skill_md


def test_depop_attributes_material_clears_missing_material_warning():
    listing = _base_listing(
        depop_specifics={
            "size": "M",
            "attributes": {"material": ["Cotton"]},
        },
        size="M",
    )
    listing.pop(native_contract.KEY, None)
    result = validate_listing(listing, 1, selected_marketplaces=["depop"])
    depop_warnings = [w for w in result.warnings if w.get("field") == "depop_specifics.material"]
    assert depop_warnings == []

    empty_listing = _base_listing(depop_specifics={"size": "M"}, size="M")
    empty_listing.pop(native_contract.KEY, None)
    empty_result = validate_listing(empty_listing, 1, selected_marketplaces=["depop"])
    empty_warnings = [w for w in empty_result.warnings if w.get("field") == "depop_specifics.material"]
    assert len(empty_warnings) == 1
    assert "state the gap in the description" not in empty_warnings[0]["message"]


def test_cross_marketplace_size_accepts_women_bottoms_waist_and_mercari_letter_or_numeric():
    # Waist 28 shorts paired with Mercari S (4-6) or M (8-10)
    for mercari_id in ("3", "4"):  # S (4-6), M (8-10)
        listing = _base_listing(
            size="28",
            ebay_specifics={"Size": "28"},
            mercari_specifics={"nativeSizeId": mercari_id},
            depop_specifics={"size": "28"},
        )
        res = validate_listing(listing, 1, selected_marketplaces=["ebay", "mercari", "depop"])
        assert not _size_mismatch_errors(res), (mercari_id, res.errors)

    # Women's jeans Size 12 paired with Mercari 31 in. (id 22) or 33 in. (id 24)
    for mercari_id in ("22", "24"):
        listing = _base_listing(
            category_path="Clothing > Women > Jeans",
            size="12",
            ebay_specifics={"Size": "12"},
            mercari_specifics={"nativeSizeId": mercari_id},
        )
        res = validate_listing(listing, 1, selected_marketplaces=["ebay", "mercari"])
        assert not _size_mismatch_errors(res), (mercari_id, res.errors)

    # Genuine contradiction: waist 24 vs XL (Mercari id 6) must still fail
    bad = _base_listing(
        size="24",
        ebay_specifics={"Size": "24"},
        mercari_specifics={"nativeSizeId": "6"},
    )
    assert len(_size_mismatch_errors(validate_listing(bad, 1, selected_marketplaces=["ebay", "mercari"]))) == 1


def test_cross_marketplace_size_accepts_mens_dress_shirt_neck_and_letter():
    listing = _base_listing(
        department="Men",
        category_path="Clothing > Men > Shirts > Dress Shirts",
        size="16",
        ebay_specifics={"Department": "Men", "Size": "16"},
        mercari_specifics={"nativeSizeId": "11"},  # L (42-44)
        depop_specifics={"size": "L"},
    )
    res = validate_listing(listing, 1, selected_marketplaces=["ebay", "mercari", "depop"])
    assert not _size_mismatch_errors(res), res.errors

    # Genuine contradiction: Neck 16 vs Mercari S (34-36) (id 9) must still fail
    bad = _base_listing(
        department="Men",
        category_path="Clothing > Men > Shirts > Dress Shirts",
        size="16",
        ebay_specifics={"Department": "Men", "Size": "16"},
        mercari_specifics={"nativeSizeId": "9"},
    )
    assert len(_size_mismatch_errors(validate_listing(bad, 1, selected_marketplaces=["ebay", "mercari"]))) == 1


def test_price_drop_and_auto_relist_clear_stale_ebay_best_offer_thresholds():
    listing = _base_listing(
        price=25,
        ebay_specifics={
            "price": 25,
            "bestOffer": {"enabled": True, "autoAcceptPrice": "23.00", "minimumOfferPrice": "20.00"},
            "autoAccept": "23.00",
        },
    )
    dropped = price_drop.apply_price_to_listing(listing, 22.0)
    assert dropped["ebay_specifics"]["bestOffer"]["autoAcceptPrice"] == ""
    assert dropped["ebay_specifics"]["bestOffer"]["minimumOfferPrice"] == "20.00"
    assert dropped["ebay_specifics"]["autoAccept"] == ""
    assert best_offer_error(dropped) is None

    relisted = auto_relist._general_with_relist_price(listing, "ebay", 19.0, set())
    assert relisted["ebay_specifics"]["bestOffer"]["autoAcceptPrice"] == ""
    assert relisted["ebay_specifics"]["bestOffer"]["minimumOfferPrice"] == ""
    assert best_offer_error(relisted) is None

    # Locked independent eBay price higher than General preserves valid eBay offer thresholds
    independent = _base_listing(
        price=25,
        seller_fields=["ebay_specifics.price"],
        ebay_specifics={
            "price": 30,
            "bestOffer": {"enabled": True, "autoAcceptPrice": "28.00", "minimumOfferPrice": "26.00"},
        },
    )
    dropped_general = price_drop.apply_price_to_listing(independent, 22.0)
    assert dropped_general["ebay_specifics"]["bestOffer"]["autoAcceptPrice"] == "28.00"
    assert dropped_general["ebay_specifics"]["bestOffer"]["minimumOfferPrice"] == "26.00"


def test_mcp_edit_listing_merges_direct_category_ids(migrated_engine):
    with Session(migrated_engine) as db:
        conv = Conversation(id="conv_cat_merge", title="Jacket")
        db.add(conv)
        rev = ListingRevision(
            id="rev_1",
            conversation_id="conv_cat_merge",
            source="test",
            listing_json={
                "title": "Jacket",
                "price": 30,
                "direct_category_ids": {
                    "ebay": "57988",
                    "depop": "menswear_gilets",
                    "mercari": "325",
                },
            },
        )
        db.add(rev)
        db.add(Listing(conversation_id="conv_cat_merge", current_revision_id="rev_1"))
        db.commit()

        result = _tool_edit_listing(
            db,
            {
                "conversation_id": "conv_cat_merge",
                "expected_revision_id": "rev_1",
                "fields": {"direct_category_ids": {"depop": "menswear_jackets"}},
            },
        )
        assert result["ok"] is True
        current = db.get(Listing, "conv_cat_merge")
        assert current is not None
        updated_rev = db.get(ListingRevision, current.current_revision_id)
        assert updated_rev is not None
        assert updated_rev.listing_json["direct_category_ids"] == {
            "ebay": "57988",
            "depop": "menswear_jackets",
            "mercari": "325",
        }
