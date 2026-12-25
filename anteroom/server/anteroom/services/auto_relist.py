"""Per-marketplace unattended Auto-Relist and eBay Auto-Recreate (OFF by default).

Approved by the seller on 2026-11-22 (see AGENTS.md Invariant):
- Per-marketplace rules for Poshmark, eBay, Mercari, and Depop are OFF by default.
- Minimum 30-day cycle on Poshmark/Mercari/Depop; eBay recreate mode targets ~30 minutes
  before the monthly 30-day GTC renewal.
- Enforces a seller daily cap (max 100/day/marketplace), optional price adjustment
  (% or $ step with floor), and filters (likers/watchers, condition, price range,
  keywords, labels).
- Atomically swaps the old listing ID for the new listing ID across tracking tables
  so post-sale auto-delisting stays pinned.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import math
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.orm import Session, load_only

from anteroom.database import in_worker_session
from anteroom.models.automation import (
    DraftScheduleCadence,
    MarketplaceRelistLog,
    MarketplaceRelistRule,
    MarketplaceRelistSchedule,
    RelistScheduleCadence,
)
from anteroom.models.conversation import Conversation, new_id
from anteroom.models.ebay_offer import EbayOfferRule
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_promotion import MarketplaceOfferFloor
from anteroom.models.marketplace_listing import LIVE_STATES, UNSETTLED_STATES, MarketplaceListing
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.repositories.item_summaries import ItemSummary, summary_columns
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ListingRepo
from anteroom.services import clock, listing_persistence, seller_catalog_cache
from anteroom.services import listing_refresh
from anteroom.services.api_job_lock import start_gate
from anteroom.services.automation_age import ListedIndex, resolve_listed_at
from anteroom.services.cadence_schedule import (
    DEFAULT_CADENCE_WEEKDAYS as DEFAULT_RELIST_CADENCE_WEEKDAYS,
    DEFAULT_CADENCE_WINDOW_END as DEFAULT_RELIST_CADENCE_WINDOW_END,
    DEFAULT_CADENCE_WINDOW_START as DEFAULT_RELIST_CADENCE_WINDOW_START,
    CadenceWindowConfig as _RelistCadenceConfig,
    allocate_cadence_slots,
    local_date as _local_date,
    local_day_bounds_utc,
    lock_seller_cadence,
    normalize_cadence_weekdays,
    resolve_safe_timezone,
    upsert_cadence_row as _upsert_singleton_cadence,
    validate_cadence_window,
    validate_hhmm as _shared_validate_hhmm,
    validate_timezone as _shared_validate_timezone,
)
from anteroom.services.chrome_listing import (
    mercari_smart_pricing_cap,
    mercari_smart_pricing_ceiling,
    mercari_smart_pricing_meets_price,
    mercari_whole_dollars,
    poshmark_fractional_price_error,
    poshmark_smart_minimum,
)
from anteroom.services.listing_result import ListingProblem
from anteroom.services.relist_candidate import RelistCandidate, check_price, freeze, materialize
from anteroom.services.marketplace_delist import listings_for
from anteroom.services.marketplace_identity import listing_id as extract_listing_id
from anteroom.services.seller_overrides import (
    CANONICAL_PRICE,
    _write_locks,
    locked_paths,
    price_for,
    set_path,
)
from anteroom.services.vendoo_import import merge_notes, parse_notes

log = logging.getLogger("anteroom.auto_relist")

RELIST_MARKETPLACES = ("poshmark", "ebay", "mercari", "depop")
CADENCE_RELIST_MARKETPLACES = ("poshmark", "mercari", "depop")
MIN_AGE_DAYS_STANDARD = 30
MAX_DAILY_CAP = 100
DEFAULT_DAILY_CAP = 25
DEFAULT_EBAY_GTC_MINUTES = 30
MAX_SCHEDULED_PER_MARKETPLACE = 100
CADENCE_MISSED_SLOT_GRACE = timedelta(minutes=60)
RELIST_SKIP_DURATION = timedelta(hours=24)
EBAY_GTC_CYCLE = timedelta(days=30)
EBAY_CYCLE_DEDUPE_WINDOW = timedelta(hours=25)
RELIST_RETRY_BACKOFF = timedelta(hours=6)
# Non-eBay relists act on listings stale for days, under a daily cap: a pass every half hour
# misses nothing. eBay GTC rules can target a narrow 5–29 minute pre-renewal window, so their
# interval scales to half that window (clamped to 2–30 minutes).
# anteroom_private.due_automation_owners() wakes owners on the exact same schedule.
AUTO_RELIST_TICK_INTERVAL = timedelta(minutes=30)
MIN_EBAY_RELIST_TICK_MINUTES = 2
BACKOFF_STATUSES = (
    "failed",
    "down_needs_relist",
)
CAP_COUNTED_STATUSES = ("completed", "relist_pending", "failed", "down_needs_relist")
DELIST_BLOCKERS = ("signed_out", "challenge", "chrome_unavailable", "rate_limited")
RULE_DISABLED_AFTER_DELETE = "The relist rule was turned off after deletion. Review the listing before recreating it."
# How long a relist cancelled mid-delete waits to put its price back.
RESTORE_PRICE_DEADLINE_S = 30.0


class AutoRelistError(ValueError):
    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _now() -> datetime:
    return clock.naive_utc_now()


def _as_naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def tick_interval_for_rule(
    marketplace: str,
    ebay_recreate_before_gtc_minutes: int | None = None,
) -> timedelta:
    """Return how often scheduled sweeps should recheck ``marketplace``."""
    max_minutes = int(AUTO_RELIST_TICK_INTERVAL.total_seconds() // 60)
    if marketplace != "ebay":
        return AUTO_RELIST_TICK_INTERVAL
    window = DEFAULT_EBAY_GTC_MINUTES if ebay_recreate_before_gtc_minutes is None else int(ebay_recreate_before_gtc_minutes)
    minutes = min(max_minutes, max(MIN_EBAY_RELIST_TICK_MINUTES, window // 2))
    return timedelta(minutes=minutes)


def _rule_is_due(
    marketplace: str,
    last_run_at: datetime | None,
    ebay_recreate_before_gtc_minutes: int | None,
    now: datetime,
) -> bool:
    if last_run_at is None:
        return True
    last_run = _as_naive_utc(last_run_at)
    assert last_run is not None
    return last_run <= now - tick_interval_for_rule(marketplace, ebay_recreate_before_gtc_minutes)


def _validate_hhmm(value: str, label: str) -> tuple[str, int]:
    return _shared_validate_hhmm(value, label, AutoRelistError)


def _validate_timezone(tz_name: str | None) -> tuple[str, ZoneInfo]:
    return _shared_validate_timezone(tz_name, AutoRelistError)


def _validate_cadence_fields(
    *,
    enabled: bool,
    window_start: str,
    window_end: str,
    weekdays: list[int] | tuple[int, ...],
    timezone: str,
    start_next_day: bool,
) -> _RelistCadenceConfig:
    start_str, end_str, days, tz_name = validate_cadence_window(
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=timezone,
        empty_days_message="Choose at least one active day for the relist cadence.",
        err_cls=AutoRelistError,
    )
    return _RelistCadenceConfig(
        enabled=bool(enabled),
        window_start=start_str,
        window_end=end_str,
        weekdays=days,
        timezone=tz_name,
        start_next_day=bool(start_next_day),
        configured=True,
    )


def _effective_cadence(db: Session, *, fallback_timezone: str | None = None) -> _RelistCadenceConfig:
    row = db.query(RelistScheduleCadence).first()
    if row is None:
        candidate_tz = fallback_timezone
        if not candidate_tz:
            draft_tz = db.scalar(select(DraftScheduleCadence.timezone).limit(1))
            if isinstance(draft_tz, str) and draft_tz.strip():
                candidate_tz = draft_tz.strip()
        return _RelistCadenceConfig(
            enabled=False,
            window_start=DEFAULT_RELIST_CADENCE_WINDOW_START,
            window_end=DEFAULT_RELIST_CADENCE_WINDOW_END,
            weekdays=DEFAULT_RELIST_CADENCE_WEEKDAYS,
            timezone=resolve_safe_timezone(candidate_tz),
            start_next_day=False,
            configured=False,
        )
    return _RelistCadenceConfig(
        enabled=bool(row.enabled),
        window_start=row.window_start or DEFAULT_RELIST_CADENCE_WINDOW_START,
        window_end=row.window_end or DEFAULT_RELIST_CADENCE_WINDOW_END,
        weekdays=normalize_cadence_weekdays(row.weekdays, DEFAULT_RELIST_CADENCE_WEEKDAYS),
        timezone=resolve_safe_timezone(row.timezone),
        start_next_day=bool(row.start_next_day),
        configured=True,
    )


def _allocate_relist_slots(
    cfg: _RelistCadenceConfig,
    *,
    daily_limit: int,
    count: int,
    moment: datetime,
    occupied_by_day: dict[date, list[datetime]],
    done_today: int,
) -> list[datetime]:
    return allocate_cadence_slots(
        cfg,
        daily_limit=daily_limit,
        count=count,
        moment=moment,
        occupied_by_day=occupied_by_day,
        done_today=done_today,
        err_cls=AutoRelistError,
        horizon_error="Could not find open relist cadence slots within the scheduling horizon.",
    )


def _lock_relist_cadence(db: Session) -> None:
    """Serialize relist cadence reflows per seller until the transaction ends (Postgres only)."""
    lock_seller_cadence(db, "anteroom-relist-cadence")


def _has_due_cadence_schedules(
    db: Session,
    last_run_by_market: dict[str, datetime | None],
    now: datetime,
) -> bool:
    enabled_markets = set(last_run_by_market) & set(CADENCE_RELIST_MARKETPLACES)
    if not enabled_markets:
        return False
    cadence = db.query(RelistScheduleCadence).first()
    if cadence is None or not cadence.enabled:
        return False
    due_rows = (
        db.query(MarketplaceRelistSchedule.marketplace, MarketplaceRelistSchedule.scheduled_for)
        .filter(
            MarketplaceRelistSchedule.status == "scheduled",
            MarketplaceRelistSchedule.marketplace.in_(enabled_markets),
            MarketplaceRelistSchedule.scheduled_for <= now,
        )
        .all()
    )
    for market, scheduled_for in due_rows:
        last_run = last_run_by_market.get(market)
        due_at = _as_naive_utc(scheduled_for)
        if last_run is None or (due_at is not None and last_run < due_at):
            return True
    return False


def has_due_relist_rules(
    db: Session,
    moment: datetime | None = None,
    *,
    ignore_throttle: bool = False,
) -> bool:
    """Return True when any enabled rule or scheduled relist cadence slot is due."""
    now = _as_naive_utc(moment) or _now()
    rows = (
        db.query(
            MarketplaceRelistRule.marketplace,
            MarketplaceRelistRule.last_run_at,
            MarketplaceRelistRule.ebay_recreate_before_gtc_minutes,
        )
        .filter(MarketplaceRelistRule.enabled.is_(True))
        .all()
    )
    if ignore_throttle:
        return bool(rows)
    if any(
        _rule_is_due(marketplace, last_run_at, gtc_minutes, now)
        for marketplace, last_run_at, gtc_minutes in rows
    ):
        return True
    last_run_by_market = {market: _as_naive_utc(last_run) for market, last_run, _ in rows}
    return _has_due_cadence_schedules(db, last_run_by_market, now)


def _relisted_last_24h(db: Session, marketplace: str, moment: datetime) -> int:
    since = moment - timedelta(hours=24)
    return (
        db.query(MarketplaceRelistLog)
        .filter(
            MarketplaceRelistLog.marketplace == marketplace,
            MarketplaceRelistLog.status.in_(CAP_COUNTED_STATUSES),
            MarketplaceRelistLog.created_at >= since,
        )
        .count()
    )


def _relisted_on_local_day(db: Session, marketplace: str, day_local: date, tz: ZoneInfo) -> int:
    day_start_utc, day_end_utc = local_day_bounds_utc(day_local, tz)
    return (
        db.query(MarketplaceRelistLog.id)
        .filter(
            MarketplaceRelistLog.marketplace == marketplace,
            MarketplaceRelistLog.status.in_(CAP_COUNTED_STATUSES),
            MarketplaceRelistLog.created_at >= day_start_utc,
            MarketplaceRelistLog.created_at < day_end_utc,
        )
        .count()
    )


def _relisted_today(
    db: Session,
    marketplace: str,
    moment: datetime,
    *,
    cadence: _RelistCadenceConfig | None = None,
) -> int:
    """Count today's cap usage: local calendar day when cadence spreads slots, rolling 24h otherwise."""
    cfg = cadence if cadence is not None else _effective_cadence(db)
    if cfg.enabled and marketplace in CADENCE_RELIST_MARKETPLACES:
        _, tz = _validate_timezone(cfg.timezone)
        return _relisted_on_local_day(db, marketplace, _local_date(moment, tz), tz)
    return _relisted_last_24h(db, marketplace, moment)


def _schedule_summary_by_market(db: Session) -> dict[str, tuple[int, datetime | None]]:
    rows = (
        db.query(
            MarketplaceRelistSchedule.marketplace,
            func.count(MarketplaceRelistSchedule.id),
            func.min(MarketplaceRelistSchedule.scheduled_for),
        )
        .filter(MarketplaceRelistSchedule.status == "scheduled")
        .group_by(MarketplaceRelistSchedule.marketplace)
        .all()
    )
    return {market: (int(count), next_at) for market, count, next_at in rows}


def _default_rule_view(
    marketplace: str,
    relisted_today: int = 0,
    *,
    scheduled_count: int = 0,
    next_scheduled_at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "marketplace": marketplace,
        "enabled": False,
        "min_age_days": MIN_AGE_DAYS_STANDARD,
        "ebay_recreate_before_gtc_minutes": DEFAULT_EBAY_GTC_MINUTES if marketplace == "ebay" else None,
        "daily_cap": DEFAULT_DAILY_CAP,
        "refresh_enabled": False,
        "replace_locked_copy": True,
        "max_refresh_cycles": 1,
        "max_regenerations_per_day": 1,
        "price_adjust_mode": None,
        "price_adjust_value": None,
        "price_floor": None,
        "filters": {},
        "relisted_today": relisted_today,
        "remaining_today": max(DEFAULT_DAILY_CAP - relisted_today, 0),
        "scheduled_count": scheduled_count,
        "next_scheduled_at": _iso(next_scheduled_at),
        "last_run_at": None,
        "paused_reason": None,
    }


def rule_view(
    db: Session,
    row: MarketplaceRelistRule,
    moment: datetime | None = None,
    *,
    cadence: _RelistCadenceConfig | None = None,
    schedule_summary: dict[str, tuple[int, datetime | None]] | None = None,
) -> dict[str, Any]:
    now = _as_naive_utc(moment) or _now()
    done = _relisted_today(db, row.marketplace, now, cadence=cadence)
    summary = schedule_summary if schedule_summary is not None else _schedule_summary_by_market(db)
    scheduled_count, next_scheduled_at = summary.get(row.marketplace, (0, None))
    return {
        "id": row.id,
        "marketplace": row.marketplace,
        "enabled": bool(row.enabled),
        "min_age_days": int(row.min_age_days),
        "ebay_recreate_before_gtc_minutes": row.ebay_recreate_before_gtc_minutes,
        "daily_cap": int(row.daily_cap),
        "refresh_enabled": row.refresh_enabled,
        "replace_locked_copy": row.replace_locked_copy,
        "max_refresh_cycles": row.max_refresh_cycles,
        "max_regenerations_per_day": row.max_regenerations_per_day,
        "price_adjust_mode": row.price_adjust_mode,
        "price_adjust_value": row.price_adjust_value,
        "price_floor": row.price_floor,
        "filters": dict(row.filters or {}),
        "relisted_today": done,
        "remaining_today": max(int(row.daily_cap) - done, 0),
        "scheduled_count": scheduled_count,
        "next_scheduled_at": _iso(next_scheduled_at),
        "last_run_at": _iso(row.last_run_at),
        "paused_reason": None,
    }


def list_rules(db: Session, *, now: datetime | None = None) -> list[dict[str, Any]]:
    moment = _as_naive_utc(now) or _now()
    cadence = _effective_cadence(db)
    summary = _schedule_summary_by_market(db)
    existing = {row.marketplace: row for row in db.query(MarketplaceRelistRule).all()}
    result = []
    for market in RELIST_MARKETPLACES:
        if market in existing:
            result.append(rule_view(db, existing[market], moment, cadence=cadence, schedule_summary=summary))
        else:
            count, next_at = summary.get(market, (0, None))
            result.append(_default_rule_view(
                market,
                _relisted_today(db, market, moment, cadence=cadence),
                scheduled_count=count,
                next_scheduled_at=next_at,
            ))
    return result


