"""Regression tests for MCP get_marketplace_form missing_required alignment (#2508, #2452)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from test_mcp_catalog_tools import (
    _ebay_aspects_cached,
    _no_chrome_or_marketplace,  # noqa: F401
    ebay_tree,  # noqa: F401
)
from test_mcp_http import _call_tool, _clean_mcp_tables  # noqa: F401

from anteroom.database import SessionLocal
from anteroom.main import app


def test_ebay_form_fixed_price_does_not_require_auction_start_price(ebay_tree):  # noqa: F811
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services import listing_persistence, native_contract

    client = TestClient(app)
    draft, _ = _call_tool(client, "create_draft_listing", {"title": "Levi's 501 jeans", "price": 45})
    conv_id = draft["conversation_id"]
    _ebay_aspects_cached()
    form = {"known": True, "page_labels": True, "category_id": "11483", "fields": [
        {"key": "ebay_specifics.Brand", "path": "ebay_specifics.Brand", "label": "Brand", "required": True,
         "multi": False, "selection_only": False, "options": ["Levi's"], "section": "Item specifics: Required"},
        {"key": "ebay_specifics.listingFormat", "path": "ebay_specifics.listingFormat", "label": "Format",
         "required": True, "selection_only": True, "options": ["Auction", "Buy It Now"],
         "option_values": {"Auction": "AUCTION", "Buy It Now": "FIXED_PRICE"}, "section": "Pricing"},
        {"key": "ebay_specifics.listingDuration", "path": "ebay_specifics.listingDuration", "label": "Auction duration",
         "required": True, "selection_only": True, "options": ["Good 'Til Cancelled", "7 days"],
         "option_values": {"Good 'Til Cancelled": "GTC", "7 days": "DAYS_7"}, "section": "Pricing"},
        {"key": "ebay_specifics.auctionStartPrice", "path": "ebay_specifics.auctionStartPrice", "label": "Starting bid",
         "input_type": "number", "required": True, "section": "Pricing"},
        {"key": "ebay_specifics.auctionBuyItNow", "path": "ebay_specifics.auctionBuyItNow",
         "label": "Buy It Now (optional)", "input_type": "number", "required": False, "section": "Pricing"},
        {"key": "ebay_specifics.auctionReservePrice", "path": "ebay_specifics.auctionReservePrice",
         "label": "Reserve price (optional) — fees apply", "input_type": "number", "required": False,
         "section": "Pricing"},
    ]}
    with SessionLocal() as db:
        repo = ListingRepo(db)
        revision = repo.get_revision(repo.get_current(conv_id).current_revision_id)
        listing = native_contract.copy_listing(revision.listing_json)
        listing.setdefault("direct_category_ids", {})["ebay"] = "11483"
        listing["ebay_specifics"] = {"Brand": "Levi's", "listingFormat": "FIXED_PRICE", "listingDuration": "GTC"}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(db, conv_id, listing, "native_schema",
                                          parent_revision_id=revision.id, expected_revision_id=revision.id)
        db.commit()

    fixed_res, is_error = _call_tool(client, "get_marketplace_form", {"conversation_id": conv_id, "marketplace": "ebay"})
    assert not is_error, fixed_res
    assert fixed_res["missing_required"] == []
    fixed_rows = {row["path"]: row for row in fixed_res["fields"]}
    assert fixed_rows["ebay_specifics.auctionStartPrice"]["required"] is False

    # Switch to AUCTION without auctionStartPrice: now it must be required and missing.
    with SessionLocal() as db:
        repo = ListingRepo(db)
        revision = repo.get_revision(repo.get_current(conv_id).current_revision_id)
        listing = native_contract.copy_listing(revision.listing_json)
        listing["ebay_specifics"] = {"Brand": "Levi's", "listingFormat": "AUCTION", "listingDuration": "DAYS_7"}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(db, conv_id, listing, "native_schema",
                                          parent_revision_id=revision.id, expected_revision_id=revision.id)
        db.commit()
    auction_res, is_error = _call_tool(client, "get_marketplace_form", {"conversation_id": conv_id, "marketplace": "ebay"})
    assert not is_error, auction_res
    assert auction_res["missing_required"] == ["ebay_specifics.auctionStartPrice"]
    auction_rows = {row["path"]: row for row in auction_res["fields"]}
    assert auction_rows["ebay_specifics.auctionStartPrice"]["required"] is True


def test_mercari_and_poshmark_form_align_missing_required_with_list_autofill(monkeypatch):
    from anteroom.services import user_settings

    monkeypatch.setattr(user_settings, "get_mercari_shipping_label",
                        lambda: {"id": "2552", "label": "USPS Ground Advantage"})
    client = TestClient(app)

    # Mercari: General size XL + saved shipping label should satisfy nativeSizeId and shippingClassId.
    draft, is_error = _call_tool(client, "create_draft_listing", {
        "title": "Vintage Graphic Tee", "description": "Soft cotton tee", "price": 24,
        "condition": "Good", "size": "XL",
    })
    assert not is_error, draft
    conv_id = draft["conversation_id"]
    cats, _ = _call_tool(client, "search_categories", {"marketplace": "mercari", "query": "t-shirts"})
    mercari_cat = cats["categories"][0]["id"]
    posh_cats, _ = _call_tool(client, "search_categories", {"marketplace": "poshmark", "query": "tees"})
    posh_cat = posh_cats["categories"][0]["id"]
    edited, is_error = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "fields": {"direct_category_ids": {"mercari": mercari_cat, "poshmark": posh_cat}},
    })
    assert not is_error, edited

    mercari_form, is_error = _call_tool(client, "get_marketplace_form", {"conversation_id": conv_id, "marketplace": "mercari"})
    assert not is_error, mercari_form
    assert "mercari_specifics.nativeSizeId" not in mercari_form["missing_required"]
    assert "mercari_specifics.shippingClassId" not in mercari_form["missing_required"]
    m_rows = {row["path"]: row for row in mercari_form["fields"]}
    # nativeSizeId is either populated with the mapped value or marked filled_by_list.
    assert m_rows["mercari_specifics.nativeSizeId"]["value"] or (
        m_rows["mercari_specifics.nativeSizeId"].get("filled_by_list") is True
        and m_rows["mercari_specifics.nativeSizeId"].get("effective_value")
    )
    assert m_rows["mercari_specifics.shippingClassId"].get("filled_by_list") is True
    assert m_rows["mercari_specifics.shippingClassId"].get("effective_value") == "USPS Ground Advantage"

    posh_form, is_error = _call_tool(client, "get_marketplace_form", {"conversation_id": conv_id, "marketplace": "poshmark"})
    assert not is_error, posh_form
    assert "poshmark_specifics.inventoryRows" not in posh_form["missing_required"]
    p_rows = {row["path"]: row for row in posh_form["fields"]}
    assert p_rows["poshmark_specifics.inventoryRows"]["value"] or (
        p_rows["poshmark_specifics.inventoryRows"].get("filled_by_list") is True
        and p_rows["poshmark_specifics.inventoryRows"].get("effective_value")
    )

    # Clear General size and saved Mercari shipping label: now both must show as missing_required.
    monkeypatch.setattr(user_settings, "get_mercari_shipping_label", lambda: None)
    cleared, is_error = _call_tool(client, "edit_listing", {"conversation_id": conv_id, "fields": {"size": ""}})
    assert not is_error, cleared
    mercari_missing, is_error = _call_tool(client, "get_marketplace_form", {"conversation_id": conv_id, "marketplace": "mercari"})
    assert not is_error, mercari_missing
    assert "mercari_specifics.nativeSizeId" in mercari_missing["missing_required"]
    assert "mercari_specifics.shippingClassId" in mercari_missing["missing_required"]

    posh_missing, is_error = _call_tool(client, "get_marketplace_form", {"conversation_id": conv_id, "marketplace": "poshmark"})
    assert not is_error, posh_missing
    assert "poshmark_specifics.inventoryRows" in posh_missing["missing_required"]
