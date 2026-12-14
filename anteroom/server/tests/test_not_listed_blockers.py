"""Regression tests for listing blockers found in the Not Listed filters (#2910, #2924, #2932)."""
from __future__ import annotations

import asyncio
import copy
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.orm import sessionmaker

from anteroom.models.conversation import Conversation, new_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.services import automation_actions, direct_preflight, ebay_listings, native_contract, native_marketplaces
from anteroom.services.chrome_listing import depop_requirements
from anteroom.services.depop_fields import invalid_depop_size
from anteroom.services.ebay_client import EbayFailure
from anteroom.services.listing_result import ListingProblem
from anteroom.services.native_marketplaces import BUSY, ListRequest, NativeMarketplaceError
from anteroom.services.validation import validate_listing


def _depop_shirt(*, size: str = "M", depop_size: object = ..., sleeve: object = None,
                 category: str = "menswear_shirts", region: str = "US") -> dict:
    depop: dict = {
        "source": ["Preloved"],
        "age": ["Modern"],
        "style": ["Casual"],
        "occasion": ["Casual"],
        "condition": "used_good",
        "parcelSize": "Small",
        "colour": ["blue"],
    }
    if depop_size is not ...:
        depop["size"] = depop_size
    if sleeve is not None:
        depop["measurementInputs"] = {"pit-to-pit": '20.5"', "length": '31"', "sleeve-length": sleeve}
    return {
        "title": "Stafford 18 34/35 Business Dress Shirt Tan Windowpane Plaid",
        "description": "Classic dress shirt. Pit to pit 20.5 in, length 31 in.",
        "price": 24,
        "brand": "Stafford",
        "size": size,
        "weight_lb": 0,
        "weight_oz": 10,
        "package_dimensions_in": "13x10x3",
        "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > Dress Shirts",
        "direct_category_ids": {"depop": category},
        "_seller_region": {"country": region},
        "depop_specifics": depop,
    }


# --- eBay imported <categoryId>_ aspect prefixes (#2910) ---


def test_ebay_aspects_strips_imported_category_prefix_and_skips_store_categories():
    listing = {
        "brand": "SundayUp",
        "size": "M",
        "primaryColor": "Green",
        "direct_category_ids": {"ebay": "63861"},
        "ebay_specifics": {
            "department": "Women",
            "style": "Sundress",
            "63861_Dress Length": "Midi",
            "63861_StoreCategoryName": "Other:1",
            "63861_StoreCategory2Name": "Other:1",
        },
    }
    aspects = ebay_listings.ebay_aspects(listing, {})
    assert aspects["Dress Length"] == ["Midi"]
    assert "63861_Dress Length" not in aspects
    assert "Store Category Name" not in aspects
    assert "Store Category2 Name" not in aspects


def test_ebay_aspects_unprefixed_and_current_category_beat_stale_prefixes():
    listing = {
        "direct_category_ids": {"ebay": "63864"},
        "ebay_specifics": {
            "Skirt Length": "Knee Length",
            "63864_Skirt Length": "Short",
            "57991_Neck Size": "18 in",
            "63864_Rise": "High",
            "99999_Rise": "Low",
        },
    }
    aspects = ebay_listings.ebay_aspects(listing, {})
    assert aspects["Skirt Length"] == ["Knee Length"]
    assert aspects["Rise"] == ["High"]
    assert aspects["Neck Size"] == ["18 in"]


def test_ebay_aspects_explicit_clear_suppresses_prefixed_copy():
    listing = {
        "direct_category_ids": {"ebay": "63861"},
        "ebay_specifics": {
            "Material": "",
            "63861_Material": "Silk",
            "63861_Dress Length": "Midi",
        },
    }
    aspects = ebay_listings.ebay_aspects(listing, {})
    assert "Material" not in aspects
    assert aspects["Dress Length"] == ["Midi"]


# --- eBay Auto-Relist preflight (#2910 & #2924) ---


