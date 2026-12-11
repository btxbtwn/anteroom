"""Regression tests for draft verification and scheduling fixes (#2894-#2898)."""

from __future__ import annotations

from datetime import UTC, datetime

from anteroom.models.conversation import Conversation
from anteroom.models.sizes import canonical_size, size_choice
from anteroom.services import category_selection, listing_generate, mercari_form, native_contract, poshmark_form
from anteroom.services.category_tree import CategoryTreeNode
from anteroom.services.mcp_http import _tool_search_inventory
from anteroom.services.validation import validate_listing


def test_poshmark_initial_inventory_falls_back_to_custom_for_one_size():
    """#2894: One Size garments in Poshmark categories without built-in OS use custom size."""
    groups = [
        {
            "id": "0900579fd97b4e26a60056e3",
            "label": "Standard",
            "sizes": [{"id": "XS", "label": "XS"}, {"id": "S", "label": "S"}, {"id": "M", "label": "M"}],
        },
        {"id": "custom", "label": "Custom", "sizes": []},
    ]
    listing = {
        "title": "Brandy Melville One Size Ribbed Crop Tank Top",
        "size": "One Size",
        "quantity": 1,
        "poshmark_specifics": {},
    }
    rows = poshmark_form.initial_inventory(listing, groups)
    assert rows == [{"sizeSetId": "custom", "sizeId": "One Size", "quantity": 1, "sku": ""}]


def test_poshmark_custom_one_size_passes_cross_marketplace_validation():
    """#2894: Poshmark custom One Size matches General/eBay/Mercari/Depop One Size."""
    listing = {
        "title": "Brandy Melville One Size Y2K Ribbed Crop Tank Top",
        "description": "Ribbed crop tank top. Pit to pit 13.5 in, length 16 in.",
        "brand": "Brandy Melville",
        "condition": "Pre-Owned - Good",
        "price": 19,
        "size": "One Size",
        "department": "Women",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
        "direct_category_ids": {
            "ebay": "53159",
            "poshmark": "000e8975d97b4e80ef00a955/00188975d97b4e80ef00a955",
            "mercari": "165",
            "depop": "womenswear_other-tops",
        },
        "ebay_specifics": {"Size": "One Size", "Brand": "Brandy Melville", "Type": "Tank", "Color": "Gray", "Department": "Women"},
        "poshmark_specifics": {
            "inventoryRows": [{"sizeSetId": "custom", "sizeId": "One Size", "quantity": 1, "sku": ""}],
        },
        "mercari_specifics": {"nativeSizeId": "163"},
        "depop_specifics": {"size": "One size"},
    }
    result = validate_listing(listing, require_photos=False, selected_marketplaces=["ebay", "poshmark", "mercari", "depop"])
    assert not any(err.get("field") == "size" for err in result.errors), result.errors