def list_logs(db: Session, *, marketplace: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    query = db.query(MarketplaceRelistLog, Conversation.title).outerjoin(
        Conversation, Conversation.id == MarketplaceRelistLog.conversation_id
    )
    if marketplace:
        query = query.filter(MarketplaceRelistLog.marketplace == marketplace)
    rows = query.order_by(MarketplaceRelistLog.created_at.desc()).limit(min(max(limit, 1), 200)).all()
    return [
        {
            "id": entry.id,
            "conversation_id": entry.conversation_id,
            "title": title,
            "marketplace": entry.marketplace,
            "old_listing_id": entry.old_listing_id,
            "new_listing_id": entry.new_listing_id,
            "old_price": entry.old_price,
            "new_price": entry.new_price,
            "status": entry.status,
            "reason": entry.reason,
            "created_at": _iso(entry.created_at),
        }
        for entry, title in rows
    ]


def _clean_filters(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for int_key in ("min_likes", "max_likes"):
        val = raw.get(int_key)
        if val is not None and val != "":
            try:
                parsed = int(val)
            except (TypeError, ValueError) as exc:
                raise AutoRelistError(f"{int_key} must be a whole number.") from exc
            if parsed < 0:
                raise AutoRelistError(f"{int_key} cannot be negative.")
            cleaned[int_key] = parsed
    if "min_likes" in cleaned and "max_likes" in cleaned and cleaned["min_likes"] > cleaned["max_likes"]:
        raise AutoRelistError("Minimum likers/watchers cannot exceed maximum.")
    for num_key in ("min_price", "max_price"):
        val = raw.get(num_key)
        if val is not None and val != "":
            try:
                parsed_f = float(val)
            except (TypeError, ValueError) as exc:
                raise AutoRelistError(f"{num_key} must be a price.") from exc
            if parsed_f < 0:
                raise AutoRelistError(f"{num_key} cannot be negative.")
            cleaned[num_key] = round(parsed_f, 2)
    if "min_price" in cleaned and "max_price" in cleaned and cleaned["min_price"] > cleaned["max_price"]:
        raise AutoRelistError("Minimum price filter cannot exceed maximum price filter.")
    for list_key in ("conditions", "keywords", "labels"):
        val = raw.get(list_key)
        if isinstance(val, list):
            items = [str(item).strip() for item in val if str(item or "").strip()]
            if items:
                cleaned[list_key] = items[:50]
    return cleaned


def save_rule(db: Session, marketplace: str, body: dict[str, Any], *, confirm: bool = False) -> dict[str, Any]:
    market = str(marketplace or "").strip().lower()
    if market not in RELIST_MARKETPLACES:
        raise AutoRelistError("Auto-relist supports Poshmark, eBay, Mercari, and Depop.")
    enabled = bool(body.get("enabled", False))
    if enabled and confirm is not True:
        raise AutoRelistError("Confirm enabling unattended auto-relist for this marketplace.")

    min_age = int(body.get("min_age_days", MIN_AGE_DAYS_STANDARD))
    if market != "ebay" and min_age < MIN_AGE_DAYS_STANDARD:
        raise AutoRelistError(f"{market.title()} auto-relist requires at least a {MIN_AGE_DAYS_STANDARD}-day minimum age cycle.")
    if not 1 <= min_age <= 365:
        raise AutoRelistError("Minimum age cycle must be between 1 and 365 days.")

    gtc_minutes = body.get("ebay_recreate_before_gtc_minutes")
    if market == "ebay":
        gtc_val = DEFAULT_EBAY_GTC_MINUTES if gtc_minutes is None else int(gtc_minutes)
        if not 5 <= gtc_val <= 1440:
            raise AutoRelistError("eBay GTC recreate window must be between 5 and 1,440 minutes before renewal.")
        gtc_minutes = gtc_val
    else:
        gtc_minutes = None

    daily_cap = int(body.get("daily_cap", DEFAULT_DAILY_CAP))
    if not 1 <= daily_cap <= MAX_DAILY_CAP:
        raise AutoRelistError(f"Daily cap must be between 1 and {MAX_DAILY_CAP} listings per day.")

    price_mode = body.get("price_adjust_mode") or None
    price_value = body.get("price_adjust_value")
    price_floor = body.get("price_floor")
    if price_mode not in (None, "percent", "amount"):
        raise AutoRelistError("Price adjustment mode must be percent, amount, or none.")
    if price_mode is not None:
        if price_value is None:
            raise AutoRelistError("Enter a positive price adjustment step.")
        try:
            price_value = float(price_value)
        except (TypeError, ValueError) as exc:
            raise AutoRelistError("Enter a positive price adjustment step.") from exc
        if not math.isfinite(price_value) or price_value <= 0 or (price_mode == "percent" and price_value >= 100):
            raise AutoRelistError("Enter a valid positive price adjustment step.")
        if price_floor is not None and price_floor != "":
            price_floor = round(float(price_floor), 2)
            if price_floor < 0:
                raise AutoRelistError("Price floor cannot be negative.")
        else:
            price_floor = None
    else:
        price_value = None
        price_floor = round(float(price_floor), 2) if price_floor not in (None, "") else None

    filters = _clean_filters(body.get("filters"))
    refresh = body.get("refresh_enabled", False)
    replace_locked_copy = body.get("replace_locked_copy", True)
    if not isinstance(refresh, bool) or not isinstance(replace_locked_copy, bool):
        raise AutoRelistError("Refresh settings must be true or false.")
    if refresh:
        if body.get("enabled") is not True:
            raise AutoRelistError("Enable Auto-Relist before enabling refresh.")
        if not price_mode or not price_floor or not math.isfinite(price_floor) or price_floor <= 0:
            raise AutoRelistError("Set a price adjustment and a positive price floor before enabling refresh.")
    cycles = body.get("max_refresh_cycles", 1)
    regenerations = body.get("max_regenerations_per_day", 1)
    if type(cycles) is not int or not 1 <= cycles <= 3:
        raise AutoRelistError("Choose between 1 and 3 refresh cycles.")
    if type(regenerations) is not int or not 1 <= regenerations <= daily_cap:
        raise AutoRelistError("Daily regenerations must be at least 1 and cannot exceed the daily relist cap.")

    moment = _now()
    with start_gate(db):
        row = db.query(MarketplaceRelistRule).filter_by(marketplace=market).first()
        if row is None:
            row = MarketplaceRelistRule(id=new_id(), marketplace=market)
            db.add(row)
        row.enabled = enabled
        row.min_age_days = min_age
        row.ebay_recreate_before_gtc_minutes = gtc_minutes
        row.daily_cap = daily_cap
        row.refresh_enabled = refresh
        row.replace_locked_copy = replace_locked_copy
        row.max_refresh_cycles = cycles
        row.max_regenerations_per_day = regenerations
        row.price_adjust_mode = price_mode
        row.price_adjust_value = price_value
        row.price_floor = price_floor
        row.filters = filters
        row.updated_at = moment
        db.flush()
        if market in CADENCE_RELIST_MARKETPLACES:
            if enabled and _effective_cadence(db).enabled:
                sync_relist_schedules(db, marketplace=market, now=moment, commit=False)
            elif not enabled:
                _lock_relist_cadence(db)
                db.query(MarketplaceRelistSchedule).filter(
                    MarketplaceRelistSchedule.marketplace == market,
                ).delete(synchronize_session=False)
        db.commit()
    db.refresh(row)
    return rule_view(db, row, moment)


def _cadence_view(
    db: Session,
    cfg: _RelistCadenceConfig,
    *,
    moment: datetime,
    preview_count: int = 5,
    reflowed_count: int | None = None,
) -> dict[str, Any]:
    _, tz = _validate_timezone(cfg.timezone)
    rules = {
        row.marketplace: row
        for row in db.query(MarketplaceRelistRule)
        .filter(MarketplaceRelistRule.marketplace.in_(CADENCE_RELIST_MARKETPLACES))
        .all()
    }
    enabled_caps = [
        min(int(rule.daily_cap), MAX_DAILY_CAP)
        for rule in rules.values()
        if rule.enabled
    ]
    preview_daily_limit = min(enabled_caps) if enabled_caps else DEFAULT_DAILY_CAP
    next_slots = _allocate_relist_slots(
        cfg,
        daily_limit=preview_daily_limit,
        count=max(1, min(preview_count, preview_daily_limit, 20)),
        moment=moment,
        occupied_by_day={},
        done_today=0,
    )
    scheduled_count = (
        db.query(MarketplaceRelistSchedule.id)
        .filter(MarketplaceRelistSchedule.status == "scheduled")
        .count()
    )
    next_scheduled = (
        db.query(func.min(MarketplaceRelistSchedule.scheduled_for))
        .filter(MarketplaceRelistSchedule.status == "scheduled")
        .scalar()
    )
    payload: dict[str, Any] = {
        "configured": cfg.configured,
        "preparation_daily_cap": db.scalar(select(RelistScheduleCadence.preparation_daily_cap)) or 10,
        "enabled": cfg.enabled,
        "window_start": cfg.window_start,
        "window_end": cfg.window_end,
        "weekdays": list(cfg.weekdays),
        "timezone": cfg.timezone,
        "start_next_day": cfg.start_next_day,
        "next_slots": [_iso(slot) for slot in next_slots],
        "scheduled_count": scheduled_count,
        "next_scheduled_at": _iso(next_scheduled),
    }
    if reflowed_count is not None:
        payload["reflowed_count"] = reflowed_count
    return payload


def get_cadence(
    db: Session,
    *,
    timezone: str | None = None,
    now: datetime | None = None,
    preview_count: int = 5,
) -> dict[str, Any]:
    moment = _as_naive_utc(now) or _now()
    cfg = _effective_cadence(db, fallback_timezone=timezone)
    return _cadence_view(db, cfg, moment=moment, preview_count=preview_count)


def _upsert_cadence_row(db: Session, cfg: _RelistCadenceConfig, moment: datetime) -> RelistScheduleCadence:
    return _upsert_singleton_cadence(
        db,
        RelistScheduleCadence,
        {
            "enabled": cfg.enabled,
            "window_start": cfg.window_start,
            "window_end": cfg.window_end,
            "weekdays": list(cfg.weekdays),
            "timezone": cfg.timezone,
            "start_next_day": cfg.start_next_day,
        },
        moment,
    )


def save_cadence(
    db: Session,
    *,
    enabled: bool,
    window_start: str,
    window_end: str,
    weekdays: list[int],
    timezone: str,
    start_next_day: bool = False,
    preparation_daily_cap: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    moment = _as_naive_utc(now) or _now()
    cfg = _validate_cadence_fields(
        enabled=enabled,
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=timezone,
        start_next_day=start_next_day,
    )
    if preparation_daily_cap is not None and (
        type(preparation_daily_cap) is not int or not 1 <= preparation_daily_cap <= 2147483647
    ):
        raise AutoRelistError("Enter a positive whole number for daily preparations.")
    row = _upsert_cadence_row(db, cfg, moment)
    if preparation_daily_cap is not None:
        row.preparation_daily_cap = preparation_daily_cap
    moved = sync_relist_schedules(db, now=moment, commit=False, reflow_all=True)
    db.commit()
    return _cadence_view(db, cfg, moment=moment, reflowed_count=moved)


def sync_relist_schedules(
    db: Session,
    *,
    marketplace: str | None = None,
    now: datetime | None = None,
    commit: bool = False,
    listed_index: ListedIndex | None = None,
    still_pending: set[tuple[str, str]] | None = None,
    reflow_all: bool = False,
    eligible_out: dict[str, dict[str, Any]] | None = None,
) -> int:
    """Sync and reflow persisted cadence relist slots for enabled non-eBay Auto-Relist rules.

    Eligible listings (oldest first) are assigned evenly spaced slots across the
    seller's cadence window using each marketplace's ``daily_cap``. Already-due
    slots within ``CADENCE_MISSED_SLOT_GRACE`` stay pinned so the scheduler runs
    them immediately; older missed slots reflow forward so reconnecting Chrome
    never triggers a burst.
    """
    _lock_relist_cadence(db)
    moment = _as_naive_utc(now) or _now()
    if marketplace is not None:
        market_norm = str(marketplace).strip().lower()
        if market_norm not in CADENCE_RELIST_MARKETPLACES:
            return 0
        target_markets: tuple[str, ...] = (market_norm,)
    else:
        target_markets = CADENCE_RELIST_MARKETPLACES

    cfg = _effective_cadence(db)
    if not cfg.enabled:
        db.query(MarketplaceRelistSchedule).filter(
            MarketplaceRelistSchedule.marketplace.in_(target_markets),
            MarketplaceRelistSchedule.status == "scheduled",
        ).delete(synchronize_session=False)
        db.flush()
        if commit:
            db.commit()
        return 0

    _, tz = _validate_timezone(cfg.timezone)
    today_local = _local_date(moment, tz)
    _, start_min = _validate_hhmm(cfg.window_start, "Window start")
    _, end_min = _validate_hhmm(cfg.window_end, "Window end")

    def _within_cadence_window(naive_utc: datetime) -> bool:
        local_dt = naive_utc.replace(tzinfo=UTC).astimezone(tz)
        if local_dt.weekday() not in cfg.weekdays:
            return False
        minute_of_day = local_dt.hour * 60 + local_dt.minute
        return start_min <= minute_of_day <= end_min

    pending_pairs = still_pending if still_pending is not None else {
        (conv_id, mkt)
        for mkt, conv_id in db.query(
            MarketplaceRelistLog.marketplace, MarketplaceRelistLog.conversation_id
        ).filter(
            MarketplaceRelistLog.marketplace.in_(target_markets),
            MarketplaceRelistLog.status == "relist_pending",
        ).all()
    }
    rules = {
        rule.marketplace: rule
        for rule in db.query(MarketplaceRelistRule)
        .filter(MarketplaceRelistRule.marketplace.in_(target_markets))
        .all()
    }
    index = listed_index or ListedIndex()
    moved = 0
    skip_cutoff = moment - RELIST_SKIP_DURATION

    for market in target_markets:
        rule = rules.get(market)
        if rule is None or not rule.enabled:
            db.query(MarketplaceRelistSchedule).filter(
                MarketplaceRelistSchedule.marketplace == market,
            ).delete(synchronize_session=False)
            continue

        # Expire old 24h skips before loading active schedule rows.
        db.query(MarketplaceRelistSchedule).filter(
            MarketplaceRelistSchedule.marketplace == market,
            MarketplaceRelistSchedule.status == "skipped",
            MarketplaceRelistSchedule.updated_at <= skip_cutoff,
        ).delete(synchronize_session=False)

        existing_rows = (
            db.query(MarketplaceRelistSchedule)
            .filter(MarketplaceRelistSchedule.marketplace == market)
            .with_for_update()
            .all()
        )
        skipped_convs = {row.conversation_id for row in existing_rows if row.status == "skipped"}
        existing_scheduled = [row for row in existing_rows if row.status == "scheduled"]

        candidates = _eligible_candidates(
            db,
            rule,
            moment,
            respect_backoff=True,
            preview=False,
            listed_index=index,
            ignore_cap=True,
            max_candidates=MAX_SCHEDULED_PER_MARKETPLACE,
            cadence=cfg,
        )
        eligible_list = [
            item for item in candidates
            if (item["conversation_id"], market) not in pending_pairs
            and item["conversation_id"] not in skipped_convs
        ]
        eligible_by_conv = {item["conversation_id"]: item for item in eligible_list}
        if eligible_out is not None:
            eligible_out.update(eligible_by_conv)

        surviving: list[MarketplaceRelistSchedule] = []
        for row in existing_scheduled:
            candidate = eligible_by_conv.get(row.conversation_id)
            if candidate is None or row.listing_id != candidate["listing_id"]:
                db.delete(row)
            else:
                surviving.append(row)

        daily_limit = min(int(rule.daily_cap), MAX_DAILY_CAP)
        done_today = _relisted_on_local_day(db, market, today_local, tz)
        remaining_today = max(daily_limit - done_today, 0)
        grace_cutoff = moment - CADENCE_MISSED_SLOT_GRACE

        pinned_due: list[MarketplaceRelistSchedule] = []
        pinned_today: list[MarketplaceRelistSchedule] = []
        pinned_ids: set[str] = set()
        if not reflow_all:
            due_candidates = sorted(
                [
                    row for row in surviving
                    if row.scheduled_for <= moment
                    and row.scheduled_for >= grace_cutoff
                    and _local_date(row.scheduled_for, tz).weekday() in cfg.weekdays
                ],
                key=lambda r: (r.scheduled_for, r.queue_position or 0, r.conversation_id),
            )
            pinned_due = due_candidates[:remaining_today]
            pinned_ids = {row.conversation_id for row in pinned_due}

            if cfg.start_next_day:
                today_future = sorted(
                    [
                        row for row in surviving
                        if row.conversation_id not in pinned_ids
                        and row.scheduled_for > moment
                        and _local_date(row.scheduled_for, tz) <= today_local
                        and _within_cadence_window(row.scheduled_for)
                    ],
                    key=lambda r: (r.scheduled_for, r.queue_position or 0, r.conversation_id),
                )
                today_budget = max(remaining_today - len(pinned_due), 0)
                pinned_today = today_future[:today_budget]
                pinned_ids.update(row.conversation_id for row in pinned_today)

        pinned = pinned_due + pinned_today
        reflowable_existing = sorted(
            [row for row in surviving if row.conversation_id not in pinned_ids],
            key=lambda r: (
                r.queue_position is None,
                r.queue_position or 0,
                r.scheduled_for,
                r.conversation_id,
            ),
        )
        surviving_ids = {row.conversation_id for row in surviving}
        new_items = [item for item in eligible_list if item["conversation_id"] not in surviving_ids]

        max_to_schedule = max(MAX_SCHEDULED_PER_MARKETPLACE - len(pinned), 0)
        keep_existing = reflowable_existing[:max_to_schedule]
        for dropped in reflowable_existing[max_to_schedule:]:
            db.delete(dropped)
        add_new = new_items[: max(max_to_schedule - len(keep_existing), 0)]
        total_reflow = len(keep_existing) + len(add_new)

        occupied_by_day: dict[date, list[datetime]] = {}
        for row in pinned:
            day = _local_date(row.scheduled_for, tz)
            occupied_by_day.setdefault(day, []).append(row.scheduled_for)

        slots = _allocate_relist_slots(
            cfg,
            daily_limit=daily_limit,
            count=total_reflow,
            moment=moment,
            occupied_by_day=occupied_by_day,
            done_today=done_today,
        )

        active_rows: list[MarketplaceRelistSchedule] = list(pinned)
        for row, slot in zip(keep_existing, slots[: len(keep_existing)], strict=True):
            if row.scheduled_for != slot:
                moved += 1
                row.scheduled_for = slot
                row.updated_at = moment
            active_rows.append(row)

        for item, slot in zip(add_new, slots[len(keep_existing) :], strict=True):
            new_row = MarketplaceRelistSchedule(
                id=new_id(),
                conversation_id=item["conversation_id"],
                marketplace=market,
                listing_id=item["listing_id"],
                scheduled_for=slot,
                status="scheduled",
                created_at=moment,
                updated_at=moment,
            )
            db.add(new_row)
            active_rows.append(new_row)

        active_rows.sort(key=lambda r: (r.scheduled_for, r.conversation_id))
        for idx, row in enumerate(active_rows, start=1):
            if row.queue_position != idx:
                row.queue_position = idx

    db.flush()
    if commit:
        db.commit()
    return moved


def reflow_relist_cadence(db: Session, *, now: datetime | None = None, commit: bool = False) -> int:
    """Reflow active scheduled relists if cadence is enabled (called on listing delete, etc.)."""
    if not _effective_cadence(db).enabled:
        return 0
    return sync_relist_schedules(db, now=now, commit=commit)


def list_scheduled_relists(
    db: Session,
    *,
    marketplace: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Read upcoming cadence-scheduled relists ordered chronologically (pure read)."""
    query = (
        db.query(MarketplaceRelistSchedule, Conversation.title)
        .outerjoin(Conversation, Conversation.id == MarketplaceRelistSchedule.conversation_id)
        .filter(MarketplaceRelistSchedule.status == "scheduled")
    )
    if marketplace:
        market = str(marketplace).strip().lower()
        if market not in RELIST_MARKETPLACES:
            raise AutoRelistError("Auto-relist supports Poshmark, eBay, Mercari, and Depop.")
        query = query.filter(MarketplaceRelistSchedule.marketplace == market)
    rows = (
        query.order_by(
            MarketplaceRelistSchedule.scheduled_for.asc(),
            MarketplaceRelistSchedule.queue_position.asc(),
            MarketplaceRelistSchedule.conversation_id.asc(),
        )
        .limit(min(max(limit, 1), 200))
        .all()
    )
    if not rows:
        return []
    markets = {sched.marketplace for sched, _ in rows}
    conv_ids = {sched.conversation_id for sched, _ in rows}
    rules = {
        rule.marketplace: rule
        for rule in db.query(MarketplaceRelistRule)
        .filter(MarketplaceRelistRule.marketplace.in_(markets))
        .all()
    }
    prices: dict[tuple[str, str], float | None] = {}
    for ml_conv_id, ml_market, ml_price in (
        db.query(
            MarketplaceListing.conversation_id,
            MarketplaceListing.marketplace,
            MarketplaceListing.listed_price,
        )
        .filter(
            MarketplaceListing.conversation_id.in_(conv_ids),
            MarketplaceListing.marketplace.in_(markets),
            MarketplaceListing.state.in_(LIVE_STATES),
        )
        .all()
    ):
        if ml_price is not None:
            prices[(ml_conv_id, ml_market)] = float(ml_price)

    result: list[dict[str, Any]] = []
    restarts = listing_refresh.staged_prices(db, conv_ids) if any(r.refresh_enabled for r in rules.values()) else {}
    for sched, title in rows:
        price = prices.get((sched.conversation_id, sched.marketplace))
        rule = rules.get(sched.marketplace)
        proposed_price = compute_relist_price(price, rule) if (rule is not None and price is not None) else price
        if rule and rule.refresh_enabled:
            proposed_price = restarts.get((sched.conversation_id, sched.marketplace), proposed_price)
        result.append({
            "id": sched.id,
            "conversation_id": sched.conversation_id,
            "title": title,
            "marketplace": sched.marketplace,
            "listing_id": sched.listing_id,
            "scheduled_for": _iso(sched.scheduled_for),
            "queue_position": sched.queue_position,
            "price": price,
            "proposed_price": proposed_price,
        })
    return result


def skip_scheduled_relist(db: Session, schedule_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Skip one scheduled relist for 24 hours and reflow the remaining queue for that marketplace."""
    _lock_relist_cadence(db)
    moment = _as_naive_utc(now) or _now()
    row = db.get(MarketplaceRelistSchedule, schedule_id)
    if row is None or row.status != "scheduled":
        raise AutoRelistError("Scheduled relist not found.", status_code=404)
    market = row.marketplace
    row.status = "skipped"
    row.queue_position = None
    row.updated_at = moment
    db.flush()
    moved = sync_relist_schedules(db, marketplace=market, now=moment, commit=False)
    db.commit()
    return {"ok": True, "id": row.id, "marketplace": market, "reflowed_count": moved}


# Poshmark and Mercari take whole-dollar prices only.
WHOLE_DOLLAR_RELIST = frozenset({"poshmark", "mercari"})


def effective_price_floor(rule: MarketplaceRelistRule) -> float | None:
    """Lowest price this Auto-Relist rule can step down to, or None when no floor is configured."""
    if not rule.price_adjust_mode or not rule.price_adjust_value:
        return None
    if rule.price_floor is None:
        return None
    raw_floor = round(float(rule.price_floor), 2)
    if raw_floor <= 0:
        return None
    floor = max(raw_floor, 1.0)
    if rule.marketplace in WHOLE_DOLLAR_RELIST:
        return float(math.ceil(floor))
    return floor


def _whole_dollar_relist_price(price: float) -> float:
    """Round a Poshmark/Mercari price down to whole dollars without raising it."""
    return float(max(math.floor(round(price, 2) + 1e-9), 1))


def compute_relist_price(current_price: float | None, rule: MarketplaceRelistRule) -> float | None:
    """Compute adjusted price respecting the seller's floor without ever raising the price."""
    if current_price is None or current_price <= 0:
        return current_price
    if rule.marketplace in WHOLE_DOLLAR_RELIST:
        return _compute_whole_dollar_relist_price(current_price, rule)
    if not rule.price_adjust_mode or not rule.price_adjust_value:
        return current_price
    floor = float(rule.price_floor) if rule.price_floor is not None else 1.0
    floor = max(floor, 1.0)
    if current_price <= floor:
        return round(current_price, 2)
    if rule.price_adjust_mode == "percent":
        next_price = current_price * (1.0 - float(rule.price_adjust_value) / 100.0)
    else:
        next_price = current_price - float(rule.price_adjust_value)
    next_price = round(min(max(next_price, floor), current_price), 2)
    return next_price


def _compute_whole_dollar_relist_price(current_price: float, rule: MarketplaceRelistRule) -> float:
    """Whole-dollar drop for Poshmark/Mercari, including legacy fractional prices at/below the floor."""
    if not rule.price_adjust_mode or not rule.price_adjust_value:
        return _whole_dollar_relist_price(current_price)
    floor = max(float(rule.price_floor), 1.0) if rule.price_floor is not None else 1.0
    if current_price < floor:
        return _whole_dollar_relist_price(current_price)
    if rule.price_adjust_mode == "percent":
        next_price = current_price * (1.0 - float(rule.price_adjust_value) / 100.0)
    else:
        next_price = current_price - float(rule.price_adjust_value)
    next_price = round(min(max(next_price, floor), current_price), 2)
    # Round the drop down so it is still a drop, but never under the floor.
    whole = math.floor(next_price)
    if whole < floor:
        whole = math.ceil(floor)
    return float(min(whole, current_price))


def is_due_for_relist(marketplace: str, listed_at: datetime | None, rule: MarketplaceRelistRule, now: datetime) -> bool:
    stamp = _as_naive_utc(listed_at)
    if stamp is None:
        return False
    age = now - stamp
    if age < timedelta(0):
        return False
    if marketplace == "ebay":
        before_mins = int(rule.ebay_recreate_before_gtc_minutes or DEFAULT_EBAY_GTC_MINUTES)
        threshold = EBAY_GTC_CYCLE - timedelta(minutes=before_mins)
        if age < threshold:
            return False
        # Match every 30-day GTC renewal cycle (29d23h30m, 59d23h30m, ...), not only the first cycle.
        return (age % EBAY_GTC_CYCLE) >= threshold
    return age >= timedelta(days=max(int(rule.min_age_days or MIN_AGE_DAYS_STANDARD), MIN_AGE_DAYS_STANDARD))


def matches_filters(item: dict[str, Any], filters: dict[str, Any]) -> bool:
    if not filters:
        return True
    likes = item.get("likes")
    if "min_likes" in filters and (likes is None or likes < filters["min_likes"]):
        return False
    if "max_likes" in filters and likes is not None and likes > filters["max_likes"]:
        return False
    price = item.get("price")
    if "min_price" in filters and (price is None or price < filters["min_price"]):
        return False
    if "max_price" in filters and (price is None or price > filters["max_price"]):
        return False
    conditions = filters.get("conditions")
    if conditions:
        cond = str(item.get("condition") or "").strip().lower()
        if cond not in {str(c).strip().lower() for c in conditions}:
            return False
    keywords = filters.get("keywords")
    if keywords:
        haystack = f"{item.get('title') or ''} {item.get('description') or ''}".lower()
        if not any(str(kw).strip().lower() in haystack for kw in keywords if str(kw).strip()):
            return False
    labels = filters.get("labels")
    if labels:
        item_labels = {str(lbl).strip().lower() for lbl in (item.get("labels") or []) if str(lbl).strip()}
        if not item_labels.intersection({str(lbl).strip().lower() for lbl in labels}):
            return False
    return True


def swap_tracked_listing_id(
    db: Session,
    conv_id: str,
    marketplace: str,
    *,
    old_listing_id: str | None,
    new_listing_id: str,
    new_listing_url: str | None = None,
    new_price: float | None = None,
    now: datetime,
    connection_id: str | None = None,
    job_id: str | None = None,
    sent_revision_id: str | None = None,
) -> None:
    """Atomically replace old_listing_id with new_listing_id so post-sale auto-delisting stays pinned."""
    from anteroom.services import marketplace_connections

    repo = MarketplaceListingRepo(db)
    row = repo.row(conv_id, marketplace, job_id=job_id) if job_id else None
    if row is None and connection_id is not None:
        row = repo.row(conv_id, marketplace, connection_id=connection_id)
    if row is None and old_listing_id:
        active_rank = case(
            (MarketplaceListing.state.in_(LIVE_STATES), 2),
            (MarketplaceListing.state.in_(UNSETTLED_STATES), 1),
            else_=0,
        )
        row = (
            db.query(MarketplaceListing)
            .filter(
                MarketplaceListing.conversation_id == conv_id,
                MarketplaceListing.marketplace == marketplace,
                or_(
                    MarketplaceListing.listing_id == old_listing_id,
                    MarketplaceListing.ebay_listing_id == old_listing_id,
                ),
            )
            .order_by(active_rank.desc(), MarketplaceListing.updated_at.desc())
            .first()
        )
    if row is None:
        candidate = repo.row(conv_id, marketplace)
        if candidate is not None:
            if candidate.state in (*LIVE_STATES, *UNSETTLED_STATES) or marketplace not in {"ebay", "etsy"}:
                row = candidate
            else:
                active_conn = marketplace_connections.active_connection_id(db, marketplace)
                if active_conn is None or candidate.connection_id in (None, active_conn):
                    row = candidate
    if row is None:
        target_conn = connection_id
        if target_conn is None and marketplace in {"ebay", "etsy"}:
            target_conn = marketplace_connections.active_connection_id(db, marketplace)
        row = MarketplaceListing(
            id=new_id(),
            conversation_id=conv_id,
            marketplace=marketplace,
            connection_id=target_conn,
        )
        db.add(row)
    elif old_listing_id and old_listing_id != new_listing_id:
        marketplace_connections.archive_listing(db, row, end_reason="relisted", deleted_id=old_listing_id)
    row.state = "published"
    if sent_revision_id:
        row.revision_id = sent_revision_id
    row.listing_id = new_listing_id
    if new_listing_url:
        row.listing_url = new_listing_url
    if marketplace == "ebay":
        row.ebay_listing_id = new_listing_id
    row.listed_at = now
    from anteroom.services import poshmark_health

    poshmark_health.reset_for_relist(row, now)
    if new_price is not None:
        row.listed_price = new_price
        row.price_recorded_at = now
    row.error = None
    row.error_code = None

    # Update offer floors and eBay offer rules that referenced the old listing ID.
    if old_listing_id and old_listing_id != new_listing_id:
        floor_row = db.query(MarketplaceOfferFloor).filter_by(marketplace=marketplace, listing_id=old_listing_id).first()
        if floor_row is not None:
            existing_new = db.query(MarketplaceOfferFloor).filter_by(marketplace=marketplace, listing_id=new_listing_id).first()
            if existing_new is None:
                floor_row.listing_id = new_listing_id
        if marketplace == "ebay":
            ebay_rule = db.query(EbayOfferRule).filter_by(listing_id=old_listing_id).first()
            if ebay_rule is not None:
                existing_rule = db.query(EbayOfferRule).filter_by(account_id=ebay_rule.account_id, listing_id=new_listing_id).first()
                if existing_rule is None:
                    ebay_rule.listing_id = new_listing_id

    # Clear stale delist record and refresh seller mark if present so marketplace_delist.listings sees the new ID cleanly.
    conv = db.get(Conversation, conv_id)
    if conv is not None:
        notes = parse_notes(conv.notes)
        delists = dict(notes.get("marketplaceDelists") or {})
        delists.pop(marketplace, None)
        marks = dict(notes.get("marketplaceMarks") or {})
        if marketplace in marks and isinstance(marks[marketplace], dict) and marks[marketplace].get("state") == "listed":
            marks[marketplace] = {
                **marks[marketplace],
                "url": new_listing_url or marks[marketplace].get("url"),
                "listing_id": new_listing_id,
                "at": now.isoformat() + "Z",
            }
        conv.notes = merge_notes(conv.notes, {"marketplaceDelists": delists, "marketplaceMarks": marks})


def _sql_age_cutoff(rule: MarketplaceRelistRule, moment: datetime) -> datetime:
    if rule.marketplace == "ebay":
        before_mins = int(rule.ebay_recreate_before_gtc_minutes or DEFAULT_EBAY_GTC_MINUTES)
        return moment - (EBAY_GTC_CYCLE - timedelta(minutes=before_mins))
    return moment - timedelta(days=max(int(rule.min_age_days or MIN_AGE_DAYS_STANDARD), MIN_AGE_DAYS_STANDARD))


def _eligible_candidates(
    db: Session,
    rule: MarketplaceRelistRule,
    moment: datetime,
    *,
    conv_id: str | None = None,
    respect_backoff: bool = True,
    preview: bool = False,
    listed_index: ListedIndex | None = None,
    ignore_cap: bool = False,
    max_candidates: int | None = None,
    cadence: _RelistCadenceConfig | None = None,
    discovery: bool = False,
) -> list[dict[str, Any]]:
    limit_count = 0
    if not preview:
        if ignore_cap:
            limit_count = max_candidates if max_candidates is not None else MAX_SCHEDULED_PER_MARKETPLACE
        else:
            done_today = _relisted_today(db, rule.marketplace, moment, cadence=cadence)
            limit_count = max(min(int(rule.daily_cap), MAX_DAILY_CAP) - done_today, 0)
            if max_candidates is not None:
                limit_count = min(limit_count, max_candidates)
        if limit_count <= 0:
            return []

    lookahead = discovery and rule.marketplace == "ebay"
    age_cutoff = _sql_age_cutoff(rule, moment + timedelta(hours=24) if lookahead else moment)
    # Every live item is read on each pass: only the fields deciding whether it is due.
    query = (
        db.query(MarketplaceListing, *summary_columns(db))
        .select_from(Conversation)
        .outerjoin(
            MarketplaceListing,
            (MarketplaceListing.conversation_id == Conversation.id)
            & (MarketplaceListing.marketplace == rule.marketplace),
        )
        .filter(
            Conversation.status != "sold",
            (
                (
                    MarketplaceListing.id.isnot(None)
                    & MarketplaceListing.state.in_(LIVE_STATES)
                    & (MarketplaceListing.listing_id.isnot(None) | MarketplaceListing.listing_url.isnot(None))
                    & ((MarketplaceListing.listed_at.is_(None)) | (MarketplaceListing.listed_at <= age_cutoff))
                )
                | (
                    (
                        MarketplaceListing.id.is_(None)
                        | (
                            MarketplaceListing.state.in_(("not_saved", *LIVE_STATES))
                            & MarketplaceListing.listing_id.is_(None)
                            & MarketplaceListing.listing_url.is_(None)
                        )
                    )
                    & Conversation.notes.isnot(None)
                    & (Conversation.notes != "")
                )
            ),
        )
    )
    if conv_id is not None:
        query = query.filter(Conversation.id == conv_id)
    rows = [(ml, ItemSummary(*item)) for ml, *item in query.options(load_only(*_DUE_FIELDS)).all()]
    if not rows:
        return []

    matched_conv_ids = [conv.id for _ml, conv in rows]
    excluded_convs: set[str] = {
        excluded_id
        for row in db.query(MarketplaceSale.conversation_id)
        .filter(
            MarketplaceSale.conversation_id.in_(matched_conv_ids),
            MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending")),
        )
        .all()
        if (excluded_id := row[0]) is not None
    }
    in_backoff = set()
    if respect_backoff:
        backoff_since = moment - RELIST_RETRY_BACKOFF
        in_backoff = {
            excluded_id
            for row in db.query(MarketplaceRelistLog.conversation_id)
            .filter(
                MarketplaceRelistLog.marketplace == rule.marketplace,
                MarketplaceRelistLog.conversation_id.in_(matched_conv_ids),
                MarketplaceRelistLog.status.in_(BACKOFF_STATUSES),
                MarketplaceRelistLog.created_at >= backoff_since,
            )
            .all()
            if (excluded_id := row[0]) is not None
        }
        if not preview:
            excluded_convs.update(in_backoff)
    if rule.marketplace == "ebay":
        cycle_since = moment - EBAY_CYCLE_DEDUPE_WINDOW
        excluded_convs.update(
            excluded_id
            for row in db.query(MarketplaceRelistLog.conversation_id)
            .filter(
                MarketplaceRelistLog.marketplace == "ebay",
                MarketplaceRelistLog.conversation_id.in_(matched_conv_ids),
                MarketplaceRelistLog.status == "completed",
                MarketplaceRelistLog.created_at >= cycle_since,
            )
            .all()
            if (excluded_id := row[0]) is not None
        )

    def _row_rank(ml: MarketplaceListing | None) -> tuple[int, int, int, datetime]:
        if ml is None:
            return (0, 0, 0, datetime.min)
        has_live = 1 if ml.state in LIVE_STATES else 0
        has_ref = 1 if (has_live and (ml.listing_id or ml.listing_url)) else 0
        has_unsettled = 1 if ml.state in UNSETTLED_STATES else 0
        updated = _as_naive_utc(ml.updated_at) or datetime.min
        return (has_ref, has_live, has_unsettled, updated)

    best_by_conv: dict[str, tuple[MarketplaceListing | None, ItemSummary]] = {}
    for ml, conv in rows:
        if conv.id in excluded_convs:
            continue
        existing = best_by_conv.get(conv.id)
        if existing is None or _row_rank(ml) > _row_rank(existing[0]):
            best_by_conv[conv.id] = (ml, conv)
    eligible_rows = list(best_by_conv.values())
    if not eligible_rows:
        return []
    eligible_convs = [conv for _ml, conv in eligible_rows]
    conv_ids = [conv.id for conv in eligible_convs]

    # A promotion pass may already have read every unsold item's links for this version.
    catalog = seller_catalog_cache.current(db)
    known_by_conv = catalog.known_listings() if catalog is not None else None
    if known_by_conv is None:
        known_by_conv = listings_for(db, eligible_convs, native=MarketplaceListingRepo(db).listing_urls_for(conv_ids))

    targets = []
    for ml, conv in eligible_rows:
        entry = (known_by_conv.get(conv.id) or {}).get(rule.marketplace) or {}
        if entry.get("sold_here") or entry.get("state") not in (None, "live", "failed") or not entry.get("listing_id"):
            continue
        selected_id = str(entry["listing_id"])
        ml_id = (
            str(ml.listing_id)
            if (ml is not None and ml.listing_id)
            else (extract_listing_id(rule.marketplace, ml.listing_url) if (ml is not None and ml.listing_url) else None)
        )
        matched_ml = ml if (ml is not None and ml_id == selected_id) else None
        targets.append((conv, selected_id, matched_ml))

    index = listed_index or ListedIndex()
    index.load(db, (conv.id for conv, _, ml in targets if ml is None or ml.listed_at is None))
    due = []
    for conv, selected_id, matched_ml in targets:
        if matched_ml is not None and matched_ml.listed_at is not None:
            listed_at = matched_ml.listed_at
        else:
            listed_at, _src = resolve_listed_at(
                index, conv, [matched_ml] if matched_ml is not None else [], {rule.marketplace},
            )
        due_now = is_due_for_relist(rule.marketplace, listed_at, rule, moment)
        if lookahead and listed_at is not None:
            window = timedelta(minutes=rule.ebay_recreate_before_gtc_minutes or DEFAULT_EBAY_GTC_MINUTES)
            age = moment - (_as_naive_utc(listed_at) or moment)
            due_now = (age % EBAY_GTC_CYCLE) >= EBAY_GTC_CYCLE - window - timedelta(hours=24)
        if due_now:
            due.append((conv, selected_id, matched_ml, _as_naive_utc(listed_at)))
    if not due:
        return []
    # Oldest listed items go first, bounded by daily cap. A listing's stored
    # fields are read only for due items, oldest first, until the cap is met.
    due.sort(key=lambda target: target[3] or datetime.min)
    revision_ids = dict(db.execute(
        select(Listing.conversation_id, ListingRevision.id)
        .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
        .where(Listing.conversation_id.in_({conv.id for conv, *_ in due}))).all())
    filters = rule.filters or {}
    # Likes are read only from the due listings, and only when the rule filters on them.
    observations: dict[str, Any] = dict(db.execute(
        select(MarketplaceListing.id, MarketplaceListing.inventory_observation)
        .where(MarketplaceListing.id.in_({ml.id for _conv, _id, ml, _at in due if ml is not None}))
    ).all()) if "min_likes" in filters or "max_likes" in filters else {}
    candidates: list[dict[str, Any]] = []
    bodies: dict[str, dict] = {}
    held = {} if discovery else listing_refresh.holds(db, rule, moment)
    for position, (conv, selected_id, matched_ml, listed_at) in enumerate(due):
        if not preview and not discovery and len(candidates) >= limit_count:
            break
        hold = held.get(conv.id)
        if hold and hold[0] == selected_id and not hold[1]:
            continue
        rev_id = revision_ids.get(conv.id)
        if rev_id is not None and rev_id not in bodies and (preview or _needs_listing_fields(conv, matched_ml, filters)):
            # Read this and the next listings' fields together, as many as the cap still needs.
            batch = due[position:] if preview else due[position:position + limit_count - len(candidates)]
            wanted = {revision_ids[item.id] for item, _id, ml, _at in batch if item.id in revision_ids
                      and (preview or _needs_listing_fields(item, ml, filters))} - bodies.keys()
            bodies.update({revision: {} for revision in wanted} | ListingRepo(db).revision_bodies(wanted))
        data = dict(bodies.get(rev_id) or {}) if rev_id is not None else {}
        notes = parse_notes(conv.notes)
        raw_labels = notes.get("vendooLabels") or ""
        labels = [part.strip() for part in str(raw_labels).split(",") if part.strip()]
        obs = observations.get(matched_ml.id) if matched_ml is not None else None
        if not isinstance(obs, dict):
            obs = {}
        likes = obs.get("likes") if isinstance(obs.get("likes"), int) else obs.get("watchers")
        # Start from what this marketplace shows, never the General price: with
        # pricing rules on, the two differ.
        price_raw = (
            matched_ml.listed_price
            if (matched_ml is not None and matched_ml.listed_price is not None)
            else price_for(data, rule.marketplace)
        )
        try:
            price = float(price_raw) if price_raw is not None else None
        except (TypeError, ValueError):
            price = None

        item = {
            "conversation_id": conv.id,
            "title": conv.title or data.get("title") or "",
            "description": data.get("description") or "",
            "condition": data.get("condition") or "",
            "price": price,
            "likes": likes,
            "labels": labels,
            "listing_id": selected_id,
            "revision_id": rev_id,
            "listed_at": listed_at,
        }
        if not matches_filters(item, filters):
            continue
        if hold and hold[0] == selected_id:
            item["refresh_due"] = True
        if preview:
            item.update(in_backoff=conv.id in in_backoff, listing_fields=data)
        candidates.append(item)

    if preview and candidates:
        # The preview checks each listing's readiness, which reads the whole item.
        items = {conv.id: conv for conv in db.query(Conversation).filter(
            Conversation.id.in_({item["conversation_id"] for item in candidates}))}
        for item in candidates:
            item["conversation"] = items.get(item["conversation_id"])
    return candidates


# What the due check reads from each live listing's record.
_DUE_FIELDS = (
    MarketplaceListing.id, MarketplaceListing.conversation_id, MarketplaceListing.marketplace,
    MarketplaceListing.state, MarketplaceListing.listing_id, MarketplaceListing.listing_url,
    MarketplaceListing.listed_at, MarketplaceListing.listed_price,
    MarketplaceListing.created_at, MarketplaceListing.updated_at,
)


def _needs_listing_fields(item: ItemSummary, ml: MarketplaceListing | None, filters: dict[str, Any]) -> bool:
    """Whether a due item's stored listing decides its price, title or a filter."""
    return (ml is None or ml.listed_price is None or not item.title
            or bool(filters.get("keywords")) or bool(filters.get("conditions")))


def preview_status(db: Session, *, marketplace: str | None = None, limit: int = 25) -> dict[str, Any]:
    """Read rule state and advisory readiness without entering the relist runner."""
    from anteroom.services.cloud_sessions import CLOUD_WRITE_MARKETPLACES

    moment = _now()
    markets = (marketplace,) if marketplace else RELIST_MARKETPLACES
    cadence = _effective_cadence(db)
    schedule_summary = _schedule_summary_by_market(db)
    scheduled_times = {
        (conv_id, market): scheduled_for
        for conv_id, market, scheduled_for in db.query(
            MarketplaceRelistSchedule.conversation_id,
            MarketplaceRelistSchedule.marketplace,
            MarketplaceRelistSchedule.scheduled_for,
        )
        .filter(
            MarketplaceRelistSchedule.marketplace.in_(markets),
            MarketplaceRelistSchedule.status == "scheduled",
        )
        .all()
    }
    rules = {rule.marketplace: rule for rule in db.query(MarketplaceRelistRule)
             .filter(MarketplaceRelistRule.marketplace.in_(markets)).all()}
    pending_rows = (db.query(MarketplaceRelistLog.marketplace, MarketplaceRelistLog.conversation_id)
                    .filter(MarketplaceRelistLog.marketplace.in_(markets), MarketplaceRelistLog.status == "relist_pending")
                    .all())
    pending = {market: {conv_id for name, conv_id in pending_rows if name == market} for market in markets}
    previews = []
    listed_index = ListedIndex()
    for market in markets:
        rule = rules.get(market)
        if rule:
            view = rule_view(db, rule, moment, cadence=cadence, schedule_summary=schedule_summary)
        else:
            count, next_at = schedule_summary.get(market, (0, None))
            view = _default_rule_view(
                market,
                _relisted_today(db, market, moment, cadence=cadence),
                scheduled_count=count,
                next_scheduled_at=next_at,
            )
        if rule and rule.enabled:
            candidates = _eligible_candidates(db, rule, moment, preview=True, listed_index=listed_index, cadence=cadence)
            details, counts = _preview_candidates(db, rule, view["remaining_today"], candidates, pending[market], limit)
            for detail in details:
                if (when := scheduled_times.get((detail["conversation_id"], market))) is not None:
                    detail["scheduled_for"] = _iso(when)
        else:
            details, counts = [], {"within_cap": 0, "over_cap": 0, "retry_backoff": 0, "pending": 0}
        connection = "Signed-in Chrome with Anteroom Bridge"
        if market in CLOUD_WRITE_MARKETPLACES:
            connection = f"Active marketplace cloud session or {connection}"
        if market == "ebay":
            connection = "Connected eBay API account"
        previews.append({
            **view, "candidate_counts": counts, "pending_items": len(pending[market]), "candidates": details,
            "connection_requirement": connection,
        })
    return {"as_of": _iso(moment), "cadence": _cadence_view(db, cadence, moment=moment),
            "rules": previews, "connection_verified": False,
            "note": "Eligibility and listing checks use saved records. The next pass rechecks the rule, listing and connection."}


def _preview_candidates(db: Session, rule: MarketplaceRelistRule, remaining: int, candidates: list[dict],
                        pending: set[str], limit: int) -> tuple[list[dict], dict[str, int]]:
    from anteroom.services import direct_preflight

    market = rule.marketplace
    counts = {"within_cap": 0, "over_cap": 0, "retry_backoff": 0, "pending": 0}
    within_cap, blocked = [], []
    rank = 0
    for item in candidates:
        conv_id = item["conversation_id"]
        if not item["in_backoff"]:
            # The scheduled planner applies its cap before excluding unsettled attempts.
            rank += 1
        state = "within_cap" if rank <= remaining else "over_cap"
        if item["in_backoff"]:
            state = "retry_backoff"
        if conv_id in pending:
            state = "pending"
        counts[state] += 1
        selected = within_cap if state == "within_cap" else blocked
        if len(selected) < limit:
            selected.append((item, state))
    details = []
    selected_items = (within_cap + blocked)[:limit]
    restarts = listing_refresh.staged_prices(db, {item["conversation_id"] for item, _ in selected_items if item.get("refresh_due")})
    proposed_prices: dict[str, float | None] = {}
    staged_data: dict[str, tuple[dict, dict]] = {}
    batch_items: list[tuple[Any, dict]] = []
    for item, state in selected_items:
        conv_id = item["conversation_id"]
        new_price = restarts.get((conv_id, market), compute_relist_price(item["price"], rule))
        proposed_prices[conv_id] = new_price
        if state == "within_cap" and item["revision_id"] is not None:
            original_data = item["listing_fields"]
            data = original_data
            current_val = price_for(original_data, market)
            price_changes = new_price is not None and (
                current_val is None or round(float(current_val), 2) != round(new_price, 2)
            )
            if price_changes and new_price is not None:
                data = _snapshot_with_relist_price(data, market, new_price)
            if market == "mercari" and mercari_smart_pricing_meets_price(data):
                if data is original_data:
                    data = copy.deepcopy(data)
                _disable_mercari_smart_pricing_at_floor(data)
            staged_data[conv_id] = (original_data, data)
            batch_items.append((item["conversation"], data))

    prepared_snapshots, preflight_context = (
        direct_preflight.prepare_many(db, batch_items, market)
        if batch_items
        else ({}, direct_preflight.Context(db=db))
    )

    for item, state in selected_items:
        conv_id = item["conversation_id"]
        new_price = proposed_prices[conv_id]
        detail = {
            "conversation_id": conv_id, "title": item["title"], "listing_id": item["listing_id"],
            "revision_id": item["revision_id"], "listed_at": _iso(item["listed_at"]),
            "price": item["price"], "proposed_price": new_price, "status": state,
        }
        if state == "within_cap":
            if item["revision_id"] is None:
                gaps = [direct_preflight.gap("listing", "Save the listing's fields before relisting.")]
            else:
                original_data, data = staged_data[conv_id]
                prepared = prepared_snapshots[conv_id]
                gaps = direct_preflight.gaps(prepared, market, preflight_context)
                if market == "mercari" and (note := _mercari_smart_pricing_disabled_note(original_data, data, future=True)):
                    gaps.append(direct_preflight.gap("mercari_specifics.smartPricing.enabled", note, blocking=False))
            detail.update(local_fields_ready=not direct_preflight.blocking(gaps), listing_gaps=gaps)
        details.append(detail)
    return details, counts


def _mercari_smart_pricing_disabled_note(before: dict, after: dict, *, future: bool = False) -> str | None:
    """Seller-facing explanation when a relist price drop turned Mercari Smart Pricing off."""
    before_smart = (before.get("mercari_specifics") or {}).get("smartPricing") if isinstance(before, dict) else None
    after_smart = (after.get("mercari_specifics") or {}).get("smartPricing") if isinstance(after, dict) else None
    if not (isinstance(before_smart, dict) and before_smart.get("enabled") is True
            and isinstance(after_smart, dict) and after_smart.get("enabled") is False):
        return None
    price_dollars = mercari_whole_dollars(price_for(after, "mercari"))
    min_dollars = mercari_whole_dollars(after_smart.get("minimumPrice"))
    if price_dollars is not None and price_dollars < 2:
        if future:
            return f"Relisting at ${price_dollars} will turn off Mercari Smart Pricing because Mercari requires $2 or more."
        return "Turned off Mercari Smart Pricing because Mercari requires $2 or more."
    if price_dollars is not None and min_dollars is not None:
        if min_dollars >= price_dollars:
            if future:
                return (f"Relisting at ${price_dollars} reaches your ${min_dollars} Smart Pricing minimum, so Mercari "
                        f"Smart Pricing will be turned off (your ${min_dollars} minimum stays saved).")
            return (f"Turned off Mercari Smart Pricing because the new price (${price_dollars}) reached its "
                    f"${min_dollars} minimum (your ${min_dollars} minimum stays saved).")
        if min_dollars > mercari_smart_pricing_ceiling(price_dollars):
            cap = mercari_smart_pricing_cap(price_dollars)
            if future:
                return (f"Relisting at ${price_dollars} would put your ${min_dollars} Smart Pricing minimum above "
                        f"Mercari's {cap} limit (95% of the listing price), so Mercari Smart Pricing will be turned off "
                        f"(your ${min_dollars} minimum stays saved).")
            return (f"Turned off Mercari Smart Pricing because the new price (${price_dollars}) put its "
                    f"${min_dollars} minimum above Mercari's {cap} limit (95% of the listing price) "
                    f"(your ${min_dollars} minimum stays saved).")
    return "Mercari Smart Pricing will be turned off." if future else "Turned off Mercari Smart Pricing."


def _disable_mercari_smart_pricing_at_floor(updated: dict) -> None:
    """Turn Mercari Smart Pricing off when a relist drop reaches its floor or passes Mercari's 95% cap.

    The saved ``minimumPrice`` stays untouched so we never lower the seller's floor
    behind their back; disabling Smart Pricing keeps the relist draft valid on Mercari.
    Any captured ``_native_forms.mercari`` contract is updated in lockstep so toggling
    Smart Pricing off does not trigger a stale-form reload gap in preview or readiness.
    """
    if not mercari_smart_pricing_meets_price(updated):
        return
    specifics = updated.get("mercari_specifics")
    if not (isinstance(specifics, dict) and isinstance(specifics.get("smartPricing"), dict)):
        return
    specifics["smartPricing"]["enabled"] = False
    native_forms = updated.get("_native_forms")
    mercari_contract = native_forms.get("mercari") if isinstance(native_forms, dict) else None
    if isinstance(mercari_contract, dict):
        contract_inputs = mercari_contract.get("inputs")
        if isinstance(contract_inputs, dict) and "mercari_specifics.smartPricing.enabled" in contract_inputs:
            contract_inputs["mercari_specifics.smartPricing.enabled"] = False
        for row in mercari_contract.get("fields") or []:
            if isinstance(row, dict) and (row.get("path") or row.get("key")) == "mercari_specifics.smartPricing.minimumPrice":
                row["required"] = False


def _snapshot_with_relist_price(data: dict, marketplace: str, price: float) -> dict:
    from anteroom.services.vendoo_marketplace_fields import clear_stale_ebay_best_offer_thresholds

    updated = copy.deepcopy(data)
    path = CANONICAL_PRICE[marketplace]
    set_path(updated, path, round(price, 2))
    _write_locks(updated, locked_paths(updated) | {path})
    if marketplace == "mercari":
        _disable_mercari_smart_pricing_at_floor(updated)
    if marketplace == "ebay":
        clear_stale_ebay_best_offer_thresholds(updated, round(price, 2))
    return updated


def _general_with_relist_price(data: dict, marketplace: str, price: float, live_elsewhere: set[str]) -> dict:
    """The listing with the relist price on this marketplace and General.

    The other marketplaces the item is live on keep their price. The ones it is
    not listed on keep following General, so a later cross-list sends the new price.
    """
    from anteroom.services.vendoo_marketplace_fields import clear_stale_ebay_best_offer_thresholds

    others = {market: price_for(data, market) for market in live_elsewhere if market in CANONICAL_PRICE}
    mercari_before = price_for(data, "mercari")
    updated = _snapshot_with_relist_price(data, marketplace, price)
    updated["price"] = round(price, 2)
    held = set()
    for market, before in others.items():
        if before is not None and price_for(updated, market) != before:
            set_path(updated, CANONICAL_PRICE[market], before)
            held.add(CANONICAL_PRICE[market])
    if held:
        _write_locks(updated, locked_paths(updated) | held)
    if marketplace != "mercari" and "mercari" not in live_elsewhere and price_for(updated, "mercari") != mercari_before:
        _disable_mercari_smart_pricing_at_floor(updated)
    ebay_price = price_for(updated, "ebay")
    if ebay_price is not None:
        clear_stale_ebay_best_offer_thresholds(updated, ebay_price)
    return updated


def _prepare_price_revision(
    db: Session, conv_id: str, marketplace: str, new_price: float | None, current_revision_id: str | None,
) -> str | None:
    """Save the relist price as this marketplace's own price and as the General price.

    The relisted marketplace's price is locked, so the pricing rules cannot
    raise it again from the new General price. Every other marketplace the item
    is live on keeps the price it had: one that would move with General is held
    where it was.
    """
    if current_revision_id is None:
        return current_revision_id
    rev = db.get(ListingRevision, current_revision_id)
    if rev is None or not isinstance(rev.listing_json, dict):
        return current_revision_id
    current_val = price_for(rev.listing_json, marketplace)
    updated = rev.listing_json
    if new_price is not None and (current_val is None or round(float(current_val), 2) != round(new_price, 2)):
        live_elsewhere = {
            market for (market,) in db.query(MarketplaceListing.marketplace).filter(
                MarketplaceListing.conversation_id == conv_id,
                MarketplaceListing.marketplace != marketplace,
                MarketplaceListing.state.in_(LIVE_STATES),
            )
        }
        updated = _general_with_relist_price(updated, marketplace, new_price, live_elsewhere)
    if marketplace == "mercari" and mercari_smart_pricing_meets_price(updated):
        if updated is rev.listing_json:
            updated = copy.deepcopy(updated)
        _disable_mercari_smart_pricing_at_floor(updated)
    if marketplace == "poshmark":
        from anteroom.services import direct_preflight

        conv = db.get(Conversation, conv_id)
        if conv is None:
            return None
        snapshot = direct_preflight.prepare(db, conv, updated, marketplace)
        specifics = snapshot.get("poshmark_specifics")
        smart = specifics.get("smartSell") if isinstance(specifics, dict) else None
        if isinstance(smart, dict) and smart.get("enabled") is True and poshmark_smart_minimum(snapshot) == 0:
            raise ListingProblem("Enter a positive Lowest Price for Poshmark Smart Sell, or turn Smart Sell off.")
    if updated is rev.listing_json:
        return current_revision_id
    saved = listing_persistence.save_revision(
        db,
        conv_id,
        updated,
        source="auto_relist",
        parent_revision_id=current_revision_id,
        expected_revision_id=current_revision_id,
        commit=True,
    )
    return saved.id


def _restore_price_revision(db: Session, conv_id: str, price_revision_id: str, original_revision_id: str) -> None:
    """Put back the prices from before a relist that never delisted, unless the listing changed since."""
    if price_revision_id == original_revision_id:
        return
    listing_row = db.query(Listing).filter(Listing.conversation_id == conv_id).first()
    original = db.get(ListingRevision, original_revision_id)
    if listing_row is None or listing_row.current_revision_id != price_revision_id or original is None:
        return
    listing_persistence.save_revision(
        db,
        conv_id,
        copy.deepcopy(original.listing_json),
        source="auto_relist",
        parent_revision_id=price_revision_id,
        expected_revision_id=price_revision_id,
        commit=True,
    )


def _restore_attempt_price(db: Session, attempt: MarketplaceRelistLog) -> None:
    """Put back the price an unsettled attempt saved, unless the listing changed since."""
    if not attempt.price_revision_id or not attempt.original_revision_id:
        return
    _restore_price_revision(db, attempt.conversation_id, attempt.price_revision_id, attempt.original_revision_id)


async def _restore_price_after_cancel(conv_id: str, price_revision_id: str, original_revision_id: str) -> None:
    """Put the price back for a relist cancelled while deleting; the cancellation still goes on."""
    restore = asyncio.ensure_future(
        in_worker_session(_restore_price_revision, conv_id, price_revision_id, original_revision_id)
    )
    try:
        await asyncio.wait_for(asyncio.shield(restore), RESTORE_PRICE_DEADLINE_S)
    except (Exception, asyncio.CancelledError):  # noqa: BLE001 - reconcile settles the attempt later
        log.warning("Auto-relist could not put back the prices of %s after a cancelled delist", conv_id, exc_info=True)


PENDING_STAGE_DELETING = "stage:deleting"
PENDING_STAGE_PUBLISHING = "stage:publishing"
PENDING_NO_JOB_GRACE = timedelta(minutes=15)
UNCONFIRMED_DELETE = "The marketplace did not confirm the delete; checking whether the old listing is gone."
# Removal checks still reading the old listing, or waiting for the seller to look.
UNRESOLVED_REMOVAL = {"checking", "needs_review", "waiting_for_chrome", "reconnect"}


def _delete_receipt(db: Session, attempt: MarketplaceRelistLog) -> dict | None:
    """The delete record this attempt wrote for its old listing, if any."""
    conv = db.get(Conversation, attempt.conversation_id)
    if conv is None:
        return None
    delists = parse_notes(conv.notes).get("marketplaceDelists")
    receipt = delists.get(attempt.marketplace) if isinstance(delists, dict) else None
    if (not isinstance(receipt, dict) or not attempt.old_listing_id
            or receipt.get("listing_id") != attempt.old_listing_id):
        return None
    try:
        at = _as_naive_utc(datetime.fromisoformat(str(receipt.get("at"))))
    except ValueError:
        return None
    # Receipts keep whole seconds.
    return receipt if at is not None and at >= attempt.created_at.replace(microsecond=0) else None


def _has_delete_receipt(db: Session, attempt: MarketplaceRelistLog) -> bool:
    receipt = _delete_receipt(db, attempt)
    return bool(receipt and receipt.get("state") == "deleted")


def _reconcile_pending_relists(
    db: Session,
    moment: datetime,
    marketplace: str | None = None,
) -> set[tuple[str, str]]:
    """Reconcile any ``relist_pending`` logs against settled marketplace records.

    Returns the set of ``(conversation_id, marketplace)`` pairs still waiting on
    an active or unverified publish so subsequent sweeps never trigger a duplicate relist.
    """
    from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
    from anteroom.repositories.queries import JobRepo

    query = db.query(MarketplaceRelistLog).filter(MarketplaceRelistLog.status == "relist_pending")
    if marketplace:
        query = query.filter(MarketplaceRelistLog.marketplace == marketplace)
    pending_rows = query.all()
    if not pending_rows:
        return set()

    still_pending: set[tuple[str, str]] = set()
    changed = False
    job_repo = JobRepo(db)
    ml_repo = MarketplaceListingRepo(db)
    for row in pending_rows:
        if row.native_job_id:
            ml = (
                ml_repo.row(row.conversation_id, row.marketplace, job_id=row.native_job_id)
                or ml_repo.row(row.conversation_id, row.marketplace)
            )
        else:
            ml = ml_repo.row(row.conversation_id, row.marketplace)
        if row.native_job_id:
            job = job_repo.get(row.native_job_id)
            if (ml is None or job is None or job.conversation_id != row.conversation_id
                    or ml.job_id != row.native_job_id or job.status in ACTIVE_JOB_STATUSES
                    or (row.candidate and ml.state in UNSETTLED_STATES)):
                still_pending.add((row.conversation_id, row.marketplace))
                continue
            if job.status == "completed" and ml.state in LIVE_STATES and ml.listing_id and ml.listing_id != row.old_listing_id:
                sent_revision_id = None
                if row.candidate:
                    db.refresh(row, with_for_update=True)
                    if row.status != "relist_pending":
                        continue
                    sent_revision_id = materialize(db, row)
                swap_tracked_listing_id(
                    db,
                    row.conversation_id,
                    row.marketplace,
                    old_listing_id=row.old_listing_id,
                    new_listing_id=str(ml.listing_id),
                    new_listing_url=ml.listing_url,
                    new_price=row.new_price,
                    now=moment,
                    connection_id=ml.connection_id,
                    job_id=row.native_job_id,
                    sent_revision_id=sent_revision_id,
                )
                row.status = "completed"
                row.new_listing_id = str(ml.listing_id)
                row.reason = None
                changed = True
                continue
            row.status = "down_needs_relist"
            if row.marketplace == "mercari":
                row.reason = _mercari_recovery_reason(ml.error if ml is not None else None)
            elif ml is not None and ml.error:
                row.reason = str(ml.error)[:500]
            changed = True
            continue

        # No native_job_id recorded yet (e.g. crashed during delete or before list_now returned):
        # verify marketplace state before clearing the hold or offering recovery; never retry publish.
        active_conv_job = (
            db.query(Job.id)
            .filter(Job.conversation_id == row.conversation_id, Job.status.in_(ACTIVE_JOB_STATUSES))
            .first()
        )
        if active_conv_job is not None:
            still_pending.add((row.conversation_id, row.marketplace))
            continue
        ml_listed_at = _as_naive_utc(ml.listed_at) if (ml is not None and ml.listed_at is not None) else None
        if (
            ml is not None
            and not row.candidate
            and ml.state in LIVE_STATES
            and ml.listing_id
            and ml.listing_id != row.old_listing_id
            and ml_listed_at is not None
            and ml_listed_at >= row.created_at
        ):
            swap_tracked_listing_id(
                db,
                row.conversation_id,
                row.marketplace,
                old_listing_id=row.old_listing_id,
                new_listing_id=str(ml.listing_id),
                new_listing_url=ml.listing_url,
                new_price=row.new_price,
                now=moment,
                connection_id=ml.connection_id,
            )
            row.status = "completed"
            row.new_listing_id = str(ml.listing_id)
            row.reason = None
            changed = True
            continue
        reason_text = str(row.reason or "")
        pending_since = _resumed_at_from_reason(reason_text) or row.created_at
        aged_out = pending_since <= moment - PENDING_NO_JOB_GRACE
        deleting = reason_text.startswith(PENDING_STAGE_DELETING)
        receipt = _delete_receipt(db, row) if deleting else None
        verification = (receipt or {}).get("verification")
        if (deleting and (aged_out or verification == "removed") and (ml is None or ml.state not in LIVE_STATES)
                and receipt is not None and receipt.get("state") == "deleted"):
            # An unconfirmed delete a later read found gone: nothing republishes it unattended.
            row.status = "down_needs_relist"
            row.reason = (_mercari_recovery_reason(None) if row.marketplace == "mercari" else
                          "The old listing is confirmed absent and no replacement was recorded. Verify the marketplace before relisting.")
            changed = True
            continue
        if receipt is not None and receipt.get("state") == "failed" and verification == "still_present":
            _restore_attempt_price(db, row)
            row.status = "failed"
            row.reason = "The delete did not confirm, and a later check found the old listing still up. Nothing was relisted."
            changed = True
            continue
        if receipt is not None and receipt.get("state") == "failed" and verification in UNRESOLVED_REMOVAL:
            # The removal check is still reading the old listing, or needs the seller to look.
            still_pending.add((row.conversation_id, row.marketplace))
            continue
        if (aged_out and reason_text.startswith(PENDING_STAGE_DELETING) and ml is not None
                and ml.state in LIVE_STATES and ml.listing_id == row.old_listing_id
                and not _has_delete_receipt(db, row)):
            # The delete never finished and the listing is still up: nothing was relisted.
            _restore_attempt_price(db, row)
            row.status = "failed"
            row.reason = "The old listing is still live; its delete never finished. Nothing was relisted."
            changed = True
            continue
        if aged_out and reason_text.startswith(PENDING_STAGE_PUBLISHING) and (
            ml is None or ml.state not in LIVE_STATES or ml.listing_id != row.old_listing_id
        ):
            row.status = "down_needs_relist"
            row.reason = "Old listing was delisted before a replacement job ID was recorded; verify marketplace before relisting."
            changed = True
            continue
        still_pending.add((row.conversation_id, row.marketplace))
    if changed:
        for attempt in pending_rows:
            listing_refresh.settle(db, attempt)
        db.commit()
    return still_pending


def _load_enabled_rules_and_candidates(
    db: Session,
    moment: datetime,
    marketplace: str | None = None,
    *,
    scheduled: bool = False,
    respect_backoff: bool = True,
    dry_run: bool = False,
    check_chrome: bool = False,
    ignore_throttle: bool = False,
) -> list[dict[str, Any]]:
    query = db.query(MarketplaceRelistRule).filter(MarketplaceRelistRule.enabled.is_(True))
    market: str | None = None
    if marketplace:
        market = str(marketplace).strip().lower()
        if market not in RELIST_MARKETPLACES:
            raise AutoRelistError("Auto-relist supports Poshmark, eBay, Mercari, and Depop.")
        query = query.filter(MarketplaceRelistRule.marketplace == market)
    still_pending = _reconcile_pending_relists(db, moment, market)
    rules = query.all()
    cadence = _effective_cadence(db)
    if scheduled and not ignore_throttle:
        due_cadence_markets: set[str] = set()
        if cadence.enabled:
            last_run_by_market = {rule.marketplace: _as_naive_utc(rule.last_run_at) for rule in rules}
            candidate_markets = set(last_run_by_market) & set(CADENCE_RELIST_MARKETPLACES)
            if candidate_markets:
                for sched_market, scheduled_for in (
                    db.query(MarketplaceRelistSchedule.marketplace, MarketplaceRelistSchedule.scheduled_for)
                    .filter(
                        MarketplaceRelistSchedule.status == "scheduled",
                        MarketplaceRelistSchedule.marketplace.in_(candidate_markets),
                        MarketplaceRelistSchedule.scheduled_for <= moment,
                    )
                    .all()
                ):
                    last_run = last_run_by_market.get(sched_market)
                    due_at = _as_naive_utc(scheduled_for)
                    if last_run is None or (due_at is not None and last_run < due_at):
                        due_cadence_markets.add(sched_market)
        rules = [
            rule for rule in rules
            if _rule_is_due(rule.marketplace, rule.last_run_at, rule.ebay_recreate_before_gtc_minutes, moment)
            or rule.marketplace in due_cadence_markets
        ]
    if not rules:
        return []
    plan: list[dict[str, Any]] = []
    stamped = False
    if not dry_run and any(r.refresh_enabled for r in rules):
        listing_refresh.discover(db, rules, moment)
        db.commit()
    listed_index = seller_catalog_cache.listed_index(db)
    for rule in rules:
        if scheduled and not dry_run:
            # A stamp no screen shows (seller_change.UNANNOUNCED): the owner is not woken again until the next interval.
            # Chrome reconnect bypasses this throttle with ``ignore_throttle=True``.
            rule.last_run_at = moment
            stamped = True
            if check_chrome and (refusal := _executor_refusal(db, rule.marketplace)) is not None:
                # Nothing could be relisted there now, so its listings are not read.
                log.info("Auto-relist skips %s this pass: %s", rule.marketplace, refusal)
                continue
        if scheduled and not dry_run and cadence.enabled and rule.marketplace in CADENCE_RELIST_MARKETPLACES:
            eligible_by_conv: dict[str, dict[str, Any]] = {}
            sync_relist_schedules(
                db,
                marketplace=rule.marketplace,
                now=moment,
                commit=False,
                listed_index=listed_index,
                still_pending=still_pending,
                eligible_out=eligible_by_conv,
            )
            due_schedules = (
                db.query(MarketplaceRelistSchedule)
                .filter(
                    MarketplaceRelistSchedule.marketplace == rule.marketplace,
                    MarketplaceRelistSchedule.status == "scheduled",
                    MarketplaceRelistSchedule.scheduled_for <= moment,
                )
                .order_by(
                    MarketplaceRelistSchedule.scheduled_for.asc(),
                    MarketplaceRelistSchedule.queue_position.asc(),
                    MarketplaceRelistSchedule.conversation_id.asc(),
                )
                .all()
            )
            if not due_schedules:
                continue
            done_today = _relisted_today(db, rule.marketplace, moment, cadence=cadence)
            remaining_today = max(min(int(rule.daily_cap), MAX_DAILY_CAP) - done_today, 0)
            added_for_market = 0
            for sched in due_schedules:
                if added_for_market >= remaining_today:
                    break
                if (sched.conversation_id, rule.marketplace) in still_pending:
                    continue
                if respect_backoff:
                    item = eligible_by_conv.get(sched.conversation_id)
                else:
                    matched = _eligible_candidates(
                        db,
                        rule,
                        moment,
                        conv_id=sched.conversation_id,
                        respect_backoff=False,
                        listed_index=listed_index,
                        cadence=cadence,
                    )
                    item = matched[0] if matched else None
                if item is None or (sched.listing_id and item["listing_id"] != sched.listing_id):
                    continue
                new_price = compute_relist_price(item["price"], rule)
                plan.append({
                    "rule_id": rule.id,
                    "marketplace": rule.marketplace,
                    "new_price": new_price,
                    "scheduled_for": sched.scheduled_for,
                    **item,
                })
                added_for_market += 1
            continue
        candidates = _eligible_candidates(
            db, rule, moment, respect_backoff=respect_backoff, listed_index=listed_index, cadence=cadence,
        )
        for item in candidates:
            if (item["conversation_id"], rule.marketplace) in still_pending:
                continue
            new_price = compute_relist_price(item["price"], rule)
            plan.append({
                "rule_id": rule.id,
                "marketplace": rule.marketplace,
                "new_price": new_price,
                **item,
            })
    if stamped:
        db.commit()
    # Oldest first across marketplaces, so one marketplace's backlog cannot use
    # every pass's time budget while another's listings wait.
    plan.sort(key=lambda entry: (entry.get("scheduled_for") or datetime.max, entry["listed_at"] or datetime.min))
    return plan


def _executor_refusal(db: Session, marketplace: str) -> str | None:
    """Why a scheduled pass could not relist on ``marketplace`` now, or None when it can.

    The same checks the delete and publish make first: eBay's API needs a connected
    account; the others need a cloud session or the seller's connected Chrome.
    """
    if marketplace == "ebay":
        from anteroom.services.keychain import get_marketplace_accounts

        try:
            account = get_marketplace_accounts().get("ebay") or {}
        except Exception:  # noqa: BLE001 - an unreadable sign-in skips eBay this pass, not the other marketplaces
            log.warning("Auto-relist could not read the eBay sign-in", exc_info=True)
            return "The eBay sign-in could not be read."
        if not account.get("accessToken"):
            return "eBay isn't connected."
        return account.get("authError") or None
    from anteroom.services.extension_connection import marketplace_actions_refusal

    return marketplace_actions_refusal(None if marketplace == "depop" else marketplace, db=db)


def _record_log(
    db: Session,
    *,
    conv_id: str,
    marketplace: str,
    old_listing_id: str | None,
    new_listing_id: str | None,
    old_price: float | None,
    new_price: float | None,
    status: str,
    reason: str | None,
    moment: datetime,
    new_listing_url: str | None = None,
    native_job_id: str | None = None,
    attempt_id: str | None = None,
    price_revision_id: str | None = None,
    original_revision_id: str | None = None,
    candidate: dict | None = None,
) -> dict[str, Any]:
    row = db.get(MarketplaceRelistLog, attempt_id, with_for_update=True) if attempt_id else None
    if row and row.candidate and row.status == "completed":
        return {"conversation_id": conv_id, "marketplace": marketplace, "status": row.status,
                "old_listing_id": row.old_listing_id, "new_listing_id": row.new_listing_id, "reason": row.reason}
    if row and row.candidate:
        if row.native_job_id and (status == "down_needs_relist" or (
            native_job_id and native_job_id != row.native_job_id
        )):
            # Only reconciliation against this attempt's job can settle an ambiguous dispatch.
            status, native_job_id, new_listing_id = "relist_pending", row.native_job_id, None
        if status == "completed" and new_listing_id == row.old_listing_id:
            status, new_listing_id = "down_needs_relist", None
            reason = "The marketplace did not confirm a new listing ID."
    if status == "completed" and new_listing_id:
        sent_revision_id = materialize(db, row) if row and row.candidate else None
        swap_tracked_listing_id(
            db,
            conv_id,
            marketplace,
            old_listing_id=old_listing_id,
            new_listing_id=new_listing_id,
            new_listing_url=new_listing_url,
            new_price=new_price,
            now=moment,
            job_id=native_job_id or (row.native_job_id if row else None),
            sent_revision_id=sent_revision_id,
        )
    if row is None:
        row = MarketplaceRelistLog(id=attempt_id or new_id(), conversation_id=conv_id,
                                  marketplace=marketplace, old_listing_id=old_listing_id,
                                  old_price=old_price, new_price=new_price, created_at=moment, candidate=candidate)
        db.add(row)
    if native_job_id is not None:
        row.native_job_id = native_job_id
    if price_revision_id is not None:
        row.price_revision_id = price_revision_id
        row.original_revision_id = original_revision_id
    row.new_listing_id = new_listing_id
    row.status = status
    row.reason = reason
    listing_refresh.settle(db, row)
    if (
        status == "completed"
        and not row.candidate
        and row.price_revision_id
        and row.original_revision_id
        and row.price_revision_id != row.original_revision_id
    ):
        # _prepare_price_revision held every other live marketplace at its existing price,
        # so any live marketplace still at original_revision_id has no unsent edits.
        db.query(MarketplaceListing).filter(
            MarketplaceListing.conversation_id == conv_id,
            MarketplaceListing.marketplace != marketplace,
            MarketplaceListing.state.in_(LIVE_STATES),
            MarketplaceListing.revision_id == row.original_revision_id,
        ).update({"revision_id": row.price_revision_id}, synchronize_session=False)
    rule = db.query(MarketplaceRelistRule).filter_by(marketplace=marketplace).first()
    if rule is not None:
        rule.last_run_at = moment
    db.commit()
    return {
        "conversation_id": conv_id,
        "marketplace": marketplace,
        "old_listing_id": old_listing_id,
        "new_listing_id": new_listing_id,
        "status": status,
        "reason": reason,
    }


def _mercari_recovery_reason(error: str | None) -> str:
    return ("The original Mercari listing was removed. Check your live listings first. If the replacement is absent, "
            "open the saved Mercari draft, review its photos and publish it manually. " + (error or ""))[:500].rstrip()


def _rule_enabled(db: Session, rule_id: str) -> bool:
    rule = db.get(MarketplaceRelistRule, rule_id)
    return bool(rule and rule.enabled)


def _record_log_payload(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    return _record_log(db, **payload)


def _relist_skip(
    db: Session,
    rule: MarketplaceRelistRule | None,
    conv_id: str,
    moment: datetime,
    *,
    cadence: _RelistCadenceConfig | None = None,
) -> Literal["marketplace", "listing"] | None:
    """A disabled or capped rule stops this marketplace. A pending attempt skips one listing."""
    if rule is None or not rule.enabled:
        return "marketplace"
    if _relisted_today(db, rule.marketplace, moment, cadence=cadence) >= min(int(rule.daily_cap), MAX_DAILY_CAP):
        return "marketplace"
    pending = (
        db.query(MarketplaceRelistLog.id)
        .filter(
            MarketplaceRelistLog.conversation_id == conv_id,
            MarketplaceRelistLog.marketplace == rule.marketplace,
            MarketplaceRelistLog.status == "relist_pending",
        )
        .first()
    )
    return "listing" if pending is not None else None


def _shipping_check_skip(
    db: Session, rule_id: str, conv_id: str, moment: datetime,
) -> Literal["marketplace", "listing"] | None:
    return _relist_skip(db, db.get(MarketplaceRelistRule, rule_id), conv_id, moment)


def _clear_scheduled_slot(db: Session, conv_id: str, marketplace: str) -> None:
    _lock_relist_cadence(db)
    db.query(MarketplaceRelistSchedule).filter(
        MarketplaceRelistSchedule.conversation_id == conv_id,
        MarketplaceRelistSchedule.marketplace == marketplace,
        MarketplaceRelistSchedule.status == "scheduled",
    ).delete(synchronize_session=False)


def _scheduled_slot_is_due(
    db: Session,
    conv_id: str,
    marketplace: str,
    old_listing_id: str,
    moment: datetime,
) -> bool:
    _lock_relist_cadence(db)
    sched = (
        db.query(MarketplaceRelistSchedule)
        .filter(
            MarketplaceRelistSchedule.conversation_id == conv_id,
            MarketplaceRelistSchedule.marketplace == marketplace,
        )
        .with_for_update()
        .first()
    )
    if sched is None or sched.status != "scheduled":
        return False
    due_at = _as_naive_utc(sched.scheduled_for)
    if due_at is None or due_at > moment:
        return False
    if sched.listing_id and sched.listing_id != old_listing_id:
        return False
    return True


def _consume_due_scheduled_slot(
    db: Session,
    conv_id: str,
    marketplace: str,
    old_listing_id: str,
    moment: datetime,
) -> bool:
    """Atomically verify and delete a due cadence schedule row; returns False if skipped or moved."""
    if not _scheduled_slot_is_due(db, conv_id, marketplace, old_listing_id, moment):
        return False
    deleted = (
        db.query(MarketplaceRelistSchedule)
        .filter(
            MarketplaceRelistSchedule.conversation_id == conv_id,
            MarketplaceRelistSchedule.marketplace == marketplace,
            MarketplaceRelistSchedule.status == "scheduled",
        )
        .delete(synchronize_session=False)
    )
    return deleted == 1


def _reserve_relist_attempt(
    db: Session,
    entry: dict[str, Any],
    moment: datetime,
    readiness_error: str | None = None,
) -> dict[str, Any]:
    """Serialize rule-enabled check, daily-cap reservation, candidate freshness, and revision prep."""
    rule_id = entry["rule_id"]
    conv_id = entry["conversation_id"]
    marketplace = entry["marketplace"]
    old_listing_id = entry["listing_id"]
    old_price = entry["price"]
    new_price = entry["new_price"]
    current_revision_id = entry["revision_id"]
    cadence_planned = entry.get("scheduled_for") is not None
    with start_gate(db):
        rule = (
            db.query(MarketplaceRelistRule)
            .filter(MarketplaceRelistRule.id == rule_id)
            .with_for_update()
            .first()
        )
        cadence = _effective_cadence(db)
        if rule is None or not rule.enabled:
            _clear_scheduled_slot(db, conv_id, marketplace)
            outcome = _record_log(
                db,
                conv_id=conv_id,
                marketplace=marketplace,
                old_listing_id=old_listing_id,
                new_listing_id=None,
                old_price=old_price,
                new_price=old_price,
                status="skipped_rule_disabled",
                reason="Skipped because auto-relist was turned off before delisting.",
                moment=moment,
            )
            return {"reserved": False, "outcome": outcome}

        if cadence_planned and not _scheduled_slot_is_due(db, conv_id, marketplace, old_listing_id, moment):
            return {"reserved": False, "outcome": None}

        if _relist_skip(db, rule, conv_id, moment, cadence=cadence) is not None:
            return {"reserved": False, "outcome": None}

        # Re-check only this single item under the rule lock instead of scanning the catalog.
        candidates = _eligible_candidates(db, rule, moment, conv_id=conv_id, respect_backoff=False, cadence=cadence)
        candidate = candidates[0] if candidates else None
        if (
            candidate is None
            or candidate.get("refresh_due") != entry.get("refresh_due")
            or candidate["listing_id"] != old_listing_id
            or candidate["revision_id"] != current_revision_id
            or compute_relist_price(candidate["price"], rule) != new_price
        ):
            _clear_scheduled_slot(db, conv_id, marketplace)
            db.commit()
            return {"reserved": False, "outcome": None}

        frozen = entry.get("candidate")
        if frozen:
            new_price = frozen["price"]
        price_error = poshmark_fractional_price_error(new_price) if marketplace == "poshmark" else None
        preflight_error = readiness_error or price_error
        if marketplace == "ebay" and not preflight_error:
            from anteroom.services.ebay_listing_promotion import selection

            saved = db.get(ListingRevision, current_revision_id) if current_revision_id else None
            if saved is not None:
                try:
                    selection(saved.listing_json)
                except ListingProblem as exc:
                    preflight_error = str(exc)
        revision_id = None
        if not preflight_error:
            try:
                if frozen:
                    check_price(rule, frozen["price"])
                revision_id = current_revision_id if frozen else _prepare_price_revision(
                    db, conv_id, marketplace, new_price, current_revision_id,
                )
            except ListingProblem as exc:
                preflight_error = str(exc)
        if not revision_id:
            if entry.get("refresh_due"):
                refresh = listing_refresh.target(db, conv_id, marketplace)
                if refresh and refresh.status == "staged":
                    listing_refresh.review(refresh, entry.get("refresh_failure", "validation_failed"))
            _clear_scheduled_slot(db, conv_id, marketplace)
            outcome = _record_log(
                db,
                conv_id=conv_id,
                marketplace=marketplace,
                old_listing_id=old_listing_id,
                new_listing_id=None,
                old_price=old_price,
                new_price=new_price,
                status="failed",
                reason=preflight_error or "Listing has no saved revision to relist.",
                moment=moment,
            )
            return {"reserved": False, "outcome": outcome}

        if cadence_planned:
            if not _consume_due_scheduled_slot(db, conv_id, marketplace, old_listing_id, moment):
                if current_revision_id is not None and revision_id != current_revision_id:
                    _restore_price_revision(db, conv_id, revision_id, current_revision_id)
                return {"reserved": False, "outcome": None}
        else:
            _clear_scheduled_slot(db, conv_id, marketplace)
        if entry.get("refresh_due") and (not frozen or not listing_refresh.validate(
            db, frozen, rule, conv_id, revision_id, old_listing_id, moment, reserve=True,
        )):
            db.rollback()
            return {"reserved": False, "outcome": None}
        attempt_id = frozen["attempt_id"] if frozen else new_id()
        _record_log(
            db,
            attempt_id=attempt_id,
            candidate=frozen,
            conv_id=conv_id,
            marketplace=marketplace,
            old_listing_id=old_listing_id,
            new_listing_id=None,
            old_price=old_price,
            new_price=new_price,
            status="relist_pending",
            reason=f"{PENDING_STAGE_DELETING} | Delisting old listing before relist.",
            moment=moment,
            price_revision_id=revision_id,
            original_revision_id=current_revision_id,
        )
        completion_note = None
        if revision_id != current_revision_id and current_revision_id is not None:
            orig_rev = db.get(ListingRevision, current_revision_id)
            prep_rev = db.get(ListingRevision, revision_id)
            if orig_rev is not None and prep_rev is not None and isinstance(orig_rev.listing_json, dict) and isinstance(prep_rev.listing_json, dict):
                completion_note = _mercari_smart_pricing_disabled_note(orig_rev.listing_json, prep_rev.listing_json)
        return {"reserved": True, "attempt_id": attempt_id, "revision_id": revision_id,
                "original_revision_id": current_revision_id, "completion_note": completion_note}


def _discard_pre_dispatch_attempt(db: Session, attempt_id: str) -> None:
    """Remove an un-dispatched pending relist log when Chrome disconnected before delist started."""
    row = db.get(MarketplaceRelistLog, attempt_id)
    if row is not None and row.status == "relist_pending" and row.native_job_id is None:
        listing_refresh.release(db, row)
        db.delete(row)
        db.commit()


def _update_attempt_stage(
    db: Session,
    attempt_id: str,
    reason: str | None = None,
    native_job_id: str | None = None,
) -> None:
    row = db.get(MarketplaceRelistLog, attempt_id)
    if row is None or row.status != "relist_pending":
        return
    if reason is not None:
        row.reason = reason
    if native_job_id is not None:
        row.native_job_id = native_job_id
    db.commit()


CHROME_RELIST_RESUME_WINDOW = timedelta(days=7)
_RESUMED_AT_MARKER = "resumed_at="


def _resumed_at_from_reason(reason: str | None) -> datetime | None:
    """Parse ``resumed_at=<iso>`` from a claimed reconnect-resume reason, or None."""
    if not reason or _RESUMED_AT_MARKER not in reason:
        return None
    for part in str(reason).split("|"):
        segment = part.strip()
        if segment.startswith(_RESUMED_AT_MARKER):
            raw = segment[len(_RESUMED_AT_MARKER):].strip()
            try:
                return _as_naive_utc(datetime.fromisoformat(raw))
            except ValueError:
                return None
    return None


def _is_chrome_disconnect_relist_reason(reason: str | None) -> bool:
    if not reason:
        return False
    from anteroom.services.extension_connection import is_chrome_disconnected_refusal
    from anteroom.services.hosted_browser_relay import CHROME_DISCONNECTED

    text_val = str(reason).strip()
    if "Update Anteroom Bridge" in text_val:
        return False
    return (
        is_chrome_disconnected_refusal(text_val)
        or text_val.endswith("Connect Chrome first.")
        or text_val.endswith(CHROME_DISCONNECTED)
    )


def _load_chrome_interrupted_relist_resumes(
    db: Session,
    moment: datetime,
    marketplace: str | None = None,
    *,
    check_chrome: bool = False,
) -> list[dict[str, Any]]:
    """Claim recent ``down_needs_relist`` attempts whose replacement publish never dispatched due to Chrome disconnect."""
    query = db.query(MarketplaceRelistRule).filter(MarketplaceRelistRule.enabled.is_(True))
    if marketplace:
        market_norm = str(marketplace).strip().lower()
        if market_norm not in RELIST_MARKETPLACES:
            raise AutoRelistError("Auto-relist supports Poshmark, eBay, Mercari, and Depop.")
        query = query.filter(MarketplaceRelistRule.marketplace == market_norm)
    rules = {rule.marketplace: rule for rule in query.all()}
    if not rules:
        return []
    eligible_markets = [
        market for market in rules
        if not (check_chrome and _executor_refusal(db, market) is not None)
    ]
    if not eligible_markets:
        return []

    cutoff = moment - CHROME_RELIST_RESUME_WINDOW
    candidates = (
        db.query(MarketplaceRelistLog)
        .filter(
            MarketplaceRelistLog.marketplace.in_(eligible_markets),
            MarketplaceRelistLog.status == "down_needs_relist",
            MarketplaceRelistLog.native_job_id.is_(None),
            MarketplaceRelistLog.created_at >= cutoff,
        )
        .order_by(MarketplaceRelistLog.created_at.desc(), MarketplaceRelistLog.id.desc())
        .all()
    )
    if not candidates:
        return []

    # Only consider the newest log row for each (conversation_id, marketplace) pair.
    seen_pairs: set[tuple[str, str]] = set()
    latest_candidates: list[MarketplaceRelistLog] = []
    for row in candidates:
        pair = (row.conversation_id, row.marketplace)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        if not _is_chrome_disconnect_relist_reason(row.reason):
            continue
        newer = (
            db.query(MarketplaceRelistLog.id)
            .filter(
                MarketplaceRelistLog.conversation_id == row.conversation_id,
                MarketplaceRelistLog.marketplace == row.marketplace,
                or_(
                    MarketplaceRelistLog.created_at > row.created_at,
                    (MarketplaceRelistLog.created_at == row.created_at) & (MarketplaceRelistLog.id > row.id),
                ),
            )
            .first()
        )
        if newer is not None:
            continue
        latest_candidates.append(row)

    if not latest_candidates:
        return []

    conv_ids = list({row.conversation_id for row in latest_candidates})
    sold_convs = {
        sold_id
        for (sold_id,) in db.query(MarketplaceSale.conversation_id)
        .filter(
            MarketplaceSale.conversation_id.in_(conv_ids),
            MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending")),
        )
        .all()
        if sold_id is not None
    }
    convs = {
        conv.id: conv
        for conv in db.query(Conversation).filter(Conversation.id.in_(conv_ids)).all()
    }
    listings = {
        row.conversation_id: row
        for row in db.query(Listing).filter(Listing.conversation_id.in_(conv_ids)).all()
    }
    ml_state_by_pair = {
        (conv_id, market): state
        for conv_id, market, state in db.query(
            MarketplaceListing.conversation_id,
            MarketplaceListing.marketplace,
            MarketplaceListing.state,
        )
        .filter(
            MarketplaceListing.conversation_id.in_(conv_ids),
            MarketplaceListing.marketplace.in_(eligible_markets),
        )
        .all()
    }

    claimed: list[dict[str, Any]] = []
    for row in latest_candidates:
        conv = convs.get(row.conversation_id)
        if conv is None or conv.status == "sold" or row.conversation_id in sold_convs:
            continue
        listing = listings.get(row.conversation_id)
        if (
            listing is None
            or not listing.current_revision_id
            or not row.price_revision_id
            or listing.current_revision_id != row.price_revision_id
        ):
            continue
        ml_state = ml_state_by_pair.get((row.conversation_id, row.marketplace))
        if ml_state is not None and (ml_state in LIVE_STATES or ml_state in UNSETTLED_STATES):
            continue
        original_reason = row.reason
        result = db.execute(
            update(MarketplaceRelistLog)
            .execution_options(synchronize_session=False)
            .where(
                MarketplaceRelistLog.id == row.id,
                MarketplaceRelistLog.status == "down_needs_relist",
                MarketplaceRelistLog.native_job_id.is_(None),
            )
            .values(
                status="relist_pending",
                reason=f"{PENDING_STAGE_PUBLISHING} | {_RESUMED_AT_MARKER}{moment.isoformat()} | Resuming replacement listing after Chrome reconnect.",
            )
        )
        if getattr(result, "rowcount", 0) != 1:
            continue
        claimed.append({
            "attempt_id": row.id,
            "conversation_id": row.conversation_id,
            "marketplace": row.marketplace,
            "old_listing_id": row.old_listing_id,
            "old_price": row.old_price,
            "new_price": row.new_price,
            "rule_id": rules[row.marketplace].id,
            "revision_id": row.price_revision_id,
            "candidate": bool(row.candidate),
            "original_reason": original_reason,
        })
    if claimed:
        db.commit()
    return claimed


def _restore_deferred_chrome_resume(db: Session, attempt_id: str, original_reason: str | None) -> None:
    """Put a claimed resume back to ``down_needs_relist`` if shutdown or a blocker stopped it before dispatch."""
    db.execute(
        update(MarketplaceRelistLog)
        .execution_options(synchronize_session=False)
        .where(
            MarketplaceRelistLog.id == attempt_id,
            MarketplaceRelistLog.status == "relist_pending",
            MarketplaceRelistLog.native_job_id.is_(None),
        )
        .values(status="down_needs_relist", reason=original_reason)
    )
    db.commit()


async def run_auto_relist(
    *,
    candidate: RelistCandidate | None = None,
    now: datetime | None = None,
    marketplace: str | None = None,
    dry_run: bool = False,
    scheduled: bool = False,
    respect_backoff: bool = True,
    ignore_throttle: bool = False,
    chrome_reconnected: bool = False,
    delister=None,
    lister=None,
    time_budget: timedelta | None = None,
) -> list[dict[str, Any]]:
    """Run per-marketplace unattended auto-relist / eBay auto-recreate for opted-in marketplaces.

    Releases DB connections before every external marketplace/extension await.
    Once ``time_budget`` is spent, no further relist starts; the next pass takes
    the rest, oldest first.
    """
    from anteroom import sandbox

    if not dry_run and sandbox.enabled():
        raise AutoRelistError(sandbox.LISTING_DETAIL, 403)
    moment = _as_naive_utc(now) or _now()
    check_chrome = scheduled and delister is None and not dry_run
    # Reconcile pending rows and build the regular plan BEFORE claiming reconnect resumes
    # so freshly claimed resumes are never reconciled in the same pass before dispatch.
    plan = await in_worker_session(
        lambda db: _load_enabled_rules_and_candidates(
            db,
            moment,
            marketplace,
            scheduled=scheduled,
            respect_backoff=respect_backoff,
            dry_run=dry_run,
            check_chrome=check_chrome,
            ignore_throttle=ignore_throttle,
        )
    )
    if candidate is not None:
        plan = [entry for entry in plan if (
            entry["conversation_id"], entry["marketplace"], entry["listing_id"], entry["revision_id"]
        ) == (candidate.conversation_id, candidate.marketplace, candidate.old_listing_id, candidate.source_revision_id)]
    if not dry_run and scheduled:
        from anteroom.services.service_context import current
        from anteroom.services.streaming import spawn

        if current() is None:
            for task_id in await in_worker_session(listing_refresh.desktop_queue, moment):
                spawn(listing_refresh.run_desktop(task_id))
    chrome_resumes: list[dict[str, Any]] = []
    if candidate is None and scheduled and not dry_run and chrome_reconnected:
        chrome_resumes = await in_worker_session(
            lambda db: _load_chrome_interrupted_relist_resumes(
                db, moment, marketplace, check_chrome=check_chrome,
            )
        )
    if not plan and not chrome_resumes:
        return []
    if dry_run:
        return [
            {
                "conversation_id": entry["conversation_id"],
                "title": entry["title"],
                "marketplace": entry["marketplace"],
                "old_listing_id": entry["listing_id"],
                "new_listing_id": None,
                "old_price": entry["price"],
                "new_price": entry["new_price"],
                "status": "dry_run",
                "reason": None,
            }
            for entry in plan
        ]

    async def _run_delist(
        conv_id: str,
        marketplace: str,
        expected_listing_id: str,
        rule_id: str,
        revision_id: str,
        *,
        expected_photo_versions=None,
        candidate_id=None,
    ) -> dict[str, Any]:
        if not await in_worker_session(_rule_enabled, rule_id):
            return {
                "ok": False,
                "skipped": True,
                "error": "The relist rule was turned off. Nothing was delisted.",
            }
        if delister is not None:
            return await delister(conv_id, marketplace)
        from anteroom.services.marketplace_delist import DelistError, delist as default_delist

        try:
            delist_kwargs: dict[str, Any] = {
                "confirm": True,
                "expected": {marketplace: expected_listing_id},
                "relist_rule_id": rule_id,
                "expected_revision_id": revision_id if marketplace in {"depop", "ebay", "mercari"} else None,
            }
            if expected_photo_versions is not None:
                delist_kwargs["expected_photo_versions"] = expected_photo_versions
            if candidate_id:
                delist_kwargs.update(candidate_id=candidate_id, expected_revision_id=revision_id)
            res = await default_delist(conv_id, [marketplace], **delist_kwargs)
        except DelistError as exc:
            if exc.reason == "relist_rule_disabled":
                return {"ok": False, "skipped": True, "error": str(exc)}
            from anteroom.services.extension_connection import is_chrome_disconnected_refusal

            return {
                "ok": False,
                "error": str(exc),
                "error_code": exc.reason,
                "pre_dispatch_chrome": exc.reason == "chrome_unavailable" and is_chrome_disconnected_refusal(str(exc)),
                "pre_dispatch_busy": exc.status_code == 409 and "Another automation job is queued or running" in str(exc),
            }
        entry_res = res.get(marketplace) or {}
        if entry_res.get("state") == "deleted" and entry_res.get("ended_by_sale"):
            return {"ok": False, "already_gone": True, "ended_by_sale": True,
                    "error": f"The old {marketplace.title()} listing has sold there. Check it before relisting."}
        if marketplace == "mercari" and entry_res.get("state") == "deleted" and entry_res.get("already_gone"):
            return {"ok": False, "already_gone": True,
                    "error": "The original Mercari listing was already absent. Check why it was removed before using the saved draft."}
        return {
            "ok": entry_res.get("state") == "deleted",
            "error": entry_res.get("error"),
            "error_code": entry_res.get("error_code"),
            # The delete may have happened: a read of the old listing settles it, never a second delete.
            "unconfirmed": entry_res.get("state") == "failed" and bool(entry_res.get("verification")),
        }

    async def _run_list(
        conv_id: str,
        marketplace: str,
        revision_id: str,
        attempt_id: str,
        rule_id: str,
        *,
        on_dispatch=None,
        prepared_photos=None,
        candidate_id=None,
    ) -> dict[str, Any]:
        if lister is not None:
            if not await in_worker_session(_rule_enabled, rule_id):
                return {"ok": False, "skipped": True, "error": RULE_DISABLED_AFTER_DELETE}
            if on_dispatch is not None:
                on_dispatch(True)
            return await lister(conv_id, marketplace, revision_id)
        from anteroom.services.automation_actions import IDLE_TIMEOUT_S, _turn, _wait_until_free, wait_for_native_result
        from anteroom.services.native_marketplaces import BUSY, ListRequest, NativeMarketplaceError, list_now

        try:
            async with _turn(marketplace):
                loop = asyncio.get_running_loop()
                deadline = loop.time() + IDLE_TIMEOUT_S
                while loop.time() < deadline and await _wait_until_free(marketplace, deadline=deadline):
                    if not await in_worker_session(_rule_enabled, rule_id):
                        return {"ok": False, "skipped": True, "error": RULE_DISABLED_AFTER_DELETE}
                    try:
                        if on_dispatch is not None:
                            on_dispatch(True)
                        list_kwargs: dict[str, Any] = {"relist_rule_id": rule_id}
                        if candidate_id:
                            list_kwargs["candidate_id"] = candidate_id
                        if prepared_photos is not None:
                            list_kwargs["prepared_photos"] = prepared_photos
                        res = await list_now(
                            conv_id,
                            cast(Any, marketplace),
                            ListRequest(revision_id=revision_id, confirm=True),
                            **list_kwargs,
                        )
                    except NativeMarketplaceError as exc:
                        if exc.reason == "relist_rule_disabled":
                            return {"ok": False, "skipped": True, "error": RULE_DISABLED_AFTER_DELETE}
                        if exc.reason != BUSY:
                            from anteroom.services.extension_connection import is_chrome_disconnected_refusal

                            return {
                                "ok": False,
                                "error": str(exc),
                                "error_code": exc.reason,
                                "pre_dispatch_chrome": exc.reason == "chrome_unavailable" and is_chrome_disconnected_refusal(str(exc)),
                            }
                        # The job gate refused before any marketplace write.
                        if on_dispatch is not None:
                            on_dispatch(False)
                        await asyncio.sleep(0.5)
                    else:
                        break
                else:
                    return {"ok": False, "error": f"The {marketplace} publish slot stayed busy after delisting."}
                dispatched_job_id = res.get("job_id")
                if dispatched_job_id:
                    await in_worker_session(
                        _update_attempt_stage,
                        attempt_id,
                        None,
                        str(dispatched_job_id),
                    )
                res = await wait_for_native_result(conv_id, marketplace, res)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        from anteroom.services.ebay_listing_promotion import WARNING_CODE

        error = None if res.get("error_code") == WARNING_CODE else res.get("error")
        ok = res.get("state") in LIVE_STATES and not error
        new_id_val = res.get("listing_id") or extract_listing_id(marketplace, res.get("listing_url"))
        return {
            "ok": ok,
            "listing_id": new_id_val,
            "listing_url": res.get("listing_url"),
            "error": error,
            "warning": res.get("error") if res.get("error_code") == WARNING_CODE else None,
            "timed_out": bool(res.get("timed_out") or (candidate_id and res.get("state") in UNSETTLED_STATES)),
            "native_job_id": res.get("job_id"),
        }

    from anteroom.services import process_handoff
    from anteroom.services.native_marketplaces import (
        NativeMarketplaceError,
        check_depop_relist_size_and_shipping,
        check_ebay_relist_readiness,
        prepare_ebay_relist_photos,
        release_prepared_photos,
    )

    outcomes: list[dict[str, Any]] = []
    blocked_markets: set[str] = set()
    discarded_pre_dispatch = False
    started = clock.monotonic()

    # Resume any recent mid-relist replacement publishes that stopped pre-dispatch on Chrome disconnect.
    remaining_resumes = list(chrome_resumes)
    active_pre_dispatch: dict[str, Any] | None = None
    try:
        for resume_idx, resume_entry in enumerate(chrome_resumes):
            remaining_resumes.pop(0)
            market = resume_entry["marketplace"]
            if (
                process_handoff.draining()
                or market in blocked_markets
                or (time_budget is not None and resume_idx and clock.monotonic() - started >= time_budget.total_seconds())
            ):
                await in_worker_session(
                    _restore_deferred_chrome_resume,
                    resume_entry["attempt_id"],
                    resume_entry.get("original_reason"),
                )
                continue
            conv_id = resume_entry["conversation_id"]
            attempt_id = resume_entry["attempt_id"]
            active_pre_dispatch = resume_entry

            def _mark_dispatched(dispatched: bool, entry: dict[str, Any] = resume_entry) -> None:
                nonlocal active_pre_dispatch
                active_pre_dispatch = None if dispatched else entry

            list_res = await _run_list(
                conv_id,
                market,
                resume_entry["revision_id"],
                attempt_id,
                resume_entry["rule_id"],
                on_dispatch=_mark_dispatched,
                candidate_id=attempt_id if resume_entry.get("candidate") else None,
            )
            active_pre_dispatch = None
            new_id_val = list_res.get("listing_id") or extract_listing_id(market, list_res.get("listing_url"))
            if not list_res.get("ok") or not new_id_val:
                blocked_markets.add(market)
                error_msg = str(list_res.get("error") or "Old listing was delisted, but relist did not confirm.")
                if list_res.get("skipped"):
                    status = "skipped_rule_disabled"
                elif list_res.get("timed_out"):
                    status = "relist_pending"
                else:
                    status = "down_needs_relist"
                    if market == "mercari":
                        error_msg = _mercari_recovery_reason(error_msg)
                outcomes.append(await in_worker_session(_record_log_payload, {
                    "attempt_id": attempt_id,
                    "conv_id": conv_id,
                    "marketplace": market,
                    "old_listing_id": resume_entry["old_listing_id"],
                    "new_listing_id": None,
                    "old_price": resume_entry["old_price"],
                    "new_price": resume_entry["new_price"],
                    "status": status,
                    "native_job_id": list_res.get("native_job_id"),
                    "reason": error_msg,
                    "moment": moment if now is not None else _now(),
                }))
                continue
            outcomes.append(await in_worker_session(_record_log_payload, {
                "attempt_id": attempt_id,
                "conv_id": conv_id,
                "marketplace": market,
                "old_listing_id": resume_entry["old_listing_id"],
                "new_listing_id": str(new_id_val),
                "old_price": resume_entry["old_price"],
                "native_job_id": list_res.get("native_job_id") if resume_entry.get("candidate") else None,
                "new_price": resume_entry["new_price"],
                "status": "completed",
                "reason": list_res.get("warning"),
                "moment": moment if now is not None else _now(),
                "new_listing_url": list_res.get("listing_url"),
            }))
    except BaseException:
        to_restore = ([active_pre_dispatch] if active_pre_dispatch is not None else []) + remaining_resumes
        for deferred in to_restore:
            try:
                await asyncio.shield(in_worker_session(
                    _restore_deferred_chrome_resume,
                    deferred["attempt_id"],
                    deferred.get("original_reason"),
                ))
            except Exception:  # noqa: BLE001 - best-effort cleanup on cancellation
                log.warning("Auto-relist could not restore deferred resume %s", deferred["attempt_id"], exc_info=True)
        raise

    for index, entry in enumerate(plan):
        if process_handoff.draining():
            log.info("Auto-relist stops for this Machine's shutdown; %d due listings wait for the next one.", len(plan) - index)
            break
        if time_budget is not None and index and clock.monotonic() - started >= time_budget.total_seconds():
            log.info("Auto-relist pass used its %s; %d due listings wait for the next pass.", time_budget, len(plan) - index)
            break
        conv_id = entry["conversation_id"]
        market = entry["marketplace"]
        if market in blocked_markets:
            continue
        old_id = entry["listing_id"]
        rule_id = entry["rule_id"]
        step_now = moment if now is not None else _now()

        # A preflight read can be cancelled without leaving a pending delete or new price.
        readiness_error = None
        replacement = candidate
        if entry.get("refresh_due"):
            replacement = await in_worker_session(listing_refresh.candidate_for, entry, step_now)
            if not replacement:
                continue
        if replacement is not None:
            try:
                entry["candidate"] = await in_worker_session(freeze, replacement, new_id(), rule_id)
            except (ListingProblem, NativeMarketplaceError) as exc:
                readiness_error = str(exc)
                if isinstance(exc, ListingProblem) and exc.code == "comps_below_threshold":
                    entry["refresh_failure"] = exc.code
        proposed = entry["candidate"]["price"] if entry.get("candidate") else entry["new_price"]
        if not readiness_error and delister is None and market == "depop" and entry["revision_id"]:
            skip = await in_worker_session(_shipping_check_skip, rule_id, conv_id, step_now)
            if skip is not None:
                if skip == "marketplace":
                    blocked_markets.add(market)
                continue
            try:
                await check_depop_relist_size_and_shipping(conv_id, entry["revision_id"], proposed)
            except NativeMarketplaceError as exc:
                readiness_error = str(exc)
                if exc.reason in DELIST_BLOCKERS:
                    blocked_markets.add(market)
                if scheduled and exc.reason == "chrome_unavailable" and not readiness_error.startswith("Update Anteroom Bridge"):
                    # Chrome disconnected before any reservation or delete: leave for reconnect.
                    continue
        elif not readiness_error and delister is None and market == "ebay" and entry["revision_id"]:
            try:
                if replacement:
                    await check_ebay_relist_readiness(conv_id, entry["revision_id"], proposed, entry["candidate"]["listing"])
                else:
                    await check_ebay_relist_readiness(conv_id, entry["revision_id"], proposed)
            except NativeMarketplaceError as exc:
                readiness_error = str(exc)
                if exc.reason in DELIST_BLOCKERS:
                    blocked_markets.add(market)

        # Atomically lock the rule, re-check rule.enabled, daily cap and freshness, prepare revision,
        # and commit a relist_pending row before dispatching either external write.
        reservation = await in_worker_session(_reserve_relist_attempt, entry, step_now, readiness_error)
        if not reservation["reserved"]:
            if reservation.get("outcome") is not None:
                outcomes.append(reservation["outcome"])
            continue

        attempt_id = reservation["attempt_id"]
        revision_id = reservation["revision_id"]
        candidate_id = attempt_id if replacement else None
        entry["new_price"] = proposed

        prepared_photos = None
        try:
            if delister is None and lister is None and market == "ebay":
                try:
                    if candidate_id:
                        prepared_photos = await prepare_ebay_relist_photos(conv_id, revision_id, candidate_id, rule_id)
                    else:
                        prepared_photos = await prepare_ebay_relist_photos(conv_id, revision_id)
                except asyncio.CancelledError:
                    await _restore_price_after_cancel(conv_id, revision_id, reservation["original_revision_id"])
                    try:
                        await asyncio.shield(in_worker_session(_discard_pre_dispatch_attempt, attempt_id))
                    except Exception:  # noqa: BLE001
                        log.warning("Auto-relist could not discard cancelled photo-prep attempt %s", attempt_id, exc_info=True)
                    raise
                except Exception as exc:  # noqa: BLE001 - keep original eBay listing live if photo prep fails
                    if isinstance(exc, NativeMarketplaceError) and exc.reason in DELIST_BLOCKERS:
                        blocked_markets.add(market)
                    try:
                        await in_worker_session(
                            _restore_price_revision, conv_id, revision_id, reservation["original_revision_id"],
                        )
                    except Exception:  # noqa: BLE001
                        log.warning("Auto-relist could not put back the prices of %s after photo prep failed", conv_id,
                                    exc_info=True)
                    outcomes.append(await in_worker_session(_record_log_payload, {
                        "attempt_id": attempt_id, "conv_id": conv_id,
                        "marketplace": market,
                        "old_listing_id": old_id,
                        "new_listing_id": None,
                        "old_price": entry["price"],
                        "new_price": entry["price"],
                        "status": "failed",
                        "reason": str(getattr(exc, "detail", None) or exc)
                                  or "Could not preserve the approved photos. Review them and try again.",
                        "moment": moment if now is not None else _now(),
                    }))
                    continue

            try:
                delist_res = await _run_delist(
                    conv_id,
                    market,
                    old_id,
                    rule_id,
                    revision_id,
                    expected_photo_versions=prepared_photos.expected_versions if prepared_photos is not None else None,
                    candidate_id=candidate_id,
                )
            except asyncio.CancelledError:
                # Nothing was relisted. Reconcile settles the attempt once the delete is known.
                await _restore_price_after_cancel(conv_id, revision_id, reservation["original_revision_id"])
                raise
            except Exception as exc:  # noqa: BLE001 - any refusal still settles the attempt and its price
                log.warning("Auto-relist delist of %s on %s stopped", conv_id, market, exc_info=True)
                delist_res = {"ok": False, "error": str(getattr(exc, "detail", None) or exc)
                              or "Could not delist the old listing."}
            if delist_res.get("unconfirmed"):
                # Whether the old listing is gone is not known yet. Keep the attempt and its
                # price until the removal check reads it; _reconcile_pending_relists settles it.
                blocked_markets.add(market)
                outcomes.append(await in_worker_session(_record_log_payload, {
                    "attempt_id": attempt_id, "conv_id": conv_id,
                    "marketplace": market,
                    "old_listing_id": old_id,
                    "new_listing_id": None,
                    "old_price": entry["price"],
                    "new_price": entry["new_price"],
                    "status": "relist_pending",
                    "reason": f"{PENDING_STAGE_DELETING} | {UNCONFIRMED_DELETE} "
                              + str(delist_res.get("error") or ""),
                    "moment": moment if now is not None else _now(),
                }))
                continue
            if not delist_res.get("ok"):
                if delist_res.get("error_code") in DELIST_BLOCKERS:
                    blocked_markets.add(market)
                # Nothing was relisted, so the relist price must not stay saved.
                try:
                    await in_worker_session(
                        _restore_price_revision, conv_id, revision_id, reservation["original_revision_id"],
                    )
                except Exception:  # noqa: BLE001 - record the failed delist and go on with the pass
                    log.warning("Auto-relist could not put back the prices of %s after a failed delist", conv_id,
                                exc_info=True)
                if scheduled and delister is None and (delist_res.get("pre_dispatch_chrome") or delist_res.get("pre_dispatch_busy")):
                    # Chrome disconnected or another automation job held the slot before any delete
                    # was dispatched: discard the pending attempt so neither daily cap, 6-hour backoff,
                    # nor Needs Attention treats a transient pre-dispatch deferral as a failure.
                    await in_worker_session(_discard_pre_dispatch_attempt, attempt_id)
                    discarded_pre_dispatch = True
                    continue
                delist_status = "skipped_rule_disabled" if delist_res.get("skipped") else "failed"
                if delist_res.get("already_gone"):
                    delist_status = "down_needs_relist"
                outcomes.append(await in_worker_session(_record_log_payload, {
                    "attempt_id": attempt_id, "conv_id": conv_id,
                    "marketplace": market,
                    "old_listing_id": old_id,
                    "new_listing_id": None,
                    "old_price": entry["price"],
                    "new_price": entry["price"] if delist_status == "skipped_rule_disabled" else entry["new_price"],
                    "status": delist_status,
                    "reason": str(delist_res.get("error") or "Could not delist the old listing."),
                    "moment": moment if now is not None else _now(),
                }))
                continue

            await in_worker_session(
                _update_attempt_stage,
                attempt_id,
                f"{PENDING_STAGE_PUBLISHING} | Old listing delisted; publishing replacement listing.",
            )

            list_res = await _run_list(conv_id, market, revision_id, attempt_id, rule_id,
                                       prepared_photos=prepared_photos, candidate_id=candidate_id)
            new_id_val = list_res.get("listing_id") or extract_listing_id(market, list_res.get("listing_url"))
            if not list_res.get("ok") or not new_id_val:
                # The old listing is already gone. Leave the next listing live if
                # this replacement could not be confirmed.
                blocked_markets.add(market)
                error_msg = str(list_res.get("error") or "Old listing was delisted, but relist did not confirm.")
                if list_res.get("skipped"):
                    status = "skipped_rule_disabled"
                elif list_res.get("timed_out"):
                    status = "relist_pending"
                else:
                    status = "down_needs_relist"
                    if market == "mercari":
                        error_msg = _mercari_recovery_reason(error_msg)
                outcomes.append(await in_worker_session(_record_log_payload, {
                    "attempt_id": attempt_id, "conv_id": conv_id,
                    "marketplace": market,
                    "old_listing_id": old_id,
                    "new_listing_id": None,
                    "old_price": entry["price"],
                    "new_price": entry["new_price"],
                    "status": status,
                    "native_job_id": list_res.get("native_job_id"),
                    "reason": error_msg,
                    "moment": moment if now is not None else _now(),
                }))
                if status == "relist_pending":
                    log.warning("Auto-relist publish timed out on %s for %s; marked relist_pending for reconciliation: %s", market, conv_id, error_msg)
                elif status == "skipped_rule_disabled":
                    log.info("Auto-relist stopped recreating %s on %s because rule was turned off: %s", conv_id, market, error_msg)
                else:
                    log.error("Auto-relist left item %s down on %s: %s", conv_id, market, error_msg)
                continue

            outcomes.append(await in_worker_session(_record_log_payload, {
                "attempt_id": attempt_id, "conv_id": conv_id,
                "marketplace": market,
                "old_listing_id": old_id,
                "new_listing_id": str(new_id_val),
                "old_price": entry["price"],
                "native_job_id": list_res.get("native_job_id") if candidate_id else None,
                "new_price": entry["new_price"],
                "status": "completed",
                "reason": " ".join(note for note in (list_res.get("warning"), reservation.get("completion_note")) if note) or None,
                "moment": moment if now is not None else _now(),
                "new_listing_url": list_res.get("listing_url"),
            }))
        finally:
            if prepared_photos is not None and not prepared_photos.consumed:
                try:
                    await asyncio.shield(asyncio.to_thread(release_prepared_photos, prepared_photos))
                except Exception:  # noqa: BLE001 - best-effort cleanup of prepared photo copies
                    log.warning("Auto-relist could not release prepared photos for %s", conv_id, exc_info=True)

    if outcomes or discarded_pre_dispatch:
        reflow_moment = moment if now is not None else _now()
        try:
            await in_worker_session(lambda db: reflow_relist_cadence(db, now=reflow_moment, commit=True))
        except Exception:  # noqa: BLE001 - completed relists are already committed
            log.warning("Auto-relist could not reflow cadence schedules after pass", exc_info=True)

    return outcomes


def effective_cadence(db: Session, *, fallback_timezone: str | None = None) -> _RelistCadenceConfig:
    return _effective_cadence(db, fallback_timezone=fallback_timezone)


def lock_relist_cadence(db: Session) -> None:
    _lock_relist_cadence(db)


def eligible_candidates(
    db: Session, rule: MarketplaceRelistRule, now: datetime, *, ignore_cap: bool = False, discovery: bool = False,
) -> list[dict]:
    return _eligible_candidates(db, rule, now, ignore_cap=ignore_cap, discovery=discovery)


def delete_receipt(db: Session, attempt: MarketplaceRelistLog) -> dict | None:
    return _delete_receipt(db, attempt)


def is_chrome_disconnect_relist_reason(reason: str | None) -> bool:
    return _is_chrome_disconnect_relist_reason(reason)