class _FakeEbayClient:
    def __init__(self, *, sku_exists: bool = False):
        self.sku_exists = sku_exists
        self.calls: list[tuple[str, str]] = []

    async def request(self, method: str, path: str, **_kwargs):
        self.calls.append((method, path))
        if method == "GET" and path.startswith("/sell/inventory/v1/inventory_item/"):
            if self.sku_exists:
                return {"sku": path.rsplit("/", 1)[-1]}
            raise EbayFailure("not found", 404)
        raise AssertionError(f"Unexpected eBay request: {method} {path}")


def _dress_schema() -> list[dict]:
    return [
        {"name": "Brand", "required": True, "multi": False, "mode": "free", "values": []},
        {"name": "Department", "required": True, "multi": False, "mode": "selection",
         "values": [{"label": "Women"}]},
        {"name": "Size", "required": True, "multi": False, "mode": "free", "values": []},
        {"name": "Dress Length", "required": True, "multi": False, "mode": "selection",
         "values": [{"label": "Short"}, {"label": "Midi"}, {"label": "Long"}]},
    ]


def test_ebay_relist_readiness_refuses_missing_required_aspect():
    client = _FakeEbayClient()
    snapshot = {
        "title": "SundayUp M Sundress",
        "description": "Summer dress",
        "price": 13.5,
        "brand": "SundayUp",
        "size": "M",
        "direct_category_ids": {"ebay": "63861"},
        "ebay_specifics": {"department": "Women"},
    }
    with (
        patch.object(ebay_listings.EbayClient, "connect", AsyncMock(return_value=client)),
        patch.object(ebay_listings.marketplace_schemas, "ebay_aspects", AsyncMock(return_value=_dress_schema())),
        patch.object(ebay_listings, "_regional_listing_fields", AsyncMock(return_value={
            "category_id": "63861", "marketplace_id": "EBAY_US", "variations": None,
        })),
    ):
        with pytest.raises(ListingProblem, match="eBay needs Dress Length"):
            asyncio.run(ebay_listings.check_relist_readiness(snapshot, {}, "conv-dress-1"))


def test_ebay_relist_readiness_accepts_imported_category_prefixed_aspect():
    client = _FakeEbayClient(sku_exists=False)
    snapshot = {
        "title": "SundayUp M Sundress",
        "description": "Summer dress",
        "price": 13.5,
        "brand": "SundayUp",
        "size": "M",
        "direct_category_ids": {"ebay": "63861"},
        "ebay_specifics": {"department": "Women", "63861_Dress Length": "Midi"},
    }
    with (
        patch.object(ebay_listings.EbayClient, "connect", AsyncMock(return_value=client)),
        patch.object(ebay_listings.marketplace_schemas, "ebay_aspects", AsyncMock(return_value=_dress_schema())),
        patch.object(ebay_listings, "_regional_listing_fields", AsyncMock(return_value={
            "category_id": "63861", "marketplace_id": "EBAY_US", "variations": None,
        })),
    ):
        asyncio.run(ebay_listings.check_relist_readiness(snapshot, {}, "conv-dress-2"))


def test_ebay_relist_readiness_refuses_sku_already_owned_on_ebay():
    client = _FakeEbayClient(sku_exists=True)
    snapshot = {
        "title": "Teddi 16 Faux Suede Shirt",
        "description": "Button up shirt",
        "price": 9.0,
        "sku": "A20",
        "brand": "Teddi",
        "size": "16",
        "direct_category_ids": {"ebay": "63861"},
        "ebay_specifics": {"department": "Women", "Dress Length": "Midi"},
    }
    with (
        patch.object(ebay_listings.EbayClient, "connect", AsyncMock(return_value=client)),
        patch.object(ebay_listings.marketplace_schemas, "ebay_aspects", AsyncMock(return_value=_dress_schema())),
        patch.object(ebay_listings, "_regional_listing_fields", AsyncMock(return_value={
            "category_id": "63861", "marketplace_id": "EBAY_US", "variations": None,
        })),
    ):
        with pytest.raises(ListingProblem, match="eBay already has an item with SKU A20"):
            asyncio.run(ebay_listings.check_relist_readiness(snapshot, {}, "conv-sku-1"))
        # Once this item owns its SKU on eBay, the check succeeds without calling GET.
        client.calls.clear()
        asyncio.run(ebay_listings.check_relist_readiness(snapshot, {"ebay_inventory_written": True}, "conv-sku-1"))
        assert client.calls == []


