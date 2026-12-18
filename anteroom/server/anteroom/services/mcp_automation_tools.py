"""MCP tools for inspecting and configuring Anteroom automations.

Read tools (``get_draft_schedule``, ``get_automations``) need ``listings:read``.
Write tools configure unattended marketplace automations (Auto-Relist rules and
cadence, Scheduled Draft Publishing cadence, promotion automations, eBay offer
rules, and post-sale delist / auto-adjust quantity) and therefore require the
granted-only ``marketplaces:publish`` permission plus ``confirm=true`` on every
mutation. Each handler delegates to the same service layer, validation, and
subscription checks as the web UI.
"""
from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from anteroom.services import promotion_automations as _promo_service
from anteroom.services.mcp_schema import READ_ANNOTATIONS, prop, tool_def


class _PromoWaterfallStep(BaseModel):
    discount_percent: Annotated[int, Field(strict=True, ge=1, le=99)]
    delay_minutes: Annotated[int, Field(strict=True, ge=0, le=43200)]


class _PromoFollowConfig(BaseModel):
    reciprocal_24h: bool = False
    new_active_sellers_cap: Annotated[int, Field(strict=True, ge=0, le=_promo_service.MAX_DAILY_FOLLOWS)] = 0
    unfollow_cap: Annotated[int, Field(strict=True, ge=0, le=_promo_service.MAX_DAILY_UNFOLLOWS)] = 0
    unsubscribe_live_shows: bool = False


_PromoIds = Annotated[
    list[Annotated[str, Field(max_length=64)]],
    Field(max_length=_promo_service.MAX_LISTED_ITEMS),
]


class _PromoAutomationPayload(BaseModel):
    marketplace: Literal["poshmark", "mercari", "depop"]
    action: Literal["share", "offer", "bundle_offer", "follow"]
    name: Annotated[str, Field(max_length=80)] = ""
    scope: Literal["all", "items"] = "all"
    conversation_ids: _PromoIds = Field(default_factory=list)
    excluded_ids: _PromoIds = Field(default_factory=list)
    min_days_listed: Annotated[int, Field(strict=True, ge=0, le=365)] = 0
    share_order: Literal["newest", "oldest", "random"] | None = None
    speed: Literal["slow", "normal", "fast"] | None = None
    daily_cap: Annotated[int, Field(strict=True, ge=1, le=_promo_service.MAX_DAILY_SHARES)] | None = None
    times: Annotated[list[Annotated[str, Field(max_length=5)]], Field(max_length=_promo_service.MAX_TIMES)] = Field(default_factory=list)
    timezone: Annotated[str, Field(max_length=64)] | None = None
    share_modes: list[Literal["self", "party", "community"]] | None = None
    hourly_schedule: dict[str, Literal["none", "low", "medium", "high"]] | None = None
    discount_percent: Annotated[int, Field(strict=True, ge=1, le=99)] | None = None
    minimum_price: Annotated[str, Field(max_length=20)] | None = None
    min_likes: Annotated[int, Field(strict=True, ge=1, le=1000)] | None = None
    shipping_label: Annotated[str, Field(max_length=80)] | None = None
    waterfall_steps: list[_PromoWaterfallStep] | None = Field(default=None, max_length=5)
    bundle_pause_minutes: Annotated[int, Field(strict=True, ge=1, le=1440)] | None = None
    bundle_min_items: Annotated[int, Field(strict=True, ge=1, le=20)] | None = None
    bundle_comment: Annotated[str, Field(max_length=500)] | None = None
    follow_config: _PromoFollowConfig | None = None

RELIST_MARKETPLACES = ("poshmark", "ebay", "mercari", "depop")
PROMO_MARKETPLACES = ("poshmark", "mercari", "depop")
PROMO_ACTIONS = ("share", "offer", "bundle_offer", "follow")
PROMO_OPERATIONS = ("create", "update", "enable", "pause", "pause_all", "delete")
EBAY_OFFER_OPERATIONS = ("enable_all", "pause")

_CONFIRM_SCHEMA = prop(
    "boolean",
    "Must be true: the seller explicitly asked for this automation change.",
)
_WEEKDAYS_SCHEMA = prop(
    "array",
    "Active days of week (0=Monday through 6=Sunday).",
    items=prop("integer", minimum=0, maximum=6),
    min_items=1,
    max_items=7,
)


def _write_annotations(*, destructive: bool = False) -> dict[str, bool]:
    return {
        "readOnlyHint": False,
        "destructiveHint": destructive,
        "idempotentHint": False,
        "openWorldHint": True,
    }


