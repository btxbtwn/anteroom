"""Home command center: today's snapshot, seller goals tracker, and Needs Attention inbox.

Every read in this module is strictly read-only on marketplace state and never
publishes, updates live listings, or delists anything.
"""
from __future__ import annotations

import calendar
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from anteroom.models.automation import (
    Automation,
    AutomationApproval,
    AutomationRelistGap,
    AutomationRun,
    MarketplaceRelistLog,
)
from anteroom.models.cloud_session import CloudMarketplaceSession
from anteroom.models.conversation import Conversation
from anteroom.models.ebay_offer import EbayOfferAttempt
from anteroom.models.home import GOAL_METRICS, GOAL_PERIODS, AttentionDismissal, SellerGoal
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.models.listing import Listing
from anteroom.models.listing_promotion import ListingPromotion
from anteroom.models.marketplace_listing import LIVE_STATES, NON_FAILURE_WARNING_CODES, MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.marketplace_sale_check import MarketplaceSaleCheck
from anteroom.models.sale_return import SaleReturn
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.models.user_preference import UserPreference
from anteroom.services.cloud_sessions import SUPPORTED_CLOUD_MARKETPLACES
from anteroom.services.sale_check_freshness import (
    SALE_CHECK_MARKETS,
    SALE_CHECK_STALE_AFTER,
    SALES_HISTORY_CAPABILITY,
)

DISMISS_TTL_DAYS = 7
_RELIST_ALERT_LOOKBACK_DAYS = 30
# A resolved duplicate pair is recorded as a "not the same" review, the same
# record Settings → Similar items keeps, so both places agree.
_DUPLICATE_KIND = "duplicate_listing"
ATTENTION_KINDS = (
    "still_listed",
    "expired_session",
    "sale_check_stale",
    "failed_job",
    "unsent_edits",
    "pending_approval",
    "relist_gap",
    "duplicate_listing",
    "return_review",
    "scheduled_waiting",
    "poshmark_listing_inactive",
    "poshmark_sharing_paused",
)
_ATTENTION_KIND_SET = frozenset(ATTENTION_KINDS)
_HIDDEN_KINDS_PREF_KEY = "attention_hidden_kinds"
_SENT_PROMOTION_STATES = ("sent", "confirmed", "completed")
_DISCONNECTED_CLOUD_STATES = ("expired", "error", "revoked")
_FAILED_LISTING_STATES = ("failed", "error", "unknown")
# A due scheduled draft that still waits for Chrome this long is worth surfacing.
CHROME_WAIT_ALERT_AFTER = timedelta(minutes=5)
_PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}
_MARKETPLACE_LABELS = {
    "ebay": "eBay",
    "poshmark": "Poshmark",
    "mercari": "Mercari",
    "depop": "Depop",
    "etsy": "Etsy",
}


@dataclass(frozen=True)
class _ConvRow:
    """Lightweight conversation projection reused from preloaded analytics inputs."""

    id: str
    title: str | None
    updated_at: datetime | None
    status: str | None
    created_at: datetime | None


class HomeGoalError(ValueError):
    """Validation failure for seller goals."""


def _market_name(slug: str | None) -> str:
    key = str(slug or "").strip().lower()
    return _MARKETPLACE_LABELS.get(key, key.title() if key else "Marketplace")


def _zone(tz_name: str | None) -> ZoneInfo:
    raw = (tz_name or "").strip() or "UTC"
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo is not None else moment


def _iso(moment: datetime | None) -> str | None:
    aware = _utc(moment)
    return aware.isoformat() if aware is not None else None