# --- Scheduled publish busy-slot retry (#2926) ---


def test_native_one_waits_and_succeeds_after_pre_dispatch_marketplace_busy():
    attempts = {"count": 0}

    async def fake_list_now(*_args, **_kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise NativeMarketplaceError(409, "Another Mercari action is running. Wait for it to finish.", reason=BUSY)
        return {"ok": True, "state": "published", "job_id": "job-ok"}

    wait_calls = {"count": 0}

    async def fake_wait_until_free(_name, *, deadline=None):
        assert deadline is not None
        wait_calls["count"] += 1
        return True

    with (
        patch.object(native_marketplaces, "list_now", fake_list_now),
        patch.object(automation_actions, "_wait_until_free", fake_wait_until_free),
        patch.object(automation_actions, "_wait_for_job", AsyncMock(return_value=True)),
        patch.object(automation_actions, "_db_work", AsyncMock(return_value=("completed", None))),
        patch.object(automation_actions.asyncio, "sleep", AsyncMock()),
    ):
        outcome = asyncio.run(automation_actions._native_one("conv-1", "mercari", "rev-1", "list"))

    assert outcome["ok"] is True
    assert attempts["count"] == 2
    assert wait_calls["count"] == 2


def test_native_one_does_not_retry_non_busy_errors():
    attempts = {"count": 0}

    async def fake_list_now(*_args, **_kwargs):
        attempts["count"] += 1
        raise NativeMarketplaceError(400, "Depop needs a size.", reason="missing_fields")

    with (
        patch.object(native_marketplaces, "list_now", fake_list_now),
        patch.object(automation_actions, "_wait_until_free", AsyncMock(return_value=True)),
    ):
        outcome = asyncio.run(automation_actions._native_one("conv-1", "depop", "rev-1", "list"))

    assert outcome["ok"] is False
    assert "Depop needs a size." in outcome["error"]
    assert attempts["count"] == 1


def test_native_one_stops_on_busy_when_deadline_expires():
    async def fake_list_now(*_args, **_kwargs):
        raise NativeMarketplaceError(409, "Another Depop action is running. Wait for it to finish.", reason=BUSY)

    with (
        patch.object(native_marketplaces, "list_now", fake_list_now),
        patch.object(automation_actions, "_wait_until_free", AsyncMock(return_value=True)),
        patch.object(automation_actions, "IDLE_TIMEOUT_S", 0),
    ):
        outcome = asyncio.run(automation_actions._native_one("conv-1", "depop", "rev-1", "list"))

    assert outcome["ok"] is False
    assert "still running" in outcome["error"]


# --- Depop invalid sizes & measurements preflight (#2932) ---


@pytest.mark.parametrize(
    ("category", "size", "depop_size"),
    [
        ("menswear_shirts", "18", ...),
        ("menswear_shirts", "16", ...),
        ("menswear_shirts", "XLT", ...),
        ("kidswear_jeans", "16", ...),
        ("menswear_jeans", "M", "12"),
        ("womenswear_other-tops", "M", "8 Petite"),
        ("womenswear_trousers", "M", "0S"),
        ("womenswear_jeans", "M", "9 REG"),
        ("menswear_shirts", "M", ""),
    ],
)
def test_invalid_depop_size_flags_unoffered_and_blank_sizes(category: str, size: str, depop_size: object):
    listing = _depop_shirt(category=category, size=size, depop_size=depop_size)
    issue = invalid_depop_size(listing)
    assert issue is not None
    assert issue["field"] == "depop_specifics.size"

    validated = validate_listing(copy.deepcopy(listing), 1, selected_marketplaces=["depop"])
    assert any(err["field"] == "depop_specifics.size" for err in validated.errors)

    reqs = depop_requirements(listing, direct_preflight.Context())
    assert any(req["field"] == "depop_specifics.size" and req["blocking"] for req in reqs)


@pytest.mark.parametrize(
    ("category", "size", "depop_size", "region"),
    [
        ("menswear_jeans", "36", ..., "US"),
        ("menswear_shirts", "2XL", ..., "US"),
        ("kidswear_jeans", "16 years", ..., "US"),
        ("menswear_shirts", "M", "M", "US"),
        ("menswear_shirts", "18", ..., "GB"),
    ],
)
def test_invalid_depop_size_accepts_valid_and_non_us_sizes(category: str, size: str, depop_size: object, region: str):
    listing = _depop_shirt(category=category, size=size, depop_size=depop_size, region=region)
    assert invalid_depop_size(listing) is None


def test_invalid_depop_size_skips_captured_native_form():
    listing = _depop_shirt(category="menswear_shirts", size="18")
    listing[native_contract.KEY] = {"depop": {"fields": [{"path": "depop_specifics.size", "options": ["18"]}]}}
    assert invalid_depop_size(listing) is None


def test_invalid_depop_size_skips_coded_form_aspect_size():
    listing = _depop_shirt(category="menswear_shirts", size="18")
    listing["form"] = {"aspects": {"menswear_shirts_size": "5"}}
    assert invalid_depop_size(listing) is None


def test_native_preflight_refuses_invalid_depop_measurement_and_size_without_opening_job(migrated_engine):
    Session = sessionmaker(bind=migrated_engine)
    db = Session()
    try:
        sleeve_id, size_id = new_id(), new_id()
        sleeve_rev, size_rev = new_id(), new_id()
        for conv_id, rev_id, listing in (
            (sleeve_id, sleeve_rev, _depop_shirt(size="M", sleeve="Short sleeve")),
            (size_id, size_rev, _depop_shirt(size="18")),
        ):
            db.add(Conversation(id=conv_id))
            db.add(ListingRevision(id=rev_id, conversation_id=conv_id, listing_json=listing, source="edit"))
            db.add(Listing(conversation_id=conv_id, current_revision_id=rev_id))
        db.commit()

        with pytest.raises(NativeMarketplaceError) as sleeve_exc:
            native_marketplaces._preflight(db, sleeve_id, "depop", ListRequest(revision_id=sleeve_rev))
        assert sleeve_exc.value.status_code == 400
        assert "Short sleeve" in str(sleeve_exc.value)

        with pytest.raises(NativeMarketplaceError) as size_exc:
            native_marketplaces._preflight(db, size_id, "depop", ListRequest(revision_id=size_rev))
        assert size_exc.value.status_code == 400
        assert "18" in str(size_exc.value)
    finally:
        db.close()


def test_depop_relist_check_refuses_invalid_measurement_and_size_before_chrome(migrated_engine):
    Session = sessionmaker(bind=migrated_engine)
    db = Session()
    try:
        sleeve_id, size_id = new_id(), new_id()
        sleeve_rev, size_rev = new_id(), new_id()
        for conv_id, rev_id, listing in (
            (sleeve_id, sleeve_rev, _depop_shirt(size="M", sleeve="Short")),
            (size_id, size_rev, _depop_shirt(size="16")),
        ):
            db.add(Conversation(id=conv_id))
            db.add(ListingRevision(id=rev_id, conversation_id=conv_id, listing_json=listing, source="edit"))
            db.add(Listing(conversation_id=conv_id, current_revision_id=rev_id))
        db.commit()

        async def run_in_session(fn, *args, **kwargs):
            return fn(db, *args, **kwargs)

        chrome_mock = AsyncMock(side_effect=AssertionError("Chrome should not be called"))
        with (
            patch.object(native_marketplaces, "in_worker_session", run_in_session),
            patch.object(native_marketplaces.browser_bridge, "request", chrome_mock),
        ):
            with pytest.raises(NativeMarketplaceError, match="Short"):
                asyncio.run(native_marketplaces.check_depop_relist_size_and_shipping(sleeve_id, sleeve_rev, 20.0))
            with pytest.raises(NativeMarketplaceError, match="16"):
                asyncio.run(native_marketplaces.check_depop_relist_size_and_shipping(size_id, size_rev, 20.0))
        chrome_mock.assert_not_called()
    finally:
        db.close()