def test_eu_women_size_36_maps_to_us_on_us_marketplaces_and_validates():
    """#2895: EU women's size 36 maps to US S/4 and does not fail cross-marketplace size check."""
    # eBay Women's Tops choices (with women_apparel=True or US women's numeric+letter list)
    assert size_choice("36", ["XXS", "XS", "S", "M", "L", "XL"], women_apparel=True) == "S"
    assert size_choice("EU 36", ["XXS", "XS", "S", "M", "L", "XL"], women_apparel=True) == "S"
    assert size_choice("36", ["0", "2", "4", "6", "8", "XS", "S", "M", "L"]) == "4"
    assert size_choice("46", ["XS (0-2)", "S (4-6)", "M (8-10)", "L (12-14)", "XL (16-18)"]) == "L (12-14)"
    # Depop Women's Tops (has 36) keeps 36
    assert size_choice("36", ["34", "36", "38", "40", "S", "M"]) == "36"
    # Men's bare/EU numeric sizes on generic letter lists & shoe dropdowns must NOT be converted as EU women's
    assert size_choice("34", ["XS", "S", "M", "L", "XL", "2XL"]) is None
    assert size_choice("42", ["XS", "S", "M", "L", "XL", "2XL"]) is None
    assert size_choice("EU 46", ["XS", "S", "M", "L", "XL"]) is None
    assert size_choice("EU 38", ["5", "5.5", "6", "6.5", "7", "7.5", "8", "8.5", "9"]) is None
    assert size_choice("EU 40", ["5", "5.5", "6", "6.5", "7", "7.5", "8", "8.5", "9"]) is None
    assert size_choice("36", ["30", "32", "34", "38"]) is None
    assert size_choice("36", ["XS (30-32)", "S (34-36)", "M (38-40)"]) is None

    # Mercari Women's Tops (category 165) maps 36 -> S (4-6) id "3" and 46 -> L (12-14) id "5"
    mercari_listing = {
        "size": "36",
        "department": "Women",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
        "direct_category_ids": {"mercari": "165"},
        "mercari_specifics": {},
    }
    assert mercari_form.match_size_id(mercari_listing, "165") == "3"
    assert mercari_form.match_size_id({**mercari_listing, "size": "46"}, "165") == "5"
    # Mercari Men's Hoodies (category 307) must NOT convert EU 46 as women's apparel
    mens_mercari_listing = {
        "size": "EU 46",
        "department": "Men",
        "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Activewear > Hoodies & Sweatshirts",
        "direct_category_ids": {"mercari": "307"},
        "mercari_specifics": {},
    }
    assert mercari_form.match_size_id(mens_mercari_listing, "307") == ""

    # Cross-marketplace validation accepts General=36, Depop=36, eBay=S, Poshmark=S, Mercari=S (4-6)
    listing = {
        "title": "NA-KD 36 Casual Button-Down Shirt Beige Blouse",
        "description": "Casual button-down shirt.",
        "brand": "NA-KD",
        "condition": "Pre-Owned - Good",
        "price": 24,
        "size": "36",
        "department": "Women",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
        "direct_category_ids": {
            "ebay": "53159",
            "poshmark": "000e8975d97b4e80ef00a955/00188975d97b4e80ef00a955",
            "mercari": "165",
            "depop": "womenswear_other-tops",
        },
        "ebay_specifics": {"Size": "S", "Brand": "NA-KD", "Type": "Button-Up", "Color": "Beige", "Department": "Women"},
        "poshmark_specifics": {
            "inventoryRows": [{"sizeSetId": "0900579fd97b4e26a60056e3", "sizeId": "S", "quantity": 1, "sku": ""}],
        },
        "mercari_specifics": {"nativeSizeId": "3"},
        "depop_specifics": {"size": "36"},
    }
    result = validate_listing(listing, require_photos=False, selected_marketplaces=["ebay", "poshmark", "mercari", "depop"])
    assert not any(err.get("field") == "size" for err in result.errors), result.errors


def test_apparel_hoodie_rejects_accessories_category_node():
    """#2896: Clothing garment context must reject Men's Accessories / Accessory Sets nodes."""
    accessory_node = CategoryTreeNode(
        category_id="175627",
        label="Accessory Sets",
        path="Clothing, Shoes & Accessories > Men > Men's Accessories > Accessory Sets",
        marketplace="ebay",
        parent_id="4250",
        is_leaf=True,
        has_children=False,
    )
    hoodie_node = CategoryTreeNode(
        category_id="155183",
        label="Hoodies & Sweatshirts",
        path="Clothing, Shoes & Accessories > Men > Men's Clothing > Activewear > Hoodies & Sweatshirts",
        marketplace="ebay",
        parent_id="185099",
        is_leaf=True,
        has_children=False,
    )
    context = "All in Motion S Athletic Philadelphia Eagles Full Zip Hoodie Olive Green Men's"
    assert not category_selection._usable_search_node(
        accessory_node, apparel=True, women_tops=False, context=context, department="men",
    )
    assert category_selection._usable_search_node(
        hoodie_node, apparel=True, women_tops=False, context=context, department="men",
    )