TOOLS: list[dict[str, Any]] = [
    tool_def(
        "get_draft_schedule",
        "Get draft publishing schedule",
        "Read the seller's Scheduled Draft Publishing cadence (daily limit, time window, "
        "active weekdays, timezone, next open slots) and currently scheduled drafts. Read-only.",
        {
            "timezone": prop("string", "Optional IANA timezone fallback if cadence is not configured yet (e.g. America/Chicago)."),
            "limit": prop("integer", "Maximum scheduled drafts to return.", minimum=1, maximum=200, default=50),
        },
        annotations=READ_ANNOTATIONS,
    ),
    tool_def(
        "get_automations",
        "Get all automation settings",
        "Read the seller's configured automations in one snapshot: Auto-Relist rules and cadence, "
        "Scheduled Draft Publishing cadence, promotion automations (Poshmark sharing, offers to "
        "likers, bundle offers, follows), eBay auto-offer policy/rules, incoming buyer offer "
        "rules, and post-sale delist / auto-adjust quantity settings. Read-only.",
        {
            "timezone": prop("string", "Optional IANA timezone fallback for unconfigured cadences (e.g. America/Chicago)."),
        },
        annotations=READ_ANNOTATIONS,
    ),
    tool_def(
        "set_auto_relist_rule",
        "Configure Auto-Relist rule",
        "Update one named marketplace's Auto-Relist or eBay Auto-Recreate rule (poshmark, ebay, "
        "mercari, or depop — never 'all'). Omitted fields keep their current saved values. "
        "Requires confirm=true and Marketplaces permission set to Publish, update and delist.",
        {
            "marketplace": prop("string", "Marketplace rule to update (one at a time).", enum=RELIST_MARKETPLACES),
            "enabled": prop("boolean", "Turn unattended Auto-Relist on or off for this marketplace."),
            "min_age_days": prop("integer", "Minimum days listed before relisting (30–365 for Poshmark/Mercari/Depop; 1–365 for eBay).", minimum=1, maximum=365),
            "ebay_recreate_before_gtc_minutes": prop("integer", "eBay only: minutes before 30-day GTC renewal to recreate (5–1440).", minimum=5, maximum=1440),
            "daily_cap": prop("integer", "Maximum listings to relist per day for this marketplace (1–100).", minimum=1, maximum=100),
            # No empty-string enum value: Gemini refuses the whole tool list over one (#2911).
            "price_adjust_mode": prop("string", "Optional price drop mode on relist: 'percent', 'amount', or 'none' to keep the same price.", enum=["percent", "amount", "none"]),
            "price_adjust_value": prop("number", "Positive price drop step (percentage or dollar amount). Required when price_adjust_mode is percent or amount."),
            "price_floor": prop("number", "Minimum price floor in dollars (or null to clear). Protects margin during price drops.", minimum=0),
            "clear_price_floor": prop("boolean", "Set true to clear the saved price floor."),
            "refresh_enabled": prop("boolean", "Rebuild the listing from sold comps when it reaches its price floor. Requires enabled and a positive price floor."),
            "replace_locked_copy": prop("boolean", "Allow a floor refresh to replace seller-locked title, description, and tags."),
            "max_refresh_cycles": prop("integer", "Maximum floor refresh cycles for one item (1–3).", minimum=1, maximum=3),
            "max_regenerations_per_day": prop("integer", "Maximum floor refreshes prepared per day for this marketplace (1–100).", minimum=1, maximum=100),
            "filters": prop("object", "Optional eligibility filters (min_likes, max_likes, conditions, min_price, max_price, keywords, labels)."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["marketplace", "confirm"],
        annotations=_write_annotations(destructive=True),
    ),
    tool_def(
        "set_buyer_offer_rule",
        "Configure incoming buyer offer rule",
        "Save one marketplace's incoming buyer offer rule (ebay, poshmark, mercari, or depop). "
        "Offers at or above the floor queue an Accept approval, offers inside the counter band "
        "queue a Counter approval at the floor, and lower offers follow below_band_action. "
        "Nothing is sent without the seller's approval. Requires confirm=true and Marketplaces "
        "permission set to Publish, update and delist.",
        {
            "marketplace": prop("string", "Marketplace for this offer rule.", enum=["ebay", "poshmark", "mercari", "depop"]),
            "floor": prop("number", "Shared minimum offer in dollars; omit or null to use each item's saved offer floor."),
            "counter_band_min": prop("number", "Lowest buyer offer in dollars that queues a Counter approval.", minimum=0.01),
            "counter_band_max": prop("number", "Highest buyer offer in dollars that queues a Counter approval.", minimum=0.01),
            "below_band_action": prop("string", "What to do with offers below the counter band.", enum=["decline", "leave_unanswered"]),
            "enabled": prop("boolean", "Turn this offer rule on or save it paused."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["marketplace", "counter_band_min", "counter_band_max", "enabled", "confirm"],
        annotations=_write_annotations(destructive=True),
    ),
    tool_def(
        "set_auto_relist_cadence",
        "Configure Auto-Relist cadence",
        "Update the daily Auto-Relist time window, active weekdays, timezone, or enabled state "
        "and reflow scheduled relists. Omitted fields keep their current values. Requires "
        "confirm=true and Marketplaces permission set to Publish, update and delist.",
        {
            "enabled": prop("boolean", "Spread relists across the daily cadence window."),
            "window_start": prop("string", "Daily start time in 24-hour HH:MM format (e.g. '09:00')."),
            "window_end": prop("string", "Daily end time in 24-hour HH:MM format (e.g. '17:00')."),
            "weekdays": _WEEKDAYS_SCHEMA,
            "timezone": prop("string", "IANA timezone name (e.g. 'America/Chicago')."),
            "start_next_day": prop("boolean", "Start scheduling on the next active day instead of today."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["confirm"],
        annotations=_write_annotations(destructive=False),
    ),
    tool_def(
        "set_draft_schedule_cadence",
        "Configure draft publishing cadence",
        "Update the Scheduled Draft Publishing daily limit, time window, active weekdays, or "
        "timezone and reflow queued cadence drafts. Omitted fields keep their current values. "
        "Requires confirm=true and Marketplaces permission set to Publish, update and delist.",
        {
            "daily_limit": prop("integer", "Maximum scheduled drafts to publish per day (1–100).", minimum=1, maximum=100),
            "window_start": prop("string", "Daily start time in 24-hour HH:MM format (e.g. '09:00')."),
            "window_end": prop("string", "Daily end time in 24-hour HH:MM format (e.g. '17:00')."),
            "weekdays": _WEEKDAYS_SCHEMA,
            "timezone": prop("string", "IANA timezone name (e.g. 'America/Chicago')."),
            "start_next_day": prop("boolean", "Start new cadence slots on the next active day instead of today."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["confirm"],
        annotations=_write_annotations(destructive=False),
    ),
    tool_def(
        "unschedule_drafts",
        "Unschedule drafts",
        "Cancel scheduled future publishes for the named draft conversation IDs. Requires "
        "confirm=true and Marketplaces permission set to Publish, update and delist.",
        {
            "conversation_ids": prop("array", "Draft listing / conversation IDs to unschedule.", items=prop("string"), min_items=1, max_items=200),
            "reason": prop("string", "Optional reason recorded in the schedule log."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["conversation_ids", "confirm"],
        annotations=_write_annotations(destructive=False),
    ),
    tool_def(
        "manage_promotion_automation",
        "Manage promotion automations",
        "Create, update, enable, pause, pause all, or delete promotion automations (Poshmark "
        "sharing, Poshmark/Mercari/Depop offers to likers, Poshmark bundle offers, and Poshmark "
        "follows). Creating or updating saves the rule paused; call operation='enable' to turn it "
        "on. Requires confirm=true and Marketplaces permission set to Publish, update and delist.",
        {
            "operation": prop("string", "Action to perform.", enum=PROMO_OPERATIONS),
            "automation_id": prop("string", "Automation ID (required for update, enable, pause, delete)."),
            "marketplace": prop("string", "Marketplace for create/update.", enum=PROMO_MARKETPLACES),
            "action": prop("string", "Promotion action type for create/update.", enum=PROMO_ACTIONS),
            "name": prop("string", "Optional display name for create/update."),
            "scope": prop("string", "Target scope for create/update.", enum=["all", "items"]),
            "conversation_ids": prop("array", "Target item IDs when scope='items'.", items=prop("string")),
            "excluded_ids": prop("array", "Item IDs excluded from this rule.", items=prop("string")),
            "min_days_listed": prop("integer", "Minimum days listed filter (0–365).", minimum=0, maximum=365),
            "share_order": prop("string", "Poshmark share order.", enum=["newest", "oldest", "random"]),
            "speed": prop("string", "Poshmark share speed.", enum=["slow", "normal", "fast"]),
            "daily_cap": prop("integer", "Daily cap for sharing.", minimum=1, maximum=8000),
            "times": prop("array", "Scheduled daily HH:MM times.", items=prop("string")),
            "timezone": prop("string", "IANA timezone name (e.g. 'America/Chicago')."),
            "share_modes": prop("array", "Poshmark share modes.", items=prop("string", enum=["self", "party", "community"])),
            "hourly_schedule": prop("object", "24-hour intensity map ('0'..'23' -> 'none'|'low'|'medium'|'high')."),
            "discount_percent": prop("integer", "Offer discount percentage (1–99).", minimum=1, maximum=99),
            "minimum_price": prop("string", "Optional shared minimum price floor (e.g. '10.00')."),
            "min_likes": prop("integer", "Minimum likes required before sending offers.", minimum=1, maximum=1000),
            "shipping_label": prop("string", "Poshmark shipping discount label."),
            "waterfall_steps": prop("array", "Optional multi-step offer waterfall [{discount_percent, delay_minutes}].", items=prop("object")),
            "bundle_pause_minutes": prop("integer", "Minutes to wait before sending a Poshmark bundle offer.", minimum=1, maximum=1440),
            "bundle_min_items": prop("integer", "Minimum items in bundle.", minimum=1, maximum=20),
            "bundle_comment": prop("string", "Optional comment sent with bundle offers."),
            "follow_config": prop("object", "Poshmark follow/unfollow settings."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["operation", "confirm"],
        annotations=_write_annotations(destructive=True),
    ),
    tool_def(
        "manage_ebay_offer_automation",
        "Manage eBay offer automation",
        "Enable all-listings eBay auto-offers or pause eBay offer automation (one rule_id or all "
        "eBay offer rules). Requires confirm=true and Marketplaces permission set to Publish, "
        "update and delist.",
        {
            "operation": prop("string", "Action to perform.", enum=EBAY_OFFER_OPERATIONS),
            "discount_percent": prop("integer", "Offer discount percentage (5–99) for enable_all.", minimum=5, maximum=99),
            "minimum_price": prop("string", "Optional shared minimum price floor (e.g. '10.00') for enable_all."),
            "waterfall_steps": prop("array", "Optional waterfall steps [{discount_percent, delay_minutes}] for enable_all.", items=prop("object")),
            "rule_id": prop("string", "Optional specific eBay offer rule ID to pause (omit to pause all)."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["operation", "confirm"],
        annotations=_write_annotations(destructive=True),
    ),
    tool_def(
        "set_sale_automation_settings",
        "Configure post-sale automations",
        "Update post-sale automation toggles: Delist the other marketplaces (autodelist), "
        "Auto-adjust quantity on multi-quantity sales, and per-marketplace sale detection. "
        "Requires confirm=true and Marketplaces permission set to Publish, update and delist.",
        {
            "autodelist": prop("boolean", "Automatically delist the item on other live marketplaces after a sale."),
            "auto_adjust_quantity": prop("boolean", "Decrement remaining quantity on other marketplaces instead of delisting when stock > 0."),
            "sale_detection": prop("object", "Map of marketplace name to boolean (e.g. {'ebay': true, 'poshmark': true})."),
            "confirm": _CONFIRM_SCHEMA,
        },
        required=["confirm"],
        annotations=_write_annotations(destructive=True),
    ),
]

_READ_TOOLS = frozenset({"get_draft_schedule", "get_automations"})
PERMISSIONS: dict[str, tuple[str, str]] = {
    tool["name"]: (("listings", "read") if tool["name"] in _READ_TOOLS else ("marketplaces", "publish"))
    for tool in TOOLS
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_confirm(args: dict[str, Any], action: str) -> None:
    if args.get("confirm") is not True:
        raise ValueError(
            f"Set confirm=true only once the seller has asked you to {action}. Nothing changed."
        )


def _opt_str(args: dict[str, Any], key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string.")
    cleaned = value.strip()
    return cleaned or None


def _opt_bool(args: dict[str, Any], key: str) -> bool | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean.")
    return value


def _opt_int(args: dict[str, Any], key: str) -> int | None:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer.")
    return value


def _opt_number(args: dict[str, Any], key: str) -> float | None:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{key} must be a finite number.")
    return float(value)


def _opt_weekdays(args: dict[str, Any], fallback: list[int]) -> list[int]:
    raw = args.get("weekdays")
    if raw is None:
        return list(fallback)
    if not isinstance(raw, list) or not raw:
        raise ValueError("weekdays must be a non-empty list of integers from 0 (Monday) to 6 (Sunday).")
    days: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("weekdays must contain integers from 0 (Monday) to 6 (Sunday).")
        days.append(item)
    return days


def _limit(args: dict[str, Any], *, default: int = 50, maximum: int = 200) -> int:
    raw = args.get("limit", default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"limit must be an integer between 1 and {maximum}.")
    return max(1, min(raw, maximum))


def _ebay_offers_summary(db: Session) -> dict[str, Any]:
    from anteroom.services import ebay_offers

    raw = ebay_offers.status(db)
    all_listings = raw.get("listings") or []
    active_rules = [
        {
            "conversation_id": item.get("conversationId"),
            "title": item.get("title"),
            "listing_id": item.get("listingId"),
            "rule_id": item.get("ruleId"),
            "enabled": bool(item.get("enabled")),
            "discount_percent": item.get("discountPercent"),
            "minimum_price": item.get("minimumPrice"),
            "waterfall_steps": item.get("waterfallSteps"),
        }
        for item in all_listings
        if item.get("ruleId") is not None
    ]
    enabled_count = sum(1 for item in active_rules if item["enabled"])
    return {
        "connected": bool(raw.get("connected")),
        "policy": raw.get("allListings"),
        "last_check": raw.get("lastCheck"),
        "last_error": raw.get("lastError"),
        "enabled_rule_count": enabled_count,
        "total_rule_count": len(active_rules),
        "rules": active_rules[:50],
    }


# ---------------------------------------------------------------------------
# Read handlers
# ---------------------------------------------------------------------------


def _tool_get_draft_schedule(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import draft_scheduling

    tz = _opt_str(args, "timezone")
    limit = _limit(args, default=50, maximum=200)
    cadence = draft_scheduling.get_cadence(db, timezone=tz)
    drafts = draft_scheduling.list_scheduled_drafts(db)
    scheduled_count = sum(1 for d in drafts if d.get("scheduled_status") in ("scheduled", "publishing"))
    return {
        "cadence": cadence,
        "scheduled_count": scheduled_count,
        "total_count": len(drafts),
        "drafts": drafts[:limit],
    }


def _tool_get_automations(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import auto_relist, buyer_inbox, draft_scheduling, promotion_automations, user_settings

    tz = _opt_str(args, "timezone")
    return {
        "auto_relist": {
            "cadence": auto_relist.get_cadence(db, timezone=tz),
            "rules": auto_relist.list_rules(db),
        },
        "draft_schedule_cadence": draft_scheduling.get_cadence(db, timezone=tz),
        "promotion_automations": promotion_automations.listing(db),
        "buyer_offer_rules": buyer_inbox.offer_rules(db),
        "ebay_offers": _ebay_offers_summary(db),
        "sale_detection": {
            "enabled": user_settings.get_sale_detection(),
            "autodelist": user_settings.autodelist_enabled(),
            "auto_adjust_quantity": user_settings.auto_adjust_quantity_enabled(),
        },
    }


# ---------------------------------------------------------------------------
# Write handlers
# ---------------------------------------------------------------------------


def _tool_set_auto_relist_rule(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import auto_relist, subscriptions

    raw_market = str(args.get("marketplace") or "").strip().lower()
    if raw_market in {"all", "every", "everywhere", "*"}:
        raise ValueError("Name one marketplace at a time (poshmark, ebay, mercari, or depop). Never 'all'.")
    if raw_market not in RELIST_MARKETPLACES:
        raise ValueError(f"Unknown marketplace: {raw_market or '(blank)'}. Use: {', '.join(RELIST_MARKETPLACES)}.")
    _require_confirm(args, f"update Auto-Relist settings for {raw_market}")

    existing = next((r for r in auto_relist.list_rules(db) if r.get("marketplace") == raw_market), {})
    body: dict[str, Any] = {
        "enabled": existing.get("enabled", False),
        "min_age_days": existing.get("min_age_days", auto_relist.MIN_AGE_DAYS_STANDARD),
        "ebay_recreate_before_gtc_minutes": existing.get("ebay_recreate_before_gtc_minutes"),
        "daily_cap": existing.get("daily_cap", auto_relist.DEFAULT_DAILY_CAP),
        "refresh_enabled": existing.get("refresh_enabled", False),
        "replace_locked_copy": existing.get("replace_locked_copy", True),
        "max_refresh_cycles": existing.get("max_refresh_cycles", 1),
        "max_regenerations_per_day": existing.get("max_regenerations_per_day", 1),
        "price_adjust_mode": existing.get("price_adjust_mode"),
        "price_adjust_value": existing.get("price_adjust_value"),
        "price_floor": existing.get("price_floor"),
        "filters": existing.get("filters") or {},
    }

    if "enabled" in args and args["enabled"] is not None:
        val = _opt_bool(args, "enabled")
        body["enabled"] = bool(val)
    if "min_age_days" in args and args["min_age_days"] is not None:
        body["min_age_days"] = _opt_int(args, "min_age_days")
    if "ebay_recreate_before_gtc_minutes" in args:
        val = args["ebay_recreate_before_gtc_minutes"]
        body["ebay_recreate_before_gtc_minutes"] = None if val is None else _opt_int(args, "ebay_recreate_before_gtc_minutes")
    if "daily_cap" in args and args["daily_cap"] is not None:
        body["daily_cap"] = _opt_int(args, "daily_cap")
    if "refresh_enabled" in args and args["refresh_enabled"] is not None:
        body["refresh_enabled"] = _opt_bool(args, "refresh_enabled")
    if "replace_locked_copy" in args and args["replace_locked_copy"] is not None:
        body["replace_locked_copy"] = _opt_bool(args, "replace_locked_copy")
    if "max_refresh_cycles" in args and args["max_refresh_cycles"] is not None:
        body["max_refresh_cycles"] = _opt_int(args, "max_refresh_cycles")
    if "max_regenerations_per_day" in args and args["max_regenerations_per_day"] is not None:
        body["max_regenerations_per_day"] = _opt_int(args, "max_regenerations_per_day")
    if "price_adjust_mode" in args:
        mode = args["price_adjust_mode"]
        # "" stays accepted from clients still holding the schema from before "none" (#2911).
        if mode is None or str(mode).strip().lower() in ("", "none"):
            body["price_adjust_mode"] = None
            body["price_adjust_value"] = None
        else:
            body["price_adjust_mode"] = str(mode).strip().lower()
    if "price_adjust_value" in args:
        body["price_adjust_value"] = _opt_number(args, "price_adjust_value")
    if args.get("clear_price_floor") is True:
        body["price_floor"] = None
    elif "price_floor" in args:
        floor = _opt_number(args, "price_floor")
        if floor is not None and floor < 0:
            raise ValueError("price_floor cannot be negative.")
        body["price_floor"] = floor
    if "filters" in args:
        if args["filters"] is not None and not isinstance(args["filters"], dict):
            raise ValueError("filters must be an object.")
        body["filters"] = args["filters"] or {}

    if not body["enabled"] and "refresh_enabled" not in args:
        # Disabling Auto-Relist turns floor refresh off with it, as the web UI does.
        body["refresh_enabled"] = False

    if body["enabled"]:
        subscriptions.require_feature(db, "growth_automations")

    saved = auto_relist.save_rule(db, raw_market, body, confirm=True)
    return {"ok": True, "rule": saved}


def _tool_set_buyer_offer_rule(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import buyer_inbox
    from anteroom.services.ebay_api import money_cents

    _require_confirm(args, "save an incoming buyer offer rule")
    marketplace = str(args.get("marketplace") or "").strip().lower()
    if marketplace not in buyer_inbox.OFFER_ACTION_MARKETPLACES:
        raise ValueError(
            f"Unknown marketplace: {marketplace or '(blank)'}. Use: {', '.join(buyer_inbox.OFFER_ACTION_MARKETPLACES)}."
        )
    floor_raw = args.get("floor")
    floor = _opt_number(args, "floor") if floor_raw is not None else None
    if floor is not None and floor <= 0:
        raise ValueError("floor must be a positive dollar amount.")
    band_min = _opt_number(args, "counter_band_min")
    band_max = _opt_number(args, "counter_band_max")
    if band_min is None or band_max is None:
        raise ValueError("counter_band_min and counter_band_max are required dollar amounts.")
    if band_min <= 0 or band_max <= 0:
        raise ValueError("counter_band_min and counter_band_max must be positive dollar amounts.")
    if band_min > band_max:
        raise ValueError("counter_band_min cannot be more than counter_band_max.")
    below = str(args.get("below_band_action") or "decline").strip().lower()
    if below not in ("decline", "leave_unanswered"):
        raise ValueError("below_band_action must be decline or leave_unanswered.")
    enabled = _opt_bool(args, "enabled")
    if enabled is None:
        raise ValueError("enabled is required (true to turn the rule on, false to save it paused).")
    try:
        saved = buyer_inbox.save_offer_rule(
            db, marketplace,
            floor_cents=money_cents(floor) if floor is not None else None,
            counter_band_min_cents=money_cents(band_min),
            counter_band_max_cents=money_cents(band_max),
            below_band_action=below,
            enabled=enabled,
            confirm=True,
        )
    except buyer_inbox.OfferRuleError as exc:
        raise ValueError(str(exc)) from exc
    return {"ok": True, "rule": saved}


def _tool_set_auto_relist_cadence(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import auto_relist

    _require_confirm(args, "update the Auto-Relist cadence")
    current = auto_relist.get_cadence(db)
    enabled = _opt_bool(args, "enabled")
    window_start = _opt_str(args, "window_start") or str(current["window_start"])
    window_end = _opt_str(args, "window_end") or str(current["window_end"])
    weekdays = _opt_weekdays(args, list(current["weekdays"]))
    timezone = _opt_str(args, "timezone") or str(current["timezone"])
    start_next_day = _opt_bool(args, "start_next_day")

    saved = auto_relist.save_cadence(
        db,
        enabled=bool(current["enabled"]) if enabled is None else enabled,
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=timezone,
        start_next_day=bool(current["start_next_day"]) if start_next_day is None else start_next_day,
    )
    return {"ok": True, "cadence": saved}


def _tool_set_draft_schedule_cadence(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import draft_scheduling

    _require_confirm(args, "update the draft publishing cadence")
    current = draft_scheduling.get_cadence(db)
    daily_limit = _opt_int(args, "daily_limit")
    window_start = _opt_str(args, "window_start") or str(current["window_start"])
    window_end = _opt_str(args, "window_end") or str(current["window_end"])
    weekdays = _opt_weekdays(args, list(current["weekdays"]))
    timezone = _opt_str(args, "timezone") or str(current["timezone"])
    start_next_day = _opt_bool(args, "start_next_day")

    saved = draft_scheduling.save_cadence(
        db,
        daily_limit=int(current["daily_limit"]) if daily_limit is None else daily_limit,
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=timezone,
        start_next_day=bool(current["start_next_day"]) if start_next_day is None else start_next_day,
    )
    return {"ok": True, "cadence": saved}


def _tool_unschedule_drafts(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import draft_scheduling

    _require_confirm(args, "unschedule these drafts")
    raw_ids = args.get("conversation_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValueError("conversation_ids must be a non-empty list of draft IDs.")
    if len(raw_ids) > 200:
        raise ValueError("Unschedule at most 200 drafts at once.")
    ids = [str(item).strip() for item in raw_ids if str(item or "").strip()]
    if not ids:
        raise ValueError("conversation_ids must contain at least one valid ID.")
    reason = _opt_str(args, "reason")
    result = draft_scheduling.bulk_unschedule(db, ids, reason=reason)
    return {"ok": True, **result}


_PROMO_BODY_FIELDS = (
    "marketplace",
    "action",
    "name",
    "scope",
    "conversation_ids",
    "excluded_ids",
    "min_days_listed",
    "share_order",
    "speed",
    "daily_cap",
    "times",
    "timezone",
    "share_modes",
    "hourly_schedule",
    "discount_percent",
    "minimum_price",
    "min_likes",
    "shipping_label",
    "waterfall_steps",
    "bundle_pause_minutes",
    "bundle_min_items",
    "bundle_comment",
    "follow_config",
)


def _tool_manage_promotion_automation(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import promotion_automations, subscriptions
    from anteroom.services.listing_promotions import PromotionError

    operation = str(args.get("operation") or "").strip().lower()
    if operation not in PROMO_OPERATIONS:
        raise ValueError(f"operation must be one of: {', '.join(PROMO_OPERATIONS)}.")
    _require_confirm(args, f"{operation} promotion automation")

    automation_id = _opt_str(args, "automation_id")
    try:
        if operation == "pause_all":
            paused = promotion_automations.pause(db)
            return {"ok": True, "operation": "pause_all", "paused": paused}
        if operation in {"update", "enable", "pause", "delete"} and not automation_id:
            raise ValueError(f"automation_id is required for operation '{operation}'.")
        if operation == "pause":
            promotion_automations.pause(db, automation_id)
            return {"ok": True, "operation": "pause", "automation_id": automation_id}
        if operation == "delete":
            assert automation_id is not None
            promotion_automations.delete(db, automation_id)
            return {"ok": True, "operation": "delete", "automation_id": automation_id}
        if operation == "enable":
            assert automation_id is not None
            subscriptions.require_feature(db, "growth_automations")
            enabled = promotion_automations.enable(db, automation_id)
            return {"ok": True, "operation": "enable", "automation": enabled}
        # create or update — validate through the strict Pydantic schema matching the UI route
        raw_body = {key: args[key] for key in _PROMO_BODY_FIELDS if key in args and args[key] is not None}
        try:
            validated = _PromoAutomationPayload.model_validate(raw_body)
        except ValidationError as exc:
            first = exc.errors()[0]
            loc = ".".join(str(part) for part in first.get("loc", ()))
            msg = first.get("msg") or "Invalid promotion automation field."
            raise ValueError(f"{loc}: {msg}" if loc else msg) from exc
        saved = promotion_automations.save(db, validated.model_dump(), automation_id if operation == "update" else None)
        return {"ok": True, "operation": operation, "automation": saved}
    except PromotionError as exc:
        raise ValueError(str(exc)) from exc


def _tool_manage_ebay_offer_automation(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import ebay_offers, subscriptions
    from anteroom.services.marketplace_accounts import SignInRequired

    operation = str(args.get("operation") or "").strip().lower()
    if operation not in EBAY_OFFER_OPERATIONS:
        raise ValueError(f"operation must be one of: {', '.join(EBAY_OFFER_OPERATIONS)}.")
    _require_confirm(args, f"{operation} eBay offer automation")

    try:
        if operation == "pause":
            rule_id = _opt_str(args, "rule_id")
            result = ebay_offers.pause(db, rule_id)
            return {"ok": True, "operation": "pause", "result": result}
        discount_percent = _opt_int(args, "discount_percent")
        if discount_percent is None or not (5 <= discount_percent <= 99):
            raise ValueError("discount_percent must be an integer between 5 and 99.")
        minimum_price = _opt_str(args, "minimum_price")
        waterfall_steps = args.get("waterfall_steps")
        if waterfall_steps is not None and not isinstance(waterfall_steps, list):
            raise ValueError("waterfall_steps must be a list of {discount_percent, delay_minutes} objects.")
        subscriptions.require_feature(db, "growth_automations")
        result = ebay_offers.enable_all(db, discount_percent, minimum_price, waterfall_steps=waterfall_steps)
        return {"ok": True, "operation": "enable_all", "result": result}
    except SignInRequired as exc:
        raise ValueError(str(exc)) from exc


def _tool_set_sale_automation_settings(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services.chrome_sales import clear_check_error
    from anteroom.services.user_settings import (
        SALE_DETECTION_MARKETS,
        auto_adjust_quantity_enabled,
        autodelist_enabled,
        get_sale_detection,
        set_auto_adjust_quantity,
        set_autodelist,
        set_sale_detection,
    )

    _require_confirm(args, "update post-sale automation settings")
    autodelist = _opt_bool(args, "autodelist")
    auto_adjust = _opt_bool(args, "auto_adjust_quantity")
    raw_detection = args.get("sale_detection")
    if raw_detection is not None and not isinstance(raw_detection, dict):
        raise ValueError("sale_detection must be an object mapping marketplace names to booleans.")
    if autodelist is None and auto_adjust is None and not raw_detection:
        raise ValueError("Provide at least one of autodelist, auto_adjust_quantity, or sale_detection.")

    validated_detection: list[tuple[str, bool]] = []
    if raw_detection:
        for market, enabled in raw_detection.items():
            if not isinstance(enabled, bool):
                raise ValueError(f"sale_detection.{market} must be a boolean.")
            name = str(market or "").strip().lower()
            if name not in SALE_DETECTION_MARKETS:
                raise ValueError(
                    f"Unknown sale_detection marketplace: {market}. Use: {', '.join(SALE_DETECTION_MARKETS)}."
                )
            validated_detection.append((name, enabled))

    for name, enabled in validated_detection:
        set_sale_detection(name, enabled)
        if not enabled:
            clear_check_error(name)
    if autodelist is not None:
        set_autodelist(autodelist)
    if auto_adjust is not None:
        set_auto_adjust_quantity(auto_adjust)

    return {
        "ok": True,
        "sale_detection": {
            "enabled": get_sale_detection(),
            "autodelist": autodelist_enabled(),
            "auto_adjust_quantity": auto_adjust_quantity_enabled(),
        },
    }


HANDLERS = {
    "get_draft_schedule": _tool_get_draft_schedule,
    "get_automations": _tool_get_automations,
    "set_auto_relist_rule": _tool_set_auto_relist_rule,
    "set_buyer_offer_rule": _tool_set_buyer_offer_rule,
    "set_auto_relist_cadence": _tool_set_auto_relist_cadence,
    "set_draft_schedule_cadence": _tool_set_draft_schedule_cadence,
    "unschedule_drafts": _tool_unschedule_drafts,
    "manage_promotion_automation": _tool_manage_promotion_automation,
    "manage_ebay_offer_automation": _tool_manage_ebay_offer_automation,
    "set_sale_automation_settings": _tool_set_sale_automation_settings,
}