def _day_bounds_utc(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start_local = datetime(day.year, day.month, day.day, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def period_window(period: str, today: date) -> tuple[date, date]:
    """Inclusive start/end calendar dates for ``weekly``, ``monthly``, ``quarterly``, or ``yearly``."""
    if period == "weekly":
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    if period == "monthly":
        last_day = calendar.monthrange(today.year, today.month)[1]
        return date(today.year, today.month, 1), date(today.year, today.month, last_day)
    if period == "quarterly":
        quarter_start_month = ((today.month - 1) // 3) * 3 + 1
        quarter_end_month = quarter_start_month + 2
        last_day = calendar.monthrange(today.year, quarter_end_month)[1]
        return date(today.year, quarter_start_month, 1), date(today.year, quarter_end_month, last_day)
    if period == "yearly":
        return date(today.year, 1, 1), date(today.year, 12, 31)
    raise HomeGoalError(f"Unsupported goal period: {period}")


def _default_goal_label(period: str, metric: str) -> str:
    period_label = period.capitalize()
    metric_labels = {
        "profit": "profit",
        "sales": "sales",
        "listings": "listings",
        "sell_through_rate": "sell-through rate",
    }
    return f"{period_label} {metric_labels.get(metric, metric)}"


def _listed_conversation_ids_in_window(
    db: Session,
    analytics_rows: list,
    start_utc: datetime,
    end_utc: datetime,
    *,
    direct_listed_rows: list[tuple[str, datetime]] | None = None,
) -> set[str]:
    ids: set[str] = set()
    for row in analytics_rows:
        listed_at = _utc(getattr(row, "listed_at", None))
        if listed_at is not None and start_utc <= listed_at < end_utc:
            ids.add(str(row.conversation_id))
    start_naive = _naive_utc(start_utc)
    end_naive = _naive_utc(end_utc)
    if direct_listed_rows is not None:
        for conv_id, listed_at in direct_listed_rows:
            if conv_id and start_naive <= _naive_utc(listed_at) < end_naive:
                ids.add(str(conv_id))
        return ids
    direct_rows = (
        db.query(MarketplaceListing.conversation_id)
        .filter(
            MarketplaceListing.listed_at.is_not(None),
            MarketplaceListing.listed_at >= start_naive,
            MarketplaceListing.listed_at < end_naive,
        )
        .distinct()
        .all()
    )
    for (conv_id,) in direct_rows:
        if conv_id:
            ids.add(str(conv_id))
    return ids


def _today_summary(
    db: Session,
    analytics_rows: list,
    *,
    now_utc: datetime,
    tz: ZoneInfo,
    direct_listed_rows: list[tuple[str, datetime]] | None = None,
    preloaded_conv_timestamps: dict[str, tuple[datetime | None, datetime | None]] | None = None,
) -> dict[str, Any]:
    local_today = now_utc.astimezone(tz).date()
    start_utc, end_utc = _day_bounds_utc(local_today, tz)
    start_naive = _naive_utc(start_utc)
    end_naive = _naive_utc(end_utc)

    listed_ids = _listed_conversation_ids_in_window(
        db, analytics_rows, start_utc, end_utc, direct_listed_rows=direct_listed_rows,
    )
    if preloaded_conv_timestamps is not None:
        drafts_created = sum(
            1
            for created_at, _updated_at in preloaded_conv_timestamps.values()
            if created_at is not None and start_naive <= _naive_utc(created_at) < end_naive
        )
    else:
        drafts_created = int(
            db.query(func.count(Conversation.id))
            .filter(Conversation.created_at >= start_naive, Conversation.created_at < end_naive)
            .scalar()
            or 0
        )

    today_sales = [
        row
        for row in analytics_rows
        if row.status == "sold" and row.sold_at is not None and start_utc <= (_utc(row.sold_at) or start_utc) < end_utc
    ]
    units_sold = len(today_sales)
    revenue = round(sum(float(row.sold_price or 0.0) for row in today_sales), 2)
    known_profit_rows = [row for row in today_sales if row.sold_price is not None and row.has_cost]
    fees_known = sum(1 for row in known_profit_rows if row.fees is not None)
    shipping_known = sum(1 for row in known_profit_rows if row.shipping_cost is not None)
    if units_sold == 0:
        profit: float | None = 0.0
    elif known_profit_rows:
        profit = round(sum(float(row.profit) for row in known_profit_rows), 2)
    else:
        profit = None

    promo_rows = (
        db.query(ListingPromotion.action, func.count(ListingPromotion.id), func.count(ListingPromotion.automation_id))
        .filter(
            ListingPromotion.state.in_(_SENT_PROMOTION_STATES),
            ListingPromotion.sent_at.is_not(None),
            ListingPromotion.sent_at >= start_naive,
            ListingPromotion.sent_at < end_naive,
        )
        .group_by(ListingPromotion.action)
        .all()
    )
    shares_sent = 0
    promo_offers_sent = 0
    automated_promotions = 0
    for action, count, automated_count in promo_rows:
        if action == "share":
            shares_sent += int(count or 0)
            automated_promotions += automated_count
        elif action == "offer":
            promo_offers_sent += int(count or 0)
            automated_promotions += automated_count

    ebay_offers_sent = int(
        db.query(func.count(EbayOfferAttempt.id))
        .filter(
            EbayOfferAttempt.state == "sent",
            func.coalesce(EbayOfferAttempt.sent_at, EbayOfferAttempt.created_at) >= start_naive,
            func.coalesce(EbayOfferAttempt.sent_at, EbayOfferAttempt.created_at) < end_naive,
        )
        .scalar()
        or 0
    )
    offers_sent = promo_offers_sent + ebay_offers_sent

    return {
        "date": local_today.isoformat(),
        "timezone": tz.key,
        "units_listed": len(listed_ids),
        "drafts_created": drafts_created,
        "units_sold": units_sold,
        "revenue": revenue,
        "profit": profit,
        "profit_known": len(known_profit_rows),
        "fees_known": fees_known,
        "shipping_known": shipping_known,
        "shares_sent": shares_sent,
        "offers_sent": offers_sent,
        "automation_actions": automated_promotions + ebay_offers_sent,
    }


PACE_BAND_POINTS = 5.0


def compute_goal_progress(
    db: Session,
    goal: SellerGoal,
    analytics_rows: list,
    *,
    now_utc: datetime,
    tz: ZoneInfo,
    direct_listed_rows: list[tuple[str, datetime]] | None = None,
) -> dict[str, Any]:
    local_today = now_utc.astimezone(tz).date()
    start_day, end_day = period_window(goal.period, local_today)
    start_utc, _ = _day_bounds_utc(start_day, tz)
    _, end_utc = _day_bounds_utc(end_day, tz)

    days_total = (end_day - start_day).days + 1
    days_elapsed = max(1, min(days_total, (local_today - start_day).days + 1))
    days_remaining = max(0, (end_day - local_today).days)
    # The pace line moves with the clock, not by whole days, as on T3 Code's usage page.
    window_seconds = (end_utc - start_utc).total_seconds()
    elapsed_fraction = (
        min(1.0, max(0.0, (now_utc - start_utc).total_seconds() / window_seconds)) if window_seconds > 0 else 1.0
    )

    period_sales = [
        row
        for row in analytics_rows
        if row.status == "sold" and row.sold_at is not None and start_utc <= (_utc(row.sold_at) or start_utc) < end_utc
    ]
    active_count = sum(1 for row in analytics_rows if row.stock and row.status == "active")

    current: float | None
    note: str | None = None
    if goal.metric == "profit":
        known = [row for row in period_sales if row.sold_price is not None and row.has_cost]
        if not period_sales:
            current = 0.0
        elif known:
            current = round(sum(float(row.profit) for row in known), 2)
            if len(known) < len(period_sales):
                note = f"Based on {len(known)} of {len(period_sales)} sales with cost recorded."
        else:
            current = None
            note = "Add item cost on sold listings to track profit."
    elif goal.metric == "sales":
        current = round(sum(float(row.sold_price or 0.0) for row in period_sales), 2)
    elif goal.metric == "listings":
        current = float(
            len(_listed_conversation_ids_in_window(
                db, analytics_rows, start_utc, end_utc, direct_listed_rows=direct_listed_rows,
            ))
        )
    elif goal.metric == "sell_through_rate":
        sold_count = len(period_sales)
        denom = sold_count + active_count
        current = round((sold_count / denom) * 100.0, 1) if denom > 0 else 0.0
    else:
        current = 0.0

    target = float(goal.target)
    current_value = float(current) if current is not None else 0.0
    raw_percent = round((current_value / target) * 100.0, 1) if target > 0 else 0.0
    progress_percent = min(100.0, max(0.0, raw_percent))
    remaining = round(max(0.0, target - current_value), 2)
    expected_percent = (
        100.0
        if goal.metric == "sell_through_rate"
        else round(elapsed_fraction * 100.0, 1)
    )
    # Within 5 points of the pace line is on pace (T3 Code's usage-limit rule).
    if current is None:
        pace = "under"
    elif current_value >= target:
        pace = "achieved"
    elif raw_percent - expected_percent > PACE_BAND_POINTS:
        pace = "ahead"
    elif raw_percent - expected_percent < -PACE_BAND_POINTS:
        pace = "under"
    else:
        pace = "on"

    unit = (
        "currency"
        if goal.metric in ("profit", "sales")
        else "percent"
        if goal.metric == "sell_through_rate"
        else "count"
    )

    return {
        "id": goal.id,
        "period": goal.period,
        "metric": goal.metric,
        "label": goal.label or _default_goal_label(goal.period, goal.metric),
        "custom_label": goal.label,
        "target": target,
        "current": current_value,
        "remaining": remaining,
        "progress_percent": progress_percent,
        "expected_percent": expected_percent,
        "pace": pace,
        "window_start": start_day.isoformat(),
        "window_end": end_day.isoformat(),
        "days_elapsed": days_elapsed,
        "days_total": days_total,
        "days_remaining": days_remaining,
        "unit": unit,
        "note": note,
    }


def _delist_resolved(
    current_step: str | None,
    last_error: str | None,
    raw_notes: str | dict[str, Any] | None,
) -> bool:
    """Whether a failed delist has since been resolved on every marketplace it failed on.

    That delist recorded each failure in ``marketplaceDelists``. A later delete
    records the marketplace deleted, marking it listed or not listed clears its
    record, and marking it sold says the sale ended that listing. A delist that
    stopped before recording its failures stays an alert.
    """
    from anteroom.services.marketplace_delist import DELIST_INCOMPLETE
    from anteroom.services.vendoo_import import parse_notes

    if current_step != "native_delist" or last_error != DELIST_INCOMPLETE:
        return False
    notes = raw_notes if isinstance(raw_notes, dict) else parse_notes(raw_notes)
    delists = notes.get("marketplaceDelists")
    marks = notes.get("marketplaceMarks")
    if not isinstance(delists, dict):
        delists = {}
    if not isinstance(marks, dict):
        marks = {}
    for marketplace, record in delists.items():
        if not isinstance(record, dict) or record.get("state") not in {"failed", "deleting"}:
            continue
        mark = marks.get(marketplace)
        if not (isinstance(mark, dict) and mark.get("state") == "sold"):
            return False
    return True


_LISTING_JOB_STEPS = frozenset({"save_draft", "publish", "list", "update", "check"})
_PROMOTION_JOB_STEP = "native_promote"


def _listing_job_marketplace(current_step: str | None) -> str | None:
    """The marketplace a direct List/Update/Check job acted on, if any."""
    from anteroom.domain.marketplaces import DIRECT_MARKETPLACE_SET

    parts = str(current_step or "").split("_", 2)
    if len(parts) != 3 or parts[0] != "native" or parts[1] not in DIRECT_MARKETPLACE_SET:
        return None
    return parts[1] if parts[2] in _LISTING_JOB_STEPS else None


def _duplicate_key(first: str, second: str) -> str:
    a, b = sorted((first, second))
    return f"duplicate:{a}:{b}"


def _duplicate_pair(item_key: str) -> tuple[str, str] | None:
    prefix, _, rest = item_key.partition(":")
    first, sep, second = rest.partition(":")
    if prefix != "duplicate" or not sep or not first or not second or first == second:
        return None
    return first, second


def _fingerprint(*parts: object) -> str:
    """A short hash of what makes an alert this alert. Resolve hides an item
    only while it stays equal, so a new sale, failure or expiry shows again."""
    joined = "\x1f".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:32]


def _strip_relist_stage(reason: str | None) -> str:
    from anteroom.services.auto_relist import PENDING_STAGE_DELETING, PENDING_STAGE_PUBLISHING

    text = " ".join(str(reason or "").split())
    for prefix in (f"{PENDING_STAGE_DELETING} | ", f"{PENDING_STAGE_PUBLISHING} | "):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    return text


def _is_uncertain_relist_pending(
    raw_reason: str | None,
    created_at: datetime | None,
    now_naive: datetime,
) -> bool:
    from anteroom.services.auto_relist import PENDING_NO_JOB_GRACE, UNCONFIRMED_DELETE

    raw = str(raw_reason or "")
    lowered = raw.lower()
    if UNCONFIRMED_DELETE in raw or "did not confirm" in lowered or "not confirmed" in lowered or "timed out" in lowered:
        return True
    if created_at is not None and _naive_utc(created_at) <= now_naive - PENDING_NO_JOB_GRACE:
        return True
    return False


def _failed_listing_item(ml: Any, conv_title: str | None) -> dict[str, Any]:
    default_detail = (
        f"{_market_name(ml.marketplace)} listing result was not confirmed."
        if ml.state == "unknown"
        else f"{_market_name(ml.marketplace)} listing error."
    )
    detail = (ml.error or default_detail).strip()
    own = (ml.marketplace_message or "").strip()
    if own and own.casefold() not in detail.casefold():
        detail = f"{detail} {own}"
    return {
        "key": f"publish-error:{ml.conversation_id}:{ml.marketplace}",
        "kind": "failed_job",
        "priority": "high",
        "title": conv_title or "Untitled listing",
        "detail": f"{_market_name(ml.marketplace)}: {detail[:180]}",
        "action_label": "Fix listing",
        "target": {"view": "listings", "conversation_id": ml.conversation_id},
        "occurred_at": _iso(ml.updated_at),
        # A new attempt runs as a new job; background saves (a price or
        # inventory read) touch updated_at and must not undo a Resolve.
        "fingerprint": _fingerprint(ml.state, ml.error, ml.marketplace_message, ml.job_id),
    }


def _collect_failed_jobs(
    db: Session,
    *,
    emit_failed_job: bool,
    conv_by_id: dict[str, Any] | None = None,
    sale_check_notes: dict[str, dict[str, Any]] | None = None,
    failed_listings: list[Any] | None = None,
    live_ok_pairs: set[tuple[str, str]] | None = None,
    restrict_job_ids: set[str] | None = None,
    restrict_conv_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Collect failed marketplace publish / job alerts and covered job IDs.

    When ``conv_by_id`` / ``failed_listings`` / ``live_ok_pairs`` are omitted
    (scoped inbox reads), queries only failed/errored MarketplaceListing rows
    and latest failed Jobs joined to Conversation, avoiding full-table scans.
    """
    from anteroom.repositories.note_fields import note_fields

    items: list[dict[str, Any]] = []
    covered_failed_job_ids: set[str] = set()

    if failed_listings is not None and conv_by_id is not None:
        for ml in failed_listings:
            if not ml.error and ml.state not in _FAILED_LISTING_STATES:
                continue
            if ml.state in LIVE_STATES and ml.error_code in NON_FAILURE_WARNING_CODES:
                continue
            conv = conv_by_id.get(ml.conversation_id)
            if conv is None:
                continue
            if ml.job_id:
                covered_failed_job_ids.add(ml.job_id)
            if not emit_failed_job:
                continue
            items.append(_failed_listing_item(ml, conv.title))
    elif restrict_job_ids is None or restrict_job_ids:
        ml_query = (
            db.query(
                MarketplaceListing.conversation_id,
                MarketplaceListing.marketplace,
                MarketplaceListing.state,
                MarketplaceListing.updated_at,
                MarketplaceListing.error,
                MarketplaceListing.error_code,
                MarketplaceListing.marketplace_message,
                MarketplaceListing.job_id,
                Conversation.title.label("conversation_title"),
            )
            .join(Conversation, Conversation.id == MarketplaceListing.conversation_id)
            .filter(
                or_(
                    MarketplaceListing.state.in_(_FAILED_LISTING_STATES),
                    MarketplaceListing.error.isnot(None),
                )
            )
        )
        if restrict_job_ids is not None:
            ml_query = ml_query.filter(MarketplaceListing.job_id.in_(restrict_job_ids))
        scoped_failed_listings = (
            ml_query
            .order_by(MarketplaceListing.state.in_(LIVE_STATES), MarketplaceListing.updated_at)
            .all()
        )
        for ml in scoped_failed_listings:
            if not ml.error and ml.state not in _FAILED_LISTING_STATES:
                continue
            if ml.state in LIVE_STATES and ml.error_code in NON_FAILURE_WARNING_CODES:
                continue
            if ml.job_id:
                covered_failed_job_ids.add(ml.job_id)
            if not emit_failed_job:
                continue
            items.append(_failed_listing_item(ml, ml.conversation_title))

    if restrict_conv_ids is not None and not restrict_conv_ids:
        return items, covered_failed_job_ids

    ranked_jobs_stmt = select(
        Job.id,
        Job.conversation_id,
        Job.status,
        Job.current_step,
        Job.last_error,
        Job.updated_at,
        Job.created_at,
        func.row_number()
        .over(
            partition_by=Job.conversation_id,
            order_by=(Job.created_at.desc().nulls_last(), Job.id.desc()),
        )
        .label("position"),
    )
    if restrict_conv_ids is not None:
        ranked_jobs_stmt = ranked_jobs_stmt.where(Job.conversation_id.in_(restrict_conv_ids))
    ranked_jobs = ranked_jobs_stmt.subquery()

    if conv_by_id is not None:
        failed_latest_jobs = db.execute(
            select(
                ranked_jobs.c.id,
                ranked_jobs.c.conversation_id,
                ranked_jobs.c.current_step,
                ranked_jobs.c.last_error,
                ranked_jobs.c.updated_at,
                ranked_jobs.c.created_at,
            )
            .where(ranked_jobs.c.position == 1, ranked_jobs.c.status == "failed")
        ).all()
    else:
        failed_latest_jobs = db.execute(
            select(
                ranked_jobs.c.id,
                ranked_jobs.c.conversation_id,
                ranked_jobs.c.current_step,
                ranked_jobs.c.last_error,
                ranked_jobs.c.updated_at,
                ranked_jobs.c.created_at,
                Conversation.title.label("conversation_title"),
                note_fields(Conversation.notes, db.get_bind()).label("conversation_notes"),
            )
            .join(Conversation, Conversation.id == ranked_jobs.c.conversation_id)
            .where(ranked_jobs.c.position == 1, ranked_jobs.c.status == "failed")
        ).all()

    if not failed_latest_jobs:
        return items, covered_failed_job_ids

    resolved_live_ok_pairs: set[tuple[str, str]]
    if live_ok_pairs is not None:
        resolved_live_ok_pairs = live_ok_pairs
    else:
        check_conv_ids = {
            job.conversation_id
            for job in failed_latest_jobs
            if job.id not in covered_failed_job_ids
            and job.current_step != _PROMOTION_JOB_STEP
            and _listing_job_marketplace(job.current_step) is not None
        }
        resolved_live_ok_pairs = set()
        if check_conv_ids:
            live_rows = (
                db.query(
                    MarketplaceListing.conversation_id,
                    MarketplaceListing.marketplace,
                    MarketplaceListing.error,
                    MarketplaceListing.error_code,
                )
                .filter(
                    MarketplaceListing.conversation_id.in_(check_conv_ids),
                    MarketplaceListing.state.in_(LIVE_STATES),
                )
                .all()
            )
            for conv_id, market, error, error_code in live_rows:
                if not (error and error_code not in NON_FAILURE_WARNING_CODES):
                    resolved_live_ok_pairs.add((conv_id, market))

    for job in failed_latest_jobs:
        if job.id in covered_failed_job_ids:
            continue
        # Share, offer, and bundle jobs are promotions, not listing publishes.
        if job.current_step == _PROMOTION_JOB_STEP:
            continue
        conv_id = job.conversation_id
        if conv_by_id is not None:
            conv = conv_by_id.get(conv_id)
            if conv is None:
                continue
            conv_title = conv.title
            conv_notes = sale_check_notes.get(conv_id) if sale_check_notes is not None else None
        else:
            conv_title = job.conversation_title
            conv_notes = job.conversation_notes
        marketplace = _listing_job_marketplace(job.current_step)
        if marketplace is not None and (conv_id, marketplace) in resolved_live_ok_pairs:
            # The listing is now live and healthy; the failed attempt was corrected.
            continue
        if _delist_resolved(job.current_step, job.last_error, conv_notes):
            continue
        covered_failed_job_ids.add(job.id)
        if not emit_failed_job:
            continue
        detail = (job.last_error or "A recent listing job failed.").strip()
        items.append({
            "key": f"failed-job:{conv_id}:{job.id}",
            "kind": "failed_job",
            "priority": "high",
            "title": conv_title or "Untitled listing",
            "detail": detail[:200],
            "action_label": "Inspect listing",
            "target": {"view": "listings", "conversation_id": conv_id},
            "occurred_at": _iso(job.updated_at or job.created_at),
            "fingerprint": _fingerprint(job.id, job.current_step, job.last_error),
        })

    return items, covered_failed_job_ids


def _collect_auto_relist_attention(
    db: Session,
    conv_by_id: dict[str, Any] | None,
    *,
    now_utc: datetime,
    covered_relist_pairs: set[tuple[str, str]],
    covered_failed_job_ids: set[str] | None,
    sale_check_notes: dict[str, dict[str, Any]] | None = None,
    failed_listings: list[Any] | None = None,
    live_ok_pairs: set[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Surface unresolved Auto-Relist failures and unconfirmed runs without duplicates or routine skips."""
    now_naive = _naive_utc(now_utc)
    cutoff = now_naive - timedelta(days=_RELIST_ALERT_LOOKBACK_DAYS)
    ranked = (
        select(
            MarketplaceRelistLog.id,
            MarketplaceRelistLog.conversation_id,
            MarketplaceRelistLog.marketplace,
            MarketplaceRelistLog.native_job_id,
            MarketplaceRelistLog.old_listing_id,
            MarketplaceRelistLog.status,
            MarketplaceRelistLog.reason,
            MarketplaceRelistLog.created_at,
            func.row_number()
            .over(
                partition_by=(MarketplaceRelistLog.conversation_id, MarketplaceRelistLog.marketplace),
                order_by=(MarketplaceRelistLog.created_at.desc().nulls_last(), MarketplaceRelistLog.id.desc()),
            )
            .label("position"),
        )
        .where(
            MarketplaceRelistLog.created_at >= cutoff,
            MarketplaceRelistLog.status.in_(("completed", "down_needs_relist", "failed", "relist_pending")),
        )
        .subquery()
    )
    rows = db.execute(
        select(
            ranked.c.id,
            ranked.c.conversation_id,
            ranked.c.marketplace,
            ranked.c.native_job_id,
            ranked.c.old_listing_id,
            ranked.c.status,
            ranked.c.reason,
            ranked.c.created_at,
        )
        .where(
            ranked.c.position == 1,
            ranked.c.status.in_(("down_needs_relist", "failed", "relist_pending")),
        )
    ).all()
    if not rows:
        return []

    candidate_conv_ids = {str(row.conversation_id) for row in rows if row.conversation_id}
    if conv_by_id is None:
        resolved_conv_by_id: dict[str, Any] = (
            {
                row.id: row
                for row in db.query(Conversation.id, Conversation.title, Conversation.status)
                .filter(Conversation.id.in_(candidate_conv_ids))
                .all()
            }
            if candidate_conv_ids
            else {}
        )
    else:
        resolved_conv_by_id = conv_by_id

    if covered_failed_job_ids is None:
        relist_job_ids = {str(row.native_job_id) for row in rows if row.native_job_id}
        if relist_job_ids:
            relist_conv_ids = {str(row.conversation_id) for row in rows if row.native_job_id and row.conversation_id}
            _, resolved_covered_failed_job_ids = _collect_failed_jobs(
                db,
                emit_failed_job=False,
                conv_by_id=conv_by_id,
                sale_check_notes=sale_check_notes,
                failed_listings=failed_listings,
                live_ok_pairs=live_ok_pairs,
                restrict_job_ids=relist_job_ids,
                restrict_conv_ids=relist_conv_ids,
            )
        else:
            resolved_covered_failed_job_ids = set()
    else:
        resolved_covered_failed_job_ids = covered_failed_job_ids

    listings = db.execute(
        select(
            MarketplaceListing.conversation_id,
            MarketplaceListing.marketplace,
            MarketplaceListing.state,
            MarketplaceListing.listing_id,
            MarketplaceListing.listed_at,
        )
        .where(MarketplaceListing.conversation_id.in_(candidate_conv_ids))
        .order_by(MarketplaceListing.state.in_(LIVE_STATES), MarketplaceListing.updated_at)
    ).all()
    ml_by_pair = {(ml.conversation_id, ml.marketplace): ml for ml in listings}
    active_job_conv_ids = {
        str(conv_id)
        for (conv_id,) in db.query(Job.conversation_id)
        .filter(Job.conversation_id.in_(candidate_conv_ids), Job.status.in_(ACTIVE_JOB_STATUSES))
        .distinct()
        .all()
        if conv_id
    }
    items: list[dict[str, Any]] = []
    for row in rows:
        conv_id = str(row.conversation_id)
        market = str(row.marketplace or "").strip().lower()
        conv = resolved_conv_by_id.get(conv_id)
        if conv is None or conv.status == "sold":
            continue
        if (conv_id, market) in covered_relist_pairs:
            continue
        if row.native_job_id and str(row.native_job_id) in resolved_covered_failed_job_ids:
            continue

        ml = ml_by_pair.get((conv_id, market))
        if ml is not None and ml.state in LIVE_STATES:
            if ml.listing_id and row.old_listing_id and str(ml.listing_id) != str(row.old_listing_id):
                continue
            if ml.listed_at is not None and row.created_at is not None and _naive_utc(ml.listed_at) > _naive_utc(row.created_at):
                continue

        market_label = _market_name(market)
        clean_reason = _strip_relist_stage(row.reason)
        target = {"view": "listings", "conversation_id": conv_id}
        if row.status == "relist_pending":
            if conv_id in active_job_conv_ids:
                continue
            if not _is_uncertain_relist_pending(row.reason, row.created_at, now_naive):
                continue
            if "confirm" in clean_reason.lower():
                detail = f"{market_label} Auto-Relist: {clean_reason}"
            else:
                detail = (
                    f"{market_label} Auto-Relist: marketplace result not confirmed — "
                    f"{clean_reason or f'verify on {market_label} before relisting.'}"
                )
            priority = "high"
            action_label = "Review listing"
        elif row.status == "down_needs_relist":
            detail = f"{market_label} Auto-Relist: listing is down — {clean_reason or 'needs relist.'}"
            priority = "high"
            action_label = "Review listing"
        else:
            if ml is not None and ml.state not in LIVE_STATES and ml.state not in _FAILED_LISTING_STATES:
                continue
            detail = f"{market_label} Auto-Relist: {clean_reason or 'relist attempt failed.'}"
            priority = "medium"
            action_label = "Open listing"

        items.append({
            "key": f"auto-relist:{conv_id}:{market}",
            "kind": "relist_gap",
            "priority": priority,
            "title": conv.title or "Untitled listing",
            "detail": detail[:200],
            "action_label": action_label,
            "target": target,
            "occurred_at": _iso(row.created_at),
            "fingerprint": _fingerprint(row.status, clean_reason, row.old_listing_id),
        })
    return items


def _collect_failed_automation_runs(db: Session, *, now_utc: datetime) -> list[dict[str, Any]]:
    """Surface terminal scheduled automation run failures whose latest run has not recovered."""
    cutoff = _naive_utc(now_utc) - timedelta(days=_RELIST_ALERT_LOOKBACK_DAYS)
    occurred = func.coalesce(AutomationRun.finished_at, AutomationRun.scheduled_for)
    ranked = (
        select(
            AutomationRun.id,
            AutomationRun.automation_id,
            AutomationRun.status,
            AutomationRun.error,
            AutomationRun.finished_at,
            AutomationRun.scheduled_for,
            Automation.name.label("automation_name"),
            Automation.marketplaces.label("marketplaces"),
            func.row_number()
            .over(
                partition_by=AutomationRun.automation_id,
                order_by=(occurred.desc().nulls_last(), AutomationRun.id.desc()),
            )
            .label("position"),
        )
        .join(Automation, Automation.id == AutomationRun.automation_id)
        .where(
            Automation.status != "draft",
            AutomationRun.dry_run.is_(False),
            occurred >= cutoff,
        )
        .subquery()
    )
    rows = db.execute(
        select(
            ranked.c.id,
            ranked.c.automation_id,
            ranked.c.error,
            ranked.c.finished_at,
            ranked.c.scheduled_for,
            ranked.c.automation_name,
            ranked.c.marketplaces,
        )
        .where(
            ranked.c.position == 1,
            ranked.c.status == "failed",
        )
    ).all()
    items: list[dict[str, Any]] = []
    for row in rows:
        markets = ", ".join(_market_name(m) for m in (row.marketplaces or []))
        prefix = f"{markets} automation failed" if markets else "Automation failed"
        reason = " ".join(str(row.error or "").split())
        detail = f"{prefix}: {reason}" if reason else f"{prefix}. Check Automations for details."
        items.append({
            "key": f"automation-run:{row.automation_id}",
            "kind": "failed_job",
            "priority": "medium",
            "title": row.automation_name or "Scheduled automation",
            "detail": detail[:200],
            "action_label": "Open Automations",
            "target": {"view": "automations"},
            "occurred_at": _iso(row.finished_at or row.scheduled_for),
            "fingerprint": _fingerprint(row.id, reason),
        })
    return items


def _recover_read_error(db: Session, exc: Exception) -> None:
    """Reset an aborted Postgres transaction after a read-only collector fails, without SAVEPOINT overhead."""
    from sqlalchemy.exc import SQLAlchemyError

    if isinstance(exc, SQLAlchemyError):
        db.rollback()


def _still_listed_items(
    db: Session, *, strict: bool, received_by: datetime | None = None,
) -> list[dict[str, Any]]:
    from anteroom.services import sale_delist_followup

    items: list[dict[str, Any]] = []
    # 1. Sold elsewhere / still listed alerts
    try:
        alerts = sale_delist_followup.still_listed(db)
        if received_by is not None and alerts:
            settling = set(db.scalars(select(MarketplaceSale.id).where(
                MarketplaceSale.id.in_([alert["saleId"] for alert in alerts]),
                MarketplaceSale.received_at > received_by,
            )))
            alerts = [alert for alert in alerts if alert["saleId"] not in settling]
        for alert in alerts:
            conv_id = str(alert["conversationId"])
            sale_id = str(alert["saleId"])
            left = alert.get("stillListed") or []
            markets = ", ".join(_market_name(entry.get("marketplace")) for entry in left)
            sold_on = _market_name(alert.get("soldOn"))
            items.append({
                "key": f"still-listed:{conv_id}:{sale_id}",
                "kind": "still_listed",
                "priority": "high",
                "title": str(alert.get("title") or "Untitled listing"),
                "detail": f"Sold on {sold_on}, still listed on {markets}.",
                "action_label": "Open listing",
                "target": {"view": "listings", "conversation_id": conv_id},
                "occurred_at": alert.get("soldAt"),
                # Which listings this sale left up: a relist or another sale changes it.
                "fingerprint": _fingerprint(
                    sale_id, *sorted(f"{entry.get('marketplace')}={entry.get('listingId')}" for entry in left),
                ),
            })
    except Exception as exc:
        if strict:
            raise
        _recover_read_error(db, exc)

    return items


def _connection_items(
    db: Session, now_utc: datetime, *, strict: bool,
) -> tuple[list[dict[str, Any]], set[str] | None]:
    from anteroom.services import marketplace_accounts

    items: list[dict[str, Any]] = []
    # 2. Expired or disconnected marketplace sessions/connections
    seen_session_markets: set[str] = set()
    active_cloud_markets: set[str] | None = None
    try:
        cloud_rows = db.scalars(select(CloudMarketplaceSession).where(
            CloudMarketplaceSession.marketplace.in_(SUPPORTED_CLOUD_MARKETPLACES),
        )).all()
        active_cloud_markets = set()
        for row in cloud_rows:
            market = str(row.marketplace).lower()
            expires = _utc(row.expires_at)
            is_expired = row.state == "connected" and expires is not None and expires <= now_utc
            if row.state == "connected" and not is_expired:
                active_cloud_markets.add(market)
            if row.state in _DISCONNECTED_CLOUD_STATES or is_expired:
                seen_session_markets.add(market)
                reason = row.last_error or (
                    "Session expired. Reconnect in Settings → Connections."
                    if row.state == "expired" or is_expired
                    else "Marketplace session disconnected. Reconnect in Settings → Connections."
                )
                items.append({
                    "key": f"session:{market}",
                    "kind": "expired_session",
                    "priority": "high",
                    "title": f"{_market_name(market)} session needs reconnect",
                    "detail": reason,
                    "action_label": "Open Connections",
                    "target": {"view": "settings", "settings_section": "connections"},
                    "occurred_at": _iso(row.updated_at),
                    "fingerprint": _fingerprint(row.state, _iso(row.expires_at), _iso(row.updated_at), row.last_error),
                })
    except Exception as exc:
        if strict:
            raise
        _recover_read_error(db, exc)

    try:
        account_status = marketplace_accounts.status()
        for market, info in (account_status.get("accounts") or {}).items():
            if not isinstance(info, dict):
                continue
            error = info.get("error")
            if error and market not in seen_session_markets:
                seen_session_markets.add(market)
                connected_at = info.get("connectedAt")
                items.append({
                    "key": f"session:{market}",
                    "kind": "expired_session",
                    "priority": "high",
                    "title": f"{_market_name(market)} connection needs sign-in",
                    "detail": str(error),
                    "action_label": "Open Connections",
                    "target": {"view": "settings", "settings_section": "connections"},
                    "occurred_at": (
                        datetime.fromtimestamp(connected_at, UTC).isoformat()
                        if isinstance(connected_at, (int, float))
                        else None
                    ),
                    "fingerprint": _fingerprint(error, connected_at),
                })
    except Exception as exc:
        if strict:
            raise
        _recover_read_error(db, exc)

    return items, active_cloud_markets


def _relative_span(elapsed: timedelta) -> str:
    minutes = int(max(0.0, elapsed.total_seconds())) // 60
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = hours // 24
    return f"{days} day{'s' if days != 1 else ''} ago"


def _scheduled_waiting_items(db: Session, now_utc: datetime) -> list[dict[str, Any]]:
    """Scheduled drafts past their time that still wait for disconnected Chrome."""
    from anteroom.models.job import Job
    from anteroom.models.marketplace_listing import UNSETTLED_STATES
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.draft_scheduling import LIVE_PUBLISH_STATES
    from anteroom.services.extension_connection import chrome_unavailable_for
    from anteroom.services.marketplace_delist import BROWSER_MARKETPLACES, listings_for

    clock = (_utc(now_utc) or datetime.now(UTC)).replace(tzinfo=None)
    cutoff = clock - CHROME_WAIT_ALERT_AFTER
    rows = db.query(Listing, Conversation).join(
        Conversation, Conversation.id == Listing.conversation_id,
    ).filter(
        Listing.ready_to_list.is_(True),
        Listing.scheduled_status == "scheduled",
        Listing.scheduled_confirmed_at.isnot(None),
        Listing.scheduled_publish_at.isnot(None),
        Listing.scheduled_publish_at <= cutoff,
    ).order_by(Listing.scheduled_publish_at.asc()).limit(100).all()
    if not rows:
        return []
    conv_ids = [conv.id for _listing, conv in rows]
    records = MarketplaceListingRepo(db).for_conversations(conv_ids)
    known = listings_for(db, [conv for _listing, conv in rows], native=records)
    publish_steps = {
        f"native_{market}_{action}": market
        for market in BROWSER_MARKETPLACES
        for action in ("list", "save_draft", "publish")
    }
    confirmed = [
        listing.scheduled_confirmed_at for listing, _conv in rows
        if listing.scheduled_confirmed_at is not None
    ]
    latest_job: dict[tuple[str, str], datetime] = {}
    if confirmed:
        job_rows = db.query(Job.conversation_id, Job.current_step, Job.created_at).filter(
            Job.conversation_id.in_(conv_ids),
            Job.current_step.in_(tuple(publish_steps)),
            Job.created_at >= min(confirmed),
        ).all()
        for conv_id, step, created_at in job_rows:
            market = publish_steps.get(step or "")
            if not conv_id or not market or created_at is None:
                continue
            key = (conv_id, market)
            if key not in latest_job or created_at > latest_job[key]:
                latest_job[key] = created_at
    unavailable: dict[str, bool] = {}
    items: list[dict[str, Any]] = []
    for listing, conv in rows:
        title = conv.title
        scheduled = [str(market) for market in (listing.scheduled_marketplaces or []) if str(market) in BROWSER_MARKETPLACES]
        if not scheduled:
            continue
        mine = records.get(conv.id) or {}
        known_mine = known.get(conv.id) or {}
        confirmed_at = listing.scheduled_confirmed_at
        markets: list[str] = []
        for market in scheduled:
            rec = mine.get(market) or {}
            known_entry = known_mine.get(market) or {}
            if rec.get("state") in UNSETTLED_STATES or known_entry.get("state") == "deleting":
                continue
            if (
                rec.get("state") in LIVE_PUBLISH_STATES
                or (known_entry.get("listing_id") and known_entry.get("state") != "deleted")
                or known_entry.get("sold_here")
            ):
                continue
            attempted = latest_job.get((conv.id, market))
            if confirmed_at is not None and attempted is not None and attempted >= confirmed_at:
                continue
            markets.append(market)
        waiting: list[str] = []
        for market in markets:
            if market not in unavailable:
                try:
                    unavailable[market] = chrome_unavailable_for(market, db=db, allow_cloud=True)
                except Exception:
                    unavailable[market] = False
            if unavailable[market] and market not in waiting:
                waiting.append(market)
        if not waiting:
            continue
        names = ", ".join(_market_name(market) for market in waiting)
        items.append({
            "key": f"scheduled-waiting:{listing.conversation_id}",
            "kind": "scheduled_waiting",
            "priority": "high",
            "title": title or "Untitled listing",
            "detail": f"Waiting for Chrome to list on {names}. Keep Chrome open with Anteroom Bridge connected.",
            "action_label": "Open listing",
            "target": {"view": "listings", "conversation_id": listing.conversation_id},
            "occurred_at": _iso(listing.scheduled_publish_at),
            "fingerprint": _fingerprint(
                _iso(listing.scheduled_publish_at), listing.scheduled_revision_id,
                tuple(waiting), tuple(listing.scheduled_marketplaces or []),
            ),
        })
    return items


def _sale_check_connection_up(
    db: Session,
    marketplace: str,
    *,
    active_cloud_markets: set[str] | None = None,
) -> bool:
    """Whether this marketplace has an active cloud session or Chrome can read its orders."""
    from anteroom.services import cloud_sessions

    try:
        if active_cloud_markets is not None:
            if cloud_sessions.is_cloud_enabled(marketplace) and str(marketplace or "").lower() in active_cloud_markets:
                return True
        elif cloud_sessions.has_active_session(marketplace, db=db):
            return True
    except Exception:
        pass
    try:
        from anteroom.services.extension_connection import current_extension

        extension = current_extension()
        capabilities = getattr(extension, "capabilities", frozenset())
        return bool(getattr(extension, "connected", False) and SALES_HISTORY_CAPABILITY in capabilities)
    except Exception:
        return False


def _note_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _utc(value)
    if not isinstance(value, str) or not value:
        return None
    try:
        return _utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return None


def _imported_listed_at(notes: dict[str, Any], marketplace: str) -> datetime | None:
    dates = notes.get("vendooDates")
    if not isinstance(dates, dict):
        return None
    listed_by = dates.get("listedByMarketplace")
    if isinstance(listed_by, dict):
        stamp = _note_time(listed_by.get(marketplace))
        if stamp is not None:
            return stamp
    return _note_time(dates.get("listed"))


def _collect_sale_check_attention(
    db: Session,
    *,
    now_utc: datetime,
    conversation_notes: dict[str, dict[str, Any]],
    conversation_created_at: dict[str, datetime | None],
    preloaded_direct: dict[str, dict[str, dict[str, Any]]] | None = None,
    preloaded_statuses: dict[str, Any] | None = None,
    active_cloud_markets: set[str] | None = None,
    preloaded_ml_rows: list[Any] | None = None,
    whole_shop: bool = False,
) -> list[dict[str, Any]]:
    """Warn when a marketplace with live listings has had no successful sale check recently."""
    from anteroom.services import item_status
    from anteroom.services.marketplace_delist import removed_marketplaces, reported_sales
    from anteroom.services.user_settings import get_sale_detection

    if preloaded_direct is not None:
        direct_by_conv = preloaded_direct
    else:
        direct_rows = (
            db.query(
                MarketplaceListing.conversation_id,
                MarketplaceListing.marketplace,
                MarketplaceListing.state,
                MarketplaceListing.listing_url,
                MarketplaceListing.listed_at,
                MarketplaceListing.created_at,
            )
            .filter(MarketplaceListing.marketplace.in_(SALE_CHECK_MARKETS))
            .order_by(MarketplaceListing.state.in_(LIVE_STATES), MarketplaceListing.updated_at)
            .all()
        )
        direct_by_conv = {}
        for conv_id, raw_market, state, listing_url, listed_at, created_at in direct_rows:
            market = str(raw_market or "").lower()
            if market not in SALE_CHECK_MARKETS:
                continue
            direct_by_conv.setdefault(str(conv_id), {})[market] = {
                "state": state,
                "listing_url": listing_url,
                "listed_at": listed_at,
                "created_at": created_at,
            }

    live_conv_ids: dict[str, set[str]] = {}
    earliest_by_market: dict[str, datetime] = {}
    candidate_ids = set(conversation_notes) | set(direct_by_conv)
    if preloaded_statuses is not None and candidate_ids.issubset(preloaded_statuses):
        statuses = preloaded_statuses
    else:
        statuses = item_status.statuses(
            db,
            [(conv_id, conversation_notes.get(conv_id) or {}) for conv_id in candidate_ids],
            whole_shop=whole_shop,
            preloaded_marketplace_listings=preloaded_ml_rows,
        )

    def add_live(market: str, conv_id: str, stamp: datetime | None) -> None:
        if market not in SALE_CHECK_MARKETS:
            return
        live_conv_ids.setdefault(market, set()).add(conv_id)
        if stamp is None:
            return
        previous = earliest_by_market.get(market)
        if previous is None or stamp < previous:
            earliest_by_market[market] = stamp

    for conv_id in candidate_ids:
        notes = conversation_notes.get(conv_id) or {}
        mine = direct_by_conv.get(conv_id, {})
        item = statuses.get(conv_id)
        marks_raw = notes.get("marketplaceMarks")
        marks = marks_raw if isinstance(marks_raw, dict) else {}
        sold = {market for market, record in mine.items() if record.get("state") == "sold"}
        sold.update(str(market).lower() for market in reported_sales(notes))
        sold.update(
            str(market).lower() for market, mark in marks.items()
            if isinstance(mark, dict) and mark.get("state") == "sold"
        )
        if item is not None:
            sold.update(str(market).lower() for market in item.sold_on)
        urls = {
            market: str(record["listing_url"])
            for market, record in mine.items() if record.get("listing_url")
        }
        removed = {str(market).lower() for market in removed_marketplaces(notes, urls)}
        imported_raw = notes.get("vendooMarketplaces")
        imported = (
            {str(market).lower() for market in imported_raw if isinstance(market, str)}
            if isinstance(imported_raw, list) else set()
        )
        listed_marks = {
            str(market).lower() for market, mark in marks.items()
            if isinstance(mark, dict) and mark.get("state") == "listed"
        }
        direct_live = {market for market, record in mine.items() if record.get("state") in LIVE_STATES}
        if (item is not None and item.status == "sold" and not item.sold_on
                and str(notes.get("vendooStatus") or "") == "sold"):
            sold.update(direct_live | imported | listed_marks)
        live_markets = (direct_live | ((imported | listed_marks) - removed)) - removed - sold
        for market in live_markets:
            if market not in SALE_CHECK_MARKETS:
                continue
            record = mine.get(market)
            stamp = (
                _utc(record.get("listed_at") or record.get("created_at"))
                if record is not None and record.get("state") in LIVE_STATES else None
            )
            stamp = stamp or _imported_listed_at(notes, market) or _utc(conversation_created_at.get(conv_id))
            add_live(market, conv_id, stamp or now_utc)
    if not live_conv_ids:
        return []
    checks = {
        str(row.marketplace).lower(): _utc(row.last_success_at)
        for row in db.query(MarketplaceSaleCheck)
        .filter(MarketplaceSaleCheck.marketplace.in_(SALE_CHECK_MARKETS))
        .all()
    }
    detection = get_sale_detection()
    items: list[dict[str, Any]] = []
    for market in SALE_CHECK_MARKETS:
        count = len(live_conv_ids.get(market, ()))
        if not count or not detection.get(market, True):
            continue
        last_success = checks.get(market)
        since = last_success or earliest_by_market.get(market)
        if since is None or now_utc - since <= SALE_CHECK_STALE_AFTER:
            continue
        label = _market_name(market)
        noun = "item" if count == 1 else "items"
        connected = _sale_check_connection_up(db, market, active_cloud_markets=active_cloud_markets)
        if connected:
            reconnect = f"Reconnect {label} in Settings → Connections; checks are failing."
        else:
            reconnect = f"Reconnect {label} in Settings → Connections and keep Chrome open."
        detail = f"{count} live {label} {noun} at risk. {reconnect}"
        if last_success is None:
            detail += " No successful check on record."
        items.append({
            "key": f"sale-check:{market}",
            "kind": "sale_check_stale",
            "priority": "high",
            "title": f"{label} sales not checked since {_relative_span(now_utc - since)}",
            "detail": detail[:240],
            "action_label": "Open Connections",
            "target": {"view": "settings", "settings_section": "connections"},
            "occurred_at": _iso(since),
            "fingerprint": _fingerprint(market, _iso(last_success), count),
        })
    return items


def _relist_gap_items(db: Session) -> tuple[list[dict[str, Any]], set[tuple[str, str]]]:
    items: list[dict[str, Any]] = []
    covered_pairs: set[tuple[str, str]] = set()
    # 5b. Unresolved relist gaps (down, needs relist)
    relist_gaps = (
        db.query(AutomationRelistGap)
        .filter(AutomationRelistGap.resolved_at.is_(None))
        .order_by(AutomationRelistGap.created_at.desc())
        .all()
    )
    for gap in relist_gaps:
        if gap.conversation_id and gap.marketplace:
            covered_pairs.add((str(gap.conversation_id), str(gap.marketplace).strip().lower()))
        items.append({
            "key": f"relist-gap:{gap.id}",
            "kind": "relist_gap",
            "priority": "high",
            "title": gap.title or "Listing down, needs relist",
            "detail": f"Down on {_market_name(gap.marketplace)} — {gap.error or gap.state or 'needs relist'}.",
            "action_label": "Open Automations",
            "target": {"view": "automations", "conversation_id": gap.conversation_id},
            "occurred_at": _iso(gap.created_at),
            "fingerprint": _fingerprint(gap.state, gap.error),
        })

    return items, covered_pairs


def _collect_attention_items(
    db: Session,
    *,
    now_utc: datetime,
    dismissed_keys: set[str],
    hidden_kinds: set[str] | frozenset[str] | None = None,
    preloaded_facets: dict[str, tuple[Any, Any]] | None = None,
    preloaded_similar_convs: list[tuple[str, Any, Any, Any]] | None = None,
    preloaded_conv_timestamps: dict[str, tuple[datetime | None, datetime | None]] | None = None,
    preloaded_revisions: dict[str, str] | None = None,
    preloaded_ml_rows: list[Any] | None = None,
    preloaded_reviews: list[Any] | None = None,
    preloaded_statuses: dict[str, Any] | None = None,
    out_conv_by_id: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    from anteroom.repositories.note_fields import note_fields
    from anteroom.services import poshmark_health, similar_items
    from anteroom.services.pending_edits import pending_edit_ids

    hidden = hidden_kinds or frozenset()
    items: list[dict[str, Any]] = []

    if "still_listed" not in hidden:
        items.extend(_still_listed_items(db, strict=False))
    active_cloud_markets: set[str] | None = None
    if "expired_session" not in hidden:
        conn_items, active_cloud_markets = _connection_items(db, now_utc, strict=False)
        items.extend(conn_items)
    if "scheduled_waiting" not in hidden:
        try:
            items.extend(_scheduled_waiting_items(db, now_utc))
        except Exception as exc:
            _recover_read_error(db, exc)

    need_sale_check = "sale_check_stale" not in hidden
    need_poshmark_health = not ({"poshmark_listing_inactive", "poshmark_sharing_paused"} <= hidden)
    need_failed_jobs = "failed_job" not in hidden
    need_unsent_edits = "unsent_edits" not in hidden
    need_return_review = "return_review" not in hidden
    need_pending_approval = "pending_approval" not in hidden
    need_relist_gap = "relist_gap" not in hidden
    need_failed_automation_runs = "failed_job" not in hidden
    need_duplicates = _DUPLICATE_KIND not in hidden

    # Only collectors that examine the whole inventory need a full Conversation or
    # MarketplaceListing scan. Scoped reads (e.g. push kinds) query only matched rows.
    need_conversations = (
        need_sale_check
        or need_poshmark_health
        or need_unsent_edits
        or need_duplicates
    )
    need_ml_rows = need_sale_check or need_unsent_edits

    conversations: list[Any] = []
    similar_convs: list[tuple[str, Any, Any, Any]] = []
    conv_by_id: dict[str, Any] | None = None
    sale_check_notes: dict[str, dict[str, Any]] | None = None
    sale_check_created: dict[str, datetime | None] = {}
    if need_conversations:
        if preloaded_similar_convs is not None and preloaded_conv_timestamps is not None:
            conversations = [
                _ConvRow(
                    id=conv_id,
                    title=title,
                    updated_at=(ts := preloaded_conv_timestamps.get(conv_id, (None, None)))[1],
                    status=status,
                    created_at=ts[0],
                )
                for conv_id, title, status, _notes in preloaded_similar_convs
            ]
            similar_convs = preloaded_similar_convs
        elif preloaded_similar_convs is not None:
            conversations = db.query(
                Conversation.id,
                Conversation.title,
                Conversation.updated_at,
                Conversation.status,
                Conversation.created_at,
            ).all()
            similar_convs = preloaded_similar_convs
        else:
            conversations = db.query(
                Conversation.id,
                Conversation.title,
                Conversation.updated_at,
                Conversation.status,
                Conversation.created_at,
                note_fields(Conversation.notes, db.get_bind()),
            ).all()
            similar_convs = [(row[0], row[1], row[3], row[5]) for row in conversations]
        conv_by_id = {conv.id: conv for conv in conversations}
        if out_conv_by_id is not None:
            out_conv_by_id.update(conv_by_id)
        from anteroom.services.vendoo_import import parse_notes

        sale_check_notes = {
            conv_id: notes_raw if isinstance(notes_raw, dict) else parse_notes(notes_raw)
            for conv_id, _title, _status, notes_raw in similar_convs
        }
        sale_check_created = {conv.id: conv.created_at for conv in conversations}

    # Single compact read of MarketplaceListing shared across sale checks,
    # failed-publish alerts, latest-job recovery checks, and unsent-edits.
    ml_rows: list[Any] = []
    sale_check_direct: dict[str, dict[str, dict[str, Any]]] = {}
    live_revs: dict[str, set[str]] = {}
    live_ok_pairs: set[tuple[str, str]] | None = None
    failed_listings: list[Any] | None = None
    if need_ml_rows:
        live_ok_pairs = set()
        failed_listings = []
        if preloaded_ml_rows is not None:
            ml_rows = preloaded_ml_rows
        else:
            ml_rows = (
                db.query(
                    MarketplaceListing.conversation_id,
                    MarketplaceListing.marketplace,
                    MarketplaceListing.state,
                    MarketplaceListing.listing_url,
                    MarketplaceListing.listed_at,
                    MarketplaceListing.created_at,
                    MarketplaceListing.updated_at,
                    MarketplaceListing.error,
                    MarketplaceListing.error_code,
                    MarketplaceListing.marketplace_message,
                    MarketplaceListing.job_id,
                    MarketplaceListing.revision_id,
                    MarketplaceListing.inventory_observation,
                )
                .order_by(MarketplaceListing.state.in_(LIVE_STATES), MarketplaceListing.updated_at)
                .all()
            )
        for ml in ml_rows:
            market = str(ml.marketplace or "").lower()
            if market in SALE_CHECK_MARKETS:
                sale_check_direct.setdefault(str(ml.conversation_id), {})[market] = {
                    "state": ml.state,
                    "listing_url": ml.listing_url,
                    "listed_at": ml.listed_at,
                    "created_at": ml.created_at,
                }
            if ml.state in LIVE_STATES:
                if not (ml.error and ml.error_code not in NON_FAILURE_WARNING_CODES):
                    live_ok_pairs.add((ml.conversation_id, ml.marketplace))
                if ml.marketplace != "depop" or ml.state != "published" or (ml.listing_url is not None and ml.listing_url != ""):
                    revs = live_revs.setdefault(ml.conversation_id, set())
                    if ml.revision_id:
                        revs.add(ml.revision_id)
            if ml.state in _FAILED_LISTING_STATES or ml.error is not None:
                failed_listings.append(ml)

    if need_sale_check:
        try:
            items.extend(_collect_sale_check_attention(
                db,
                now_utc=now_utc,
                conversation_notes=sale_check_notes or {},
                conversation_created_at=sale_check_created,
                preloaded_direct=sale_check_direct,
                preloaded_statuses=preloaded_statuses,
                active_cloud_markets=active_cloud_markets,
                preloaded_ml_rows=ml_rows,
                whole_shop=True,
            ))
        except Exception as exc:
            _recover_read_error(db, exc)
    if need_poshmark_health:
        try:
            items.extend(
                poshmark_health.attention_items(db, now_utc=now_utc, conversation_notes=sale_check_notes or {})
            )
        except Exception as exc:
            _recover_read_error(db, exc)

    # 3. Failed marketplace publishes and failed jobs. Surface every failed or
    # unconfirmed marketplace listing first so one failure never hides another
    # marketplace's error on the same item; then include any latest failed Job
    # not already covered by a marketplace publish-error alert, never reading
    # listing_snapshot or historical jobs. Promotion jobs are not listing
    # publishes, and a direct listing job whose listing is now live and healthy
    # was corrected and needs no alert.
    covered_failed_job_ids: set[str] | None = None
    if need_failed_jobs:
        failed_items, covered_failed_job_ids = _collect_failed_jobs(
            db,
            emit_failed_job=True,
            conv_by_id=conv_by_id,
            sale_check_notes=sale_check_notes,
            failed_listings=failed_listings,
            live_ok_pairs=live_ok_pairs,
        )
        items.extend(failed_items)

    # 4. Listings with unsent live edits
    if need_unsent_edits:
        try:
            revisions = (
                preloaded_revisions
                if preloaded_revisions is not None
                else {
                    conv_id: rev_id
                    for conv_id, rev_id in db.query(Listing.conversation_id, Listing.current_revision_id).all()
                    if rev_id
                }
            )
            unsent_ids = pending_edit_ids(
                db, conversations, revisions, commit_backfill=False, preloaded_live_revisions=live_revs,
            )
            for conv_id in sorted(unsent_ids):
                conv = (conv_by_id or {}).get(conv_id)
                if conv is None:
                    continue
                items.append({
                    "key": f"unsent:{conv_id}",
                    "kind": "unsent_edits",
                    "priority": "medium",
                    "title": conv.title or "Untitled listing",
                    "detail": "Saved local edits have not been sent to live marketplaces yet.",
                    "action_label": "Review edits",
                    "target": {"view": "listings", "conversation_id": conv_id},
                    "occurred_at": _iso(conv.updated_at),
                    # The saved version not yet sent: another edit makes a new one.
                    "fingerprint": _fingerprint(revisions.get(conv_id)),
                })
        except Exception as exc:
            _recover_read_error(db, exc)

    # 4b. Refunded or cancelled sales still needing return, restock, or relist review
    if need_return_review:
        try:
            refunded = (
                db.query(MarketplaceSale, SaleReturn.id)
                .outerjoin(SaleReturn, SaleReturn.sale_id == MarketplaceSale.id)
                .filter(
                    MarketplaceSale.order_status.in_(("refunded", "cancelled")),
                    MarketplaceSale.conversation_id.isnot(None),
                    SaleReturn.id.is_(None),
                )
                .order_by(MarketplaceSale.received_at.desc())
                .limit(50)
                .all()
            )
            return_convs: dict[str, Any]
            if conv_by_id is not None:
                return_convs = conv_by_id
            elif refunded:
                return_conv_ids = {sale.conversation_id for sale, _ in refunded if sale.conversation_id}
                return_convs = (
                    {
                        row.id: row
                        for row in db.query(Conversation.id, Conversation.title, Conversation.status)
                        .filter(Conversation.id.in_(return_conv_ids))
                        .all()
                    }
                    if return_conv_ids
                    else {}
                )
            else:
                return_convs = {}
            seen_conversations: set[str] = set()
            for sale, _return_id in refunded:
                conv_id = sale.conversation_id
                if conv_id is None:
                    continue
                conv = return_convs.get(conv_id)
                if conv is None or conv_id in seen_conversations:
                    continue
                seen_conversations.add(conv_id)
                market = _market_name(sale.marketplace)
                status_label = "Refunded" if sale.order_status == "refunded" else "Cancelled"
                items.append({
                    "key": f"return-review:{sale.id}",
                    "kind": "return_review",
                    "priority": "medium",
                    "title": conv.title or "Untitled listing",
                    "detail": f"{status_label} on {market}. Record the return, restock, and decide whether to relist.",
                    "action_label": "Review return",
                    "target": {"view": "listings", "conversation_id": conv_id},
                    "occurred_at": _iso(sale.order_updated_at or sale.received_at),
                    "fingerprint": _fingerprint(sale.id, sale.order_status, sale.financial_revision),
                })
        except Exception as exc:
            _recover_read_error(db, exc)

    # 5a. Pending automation approvals (waiting for approval)
    if need_pending_approval:
        pending_approvals = (
            db.query(AutomationApproval)
            .filter(AutomationApproval.status == "pending")
            .order_by(AutomationApproval.created_at.desc())
            .all()
        )
        for approval in pending_approvals:
            markets = ", ".join(_market_name(m) for m in (approval.marketplaces or []))
            action = {"publish": "list", "delist": "delist", "relist": "relist", "update": "update"}.get(
                str(approval.action or ""), str(approval.action or "change")
            )
            items.append({
                "key": f"approval:{approval.id}",
                "kind": "pending_approval",
                "priority": "medium",
                "title": approval.title or "Automation change waiting for approval",
                "detail": f"Waiting for approval to {action}{f' on {markets}' if markets else ''}.",
                "action_label": "Review approval",
                "target": {"view": "automations", "conversation_id": approval.conversation_id},
                "occurred_at": _iso(approval.created_at),
                "fingerprint": _fingerprint(approval.status, approval.review_basis, _iso(approval.created_at)),
            })

    if need_relist_gap:
        gaps, covered_relist_pairs = _relist_gap_items(db)
        items.extend(gaps)

        # 5c. Unresolved Auto-Relist failures and unconfirmed outcomes (#2356)
        try:
            items.extend(
                _collect_auto_relist_attention(
                    db,
                    conv_by_id,
                    now_utc=now_utc,
                    covered_relist_pairs=covered_relist_pairs,
                    covered_failed_job_ids=covered_failed_job_ids,
                    sale_check_notes=sale_check_notes,
                    failed_listings=failed_listings,
                    live_ok_pairs=live_ok_pairs,
                )
            )
        except Exception as exc:
            _recover_read_error(db, exc)

    # 5d. Terminal custom scheduled automation run failures (#2356)
    if need_failed_automation_runs:
        try:
            items.extend(_collect_failed_automation_runs(db, now_utc=now_utc))
        except Exception as exc:
            _recover_read_error(db, exc)

    # 6. Potential duplicate / similar listings (read-only, no Storage fetches)
    if need_duplicates:
        try:
            reviewed_pairs = (
                {(row.first_id, row.second_id) for row in preloaded_reviews}
                if preloaded_reviews is not None
                else None
            )
            similar = similar_items.find_similar(
                db, compute_fingerprints=False, limit=25,
                include_beyond_limit=lambda a, b: _duplicate_key(a, b) in dismissed_keys,
                preloaded_facets=preloaded_facets,
                preloaded_conversations=similar_convs,
                preloaded_reviewed=reviewed_pairs,
            )
            for pair in similar.get("pairs") or []:
                first = pair.get("first") or {}
                second = pair.get("second") or {}
                first_id = str(first.get("id") or "")
                second_id = str(second.get("id") or "")
                if not first_id or not second_id:
                    continue
                reasons = ", ".join(str(r).replace("_", " ") for r in (pair.get("reasons") or []))
                items.append({
                    "key": _duplicate_key(first_id, second_id),
                    "kind": _DUPLICATE_KIND,
                    "priority": "low",
                    "title": f"Possible duplicate: {first.get('title') or 'Untitled'}",
                    "detail": f"Matches “{second.get('title') or 'Untitled'}” ({reasons or 'similar item'}).",
                    "action_label": "Review duplicates",
                    "target": {"view": "settings", "settings_section": "listings", "target_id": "similar-items"},
                    "occurred_at": None,
                    "fingerprint": _fingerprint(first_id, second_id),
                })
        except Exception as exc:
            _recover_read_error(db, exc)

    items.sort(
        key=lambda item: (
            _PRIORITY_ORDER.get(item["priority"], 9),
            "" if item.get("occurred_at") is None else item["occurred_at"],
            item["title"].casefold(),
        ),
    )
    return items


def home_summary(
    db: Session,
    *,
    tz_name: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    from anteroom.services.inventory_analytics import read_analytics_inputs, rows_from_inputs

    clock = _utc(now) or datetime.now(UTC)
    tz = _zone(tz_name)
    analytics_inputs = read_analytics_inputs(db)
    analytics_rows = rows_from_inputs(analytics_inputs)

    goal_rows = (
        db.query(SellerGoal)
        .order_by(SellerGoal.created_at.asc(), SellerGoal.id.asc())
        .all()
    )
    local_today = clock.astimezone(tz).date()
    today_start_utc, today_end_utc = _day_bounds_utc(local_today, tz)
    min_start_utc, max_end_utc = today_start_utc, today_end_utc
    for goal in goal_rows:
        if goal.metric == "listings":
            g_start, g_end = period_window(goal.period, local_today)
            s_utc, _ = _day_bounds_utc(g_start, tz)
            _, e_utc = _day_bounds_utc(g_end, tz)
            if s_utc < min_start_utc:
                min_start_utc = s_utc
            if e_utc > max_end_utc:
                max_end_utc = e_utc
    min_start_naive = _naive_utc(min_start_utc)
    max_end_naive = _naive_utc(max_end_utc)
    if analytics_inputs.marketplace_listings is not None:
        direct_listed_rows = [
            (ml.conversation_id, ml.listed_at)
            for ml in analytics_inputs.marketplace_listings
            if ml.conversation_id
            and ml.listed_at is not None
            and min_start_naive <= _naive_utc(ml.listed_at) < max_end_naive
        ]
    else:
        direct_listed_rows = [
            (conv_id, listed_at)
            for conv_id, listed_at in db.query(MarketplaceListing.conversation_id, MarketplaceListing.listed_at)
            .filter(
                MarketplaceListing.listed_at.is_not(None),
                MarketplaceListing.listed_at >= min_start_naive,
                MarketplaceListing.listed_at < max_end_naive,
            )
            .all()
            if conv_id and listed_at is not None
        ]

    today = _today_summary(
        db,
        analytics_rows,
        now_utc=clock,
        tz=tz,
        direct_listed_rows=direct_listed_rows,
        preloaded_conv_timestamps=analytics_inputs.conversation_timestamps,
    )
    goals = [
        compute_goal_progress(
            db, goal, analytics_rows, now_utc=clock, tz=tz, direct_listed_rows=direct_listed_rows,
        )
        for goal in goal_rows
    ]

    preloaded_facets = {
        conv_id: (brand, price)
        for conv_id, (price, _cost, brand, _category) in analytics_inputs.facets.items()
    }
    preloaded_similar_convs = [
        (conv_id, title, status, notes)
        for conv_id, title, status, notes in analytics_inputs.conversations
    ]
    return {
        "today": today,
        "goals": goals,
        **attention_inbox(
            db,
            now=clock,
            preloaded_facets=preloaded_facets,
            preloaded_similar_convs=preloaded_similar_convs,
            preloaded_conv_timestamps=analytics_inputs.conversation_timestamps,
            preloaded_revisions=analytics_inputs.current_revisions,
            preloaded_ml_rows=analytics_inputs.marketplace_listings,
            preloaded_statuses=analytics_inputs.statuses,
        ),
    }


def _hidden_rows(db: Session, now_utc: datetime) -> tuple[dict[str, AttentionDismissal], dict[str, AttentionDismissal]]:
    """Snoozed rows still within their window, and resolved rows, by item key."""
    now_naive = _naive_utc(now_utc)
    snoozed: dict[str, AttentionDismissal] = {}
    resolved: dict[str, AttentionDismissal] = {}
    for row in db.query(AttentionDismissal).all():
        if row.fingerprint is not None:
            resolved[row.item_key] = row
        elif row.expires_at is not None and row.expires_at > now_naive:
            snoozed[row.item_key] = row
    return snoozed, resolved


def _resolved_duplicates(
    db: Session,
    *,
    preloaded_reviews: list[Any] | None = None,
    conv_by_id: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Pairs the seller said are different items, newest first."""
    from anteroom.models.similar_item import SimilarItemReview

    if preloaded_reviews is not None:
        rows = sorted(
            (row for row in preloaded_reviews if row.decision == "dismissed"),
            key=lambda row: row.created_at or datetime.min,
            reverse=True,
        )
    else:
        rows = (
            db.query(SimilarItemReview.first_id, SimilarItemReview.second_id, SimilarItemReview.created_at)
            .filter(SimilarItemReview.decision == "dismissed")
            .order_by(SimilarItemReview.created_at.desc())
            .all()
        )
    ids = {conv_id for row in rows for conv_id in (row.first_id, row.second_id)}
    if conv_by_id is not None:
        titles = {
            conv_id: conv.title
            for conv_id in ids
            if (conv := conv_by_id.get(conv_id)) is not None
        }
    else:
        titles = dict(db.query(Conversation.id, Conversation.title).filter(Conversation.id.in_(ids)).all()) if ids else {}
    return [
        {
            "key": _duplicate_key(row.first_id, row.second_id),
            "kind": _DUPLICATE_KIND,
            "priority": "low",
            "title": f"Possible duplicate: {titles.get(row.first_id) or 'Untitled'}",
            "detail": f"Marked not a duplicate of “{titles.get(row.second_id) or 'Untitled'}”.",
            "action_label": "Review duplicates",
            "target": {"view": "settings", "settings_section": "listings", "target_id": "similar-items"},
            "occurred_at": None,
            "fingerprint": _fingerprint(row.first_id, row.second_id),
            "resolved_at": _iso(row.created_at),
        }
        for row in rows
    ]


def email_attention_items(
    db: Session, kinds: set[str], *, now: datetime, sales_received_by: datetime,
) -> list[dict[str, Any]]:
    """Read only email-enabled categories during frequent checks."""
    clock = _utc(now) or datetime.now(UTC)
    snoozed, resolved = _hidden_rows(db, clock)
    items: list[dict[str, Any]] = []
    if "still_listed" in kinds:
        items.extend(_still_listed_items(db, strict=True, received_by=sales_received_by))
    if "expired_session" in kinds:
        conn_items, _ = _connection_items(db, clock, strict=True)
        items.extend(conn_items)
    if "relist_gap" in kinds:
        gaps, _ = _relist_gap_items(db)
        items.extend(gaps)
    if "scheduled_waiting" in kinds:
        items.extend(_scheduled_waiting_items(db, clock))
    return [
        item for item in items
        if item["key"] not in snoozed
        and (item["key"] not in resolved or resolved[item["key"]].fingerprint != item["fingerprint"])
    ]


def _normalize_hidden_kinds(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    chosen = {str(kind) for kind in raw if isinstance(kind, str) and kind in _ATTENTION_KIND_SET}
    return [kind for kind in ATTENTION_KINDS if kind in chosen]


def get_hidden_attention_kinds(db: Session) -> list[str]:
    """Alert categories the seller chose to hide from Today → Needs attention."""
    value = db.scalar(select(UserPreference.value).where(UserPreference.key == _HIDDEN_KINDS_PREF_KEY))
    return _normalize_hidden_kinds(value)


def set_hidden_attention_kinds(db: Session, hidden_kinds: list[str]) -> list[str]:
    """Save which alert categories to hide from Today → Needs attention."""
    invalid = [kind for kind in hidden_kinds if kind not in _ATTENTION_KIND_SET]
    if invalid:
        raise ValueError(f"Unsupported attention category: {', '.join(invalid)}")
    cleaned = _normalize_hidden_kinds(hidden_kinds)
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    statement = insert(UserPreference).values(
        user_id=getattr(db, "user_id", LOCAL_USER_ID),
        key=_HIDDEN_KINDS_PREF_KEY,
        value=cleaned,
    )
    db.execute(statement.on_conflict_do_update(
        index_elements=[UserPreference.user_id, UserPreference.key],
        set_={"value": cleaned},
    ))
    db.commit()
    return cleaned


def attention_inbox(
    db: Session,
    *,
    now: datetime | None = None,
    kinds: set[str] | frozenset[str] | None = None,
    preloaded_facets: dict[str, tuple[Any, Any]] | None = None,
    preloaded_similar_convs: list[tuple[str, Any, Any, Any]] | None = None,
    preloaded_conv_timestamps: dict[str, tuple[datetime | None, datetime | None]] | None = None,
    preloaded_revisions: dict[str, str] | None = None,
    preloaded_ml_rows: list[Any] | None = None,
    preloaded_statuses: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Needs Attention split into what shows, what is snoozed and what is resolved."""
    from anteroom.models.similar_item import SimilarItemReview

    clock = _utc(now) or datetime.now(UTC)
    hidden_kinds = get_hidden_attention_kinds(db)
    hidden_set = set(hidden_kinds)
    if kinds is not None:
        effective_kinds = (set(kinds) & _ATTENTION_KIND_SET) - hidden_set
        if not effective_kinds:
            return {
                "needs_attention": [],
                "dismissed": [],
                "resolved": [],
                "hidden_kinds": hidden_kinds,
                "counts": {
                    "active": 0,
                    "dismissed": 0,
                    "resolved": 0,
                    "by_kind": {},
                },
            }
        effective_hidden = hidden_set | (_ATTENTION_KIND_SET - effective_kinds)
    else:
        effective_hidden = hidden_set

    snoozed_rows, resolved_rows = _hidden_rows(db, clock)
    review_rows = (
        db.query(
            SimilarItemReview.first_id,
            SimilarItemReview.second_id,
            SimilarItemReview.decision,
            SimilarItemReview.created_at,
        )
        .all()
        if _DUPLICATE_KIND not in effective_hidden
        else None
    )
    loaded_conv_by_id: dict[str, Any] | None = {} if _DUPLICATE_KIND not in effective_hidden else None
    all_items = _collect_attention_items(
        db,
        now_utc=clock,
        dismissed_keys=set(snoozed_rows),
        hidden_kinds=effective_hidden,
        preloaded_facets=preloaded_facets,
        preloaded_similar_convs=preloaded_similar_convs,
        preloaded_conv_timestamps=preloaded_conv_timestamps,
        preloaded_revisions=preloaded_revisions,
        preloaded_ml_rows=preloaded_ml_rows,
        preloaded_reviews=review_rows,
        preloaded_statuses=preloaded_statuses,
        out_conv_by_id=loaded_conv_by_id,
    )

    active_items: list[dict[str, Any]] = []
    snoozed_items: list[dict[str, Any]] = []
    resolved_items: list[dict[str, Any]] = []
    by_kind: dict[str, int] = {}

    for item in all_items:
        if item["kind"] in effective_hidden:
            continue
        resolution = resolved_rows.get(item["key"])
        snooze = snoozed_rows.get(item["key"])
        if resolution is not None and resolution.fingerprint == item["fingerprint"]:
            resolved_items.append({**item, "resolved_at": _iso(resolution.dismissed_at)})
        elif snooze is not None:
            expires_utc = _utc(snooze.expires_at) or clock
            remaining_seconds = max(0.0, (expires_utc - clock).total_seconds())
            reappears_in_days = max(1, int((remaining_seconds + 86399) // 86400))
            snoozed_items.append({
                **item,
                "dismissed_at": _iso(snooze.dismissed_at),
                "expires_at": _iso(snooze.expires_at),
                "reappears_in_days": reappears_in_days,
            })
        else:
            active_items.append(item)
            by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
    if _DUPLICATE_KIND not in effective_hidden:
        resolved_items.extend(
            _resolved_duplicates(db, preloaded_reviews=review_rows, conv_by_id=loaded_conv_by_id)
        )

    return {
        "needs_attention": active_items,
        "dismissed": snoozed_items,
        "resolved": resolved_items,
        "hidden_kinds": hidden_kinds,
        "counts": {
            "active": len(active_items),
            "dismissed": len(snoozed_items),
            "resolved": len(resolved_items),
            "by_kind": by_kind,
        },
    }


def upsert_goal(
    db: Session,
    *,
    period: str,
    metric: str,
    target: float,
    label: str | None = None,
) -> str:
    if period not in GOAL_PERIODS:
        raise HomeGoalError(f"Period must be one of: {', '.join(GOAL_PERIODS)}.")
    if metric not in GOAL_METRICS:
        raise HomeGoalError(f"Metric must be one of: {', '.join(GOAL_METRICS)}.")
    if target <= 0:
        raise HomeGoalError("Goal target must be greater than zero.")
    if metric == "sell_through_rate" and target > 100:
        raise HomeGoalError("Sell-through rate target cannot exceed 100%.")
    cleaned_label = " ".join((label or "").split()).strip() or None
    if cleaned_label and len(cleaned_label) > 80:
        raise HomeGoalError("Goal label must be 80 characters or fewer.")

    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    values = {"target": float(target), "label": cleaned_label, "updated_at": _naive_utc(datetime.now(UTC))}
    statement = insert(SellerGoal).values(
        user_id=getattr(db, "user_id", LOCAL_USER_ID), period=period, metric=metric, **values,
    )
    goal_id = db.execute(statement.on_conflict_do_update(
        index_elements=[SellerGoal.user_id, SellerGoal.period, SellerGoal.metric], set_=values,
    ).returning(SellerGoal.id)).scalar_one()
    db.commit()
    return goal_id


def update_goal(
    db: Session,
    goal_id: str,
    *,
    period: str | None = None,
    metric: str | None = None,
    target: float | None = None,
    label: str | None = None,
    label_provided: bool = False,
) -> str | None:
    if db.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. Reserve the writer before reading fields
        # that a concurrent partial edit could change.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    row = db.get(SellerGoal, goal_id, with_for_update=True, populate_existing=True)
    if row is None:
        return None
    next_period = period if period is not None else row.period
    next_metric = metric if metric is not None else row.metric
    next_target = float(target) if target is not None else row.target
    if next_period not in GOAL_PERIODS:
        raise HomeGoalError(f"Period must be one of: {', '.join(GOAL_PERIODS)}.")
    if next_metric not in GOAL_METRICS:
        raise HomeGoalError(f"Metric must be one of: {', '.join(GOAL_METRICS)}.")
    if next_target <= 0:
        raise HomeGoalError("Goal target must be greater than zero.")
    if next_metric == "sell_through_rate" and next_target > 100:
        raise HomeGoalError("Sell-through rate target cannot exceed 100%.")
    conflict = (
        db.query(SellerGoal)
        .filter(
            SellerGoal.id != goal_id,
            SellerGoal.period == next_period,
            SellerGoal.metric == next_metric,
        )
        .first()
    )
    if conflict is not None:
        raise HomeGoalError("A goal for that period and metric already exists.")
    row.period = next_period
    row.metric = next_metric
    row.target = next_target
    if label_provided:
        cleaned = " ".join((label or "").split()).strip() or None
        if cleaned and len(cleaned) > 80:
            raise HomeGoalError("Goal label must be 80 characters or fewer.")
        row.label = cleaned
    row.updated_at = _naive_utc(datetime.now(UTC))
    db.commit()
    return goal_id


def delete_goal(db: Session, goal_id: str) -> bool:
    row = db.get(SellerGoal, goal_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def _clean_key(item_key: str) -> str:
    cleaned_key = (item_key or "").strip()
    if not cleaned_key or len(cleaned_key) > 200:
        raise ValueError("Invalid attention item key.")
    return cleaned_key


def _save_hide(db: Session, *, item_key: str, kind: str, values: dict[str, Any]) -> None:
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    values = {"kind": ((kind or "").strip() or "general")[:40], **values}
    statement = insert(AttentionDismissal).values(
        user_id=getattr(db, "user_id", LOCAL_USER_ID), item_key=item_key, **values,
    )
    db.execute(statement.on_conflict_do_update(
        index_elements=[AttentionDismissal.user_id, AttentionDismissal.item_key], set_=values,
    ))


def dismiss_attention_item(
    db: Session,
    *,
    item_key: str,
    kind: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Snooze: hide the item for DISMISS_TTL_DAYS, then show it again if it still applies."""
    cleaned_key = _clean_key(item_key)
    clock = _utc(now) or datetime.now(UTC)
    dismissed_at = _naive_utc(clock)
    expires_at = _naive_utc(clock + timedelta(days=DISMISS_TTL_DAYS))
    _save_hide(db, item_key=cleaned_key, kind=kind, values={
        "dismissed_at": dismissed_at, "expires_at": expires_at, "fingerprint": None,
    })
    db.commit()
    return {
        "item_key": cleaned_key,
        "dismissed_at": _iso(dismissed_at),
        "expires_at": _iso(expires_at),
        "reappears_in_days": DISMISS_TTL_DAYS,
    }


def resolve_attention_item(
    db: Session,
    *,
    item_key: str,
    kind: str,
    fingerprint: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve: hide the item until what it reports changes.

    A duplicate pair is recorded as "not the same" and never flagged again;
    either listing can still be flagged against another one. Every other item
    stays hidden only while its fingerprint matches, so a new sale, failure or
    expiry shows again. Changes no listing and nothing on a marketplace.
    """
    from anteroom.services import similar_items

    cleaned_key = _clean_key(item_key)
    clock = _utc(now) or datetime.now(UTC)
    resolved_at = _naive_utc(clock)
    pair = _duplicate_pair(cleaned_key)
    if pair is not None:
        similar_items.dismiss(db, *pair)
        # Clear a snooze so the pair is listed once, as resolved.
        db.query(AttentionDismissal).filter(AttentionDismissal.item_key == cleaned_key).delete()
        db.commit()
        return {"item_key": cleaned_key, "kind": _DUPLICATE_KIND, "resolved_at": _iso(resolved_at)}
    cleaned_fingerprint = (fingerprint or "").strip()
    if not cleaned_fingerprint or len(cleaned_fingerprint) > 64:
        raise ValueError("Invalid attention item fingerprint.")
    _save_hide(db, item_key=cleaned_key, kind=kind, values={
        "dismissed_at": resolved_at, "expires_at": None, "fingerprint": cleaned_fingerprint,
    })
    db.commit()
    return {"item_key": cleaned_key, "kind": ((kind or "").strip() or "general")[:40], "resolved_at": _iso(resolved_at)}


def attention_items(db: Session, *, now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """Every Needs Attention item that applies right now, hidden or not, by key."""
    clock = _utc(now) or datetime.now(UTC)
    snoozed, _resolved = _hidden_rows(db, clock)
    return {
        item["key"]: item
        for item in _collect_attention_items(db, now_utc=clock, dismissed_keys=set(snoozed))
    }


def restore_attention_item(db: Session, *, item_key: str) -> bool:
    """Bring a snoozed or resolved item back. A resolved duplicate pair is
    suggested again in Similar items too; a merge is never undone here."""
    from anteroom.models.similar_item import SimilarItemReview

    cleaned_key = (item_key or "").strip()
    if not cleaned_key:
        return False
    restored = db.query(AttentionDismissal).filter(AttentionDismissal.item_key == cleaned_key).delete() > 0
    pair = _duplicate_pair(cleaned_key)
    if pair is not None:
        first, second = sorted(pair)
        restored = db.query(SimilarItemReview).filter(
            SimilarItemReview.first_id == first,
            SimilarItemReview.second_id == second,
            SimilarItemReview.decision == "dismissed",
        ).delete() > 0 or restored
    db.commit()
    return restored


def dismiss_attention_items(
    db: Session,
    items: Sequence[tuple[str, str]],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Batch-snooze Needs Attention items in a single upsert and commit."""
    clock = _utc(now) or datetime.now(UTC)
    dismissed_at = _naive_utc(clock)
    expires_at = _naive_utc(clock + timedelta(days=DISMISS_TTL_DAYS))
    user_id = getattr(db, "user_id", LOCAL_USER_ID)

    rows_by_key: dict[str, dict[str, Any]] = {}
    for item_key, kind in items:
        cleaned_key = _clean_key(item_key)
        rows_by_key[cleaned_key] = {
            "user_id": user_id,
            "item_key": cleaned_key,
            "kind": ((kind or "").strip() or "general")[:40],
            "dismissed_at": dismissed_at,
            "expires_at": expires_at,
            "fingerprint": None,
        }
    if not rows_by_key:
        return []

    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    statement = insert(AttentionDismissal).values(list(rows_by_key.values()))
    db.execute(statement.on_conflict_do_update(
        index_elements=[AttentionDismissal.user_id, AttentionDismissal.item_key],
        set_={
            "kind": statement.excluded.kind,
            "dismissed_at": statement.excluded.dismissed_at,
            "expires_at": statement.excluded.expires_at,
            "fingerprint": statement.excluded.fingerprint,
        },
    ))
    db.commit()
    return [
        {
            "item_key": cleaned_key,
            "dismissed_at": _iso(dismissed_at),
            "expires_at": _iso(expires_at),
            "reappears_in_days": DISMISS_TTL_DAYS,
        }
        for cleaned_key in rows_by_key
    ]


def resolve_attention_items(
    db: Session,
    items: Sequence[tuple[str, str, str]],
    *,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Batch-resolve Needs Attention items in O(1) queries and a single commit.

    Duplicate pairs whose conversations are missing or already merged are routed
    to ``not_found`` without aborting sibling keys. Exact input ordering is
    preserved for both ``resolved`` and ``not_found``.
    """
    from anteroom.models.similar_item import SimilarItemReview

    if not items:
        return [], []

    clock = _utc(now) or datetime.now(UTC)
    resolved_at = _naive_utc(clock)
    user_id = getattr(db, "user_id", LOCAL_USER_ID)

    ordered_entries: list[tuple[str, tuple[str, str] | None]] = []
    seen_keys: set[str] = set()
    non_dup_rows: dict[str, dict[str, Any]] = {}
    dup_conv_ids: set[str] = set()
    dup_pairs: list[tuple[str, str]] = []

    for item_key, kind, fingerprint in items:
        cleaned_key = _clean_key(item_key)
        pair = _duplicate_pair(cleaned_key)
        if pair is not None:
            first, second = sorted(pair)
            sorted_pair = (first, second)
            dup_conv_ids.add(first)
            dup_conv_ids.add(second)
            dup_pairs.append(sorted_pair)
            if cleaned_key not in seen_keys:
                seen_keys.add(cleaned_key)
                ordered_entries.append((cleaned_key, sorted_pair))
        else:
            cleaned_fingerprint = (fingerprint or "").strip()
            if not cleaned_fingerprint or len(cleaned_fingerprint) > 64:
                raise ValueError("Invalid attention item fingerprint.")
            non_dup_rows[cleaned_key] = {
                "user_id": user_id,
                "item_key": cleaned_key,
                "kind": ((kind or "").strip() or "general")[:40],
                "dismissed_at": resolved_at,
                "expires_at": None,
                "fingerprint": cleaned_fingerprint,
            }
            if cleaned_key not in seen_keys:
                seen_keys.add(cleaned_key)
                ordered_entries.append((cleaned_key, None))

    valid_dup_pairs: set[tuple[str, str]] = set()
    if dup_pairs:
        unique_dup_pairs = list(dict.fromkeys(dup_pairs))
        existing_conv_ids = set(
            db.scalars(select(Conversation.id).where(Conversation.id.in_(dup_conv_ids))).all()
        )
        existing_reviews = {
            (row.first_id, row.second_id): row
            for row in db.scalars(
                select(SimilarItemReview).where(
                    tuple_(SimilarItemReview.first_id, SimilarItemReview.second_id).in_(unique_dup_pairs)
                )
            ).all()
        }
        for first, second in unique_dup_pairs:
            if first == second or first not in existing_conv_ids or second not in existing_conv_ids:
                continue
            existing = existing_reviews.get((first, second))
            if existing is not None and existing.decision == "merged":
                continue
            valid_dup_pairs.add((first, second))
            if existing is None:
                db.add(SimilarItemReview(first_id=first, second_id=second, decision="dismissed", kept_id=None))
            else:
                existing.decision = "dismissed"
                existing.kept_id = None

        resolved_dup_keys = [
            cleaned_key
            for cleaned_key, sorted_pair in ordered_entries
            if sorted_pair is not None and sorted_pair in valid_dup_pairs
        ]
        if resolved_dup_keys:
            db.execute(delete(AttentionDismissal).where(AttentionDismissal.item_key.in_(resolved_dup_keys)))

    if non_dup_rows:
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        statement = insert(AttentionDismissal).values(list(non_dup_rows.values()))
        db.execute(statement.on_conflict_do_update(
            index_elements=[AttentionDismissal.user_id, AttentionDismissal.item_key],
            set_={
                "kind": statement.excluded.kind,
                "dismissed_at": statement.excluded.dismissed_at,
                "expires_at": statement.excluded.expires_at,
                "fingerprint": statement.excluded.fingerprint,
            },
        ))

    if non_dup_rows or valid_dup_pairs:
        db.commit()

    resolved: list[dict[str, Any]] = []
    not_found: list[str] = []
    resolved_iso = _iso(resolved_at)
    for cleaned_key, sorted_pair in ordered_entries:
        if sorted_pair is not None:
            if sorted_pair in valid_dup_pairs:
                resolved.append({"item_key": cleaned_key, "kind": _DUPLICATE_KIND, "resolved_at": resolved_iso})
            else:
                not_found.append(cleaned_key)
        else:
            resolved.append({
                "item_key": cleaned_key,
                "kind": non_dup_rows[cleaned_key]["kind"],
                "resolved_at": resolved_iso,
            })
    return resolved, not_found


def restore_attention_items(db: Session, item_keys: Sequence[str]) -> tuple[list[str], list[str]]:
    """Batch-restore snoozed or resolved Needs Attention items in 1-2 queries and at most 1 commit."""
    from anteroom.models.similar_item import SimilarItemReview

    if not item_keys:
        return [], []

    cleaned_list = [(raw or "").strip() for raw in item_keys]
    unique_keys = list(dict.fromkeys(key for key in cleaned_list if key))
    if not unique_keys:
        return [], list(item_keys)

    deleted_keys = set(
        db.scalars(
            delete(AttentionDismissal)
            .where(AttentionDismissal.item_key.in_(unique_keys))
            .returning(AttentionDismissal.item_key)
        ).all()
    )

    dup_pairs = list(dict.fromkeys(
        (min(pair[0], pair[1]), max(pair[0], pair[1]))
        for key in unique_keys
        if (pair := _duplicate_pair(key)) is not None
    ))
    deleted_pairs: set[tuple[str, str]] = set()
    if dup_pairs:
        deleted_pairs = {
            (row[0], row[1])
            for row in db.execute(
                delete(SimilarItemReview)
                .where(
                    SimilarItemReview.decision == "dismissed",
                    tuple_(SimilarItemReview.first_id, SimilarItemReview.second_id).in_(dup_pairs),
                )
                .returning(SimilarItemReview.first_id, SimilarItemReview.second_id)
            ).all()
        }

    restored: list[str] = []
    not_hidden: list[str] = []
    for raw_key, cleaned_key in zip(item_keys, cleaned_list, strict=True):
        if not cleaned_key:
            not_hidden.append(raw_key)
            continue
        key_deleted = cleaned_key in deleted_keys
        deleted_keys.discard(cleaned_key)
        pair = _duplicate_pair(cleaned_key)
        pair_deleted = False
        if pair is not None:
            sorted_pair = (min(pair[0], pair[1]), max(pair[0], pair[1]))
            pair_deleted = sorted_pair in deleted_pairs
            deleted_pairs.discard(sorted_pair)
        if key_deleted or pair_deleted:
            restored.append(cleaned_key)
        else:
            not_hidden.append(cleaned_key)

    if restored:
        db.commit()
    return restored, not_hidden
