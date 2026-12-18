"""Tests for MCP automation inspection and configuration tools."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.automation import (
    DraftScheduleCadence,
    MarketplaceRelistLog,
    MarketplaceRelistRule,
    MarketplaceRelistSchedule,
    RelistScheduleCadence,
    ScheduledPublishLog,
)
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.buyer_inbox import BuyerOfferRule
from anteroom.models.ebay_offer import EbayOfferPolicy, EbayOfferRule
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.mcp_token import McpAccessToken, McpOAuthConnection
from anteroom.models.promotion_automation import PromotionAutomation, PromotionRun
from anteroom.services import draft_scheduling, ebay_offers, mcp_automation_tools, user_settings
from anteroom.services.listing_persistence import save_revision

AUTOMATION_WRITE_TOOLS = {
    "set_auto_relist_rule",
    "set_buyer_offer_rule",
    "set_auto_relist_cadence",
    "set_draft_schedule_cadence",
    "unschedule_drafts",
    "manage_promotion_automation",
    "manage_ebay_offer_automation",
    "set_sale_automation_settings",
}


def _wipe_tables() -> None:
    with SessionLocal() as db:
        for model in (
            McpAccessToken,
            McpOAuthConnection,
            MarketplaceRelistSchedule,
            MarketplaceRelistLog,
            MarketplaceRelistRule,
            RelistScheduleCadence,
            DraftScheduleCadence,
            ScheduledPublishLog,
            PromotionRun,
            PromotionAutomation,
            BuyerOfferRule,
            EbayOfferRule,
            EbayOfferPolicy,
            Photo,
            Listing,
            ListingRevision,
            Conversation,
        ):
            db.query(model).delete()
        db.commit()
    user_settings.set_autodelist(False)
    user_settings.set_auto_adjust_quantity(False)


@pytest.fixture(autouse=True)
def _clean_tables():
    _wipe_tables()
    try:
        yield
    finally:
        _wipe_tables()


def _rpc(client: TestClient, method: str, params: dict | None = None, headers: dict | None = None):
    return client.post(
        "/api/mcp",
        headers=headers or {},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


def _call(client: TestClient, name: str, arguments: dict | None = None, headers: dict | None = None):
    resp = _rpc(client, "tools/call", {"name": name, "arguments": arguments or {}}, headers=headers)
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    text = result["content"][0]["text"]
    if result.get("isError"):
        return None, text
    return json.loads(text), None


def _make_token(client: TestClient, *, name: str, permissions: dict[str, str]) -> dict[str, str]:
    created = client.post("/api/settings/mcp-tokens", json={"name": name, "permissions": permissions})
    assert created.status_code == 201, created.text
    return {"Authorization": f"Bearer {created.json()['token']}"}


def _seed_validated_draft(title: str = "Patagonia Fleece Jacket M") -> tuple[str, str]:
    conv_id = uuid.uuid4().hex[:12]
    with SessionLocal() as db:
        db.add(Conversation(id=conv_id, title=title, status="draft", created_at=datetime.now(UTC)))
        db.commit()
        rev = save_revision(
            db,
            conv_id,
            {
                "title": title,
                "description": "Warm fleece jacket in great pre-owned condition.",
                "brand": "Patagonia",
                "size": "M",
                "condition": "Good",
                "price": 38.0,
                "primaryColor": "Blue",
                "category_path": "Women > Coats & Jackets > Fleece",
                "direct_category_ids": {"poshmark": "000e8975d97b4e80ef00a955"},
                "poshmark_specifics": {"size": "M", "color": ["Blue"]},
            },
            "edit",
        )
        return conv_id, rev.id


def test_automation_write_tools_require_marketplaces_publish_permission():
    client = TestClient(app)
    read_headers = _make_token(
        client,
        name="Read only",
        permissions={"listings": "read", "analytics": "read", "attention": "read", "marketplaces": "none"},
    )
    draft_headers = _make_token(
        client,
        name="Draft only",
        permissions={"listings": "write", "analytics": "read", "attention": "write", "marketplaces": "draft"},
    )
    publish_headers = _make_token(
        client,
        name="Full publish",
        permissions={"listings": "write", "analytics": "read", "attention": "write", "marketplaces": "publish"},
    )

    # Without token (seller's own session), granted-only write tools are hidden and refused.
    no_token_names = {t["name"] for t in _rpc(client, "tools/list").json()["result"]["tools"]}
    assert {"get_draft_schedule", "get_automations"} <= no_token_names
    assert AUTOMATION_WRITE_TOOLS.isdisjoint(no_token_names)

    # Read-only and draft-only tokens cannot see or call write automation tools.
    for hdrs in (read_headers, draft_headers):
        names = {t["name"] for t in _rpc(client, "tools/list", headers=hdrs).json()["result"]["tools"]}
        assert {"get_draft_schedule", "get_automations"} <= names
        assert AUTOMATION_WRITE_TOOLS.isdisjoint(names)
        for tool in AUTOMATION_WRITE_TOOLS:
            data, err = _call(client, tool, {"confirm": True}, headers=hdrs)
            assert data is None and err is not None
            assert "not allowed" in err.lower()

    # Token with marketplaces:publish sees all automation write tools.
    pub_names = {t["name"] for t in _rpc(client, "tools/list", headers=publish_headers).json()["result"]["tools"]}
    assert AUTOMATION_WRITE_TOOLS <= pub_names
    assert set(mcp_automation_tools.HANDLERS) <= pub_names


def test_auto_relist_rule_and_cadence_partial_updates_and_confirm():
    client = TestClient(app)
    hdrs = _make_token(
        client,
        name="Relist agent",
        permissions={"listings": "read", "analytics": "none", "attention": "none", "marketplaces": "publish"},
    )

    # Confirm is required.
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {"marketplace": "poshmark", "enabled": True, "min_age_days": 60, "daily_cap": 10, "confirm": False},
        headers=hdrs,
    )
    assert data is None and err is not None and "confirm=true" in err

    # Never accepts "all".
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {"marketplace": "all", "daily_cap": 15, "confirm": True},
        headers=hdrs,
    )
    assert data is None and err is not None and "never 'all'" in err.lower()

    # Initial save for Poshmark.
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {
            "marketplace": "poshmark",
            "enabled": True,
            "min_age_days": 60,
            "daily_cap": 10,
            "price_adjust_mode": "percent",
            "price_adjust_value": 10,
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["enabled"] is True
    assert data["rule"]["min_age_days"] == 60
    assert data["rule"]["daily_cap"] == 10
    assert data["rule"]["price_floor"] is None

    # Partial update: bump daily_cap and add price_floor without wiping min_age_days or enabled.
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {"marketplace": "poshmark", "daily_cap": 20, "price_floor": 8.5, "confirm": True},
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["enabled"] is True
    assert data["rule"]["min_age_days"] == 60
    assert data["rule"]["daily_cap"] == 20
    assert data["rule"]["price_adjust_mode"] == "percent"
    assert data["rule"]["price_adjust_value"] == 10.0
    assert data["rule"]["price_floor"] == 8.5

    # "none" turns the price drop off (Gemini refuses an empty-string enum value, #2911).
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {"marketplace": "poshmark", "price_adjust_mode": "none", "confirm": True},
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["price_adjust_mode"] is None
    assert data["rule"]["price_adjust_value"] is None
    assert data["rule"]["daily_cap"] == 20

    # Update Auto-Relist cadence.
    data, err = _call(
        client,
        "set_auto_relist_cadence",
        {
            "enabled": True,
            "window_start": "10:00",
            "window_end": "18:00",
            "timezone": "America/Chicago",
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["cadence"]["window_start"] == "10:00"
    assert data["cadence"]["window_end"] == "18:00"
    assert data["cadence"]["timezone"] == "America/Chicago"

    # Snapshot reflects saved values.
    snap, err = _call(client, "get_automations", {}, headers=hdrs)
    assert err is None and snap is not None
    assert snap["auto_relist"]["cadence"]["window_start"] == "10:00"
    posh_rule = next(r for r in snap["auto_relist"]["rules"] if r["marketplace"] == "poshmark")
    assert posh_rule["daily_cap"] == 20
    assert posh_rule["price_floor"] == 8.5
    assert snap["buyer_offer_rules"]["rules"][0]["configured"] is False


def test_auto_relist_floor_refresh_and_buyer_offer_rule():
    client = TestClient(app)
    hdrs = _make_token(
        client,
        name="Refresh Agent",
        permissions={"listings": "read", "analytics": "none", "attention": "none", "marketplaces": "publish"},
    )

    # Seed a rule with a price adjustment and floor, then enable floor refresh.
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {
            "marketplace": "poshmark",
            "enabled": True,
            "min_age_days": 60,
            "daily_cap": 20,
            "price_adjust_mode": "percent",
            "price_adjust_value": 10,
            "price_floor": 8,
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["refresh_enabled"] is False

    refreshed, err = _call(
        client,
        "set_auto_relist_rule",
        {
            "marketplace": "poshmark",
            "refresh_enabled": True,
            "replace_locked_copy": False,
            "max_refresh_cycles": 2,
            "max_regenerations_per_day": 3,
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and refreshed is not None
    assert refreshed["rule"]["refresh_enabled"] is True
    assert refreshed["rule"]["replace_locked_copy"] is False
    assert refreshed["rule"]["max_refresh_cycles"] == 2
    assert refreshed["rule"]["max_regenerations_per_day"] == 3
    assert refreshed["rule"]["enabled"] is True
    assert refreshed["rule"]["daily_cap"] == 20
    assert refreshed["rule"]["price_floor"] == 8.0

    # A partial update keeps the saved refresh settings.
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {"marketplace": "poshmark", "daily_cap": 25, "confirm": True},
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["daily_cap"] == 25
    assert data["rule"]["refresh_enabled"] is True
    assert data["rule"]["replace_locked_copy"] is False
    assert data["rule"]["max_refresh_cycles"] == 2
    assert data["rule"]["max_regenerations_per_day"] == 3

    # Turning Auto-Relist off stops floor refresh with it, matching the web UI.
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {"marketplace": "poshmark", "enabled": False, "confirm": True},
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["enabled"] is False
    assert data["rule"]["refresh_enabled"] is False
    assert data["rule"]["price_floor"] == 8.0

    # Refresh cannot be enabled without a positive price floor.
    data, err = _call(
        client,
        "set_auto_relist_rule",
        {"marketplace": "mercari", "enabled": True, "price_adjust_mode": "none", "refresh_enabled": True, "confirm": True},
        headers=hdrs,
    )
    assert data is None and err is not None
    assert "price adjustment and a positive price floor" in err

    # Save and turn on an incoming buyer offer rule; dollars convert to cents.
    data, err = _call(
        client,
        "set_buyer_offer_rule",
        {
            "marketplace": "poshmark",
            "floor": 8,
            "counter_band_min": 5,
            "counter_band_max": 8,
            "below_band_action": "decline",
            "enabled": True,
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["enabled"] is True
    assert data["rule"]["floor_cents"] == 800
    assert data["rule"]["counter_band_min_cents"] == 500
    assert data["rule"]["counter_band_max_cents"] == 800
    assert data["rule"]["below_band_action"] == "decline"

    snap, err = _call(client, "get_automations", {}, headers=hdrs)
    assert err is None and snap is not None
    rules = {rule["marketplace"]: rule for rule in snap["buyer_offer_rules"]["rules"]}
    assert set(rules) == {"ebay", "poshmark", "mercari", "depop"}
    assert rules["poshmark"]["configured"] is True
    assert rules["poshmark"]["enabled"] is True
    assert rules["poshmark"]["floor_cents"] == 800

    # Save paused (enabled=false) works and requires confirm.
    data, err = _call(
        client,
        "set_buyer_offer_rule",
        {
            "marketplace": "ebay",
            "counter_band_min": 5,
            "counter_band_max": 10,
            "enabled": False,
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and data is not None
    assert data["rule"]["enabled"] is False
    assert data["rule"]["floor_cents"] is None

    data, err = _call(
        client,
        "set_buyer_offer_rule",
        {"marketplace": "ebay", "counter_band_min": 5, "counter_band_max": 10, "enabled": True, "confirm": False},
        headers=hdrs,
    )
    assert data is None and err is not None and "confirm=true" in err

    # Invalid marketplaces, bands, floors, and actions are refused.
    for bad in (
        {"marketplace": "etsy", "counter_band_min": 5, "counter_band_max": 10},
        {"marketplace": "ebay", "counter_band_min": 10, "counter_band_max": 5},
        {"marketplace": "ebay", "floor": 0, "counter_band_min": 5, "counter_band_max": 10},
        {"marketplace": "ebay", "floor": 8.999, "counter_band_min": 5, "counter_band_max": 10},
        {"marketplace": "ebay", "counter_band_min": 5, "counter_band_max": 10, "below_band_action": "ignore"},
    ):
        data, err = _call(
            client,
            "set_buyer_offer_rule",
            {**bad, "enabled": True, "confirm": True},
            headers=hdrs,
        )
        assert data is None and err is not None


def test_draft_schedule_cadence_and_publish_listing_cadence_mode(monkeypatch):
    client = TestClient(app)
    hdrs = _make_token(
        client,
        name="Cadence Agent",
        permissions={"listings": "read", "analytics": "none", "attention": "none", "marketplaces": "publish"},
    )

    # Configure daily listing cadence.
    saved, err = _call(
        client,
        "set_draft_schedule_cadence",
        {
            "daily_limit": 7,
            "window_start": "09:00",
            "window_end": "17:00",
            "weekdays": [0, 1, 2, 3, 4, 5, 6],
            "timezone": "America/Chicago",
            "start_next_day": True,
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and saved is not None
    assert saved["cadence"]["daily_limit"] == 7
    assert saved["cadence"]["timezone"] == "America/Chicago"

    conv_id, rev_id = _seed_validated_draft()
    monkeypatch.setattr(
        draft_scheduling,
        "_validate_ready",
        lambda db, cid, marketplaces=None: (
            db.query(Listing).filter_by(conversation_id=cid).first(),
            db.query(ListingRevision).filter_by(id=rev_id).first(),
        ),
    )

    # Mutual exclusivity check: schedule_mode="cadence" + publish_at is refused.
    future = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    data, err = _call(
        client,
        "publish_listing",
        {
            "conversation_id": conv_id,
            "marketplaces": ["poshmark"],
            "expected_revision_id": rev_id,
            "confirm": True,
            "schedule_mode": "cadence",
            "publish_at": future,
        },
        headers=hdrs,
    )
    assert data is None and err is not None and "not both" in err.lower()

    # Schedule onto the cadence queue.
    scheduled, err = _call(
        client,
        "publish_listing",
        {
            "conversation_id": conv_id,
            "marketplaces": ["poshmark"],
            "expected_revision_id": rev_id,
            "confirm": True,
            "schedule_mode": "cadence",
        },
        headers=hdrs,
    )
    assert err is None and scheduled is not None
    assert scheduled["outcome"] == "scheduled"
    assert scheduled["schedule"]["scheduled_mode"] == "cadence"
    assert scheduled["schedule"]["scheduled_status"] == "scheduled"

    # Read back via get_draft_schedule.
    sched, err = _call(client, "get_draft_schedule", {}, headers=hdrs)
    assert err is None and sched is not None
    assert sched["cadence"]["daily_limit"] == 7
    assert sched["scheduled_count"] == 1
    assert sched["drafts"][0]["conversation_id"] == conv_id

    # Verify requested_by attribution.
    with SessionLocal() as db:
        listing = db.query(Listing).filter_by(conversation_id=conv_id).first()
        assert listing is not None
        assert listing.scheduled_requested_by == "mcp:Cadence Agent"

    # Unschedule via unschedule_drafts.
    unsched, err = _call(
        client,
        "unschedule_drafts",
        {"conversation_ids": [conv_id], "reason": "Seller paused queue", "confirm": True},
        headers=hdrs,
    )
    assert err is None and unsched is not None
    assert len(unsched["unscheduled"]) == 1
    assert unsched["unscheduled"][0]["conversation_id"] == conv_id

    sched_after, err = _call(client, "get_draft_schedule", {}, headers=hdrs)
    assert err is None and sched_after is not None
    assert sched_after["scheduled_count"] == 0


def test_promotion_ebay_offer_and_sale_automation_tools(monkeypatch):
    client = TestClient(app)
    hdrs = _make_token(
        client,
        name="Promo Agent",
        permissions={"listings": "read", "analytics": "none", "attention": "none", "marketplaces": "publish"},
    )

    # Create a Poshmark share promotion automation (saved paused).
    created, err = _call(
        client,
        "manage_promotion_automation",
        {
            "operation": "create",
            "marketplace": "poshmark",
            "action": "share",
            "name": "Daily Closet Share",
            "scope": "all",
            "share_order": "newest",
            "speed": "normal",
            "daily_cap": 1000,
            "times": ["09:00", "17:00"],
            "timezone": "America/Chicago",
            "confirm": True,
        },
        headers=hdrs,
    )
    assert err is None and created is not None
    auto_id = created["automation"]["id"]
    assert created["automation"]["enabled"] is False

    # Enable -> pause -> delete.
    enabled, err = _call(
        client,
        "manage_promotion_automation",
        {"operation": "enable", "automation_id": auto_id, "confirm": True},
        headers=hdrs,
    )
    assert err is None and enabled is not None
    assert enabled["automation"]["enabled"] is True

    paused, err = _call(
        client,
        "manage_promotion_automation",
        {"operation": "pause", "automation_id": auto_id, "confirm": True},
        headers=hdrs,
    )
    assert err is None and paused is not None

    deleted, err = _call(
        client,
        "manage_promotion_automation",
        {"operation": "delete", "automation_id": auto_id, "confirm": True},
        headers=hdrs,
    )
    assert err is None and deleted is not None

    # eBay offer automation delegates to ebay_offers.enable_all / pause.
    calls: list[tuple[str, tuple]] = []
    monkeypatch.setattr(
        ebay_offers,
        "enable_all",
        lambda db, pct, min_price, waterfall_steps=None: calls.append(("enable_all", (pct, min_price))) or {"enabled": True, "discountPercent": pct},
    )
    monkeypatch.setattr(
        ebay_offers,
        "pause",
        lambda db, rule_id=None: calls.append(("pause", (rule_id,))) or {"paused": 1},
    )
    eb_en, err = _call(
        client,
        "manage_ebay_offer_automation",
        {"operation": "enable_all", "discount_percent": 15, "minimum_price": "10.00", "confirm": True},
        headers=hdrs,
    )
    assert err is None and eb_en is not None and eb_en["result"]["discountPercent"] == 15
    eb_pause, err = _call(
        client,
        "manage_ebay_offer_automation",
        {"operation": "pause", "confirm": True},
        headers=hdrs,
    )
    assert err is None and eb_pause is not None
    assert calls == [("enable_all", (15, "10.00")), ("pause", (None,))]

    # Post-sale automation settings.
    sale_res, err = _call(
        client,
        "set_sale_automation_settings",
        {"autodelist": True, "auto_adjust_quantity": True, "sale_detection": {"ebay": True}, "confirm": True},
        headers=hdrs,
    )
    assert err is None and sale_res is not None
    assert sale_res["sale_detection"]["autodelist"] is True
    assert sale_res["sale_detection"]["auto_adjust_quantity"] is True
    assert sale_res["sale_detection"]["enabled"]["ebay"] is True


def test_automation_validation_and_ebay_summary_regressions(monkeypatch):
    client = TestClient(app)
    hdrs = _make_token(
        client,
        name="Validation Agent",
        permissions={"listings": "read", "analytics": "none", "attention": "none", "marketplaces": "publish"},
    )

    # 1. get_automations surfaces allListings policy and flat ruleId entries from ebay_offers.status.
    monkeypatch.setattr(
        ebay_offers,
        "status",
        lambda db: {
            "connected": True,
            "allListings": {"enabled": True, "discountPercent": 15, "minimumPrice": "10.00"},
            "lastCheck": "2026-12-10T00:00:00Z",
            "lastError": None,
            "listings": [
                {
                    "conversationId": "c1",
                    "title": "Jacket",
                    "listingId": "111",
                    "ruleId": "r1",
                    "enabled": True,
                    "discountPercent": 15,
                    "minimumPrice": "10.00",
                    "waterfallSteps": None,
                },
                {"conversationId": "c2", "title": "No Rule", "listingId": "222", "ruleId": None},
            ],
        },
    )
    snap, err = _call(client, "get_automations", {}, headers=hdrs)
    assert err is None and snap is not None
    assert snap["ebay_offers"]["policy"] == {"enabled": True, "discountPercent": 15, "minimumPrice": "10.00"}
    assert snap["ebay_offers"]["enabled_rule_count"] == 1
    assert snap["ebay_offers"]["total_rule_count"] == 1
    assert snap["ebay_offers"]["rules"][0]["rule_id"] == "r1"

    # 2. set_sale_automation_settings validates all entries before persisting any.
    user_settings.set_sale_detection("ebay", True)
    data, err = _call(
        client,
        "set_sale_automation_settings",
        {"sale_detection": {"ebay": False, "unknown_market": True}, "confirm": True},
        headers=hdrs,
    )
    assert data is None and err is not None
    assert user_settings.get_sale_detection()["ebay"] is True

    # 3. set_auto_relist_rule rejects negative price_floor, bools, and non-numeric types.
    for bad in ({"price_floor": -5}, {"price_floor": {}}, {"price_floor": True}, {"price_adjust_value": True}):
        data, err = _call(
            client,
            "set_auto_relist_rule",
            {"marketplace": "poshmark", **bad, "confirm": True},
            headers=hdrs,
        )
        assert data is None and err is not None

    # 4. Cadence setters reject non-list weekdays; promotion automation rejects bool ints and malformed types.
    data, err = _call(client, "set_auto_relist_cadence", {"weekdays": 1, "confirm": True}, headers=hdrs)
    assert data is None and err is not None
    data, err = _call(client, "set_draft_schedule_cadence", {"weekdays": [True], "confirm": True}, headers=hdrs)
    assert data is None and err is not None
    data, err = _call(
        client,
        "manage_promotion_automation",
        {"operation": "create", "marketplace": "poshmark", "action": "share", "daily_cap": True, "confirm": True},
        headers=hdrs,
    )
    assert data is None and err is not None