def test_unbranded_default_and_one_size_canonical_casing():
    """#2897: Blank brand with noBrand defaults to Unbranded, and 'one size' canonicalizes to 'One Size'."""
    assert canonical_size("one size") == "One Size"
    assert canonical_size("ONE SIZE") == "One Size"
    assert canonical_size("One Size") == "One Size"

    listing = {
        "title": "M Minimalist Open Knit Crochet Pullover Sweater Beige",
        "description": "Open knit sweater. Pit to pit 21.5 in.",
        "brand": "",
        "size": "M",
        "condition": "Pre-Owned - Good",
        "ebay_specifics": {"Type": "Sweater", "Color": "Beige", "Department": "Women"},
        "mercari_specifics": {"noBrand": True},
        "depop_specifics": {},
    }
    assert listing_generate.apply_send_readiness_fixes(listing) is True
    assert listing["brand"] == "Unbranded"
    assert listing["ebay_specifics"]["Brand"] == "Unbranded"
    assert listing["depop_specifics"]["brand"] == "Other"


def test_brand_edit_does_not_invalidate_non_dependent_marketplace_forms():
    """#2898: Changing brand alone does not force form reload on eBay/Poshmark/Depop when Brand has no dependent fields."""
    fields = [
        {"path": "poshmark_specifics.title", "label": "Title", "input_type": "text", "required": True},
        {"path": "poshmark_specifics.brand", "label": "Brand", "input_type": "text", "required": False},
    ]
    before = {
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Sweaters",
        "brand": "",
        "condition": "Pre-Owned - Good",
        "direct_category_ids": {"poshmark": "000e8975d97b4e80ef00a955/00168975d97b4e80ef00a955"},
        "poshmark_specifics": {"title": "Sweater"},
    }
    stored_inputs = native_contract.inputs(before, "poshmark", fields)
    after = {**before, "brand": "Unbranded"}
    assert native_contract.inputs_match(after, "poshmark", fields, stored_inputs) is True

    # Legacy stored contracts that recorded "brand" still match after brand edits too
    legacy_stored = {**stored_inputs, "brand": ""}
    assert native_contract.inputs_match(after, "poshmark", fields, legacy_stored) is True


def test_mcp_search_inventory_returns_schedule_fields_and_filters_unscheduled():
    """#2898: search_inventory includes scheduled_status/scheduled_publish_at and supports unscheduled_only."""
    from anteroom.database import SessionLocal
    from anteroom.models.listing import Listing

    scheduled_conv = Conversation(id="sched001_2898", title="Scheduled Draft", status="draft")
    unscheduled_conv = Conversation(id="unsched001_2898", title="Unscheduled Draft", status="draft")
    scheduled_listing = Listing(
        conversation_id="sched001_2898",
        scheduled_status="scheduled",
        scheduled_publish_at=datetime(2026, 12, 18, 15, 0, tzinfo=UTC).replace(tzinfo=None),
    )
    unscheduled_listing = Listing(
        conversation_id="unsched001_2898",
        scheduled_status=None,
        scheduled_publish_at=None,
    )
    with SessionLocal() as db:
        db.add_all([scheduled_conv, unscheduled_conv, scheduled_listing, unscheduled_listing])
        db.commit()
        try:
            all_drafts = _tool_search_inventory(db, {"status": "draft", "query": "Draft"})
            by_id = {item["conversation_id"]: item for item in all_drafts["items"]}
            assert by_id["sched001_2898"]["scheduled_status"] == "scheduled"
            assert by_id["sched001_2898"]["scheduled_publish_at"] is not None
            assert by_id["unsched001_2898"]["scheduled_status"] is None
            assert by_id["unsched001_2898"]["scheduled_publish_at"] is None

            only_unscheduled = _tool_search_inventory(db, {"status": "draft", "query": "Draft", "unscheduled_only": True})
            ids = [item["conversation_id"] for item in only_unscheduled["items"]]
            assert "unsched001_2898" in ids
            assert "sched001_2898" not in ids
        finally:
            for cid in ("sched001_2898", "unsched001_2898"):
                lrow = db.get(Listing, cid)
                if lrow is not None:
                    db.delete(lrow)
                row = db.get(Conversation, cid)
                if row is not None:
                    db.delete(row)
            db.commit()
