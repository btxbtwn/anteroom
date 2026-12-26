"""Seller opt-in scheduled draft publishing (OFF by default).

Approved by the seller on 2026-11-22 (see AGENTS.md Invariant):
- A validated draft marked "Ready to list" can be scheduled for a specific
  future UTC time on explicitly named marketplace(s), with ``confirm=True``
  recorded at schedule time and re-checked before execution.
- Editing a scheduled draft automatically unschedules it so stale unreviewed
  changes are never published.
- No code path publishes everywhere by default, on a retry, or without a
  recorded confirmation matching the current revision.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import logging
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from anteroom.database import in_worker_session
from anteroom.models.automation import DraftScheduleCadence, ScheduledPublishLog
from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation, Message, Photo, new_id
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_values import ValidationResult
from anteroom.models.listing_video import ListingVideo
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.services import clock, process_handoff
from anteroom.services.cadence_schedule import (
    DEFAULT_CADENCE_WEEKDAYS,
    DEFAULT_CADENCE_WINDOW_END,
    DEFAULT_CADENCE_WINDOW_START,
    CadenceWindowConfig as _CadenceConfig,
    allocate_cadence_slots,
    local_date as _local_date,
    local_day_bounds_utc,
    lock_seller_cadence,
    normalize_cadence_weekdays,
    resolve_safe_timezone,
    upsert_cadence_row as _upsert_singleton_cadence,
    validate_cadence_window,
    validate_timezone as _shared_validate_timezone,
)
from anteroom.services.marketplace_delist import MARKETPLACES
from anteroom.services.validation import validate_listing
from anteroom.services.vendoo_import import parse_notes

log = logging.getLogger("anteroom.draft_scheduling")

SCHEDULABLE_MARKETPLACES = MARKETPLACES
_MARKET_NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}
MAX_BULK_SCHEDULE = 100
ABANDONED_PUBLISH_GRACE = timedelta(minutes=15)
LIVE_PUBLISH_STATES = frozenset({"published", "pending_review"})
UNRESOLVED_FAILURE_STATUSES = frozenset({"failed", "needs_review"})
SCHEDULE_MODES = frozenset({"specific", "cadence"})
DEFAULT_CADENCE_DAILY_LIMIT = 5
MAX_HOLD_REASON = 120
_active_claim: ContextVar[dict[str, Any] | None] = ContextVar("scheduled_publish_claim", default=None)


def _validate_timezone(tz_name: str | None) -> tuple[str, ZoneInfo]:
    return _shared_validate_timezone(tz_name, SchedulePublishError)


def _validate_cadence_fields(
    *,
    daily_limit: int,
    window_start: str,
    window_end: str,
    weekdays: list[int] | tuple[int, ...],
    timezone: str,
    start_next_day: bool,
) -> _CadenceConfig:
    if isinstance(daily_limit, bool) or not isinstance(daily_limit, int) or not (1 <= daily_limit <= MAX_BULK_SCHEDULE):
        raise SchedulePublishError(f"Drafts per day must be between 1 and {MAX_BULK_SCHEDULE}.")
    start_str, end_str, days, tz_name = validate_cadence_window(
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=timezone,
        empty_days_message="Choose at least one active day for the publishing cadence.",
        err_cls=SchedulePublishError,
    )
    return _CadenceConfig(
        daily_limit=daily_limit,
        window_start=start_str,
        window_end=end_str,
        weekdays=days,
        timezone=tz_name,
        start_next_day=bool(start_next_day),
        configured=True,
    )


def _effective_cadence(db: Session, *, fallback_timezone: str | None = None) -> _CadenceConfig:
    row = db.query(DraftScheduleCadence).first()
    if row is None:
        return _CadenceConfig(
            daily_limit=DEFAULT_CADENCE_DAILY_LIMIT,
            window_start=DEFAULT_CADENCE_WINDOW_START,
            window_end=DEFAULT_CADENCE_WINDOW_END,
            weekdays=DEFAULT_CADENCE_WEEKDAYS,
            timezone=resolve_safe_timezone(fallback_timezone),
            start_next_day=True,
            configured=False,
        )
    return _CadenceConfig(
        daily_limit=max(1, min(int(row.daily_limit or DEFAULT_CADENCE_DAILY_LIMIT), MAX_BULK_SCHEDULE)),
        window_start=row.window_start or DEFAULT_CADENCE_WINDOW_START,
        window_end=row.window_end or DEFAULT_CADENCE_WINDOW_END,
        weekdays=normalize_cadence_weekdays(row.weekdays, DEFAULT_CADENCE_WEEKDAYS),
        timezone=resolve_safe_timezone(row.timezone),
        start_next_day=bool(row.start_next_day),
        configured=True,
    )


def _published_today_count(db: Session, today_local: date, tz: ZoneInfo) -> int:
    day_start_utc, day_end_utc = local_day_bounds_utc(today_local, tz)
    return (
        db.query(ScheduledPublishLog.id)
        .filter(
            ScheduledPublishLog.status == "published",
            ScheduledPublishLog.scheduled_for >= day_start_utc,
            ScheduledPublishLog.scheduled_for < day_end_utc,
        )
        .count()
    )


def _allocate_slots(
    cfg: _CadenceConfig,
    *,
    count: int,
    moment: datetime,
    occupied_by_day: dict[date, list[datetime]],
    published_today: int,
) -> list[datetime]:
    return allocate_cadence_slots(
        cfg,
        daily_limit=cfg.daily_limit,
        count=count,
        moment=moment,
        occupied_by_day=occupied_by_day,
        done_today=published_today,
        err_cls=SchedulePublishError,
        horizon_error="Could not find open cadence slots within the scheduling horizon.",
    )


def _occupied_by_day(
    db: Session,
    tz: ZoneInfo,
    *,
    exclude_ids: set[str] | None = None,
) -> dict[date, list[datetime]]:
    query = db.query(Listing.conversation_id, Listing.scheduled_publish_at).filter(
        Listing.scheduled_status.in_(("scheduled", "publishing")),
        Listing.scheduled_publish_at.isnot(None),
    )
    occupied: dict[date, list[datetime]] = {}
    excluded = exclude_ids or set()
    for conv_id, when in query.all():
        if conv_id in excluded or when is None:
            continue
        day = _local_date(when, tz)
        occupied.setdefault(day, []).append(when)
    return occupied


def _cadence_view(
    db: Session,
    cfg: _CadenceConfig,
    *,
    moment: datetime,
    preview_count: int = 5,
    reflowed_count: int | None = None,
) -> dict[str, Any]:
    _, tz = _validate_timezone(cfg.timezone)
    today_local = _local_date(moment, tz)
    occupied = _occupied_by_day(db, tz)
    published_today = 0 if cfg.start_next_day else _published_today_count(db, today_local, tz)
    next_slots = _allocate_slots(
        cfg,
        count=max(1, min(preview_count, cfg.daily_limit, 20)),
        moment=moment,
        occupied_by_day=occupied,
        published_today=published_today,
    )
    cadence_count = (
        db.query(Listing.conversation_id)
        .filter(Listing.scheduled_status == "scheduled", Listing.scheduled_mode == "cadence")
        .count()
    )
    payload: dict[str, Any] = {
        "configured": cfg.configured,
        "daily_limit": cfg.daily_limit,
        "window_start": cfg.window_start,
        "window_end": cfg.window_end,
        "weekdays": list(cfg.weekdays),
        "timezone": cfg.timezone,
        "start_next_day": cfg.start_next_day,
        "next_slots": [_iso(slot) for slot in next_slots],
        "cadence_count": cadence_count,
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
    moment = _as_naive_utc(now) if now is not None else _now()
    cfg = _effective_cadence(db, fallback_timezone=timezone)
    return _cadence_view(db, cfg, moment=moment, preview_count=preview_count)


def _upsert_cadence_row(db: Session, cfg: _CadenceConfig, moment: datetime) -> DraftScheduleCadence:
    return _upsert_singleton_cadence(
        db,
        DraftScheduleCadence,
        {
            "daily_limit": cfg.daily_limit,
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
    daily_limit: int,
    window_start: str,
    window_end: str,
    weekdays: list[int],
    timezone: str,
    start_next_day: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    moment = _as_naive_utc(now) if now is not None else _now()
    cfg = _validate_cadence_fields(
        daily_limit=daily_limit,
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=timezone,
        start_next_day=start_next_day,
    )
    _upsert_cadence_row(db, cfg, moment)
    moved = reflow_cadence(db, now=moment, commit=False)
    db.commit()
    return _cadence_view(db, cfg, moment=moment, reflowed_count=moved)


def reflow_cadence(
    db: Session,
    *,
    now: datetime | None = None,
    commit: bool = False,
) -> int:
    """Recompute publish times for active cadence drafts so freed or added slots auto-adjust.

    Individually pinned drafts keep their chosen times and count toward each day's daily cap.
    Already-due drafts (``<= now``) and drafts already scheduled for today when
    ``start_next_day`` is enabled stay untouched so today's queue is never pushed backward.

    Callers have usually already written their own listing row, so two reflows for one
    seller must never wait on each other's rows (that deadlocks on Postgres). Reflows are
    serialized per seller on a transaction lock, and the scan skips rows another
    transaction holds: those keep their committed slot, and a transaction that changes
    a cadence row reflows again after this one commits, seeing the result.
    """
    lock_seller_cadence(db, "anteroom-schedule-cadence")
    cadence_rows = (
        db.query(Listing)
        .filter(Listing.scheduled_status == "scheduled", Listing.scheduled_mode == "cadence")
        .with_for_update(skip_locked=True)
        .all()
    )
    if not cadence_rows:
        return 0
    moment = _as_naive_utc(now) if now is not None else _now()
    cfg = _effective_cadence(db)
    _, tz = _validate_timezone(cfg.timezone)
    today_local = _local_date(moment, tz)

    reflowable: list[Listing] = []
    for row in cadence_rows:
        when = row.scheduled_publish_at
        if when is not None and (when <= moment or (cfg.start_next_day and _local_date(when, tz) <= today_local)):
            continue
        reflowable.append(row)

    reflowable.sort(
        key=lambda r: (
            r.scheduled_queue_position is None,
            r.scheduled_queue_position or 0,
            r.scheduled_confirmed_at or datetime.max,
            r.conversation_id,
        )
    )

    moved = 0
    if reflowable:
        reflowable_ids = {row.conversation_id for row in reflowable}
        occupied = _occupied_by_day(db, tz, exclude_ids=reflowable_ids)
        published_today = 0 if cfg.start_next_day else _published_today_count(db, today_local, tz)
        slots = _allocate_slots(
            cfg,
            count=len(reflowable),
            moment=moment,
            occupied_by_day=occupied,
            published_today=published_today,
        )
        for row, slot in zip(reflowable, slots, strict=True):
            previous = row.scheduled_publish_at
            if previous != slot:
                if previous is not None:
                    moved += 1
                row.scheduled_publish_at = slot
                row.updated_at = moment

    ordered = sorted(
        cadence_rows,
        key=lambda r: (r.scheduled_publish_at or datetime.max, r.conversation_id),
    )
    for idx, row in enumerate(ordered, start=1):
        if row.scheduled_queue_position != idx:
            row.scheduled_queue_position = idx

    db.flush()
    if commit:
        db.commit()
    return moved


class SchedulePublishError(ValueError):
    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def scheduled_requester() -> str | None:
    """The MCP agent that scheduled the publish running now (``requested_by``), if one did."""
    return (_active_claim.get() or {}).get("requested_by")


def scheduled_ebay_ad_rate() -> str | None:
    return (_active_claim.get() or {}).get("confirmed_ebay_ad_rate")


def scheduled_confirmed_at() -> object | None:
    """The seller's recorded confirmation timestamp for the scheduled publish running now."""
    return (_active_claim.get() or {}).get("scheduled_confirmed_at")


def _confirmed_ebay_rate(snapshot: dict, markets: list[str], rate: str | None) -> str | None:
    if "ebay" not in markets:
        return None
    from anteroom.services.ebay_listing_promotion import confirmed_selection
    from anteroom.services.listing_result import ListingProblem

    try:
        selected = confirmed_selection(snapshot, rate)
    except ListingProblem as exc:
        raise SchedulePublishError(str(exc), 409) from exc
    return format(selected[1].normalize(), "f") if selected else None


def _now() -> datetime:
    return clock.naive_utc_now()


def _as_naive_utc(value: datetime | str) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise SchedulePublishError("Enter a valid ISO date and time to schedule publishing.") from exc
    else:
        parsed = value
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _normalize_marketplaces(marketplaces: list[str] | None) -> list[str]:
    if not marketplaces:
        raise SchedulePublishError("Choose at least one marketplace. Scheduled publishing never publishes everywhere by default.")
    seen: list[str] = []
    for raw in marketplaces:
        name = str(raw or "").strip().lower()
        if name not in SCHEDULABLE_MARKETPLACES:
            raise SchedulePublishError(f"Unsupported marketplace: {raw}")
        if name not in seen:
            seen.append(name)
    return seen


def _as_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
    except (ValueError, TypeError):
        return None


def revision_quantity(revision: ListingRevision) -> int | None:
    from anteroom.services.ebay_variations import total_quantity

    if not isinstance(revision.listing_json, dict):
        return None
    var_total = total_quantity(revision.listing_json)
    if isinstance(var_total, int) and var_total >= 0:
        return var_total
    raw = revision.listing_json.get("quantity")
    if type(raw) is int and raw >= 0:
        return raw
    return None


def _quantity_baseline(db: Session, conv_id: str) -> tuple[int | None, datetime | None, bool]:
    """Return ``(available_qty, baseline_at, from_quantity_sync)`` for the current listing.

    Walks past private ``native_schema`` saves and non-quantity edits to the revision
    that established the current quantity (or a ``sale_quantity_sync`` revision).
    For an initial revision (``parent_revision_id is None``), ``baseline_at`` is ``None``
    so all paid sales count against that starting quantity. For a subsequent
    quantity-changing revision (seller restock or ``sale_quantity_sync``), ``baseline_at``
    is that revision's creation time because its quantity already reflects prior sales.
    """
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).first()
    if listing is None or not listing.current_revision_id:
        return None, None, False
    revision = db.get(ListingRevision, listing.current_revision_id)
    seen: set[str] = set()
    while (
        revision is not None
        and revision.source == "native_schema"
        and revision.parent_revision_id
        and revision.parent_revision_id not in seen
    ):
        seen.add(revision.id)
        parent = db.get(ListingRevision, revision.parent_revision_id)
        if parent is None:
            break
        revision = parent
    if revision is None or not isinstance(revision.listing_json, dict):
        return None, None, False
    qty = revision_quantity(revision)
    effective_qty = qty if qty is not None else 1
    while (
        revision.source != "sale_quantity_sync"
        and revision.parent_revision_id
        and revision.parent_revision_id not in seen
    ):
        parent = db.get(ListingRevision, revision.parent_revision_id)
        if parent is None:
            break
        parent_qty = revision_quantity(parent)
        if (parent_qty if parent_qty is not None else 1) != effective_qty:
            break
        seen.add(revision.id)
        revision = parent
    baseline_at = _as_utc(revision.created_at) if revision.parent_revision_id is not None else None
    return qty, baseline_at, revision.source == "sale_quantity_sync"


def _sale_timestamp(sale: MarketplaceSale) -> datetime | None:
    stamps = [t for t in (_as_utc(sale.received_at), _as_utc(sale.order_observed_at)) if t is not None]
    return max(stamps) if stamps else None


def _is_sold_or_has_sale(db: Session, conv: Conversation | None) -> bool:
    """Return True if the item is marked sold or its stock is exhausted by sales.

    Multi-quantity items with stock still remaining stay schedulable/publishable:
    - A marketplace stock observation of ``remaining > 0`` suppresses the cumulative
      check only when it is at or after its own marketplace's paid sales and either
      no other marketplace has paid sales, or a ``sale_quantity_sync`` revision made
      after those sales already pushed them into that marketplace's quantity.
    - Otherwise, paid sales occurring at or after the current quantity revision's
      baseline (or all paid sales for an initial revision) are compared against the
      revision's declared available quantity so neither cross-marketplace sales nor
      seller restocks / ``sale_quantity_sync`` updates are misclassified.
    """
    if conv is None:
        return False
    if conv.status == "sold":
        return True
    marks = parse_notes(conv.notes).get("marketplaceMarks")
    if isinstance(marks, dict) and any(
        isinstance(entry, dict) and entry.get("state") == "sold"
        for entry in marks.values()
    ):
        return True
    declared_qty, baseline_at, from_quantity_sync = _quantity_baseline(db, conv.id)
    if declared_qty == 0:
        return True
    sales = (
        db.query(MarketplaceSale)
        .filter(
            MarketplaceSale.conversation_id == conv.id,
            MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending")),
        )
        .all()
    )
    if not sales:
        return False

    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.sale_inventory import stock_after_sale

    paid_sales = [sale for sale in sales if sale.order_status in PAID_STATUSES]
    ml_repo = MarketplaceListingRepo(db)

    checked_pairs: set[tuple[str, str | None]] = set()
    has_fresh_remaining = False
    for sale in paid_sales:
        pair = (sale.marketplace, sale.listing_id)
        if pair in checked_pairs:
            continue
        checked_pairs.add(pair)
        stock = stock_after_sale(db, conv.id, sale.marketplace, sale.listing_id)
        record = ml_repo.get(conv.id, sale.marketplace) or {}
        observed = record.get("inventory_observation") or {}
        obs_matches = isinstance(observed, dict) and observed.get("listing_id") == sale.listing_id
        obs_checked = _as_utc(observed.get("checked_at")) if obs_matches else None

        if stock["status"] == "sold_out":
            if obs_checked is not None:
                if baseline_at is None or obs_checked >= baseline_at:
                    return True
            elif baseline_at is None and (declared_qty is None or declared_qty <= 1):
                return True
        if stock["status"] == "remaining" and isinstance(stock.get("remaining"), int) and stock["remaining"] > 0:
            if obs_checked is not None:
                other_sales = [s for s in paid_sales if s.marketplace != sale.marketplace]
                other_stamps = [t for s in other_sales if (t := _sale_timestamp(s)) is not None]
                same_stamps = [
                    t for s in paid_sales if s.marketplace == sale.marketplace and (t := _sale_timestamp(s)) is not None
                ]
                same_ok = not same_stamps or obs_checked >= max(same_stamps)
                # One marketplace's stock only reflects other marketplaces' sales once a
                # quantity sync (Auto-adjust quantity) has run after them; otherwise the
                # cumulative check below decides.
                other_ok = not other_sales or (
                    from_quantity_sync
                    and baseline_at is not None
                    and len(other_stamps) == len(other_sales)
                    and max(other_stamps) <= baseline_at
                    and obs_checked > max(other_stamps)
                )
                if same_ok and other_ok:
                    has_fresh_remaining = True

    if has_fresh_remaining:
        return False

    unaccounted_paid = sum(
        sale.quantity if type(sale.quantity) is int and sale.quantity > 0 else 1
        for sale in paid_sales
        if baseline_at is None or (sale_ts := _sale_timestamp(sale)) is None or sale_ts >= baseline_at
    )
    if declared_qty is None:
        return True
    if declared_qty <= 1:
        unaccounted_blocking = sum(
            sale.quantity if type(sale.quantity) is int and sale.quantity > 0 else 1
            for sale in sales
            if baseline_at is None or (sale_ts := _sale_timestamp(sale)) is None or sale_ts >= baseline_at
        )
        return unaccounted_blocking >= 1
    return unaccounted_paid >= declared_qty


is_sold_or_has_sale = _is_sold_or_has_sale


def _schedule_content_digest(
    db: Session,
    conv_id: str,
    markets: list[str],
    *,
    rules: dict | None = None,
    use_given_rules: bool = False,
    photos: list[Photo] | None = None,
    videos: list[ListingVideo] | None = None,
) -> tuple[str, dict | None]:
    """Hash photos, videos, and active pricing rules so unreviewed changes never publish."""
    from anteroom.services.pricing_rules import active_rules

    current_rules = rules if use_given_rules else active_rules()
    if photos is None:
        photos = _schedule_photos(db, conv_id)
    if videos is None:
        videos = _schedule_videos(db, conv_id)
    payload = {
        "markets": sorted(markets),
        "photos": [
            (p.id, p.marketplace, p.display_order, p.stored_filename, p.checksum, p.size_bytes, p.edits)
            for p in photos
        ],
        "videos": [
            (v.id, v.checksum, v.stored_filename)
            for v in videos
        ],
        "pricing_rules": current_rules,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    return digest, current_rules


def _schedule_photos(db: Session, conv_id: str) -> list[Photo]:
    return (
        db.query(Photo).filter(Photo.conversation_id == conv_id)
        .order_by(Photo.display_order, Photo.created_at, Photo.id).all()
    )


def _schedule_videos(db: Session, conv_id: str) -> list[ListingVideo]:
    return (
        db.query(ListingVideo).filter(ListingVideo.conversation_id == conv_id)
        .order_by(ListingVideo.id).all()
    )


def verified_scheduled_media(
    db: Session, conv_id: str, marketplace: str,
) -> tuple[list[Photo], list[ListingVideo]] | None:
    """Verify the exact media rows native preflight will use for this claim."""
    entry = _active_claim.get()
    if entry is None or entry["conversation_id"] != conv_id:
        return None
    reason = "Scheduled draft changed after confirmation; review and reschedule before publishing."
    # Serialize verification with settlement and schedule changes for this draft.
    listing = db.get(Listing, conv_id, with_for_update=True, populate_existing=True)
    allowed_markets = entry.get("dispatch_marketplaces") or entry["marketplaces"]
    if (
        listing is None or listing.scheduled_status != "publishing"
        or listing.scheduled_revision_id != entry["revision_id"]
        or listing.current_revision_id != entry["revision_id"]
        or listing.scheduled_publish_at != entry["scheduled_for"]
        or listing.scheduled_confirmed_at != entry["scheduled_confirmed_at"]
        or listing.scheduled_ebay_ad_rate != entry.get("confirmed_ebay_ad_rate")
        or marketplace not in entry["marketplaces"]
        or marketplace not in allowed_markets
    ):
        raise SchedulePublishError(reason, 409)
    photos, videos = _schedule_photos(db, conv_id), _schedule_videos(db, conv_id)
    digest, _ = _schedule_content_digest(
        db, conv_id, entry["marketplaces"], rules=entry["pricing_rules"], use_given_rules=True,
        photos=photos, videos=videos,
    )
    if digest != entry["content_digest"] or digest != listing.scheduled_content_digest:
        _clear_schedule(db, listing, reason=reason)
        db.commit()
        raise SchedulePublishError(reason, 409)
    return photos, videos


def check_revision(
    db: Session,
    conv_id: str,
    listing_json: dict,
    *,
    marketplaces: list[str] | None = None,
) -> ValidationResult:
    """The check a saved version must pass to be scheduled or marked Ready to list.

    get_listing reports this same check, saved marketplace forms included, so a
    draft it calls valid is never refused here for the same revision.
    """
    from anteroom.services.photo_roles import roles_for_conversation

    photos = (db.query(Photo).filter(Photo.conversation_id == conv_id, Photo.marketplace.is_(None))
              .order_by(Photo.display_order).all())
    return validate_listing(
        copy.deepcopy(listing_json),
        len(photos),
        require_photos=True,
        selected_marketplaces=marketplaces,
        photo_roles=roles_for_conversation(db, conv_id, photos),
    )


def _validate_ready(
    db: Session,
    conv_id: str,
    *,
    marketplaces: list[str] | None = None,
) -> tuple[Listing, ListingRevision]:
    conv = db.get(Conversation, conv_id)
    if conv is None:
        raise SchedulePublishError("Listing not found.", 404)
    if _is_sold_or_has_sale(db, conv):
        raise SchedulePublishError("Sold items cannot be scheduled for publishing.", 409)
    from anteroom.services import bundles

    if blocked := bundles.bundle_block(db, conv_id):
        raise SchedulePublishError(blocked, 409)
    for market in marketplaces or ():
        if blocked := bundles.bundle_marketplace_block(db, conv_id, market):
            raise SchedulePublishError(blocked, 409)
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).first()
    if listing is None or not listing.current_revision_id:
        raise SchedulePublishError("Save a complete draft before marking it Ready to list.")
    refuse_held(listing)
    revision = db.get(ListingRevision, listing.current_revision_id)
    if revision is None or not isinstance(revision.listing_json, dict):
        raise SchedulePublishError("Save a complete draft before marking it Ready to list.")
    validation = check_revision(db, conv_id, revision.listing_json, marketplaces=marketplaces)
    if not validation.valid:
        first = validation.errors[0].get("message") if validation.errors and isinstance(validation.errors[0], dict) else "Fix validation errors first."
        raise SchedulePublishError(f"Draft is not valid yet: {first}")
    listing.validation_status = "valid"
    listing.validation_errors = validation.errors + validation.warnings
    return listing, revision


def held_message(reason: str) -> str:
    return f"This draft is on hold: {reason}. Clear the hold before marking it Ready to list or scheduling it."


def refuse_held(listing: Listing | None) -> None:
    """Refuse a draft the seller (or an agent) put on hold, naming why."""
    if listing is not None and listing.draft_hold_reason:
        raise SchedulePublishError(held_message(listing.draft_hold_reason), 409)


def schedule_view(listing: Listing | None, conv: Conversation | None = None) -> dict[str, Any]:
    if listing is None:
        return {
            "conversation_id": conv.id if conv else None,
            "title": conv.title if conv else None,
            "ready_to_list": False,
            "scheduled_publish_at": None,
            "scheduled_marketplaces": [],
            "scheduled_revision_id": None,
            "scheduled_confirmed_at": None,
            "scheduled_status": None,
            "scheduled_error": None,
            "scheduled_mode": None,
            "scheduled_queue_position": None,
            "draft_hold_reason": None,
        }
    mode = listing.scheduled_mode
    if mode is None and listing.scheduled_status == "scheduled" and listing.scheduled_publish_at is not None:
        mode = "specific"
    return {
        "conversation_id": listing.conversation_id,
        "title": conv.title if conv else None,
        "ready_to_list": bool(listing.ready_to_list),
        "scheduled_publish_at": _iso(listing.scheduled_publish_at),
        "scheduled_marketplaces": list(listing.scheduled_marketplaces or []),
        "scheduled_revision_id": listing.scheduled_revision_id,
        "scheduled_confirmed_at": _iso(listing.scheduled_confirmed_at),
        "scheduled_status": listing.scheduled_status,
        "scheduled_error": listing.scheduled_error,
        "scheduled_mode": mode,
        "scheduled_queue_position": listing.scheduled_queue_position if mode == "cadence" else None,
        "draft_hold_reason": listing.draft_hold_reason,
    }


def log_view(row: ScheduledPublishLog, title: str | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "title": title,
        "revision_id": row.revision_id,
        "marketplaces": list(row.marketplaces or []),
        "scheduled_for": _iso(row.scheduled_for),
        "status": row.status,
        "results": row.results,
        "error": row.error,
        "created_at": _iso(row.created_at),
        "finished_at": _iso(row.finished_at),
    }


def set_ready_to_list(db: Session, conv_id: str, ready: bool) -> dict[str, Any]:
    """Toggle Ready to list on a draft. Turning it off also clears any pending schedule."""
    conv = db.get(Conversation, conv_id)
    if conv is None:
        raise SchedulePublishError("Listing not found.", 404)
    if ready:
        listing, _revision = _validate_ready(db, conv_id)
        listing.ready_to_list = True
        if listing.scheduled_status == "published":
            listing.scheduled_status = None
            listing.scheduled_error = None
    else:
        listing = db.query(Listing).filter(Listing.conversation_id == conv_id).with_for_update().first()
        if listing is None:
            return schedule_view(None, conv)
        if listing.scheduled_status == "publishing":
            raise SchedulePublishError("This draft is currently publishing and cannot be turned off yet.", 409)
        if listing.scheduled_status in ("scheduled", *UNRESOLVED_FAILURE_STATUSES):
            if _clear_schedule(db, listing, reason="Unscheduled because Ready to list was turned off."):
                db.flush()
                reflow_cadence(db, commit=False)
        listing.ready_to_list = False
    db.commit()
    db.refresh(listing)
    return schedule_view(listing, conv)


def set_draft_hold(db: Session, conv_id: str, reason: str | None, *, commit: bool = True) -> dict[str, Any]:
    """Put a draft on hold with a short reason, or clear the hold with ``None`` or blank text.

    A held draft cannot be marked Ready to list or scheduled. Holding a scheduled
    draft unschedules it first and turns Ready to list off, so a draft parked for
    missing photos never publishes on its old schedule.
    """
    note = " ".join(str(reason or "").split())
    if len(note) > MAX_HOLD_REASON:
        raise SchedulePublishError(f"Keep the hold reason to {MAX_HOLD_REASON} characters.")
    conv = db.get(Conversation, conv_id)
    if conv is None:
        raise SchedulePublishError("Listing not found.", 404)
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).with_for_update().first()
    if listing is None or (note and not listing.current_revision_id):
        if not note:
            return schedule_view(None, conv)
        raise SchedulePublishError("Save the draft before putting it on hold.", 409)
    if note:
        if listing.scheduled_status == "publishing":
            raise SchedulePublishError("This draft is publishing now and cannot be put on hold.", 409)
        if _clear_schedule(db, listing, reason=f"Unscheduled because the draft was put on hold: {note}."):
            db.flush()
            reflow_cadence(db, commit=False)
        listing.ready_to_list = False
    listing.draft_hold_reason = note or None
    if commit:
        db.commit()
        db.refresh(listing)
    else:
        db.flush()
    return schedule_view(listing, conv)


def _clear_schedule(db: Session, listing: Listing, *, reason: str | None = None) -> bool:
    was_scheduled = listing.scheduled_status == "scheduled" or listing.scheduled_publish_at is not None
    if was_scheduled:
        db.add(ScheduledPublishLog(
            id=new_id(),
            conversation_id=listing.conversation_id,
            revision_id=listing.scheduled_revision_id or listing.current_revision_id,
            marketplaces=list(listing.scheduled_marketplaces or []),
            scheduled_for=listing.scheduled_publish_at or _now(),
            status="unscheduled",
            error=reason,
            created_at=_now(),
            finished_at=_now(),
        ))
    listing.scheduled_publish_at = None
    listing.scheduled_marketplaces = None
    listing.scheduled_revision_id = None
    listing.scheduled_confirmed_at = None
    listing.scheduled_status = None
    listing.scheduled_error = None
    listing.scheduled_content_digest = None
    listing.scheduled_requested_by = None
    listing.scheduled_agent_ref = None
    listing.scheduled_ebay_ad_rate = None
    listing.scheduled_mode = None
    listing.scheduled_queue_position = None
    return was_scheduled


def schedule_draft(
    db: Session,
    conv_id: str,
    *,
    publish_at: datetime | str | None = None,
    marketplaces: list[str],
    confirm: bool,
    now: datetime | None = None,
    requested_by: str | None = None,
    requested_agent_ref: str | None = None,
    confirmed_ebay_ad_rate: str | None = None,
    mode: str = "specific",
    timezone: str | None = None,
) -> dict[str, Any]:
    """Schedule a validated draft for future publishing to named marketplaces.

    ``mode="specific"`` pins the draft to ``publish_at``. ``mode="cadence"`` appends
    the draft to the seller's daily publishing cadence queue and assigns the next open slot.
    ``requested_by`` names the agent the seller allowed to schedule it; the log keeps it.
    """
    if confirm is not True:
        raise SchedulePublishError("Confirm the marketplaces and publish schedule to schedule this draft.")
    if mode not in SCHEDULE_MODES:
        raise SchedulePublishError("Schedule mode must be 'specific' or 'cadence'.")
    markets = _normalize_marketplaces(marketplaces)
    moment = _as_naive_utc(now) if now is not None else _now()
    when: datetime | None = None
    if mode == "specific":
        if publish_at is None:
            raise SchedulePublishError("Choose a future date and time to schedule publishing.")
        when = _as_naive_utc(publish_at)
        if when <= moment:
            raise SchedulePublishError("Choose a future date and time to schedule publishing.")
    listing, revision = _validate_ready(db, conv_id, marketplaces=markets)
    rate = _confirmed_ebay_rate(revision.listing_json, markets, confirmed_ebay_ad_rate)
    if listing.scheduled_status == "publishing":
        raise SchedulePublishError("This draft is currently publishing and cannot be rescheduled yet.", 409)
    conv = db.get(Conversation, conv_id)
    digest, _rules = _schedule_content_digest(db, conv_id, markets)
    listing.ready_to_list = True
    listing.scheduled_marketplaces = markets
    listing.scheduled_revision_id = revision.id
    listing.scheduled_confirmed_at = moment
    listing.scheduled_status = "scheduled"
    listing.scheduled_error = None
    listing.scheduled_content_digest = digest
    listing.scheduled_requested_by = requested_by
    listing.scheduled_agent_ref = requested_agent_ref
    listing.scheduled_ebay_ad_rate = rate

    if mode == "cadence":
        if timezone and db.query(DraftScheduleCadence.id).first() is None:
            tz_name, _ = _validate_timezone(timezone)
            default_cfg = _CadenceConfig(
                daily_limit=DEFAULT_CADENCE_DAILY_LIMIT,
                window_start=DEFAULT_CADENCE_WINDOW_START,
                window_end=DEFAULT_CADENCE_WINDOW_END,
                weekdays=DEFAULT_CADENCE_WEEKDAYS,
                timezone=tz_name,
                start_next_day=True,
                configured=True,
            )
            _upsert_cadence_row(db, default_cfg, moment)
        keep_pos = (
            listing.scheduled_mode == "cadence"
            and listing.scheduled_queue_position is not None
        )
        if not keep_pos:
            max_pos = (
                db.query(func.max(Listing.scheduled_queue_position))
                .filter(Listing.scheduled_status == "scheduled", Listing.scheduled_mode == "cadence")
                .scalar()
                or 0
            )
            listing.scheduled_queue_position = int(max_pos) + 1
        listing.scheduled_mode = "cadence"
        listing.scheduled_publish_at = None
        db.flush()
        reflow_cadence(db, now=moment, commit=False)
        when = listing.scheduled_publish_at
        if when is None:
            raise SchedulePublishError("Could not assign an open cadence slot for this draft.")
    else:
        assert when is not None
        listing.scheduled_mode = "specific"
        listing.scheduled_queue_position = None
        listing.scheduled_publish_at = when
        db.flush()
        reflow_cadence(db, now=moment, commit=False)

    log_results = {
        key: value
        for key, value in {
            "requested_by": requested_by,
            "confirmed_ebay_ad_rate": rate,
            "mode": mode,
        }.items()
        if value is not None
    }
    db.add(ScheduledPublishLog(
        id=new_id(),
        conversation_id=conv_id,
        revision_id=revision.id,
        marketplaces=markets,
        scheduled_for=when,
        status="scheduled",
        results=log_results or None,
        created_at=moment,
    ))
    db.commit()
    db.refresh(listing)
    return schedule_view(listing, conv)


def unschedule_draft(db: Session, conv_id: str, *, reason: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    conv = db.get(Conversation, conv_id)
    if conv is None:
        raise SchedulePublishError("Listing not found.", 404)
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).with_for_update().first()
    if listing is None:
        return schedule_view(None, conv)
    if listing.scheduled_status == "publishing":
        raise SchedulePublishError("This draft is currently publishing and cannot be unscheduled.", 409)
    if _clear_schedule(db, listing, reason=reason or "Unscheduled by seller."):
        db.flush()
        reflow_cadence(db, now=now, commit=False)
    db.commit()
    db.refresh(listing)
    return schedule_view(listing, conv)


def unschedule_on_edit(db: Session, conv_id: str, *, reason: str | None = None) -> bool:
    """Automatically unschedule a pending draft when edited so unreviewed changes never publish.

    Does not commit: participates in the caller's save transaction.
    """
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).with_for_update().first()
    if listing is None or listing.scheduled_status != "scheduled":
        return False
    cleared = _clear_schedule(
        db,
        listing,
        reason=reason or "Draft was edited after scheduling; review your changes and reschedule before publishing.",
    )
    if cleared:
        db.flush()
        reflow_cadence(db, commit=False)
    return cleared


def unschedule_on_sale(db: Session, conv_id: str | None) -> bool:
    """Automatically unschedule a pending draft when the item sells out or is marked sold.

    Acquires a row lock on the Conversation so concurrent native list/save_draft job
    creation serializes with sale recording and observes the committed sale before
    opening a job. Multi-quantity items with stock still remaining stay scheduled.
    Does not commit: participates in the caller's save transaction.
    """
    if not conv_id:
        return False
    if db.scalar(select(Conversation.id).where(Conversation.id == conv_id).with_for_update()) is None:
        return False
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).with_for_update().first()
    if listing is None or listing.scheduled_status != "scheduled":
        return False
    conv = db.get(Conversation, conv_id, populate_existing=True)
    if conv is None or not _is_sold_or_has_sale(db, conv):
        return False
    cleared = _clear_schedule(
        db,
        listing,
        reason="Scheduled publish cancelled because this item already sold.",
    )
    if cleared:
        db.flush()
        reflow_cadence(db, commit=False)
    return cleared


_BULK_CHUNK_SIZE = 400


def _iter_chunks(items: list[str], size: int = _BULK_CHUNK_SIZE):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _is_sold_or_has_sale_preloaded(
    db: Session,
    conv: Conversation,
    listing: Listing | None,
    revision: ListingRevision | None,
    sales: list[MarketplaceSale],
) -> bool:
    if conv.status == "sold":
        return True
    marks = parse_notes(conv.notes).get("marketplaceMarks")
    if isinstance(marks, dict) and any(
        isinstance(entry, dict) and entry.get("state") == "sold"
        for entry in marks.values()
    ):
        return True
    if sales:
        return _is_sold_or_has_sale(db, conv)
    if listing is None or not listing.current_revision_id or revision is None:
        return False
    if revision.source == "native_schema":
        declared_qty, _baseline_at, _from_sync = _quantity_baseline(db, conv.id)
        return declared_qty == 0
    if not isinstance(revision.listing_json, dict):
        return False
    return revision_quantity(revision) == 0


def bulk_schedule(
    db: Session,
    conv_ids: list[str],
    *,
    publish_at: datetime | str | None = None,
    marketplaces: list[str],
    confirm: bool,
    now: datetime | None = None,
    mode: str = "specific",
    timezone: str | None = None,
) -> dict[str, Any]:
    if confirm is not True:
        raise SchedulePublishError("Confirm the marketplaces and publish schedule to schedule drafts.")
    if mode not in SCHEDULE_MODES:
        raise SchedulePublishError("Schedule mode must be 'specific' or 'cadence'.")
    unique_ids = list(dict.fromkeys(str(item) for item in conv_ids if item))[:MAX_BULK_SCHEDULE]
    if not unique_ids:
        raise SchedulePublishError("Select at least one draft to schedule.")

    moment = _as_naive_utc(now) if now is not None else _now()
    when: datetime | None = None
    try:
        markets = _normalize_marketplaces(marketplaces)
        if mode == "specific":
            if publish_at is None:
                raise SchedulePublishError("Choose a future date and time to schedule publishing.")
            when = _as_naive_utc(publish_at)
            if when <= moment:
                raise SchedulePublishError("Choose a future date and time to schedule publishing.")
    except SchedulePublishError as exc:
        return {
            "scheduled": [],
            "failed": [{"conversation_id": cid, "error": exc.detail} for cid in unique_ids],
        }

    from anteroom.services import bundles
    from anteroom.services.photo_roles import roles_for_conversation
    from anteroom.services.pricing_rules import active_rules

    convs_by_id: dict[str, Conversation] = {}
    listings_by_id: dict[str, Listing] = {}
    sales_by_conv: dict[str, list[MarketplaceSale]] = {}
    component_conv_ids: set[str] = set()
    bundle_components_map: dict[str, list[str]] = {}
    all_photos_by_conv: dict[str, list[Photo]] = {}
    system_msgs_by_conv: dict[str, list[Message]] = {}
    videos_by_conv: dict[str, list[ListingVideo]] = {}
    id_set = set(unique_ids)

    for chunk in _iter_chunks(unique_ids):
        for conv in db.query(Conversation).filter(Conversation.id.in_(chunk)).all():
            convs_by_id[conv.id] = conv
        for listing in (
            db.query(Listing)
            .filter(Listing.conversation_id.in_(chunk))
            .order_by(Listing.conversation_id)
            .with_for_update()
            .all()
        ):
            listings_by_id[listing.conversation_id] = listing
        for sale in (
            db.query(MarketplaceSale)
            .filter(
                MarketplaceSale.conversation_id.in_(chunk),
                MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending")),
            )
            .all()
        ):
            if sale.conversation_id is not None:
                sales_by_conv.setdefault(sale.conversation_id, []).append(sale)
        for bundle_id, comp_id in (
            db.query(BundleComponent.bundle_conversation_id, BundleComponent.component_conversation_id)
            .filter(
                or_(
                    BundleComponent.component_conversation_id.in_(chunk),
                    BundleComponent.bundle_conversation_id.in_(chunk),
                )
            )
            .all()
        ):
            if comp_id in id_set:
                component_conv_ids.add(comp_id)
            if bundle_id in id_set:
                bundle_components_map.setdefault(bundle_id, []).append(comp_id)
        for photo in (
            db.query(Photo)
            .filter(Photo.conversation_id.in_(chunk))
            .order_by(Photo.conversation_id, Photo.display_order, Photo.created_at, Photo.id)
            .all()
        ):
            all_photos_by_conv.setdefault(photo.conversation_id, []).append(photo)
        for msg in (
            db.query(Message)
            .filter(Message.conversation_id.in_(chunk), Message.role == "system")
            .order_by(Message.conversation_id, Message.created_at)
            .all()
        ):
            system_msgs_by_conv.setdefault(msg.conversation_id, []).append(msg)
        for video in (
            db.query(ListingVideo)
            .filter(ListingVideo.conversation_id.in_(chunk))
            .order_by(ListingVideo.conversation_id, ListingVideo.id)
            .all()
        ):
            videos_by_conv.setdefault(video.conversation_id, []).append(video)

    # Preload current revisions for all batch listings (and any bundle components not in batch).
    extra_comp_ids = list(
        {
            comp_id
            for comp_ids in bundle_components_map.values()
            for comp_id in comp_ids
            if comp_id not in listings_by_id
        }
    )
    comp_listings_by_id: dict[str, Listing] = dict(listings_by_id)
    for chunk in _iter_chunks(extra_comp_ids):
        for listing in db.query(Listing).filter(Listing.conversation_id.in_(chunk)).all():
            comp_listings_by_id[listing.conversation_id] = listing

    rev_ids = list(
        {
            listing.current_revision_id
            for listing in comp_listings_by_id.values()
            if listing.current_revision_id
        }
    )
    revs_by_id: dict[str, ListingRevision] = {}
    for chunk in _iter_chunks(rev_ids):
        for rev in db.query(ListingRevision).filter(ListingRevision.id.in_(chunk)).all():
            revs_by_id[rev.id] = rev

    current_rules = active_rules()
    staged: list[tuple[str, Conversation, Listing, ListingRevision, ValidationResult, str | None, str]] = []
    failed: list[dict[str, str]] = []

    for conv_id in unique_ids:
        try:
            conv = convs_by_id.get(conv_id)
            if conv is None:
                raise SchedulePublishError("Listing not found.", 404)
            listing = listings_by_id.get(conv_id)
            revision = (
                revs_by_id.get(listing.current_revision_id)
                if listing is not None and listing.current_revision_id
                else None
            )
            if _is_sold_or_has_sale_preloaded(db, conv, listing, revision, sales_by_conv.get(conv_id, [])):
                raise SchedulePublishError("Sold items cannot be scheduled for publishing.", 409)
            if conv_id in component_conv_ids:
                raise SchedulePublishError(
                    "This item is part of a bundle. Unbundle it before listing or selling it separately.",
                    409,
                )
            if conv_id in bundle_components_map:
                comp_jsons: list[dict[str, Any]] = []
                for comp_id in bundle_components_map[conv_id]:
                    comp_listing = comp_listings_by_id.get(comp_id)
                    comp_rev = (
                        revs_by_id.get(comp_listing.current_revision_id)
                        if comp_listing is not None and comp_listing.current_revision_id
                        else None
                    )
                    if comp_rev is not None and isinstance(comp_rev.listing_json, dict):
                        comp_jsons.append(comp_rev.listing_json)
                bundle_json = (
                    revision.listing_json
                    if revision is not None and isinstance(revision.listing_json, dict)
                    else None
                )
                support_map = bundles.evaluate_bundle_marketplace_support(comp_jsons, bundle_json)
                for market in markets:
                    support = support_map.get(market)
                    if support and not support["supported"]:
                        raise SchedulePublishError(
                            support["reason"] or f"{market.title()} does not support this bundle combination.",
                            409,
                        )
            if listing is None or not listing.current_revision_id:
                raise SchedulePublishError("Save a complete draft before marking it Ready to list.")
            refuse_held(listing)
            if revision is None or not isinstance(revision.listing_json, dict):
                raise SchedulePublishError("Save a complete draft before marking it Ready to list.")
            all_photos = all_photos_by_conv.get(conv_id, [])
            item_photos = [p for p in all_photos if p.marketplace is None]
            validation = validate_listing(
                copy.deepcopy(revision.listing_json),
                len(item_photos),
                require_photos=True,
                selected_marketplaces=markets,
                photo_roles=roles_for_conversation(
                    db, conv_id, item_photos, messages=system_msgs_by_conv.get(conv_id, [])
                ),
            )
            if not validation.valid:
                first = (
                    validation.errors[0].get("message")
                    if validation.errors and isinstance(validation.errors[0], dict)
                    else "Fix validation errors first."
                )
                raise SchedulePublishError(f"Draft is not valid yet: {first}")
            rate = _confirmed_ebay_rate(revision.listing_json, markets, None)
            if listing.scheduled_status == "publishing":
                raise SchedulePublishError("This draft is currently publishing and cannot be rescheduled yet.", 409)
            digest, _ = _schedule_content_digest(
                db,
                conv_id,
                markets,
                rules=current_rules,
                use_given_rules=True,
                photos=all_photos,
                videos=videos_by_conv.get(conv_id, []),
            )
            staged.append((conv_id, conv, listing, revision, validation, rate, digest))
        except SchedulePublishError as exc:
            failed.append({"conversation_id": conv_id, "error": exc.detail})

    if not staged:
        return {"scheduled": [], "failed": failed}

    if mode == "cadence":
        if timezone and db.query(DraftScheduleCadence.id).first() is None:
            try:
                tz_name, _ = _validate_timezone(timezone)
            except SchedulePublishError as exc:
                for conv_id, *_ in staged:
                    failed.append({"conversation_id": conv_id, "error": exc.detail})
                return {"scheduled": [], "failed": failed}
            default_cfg = _CadenceConfig(
                daily_limit=DEFAULT_CADENCE_DAILY_LIMIT,
                window_start=DEFAULT_CADENCE_WINDOW_START,
                window_end=DEFAULT_CADENCE_WINDOW_END,
                weekdays=DEFAULT_CADENCE_WEEKDAYS,
                timezone=tz_name,
                start_next_day=True,
                configured=True,
            )
            _upsert_cadence_row(db, default_cfg, moment)

        needs_new_pos = any(
            not (listing.scheduled_mode == "cadence" and listing.scheduled_queue_position is not None)
            for _, _, listing, *_ in staged
        )
        next_pos = 0
        if needs_new_pos:
            max_pos = (
                db.query(func.max(Listing.scheduled_queue_position))
                .filter(Listing.scheduled_status == "scheduled", Listing.scheduled_mode == "cadence")
                .scalar()
                or 0
            )
            next_pos = int(max_pos)

        for _conv_id, _conv, listing, revision, validation, rate, digest in staged:
            keep_pos = (
                listing.scheduled_mode == "cadence"
                and listing.scheduled_queue_position is not None
            )
            listing.validation_status = "valid"
            listing.validation_errors = validation.errors + validation.warnings
            listing.ready_to_list = True
            listing.scheduled_marketplaces = markets
            listing.scheduled_revision_id = revision.id
            listing.scheduled_confirmed_at = moment
            listing.scheduled_status = "scheduled"
            listing.scheduled_error = None
            listing.scheduled_content_digest = digest
            listing.scheduled_requested_by = None
            listing.scheduled_agent_ref = None
            listing.scheduled_ebay_ad_rate = rate
            if not keep_pos:
                next_pos += 1
                listing.scheduled_queue_position = next_pos
            listing.scheduled_mode = "cadence"
            listing.scheduled_publish_at = None

        db.flush()
        reflow_cadence(db, now=moment, commit=False)
        for _conv_id, _conv, listing, *_ in staged:
            if listing.scheduled_publish_at is None:
                raise SchedulePublishError("Could not assign an open cadence slot for this draft.")
    else:
        assert when is not None
        for _conv_id, _conv, listing, revision, validation, rate, digest in staged:
            listing.validation_status = "valid"
            listing.validation_errors = validation.errors + validation.warnings
            listing.ready_to_list = True
            listing.scheduled_marketplaces = markets
            listing.scheduled_revision_id = revision.id
            listing.scheduled_confirmed_at = moment
            listing.scheduled_status = "scheduled"
            listing.scheduled_error = None
            listing.scheduled_content_digest = digest
            listing.scheduled_requested_by = None
            listing.scheduled_agent_ref = None
            listing.scheduled_ebay_ad_rate = rate
            listing.scheduled_mode = "specific"
            listing.scheduled_queue_position = None
            listing.scheduled_publish_at = when
        db.flush()
        reflow_cadence(db, now=moment, commit=False)

    scheduled: list[dict[str, Any]] = []
    for conv_id, conv, listing, revision, _validation, rate, _digest in staged:
        scheduled_for = listing.scheduled_publish_at
        assert scheduled_for is not None
        log_results = {
            key: value
            for key, value in {
                "confirmed_ebay_ad_rate": rate,
                "mode": mode,
            }.items()
            if value is not None
        }
        db.add(ScheduledPublishLog(
            id=new_id(),
            conversation_id=conv_id,
            revision_id=revision.id,
            marketplaces=markets,
            scheduled_for=scheduled_for,
            status="scheduled",
            results=log_results or None,
            created_at=moment,
        ))
        scheduled.append(schedule_view(listing, conv))

    db.commit()
    return {"scheduled": scheduled, "failed": failed}


def bulk_unschedule(db: Session, conv_ids: list[str], *, reason: str | None = None) -> dict[str, Any]:
    unique_ids = list(dict.fromkeys(str(item) for item in conv_ids if item))[:MAX_BULK_SCHEDULE]
    if not unique_ids:
        return {"unscheduled": [], "failed": []}

    convs_by_id: dict[str, Conversation] = {}
    listings_by_id: dict[str, Listing] = {}
    for chunk in _iter_chunks(unique_ids):
        for conv in db.query(Conversation).filter(Conversation.id.in_(chunk)).all():
            convs_by_id[conv.id] = conv
        for listing in (
            db.query(Listing)
            .filter(Listing.conversation_id.in_(chunk))
            .order_by(Listing.conversation_id)
            .with_for_update()
            .all()
        ):
            listings_by_id[listing.conversation_id] = listing

    result_pairs: list[tuple[Listing | None, Conversation]] = []
    failed: list[dict[str, str]] = []
    any_cleared = False
    any_listing = False
    clear_reason = reason or "Unscheduled by seller."

    for conv_id in unique_ids:
        conv = convs_by_id.get(conv_id)
        if conv is None:
            failed.append({"conversation_id": conv_id, "error": "Listing not found."})
            continue
        listing = listings_by_id.get(conv_id)
        if listing is None:
            result_pairs.append((None, conv))
            continue
        if listing.scheduled_status == "publishing":
            failed.append({
                "conversation_id": conv_id,
                "error": "This draft is currently publishing and cannot be unscheduled.",
            })
            continue
        if _clear_schedule(db, listing, reason=clear_reason):
            any_cleared = True
        any_listing = True
        result_pairs.append((listing, conv))

    if any_cleared:
        db.flush()
        reflow_cadence(db, commit=False)

    unscheduled = [schedule_view(listing, conv) for listing, conv in result_pairs]
    if any_listing:
        db.commit()
    return {"unscheduled": unscheduled, "failed": failed}


def _error_mentions_marketplace(error: str, marketplace: str) -> bool:
    lowered = error.lower()
    label = _MARKET_NAMES.get(marketplace, marketplace).lower()
    return marketplace.lower() in lowered or label in lowered


def _format_unresolved_error(
    remaining: list[str],
    current_error: str | None,
    records: dict[str, dict[str, Any]],
) -> str:
    segments = [part.strip() for part in str(current_error or "").split(";") if part.strip()]
    parts: list[str] = []
    for market in remaining:
        label = _MARKET_NAMES.get(market, market.title())
        prefix = f"{label} didn't list".lower()
        existing = next((seg for seg in segments if seg.lower().startswith(prefix)), None)
        if existing:
            parts.append(existing)
            continue
        rec_err = str((records.get(market) or {}).get("error") or "").strip()
        if rec_err and "down, needs relist" not in rec_err.lower():
            parts.append(f"{label} didn't list: {rec_err}")
        else:
            parts.append(f"{label} didn't list.")
    return "; ".join(parts)


def _eq_or_null(column, value):
    return column.is_(None) if value is None else column == value


def _reconcile_failed_listing(
    db: Session,
    listing: Listing,
    records: dict[str, dict[str, Any]],
    moment: datetime,
) -> bool:
    """Clear or narrow a failed/needs_review schedule when its target marketplaces are now live.

    Uses a conditional UPDATE fenced on the observed schedule identity and failure
    state so a concurrent reschedule or unschedule can never be overwritten.
    """
    if listing.scheduled_status not in UNRESOLVED_FAILURE_STATUSES:
        return False
    targets = [m for m in (listing.scheduled_marketplaces or []) if m in SCHEDULABLE_MARKETPLACES]
    if not targets:
        return False
    live_markets = {
        m for m in targets if m in records and records[m].get("state") in LIVE_PUBLISH_STATES
    }
    remaining = [m for m in targets if m not in live_markets]
    values: dict[str, Any] | None = None
    if not remaining:
        values = {
            "scheduled_status": "published",
            "scheduled_error": None,
            "scheduled_publish_at": None,
            "scheduled_confirmed_at": None,
            "scheduled_mode": None,
            "scheduled_queue_position": None,
            "ready_to_list": False,
            "updated_at": moment,
        }
    elif live_markets and listing.scheduled_error:
        err = listing.scheduled_error
        stale_error = "down, needs relist" in err.lower() or any(
            _error_mentions_marketplace(err, m) for m in live_markets
        )
        if stale_error:
            next_error = _format_unresolved_error(remaining, err, records)
            if next_error != err:
                values = {
                    "scheduled_error": next_error,
                    "updated_at": moment,
                }
    if values is None:
        return False
    result = db.execute(
        update(Listing)
        .execution_options(synchronize_session=False)
        .where(
            Listing.conversation_id == listing.conversation_id,
            Listing.scheduled_status == listing.scheduled_status,
            _eq_or_null(Listing.scheduled_error, listing.scheduled_error),
            _eq_or_null(Listing.scheduled_revision_id, listing.scheduled_revision_id),
            _eq_or_null(Listing.scheduled_publish_at, listing.scheduled_publish_at),
            _eq_or_null(Listing.scheduled_confirmed_at, listing.scheduled_confirmed_at),
        )
        .values(**values)
    )
    if getattr(result, "rowcount", 0) != 1:
        # Another transaction replaced or cleared the schedule; reload the current state.
        db.refresh(listing)
        return False
    for attr, val in values.items():
        setattr(listing, attr, val)
    return True


def reconcile_schedule_after_publish(db: Session, conv_id: str, *, commit: bool = True) -> bool:
    """Clear a stale failed scheduled-publish state or ready_to_list flag once the item is listed."""
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).first()
    if listing is None:
        return False
    if listing.scheduled_status in UNRESOLVED_FAILURE_STATUSES:
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        changed = _reconcile_failed_listing(db, listing, MarketplaceListingRepo(db).for_conversation(conv_id), _now())
        if changed and commit:
            db.commit()
        return changed
    if listing.ready_to_list and listing.scheduled_status not in ("scheduled", "publishing"):
        moment = _now()
        result = db.execute(
            update(Listing)
            .execution_options(synchronize_session=False)
            .where(
                Listing.conversation_id == conv_id,
                Listing.ready_to_list.is_(True),
                Listing.scheduled_status.is_(None)
                | Listing.scheduled_status.notin_(("scheduled", "publishing", *UNRESOLVED_FAILURE_STATUSES)),
            )
            .values(ready_to_list=False, updated_at=moment)
        )
        if getattr(result, "rowcount", 0) == 1:
            listing.ready_to_list = False
            listing.updated_at = moment
            if commit:
                db.commit()
            return True
    return False


def get_schedule_view(db: Session, conv_id: str, conv: Conversation | None = None) -> dict[str, Any]:
    """Return one draft's schedule view, reconciling any failed state whose targets are now live."""
    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).first()
    if listing is not None and listing.scheduled_status in UNRESOLVED_FAILURE_STATUSES:
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        if _reconcile_failed_listing(db, listing, MarketplaceListingRepo(db).for_conversation(conv_id), _now()):
            db.commit()
    return schedule_view(listing, conv)


def list_scheduled_drafts(db: Session) -> list[dict[str, Any]]:
    rows = (
        db.query(Listing, Conversation)
        .join(Conversation, Conversation.id == Listing.conversation_id)
        .filter(
            (
                (Conversation.status == "draft")
                & Listing.ready_to_list.is_(True)
                & (Listing.scheduled_status.is_(None) | (Listing.scheduled_status != "published"))
            )
            | Listing.scheduled_status.in_(("scheduled", "publishing", *UNRESOLVED_FAILURE_STATUSES))
            | Listing.scheduled_publish_at.isnot(None)
        )
        .order_by(Listing.scheduled_publish_at.asc(), Listing.updated_at.desc())
        .all()
    )
    failed_ids = [listing.conversation_id for listing, _conv in rows if listing.scheduled_status in UNRESOLVED_FAILURE_STATUSES]
    if failed_ids:
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        records_by_conv = MarketplaceListingRepo(db).for_conversations(failed_ids)
        moment = _now()
        changed = False
        for listing, _conv in rows:
            if listing.scheduled_status in UNRESOLVED_FAILURE_STATUSES:
                if _reconcile_failed_listing(db, listing, records_by_conv.get(listing.conversation_id) or {}, moment):
                    changed = True
        if changed:
            db.commit()
    return [
        schedule_view(listing, conv)
        for listing, conv in rows
        if not (listing.scheduled_status == "published" and not listing.ready_to_list and listing.scheduled_publish_at is None)
    ]


def list_publish_logs(db: Session, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = (
        db.query(ScheduledPublishLog, Conversation.title)
        .outerjoin(Conversation, Conversation.id == ScheduledPublishLog.conversation_id)
        .order_by(ScheduledPublishLog.created_at.desc())
        .limit(min(max(limit, 1), 200))
        .all()
    )
    return [log_view(entry, title) for entry, title in rows]


def _is_chrome_disconnect_error(error: str | None) -> bool:
    if not error:
        return False
    from anteroom.services.extension_connection import is_chrome_disconnected_refusal

    text = str(error).strip()
    if is_chrome_disconnected_refusal(text):
        return True
    lowered = text.lower()
    return "connect chrome first" in lowered or "open anteroom in chrome" in lowered


_NATIVE_PUBLISH_STEPS: tuple[str, ...] = tuple(
    f"native_{market}_{suffix}"
    for market in SCHEDULABLE_MARKETPLACES
    for suffix in ("list", "save_draft", "publish")
)


def _has_native_publish_job_since_preloaded(
    publish_jobs_max_created: dict[tuple[str, str], datetime],
    conv_id: str,
    market: str,
    since: datetime,
) -> bool:
    since_naive = _as_naive_utc(since)
    for suffix in ("list", "save_draft", "publish"):
        latest = publish_jobs_max_created.get((conv_id, f"native_{market}_{suffix}"))
        if latest is not None and _as_naive_utc(latest) >= since_naive:
            return True
    return False


def _partition_scheduled_markets(
    db: Session,
    conv_id: str,
    markets: list[str],
    *,
    confirmed_at: datetime | None = None,
    preloaded_records: dict[str, dict[str, Any]] | None = None,
    preloaded_known: dict[str, dict[str, Any]] | None = None,
    preloaded_publish_jobs: dict[tuple[str, str], datetime] | None = None,
) -> tuple[list[str], list[str], list[str], list[str], dict[str, dict[str, Any]]]:
    """Classify scheduled marketplaces into already-live, unsettled, already-attempted, and never-attempted targets."""
    from anteroom.models.marketplace_listing import UNSETTLED_STATES
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.marketplace_delist import DelistError, listings

    records = (
        preloaded_records
        if preloaded_records is not None
        else MarketplaceListingRepo(db).for_conversation(conv_id)
    )
    if preloaded_known is not None:
        known = preloaded_known
    else:
        try:
            known = listings(db, conv_id)
        except DelistError:
            known = {}
    already_live: list[str] = []
    unsettled: list[str] = []
    already_attempted: list[str] = []
    remaining: list[str] = []
    for market in markets:
        rec = records.get(market) or {}
        known_entry = known.get(market) or {}
        if rec.get("state") in UNSETTLED_STATES or known_entry.get("state") == "deleting":
            unsettled.append(market)
        elif (
            rec.get("state") in LIVE_PUBLISH_STATES
            or (known_entry.get("listing_id") and known_entry.get("state") != "deleted")
            or known_entry.get("sold_here")
        ):
            already_live.append(market)
        elif confirmed_at is not None and (
            _has_native_publish_job_since_preloaded(preloaded_publish_jobs, conv_id, market, confirmed_at)
            if preloaded_publish_jobs is not None
            else _has_native_publish_job_since(db, conv_id, market, confirmed_at)
        ):
            # Already attempted under this schedule confirmation (e.g. published then delisted by the seller):
            # never auto-republish on a deferred reconnect pass.
            already_attempted.append(market)
        else:
            remaining.append(market)
    return already_live, unsettled, already_attempted, remaining, records


def _has_native_publish_job_since(db: Session, conv_id: str, market: str, since: datetime) -> bool:
    steps = (f"native_{market}_list", f"native_{market}_save_draft", f"native_{market}_publish")
    return (
        db.query(Job.id)
        .filter(
            Job.conversation_id == conv_id,
            Job.current_step.in_(steps),
            Job.created_at >= since,
        )
        .first()
        is not None
    )


def _never_attempted_chrome_failed_markets(
    db: Session,
    row: Listing,
    remaining: list[str],
    records: dict[str, dict[str, Any]],
    *,
    preloaded_publish_jobs: dict[tuple[str, str], datetime] | None = None,
    preloaded_failed_logs: dict[tuple[str, str | None, datetime | None], ScheduledPublishLog] | None = None,
) -> bool:
    """True only when every remaining channel on a failed schedule never started due to Bridge disconnect."""
    if not remaining or row.scheduled_confirmed_at is None or row.scheduled_publish_at is None:
        return False
    if preloaded_failed_logs is not None:
        latest_log = preloaded_failed_logs.get(
            (row.conversation_id, row.scheduled_revision_id, row.scheduled_publish_at)
        )
    else:
        latest_log = (
            db.query(ScheduledPublishLog)
            .filter(
                ScheduledPublishLog.conversation_id == row.conversation_id,
                ScheduledPublishLog.revision_id == row.scheduled_revision_id,
                ScheduledPublishLog.scheduled_for == row.scheduled_publish_at,
                ScheduledPublishLog.status == "failed",
            )
            .order_by(ScheduledPublishLog.created_at.desc())
            .first()
        )
    if latest_log is None:
        return False
    results = latest_log.results if isinstance(latest_log.results, dict) else {}
    errors = results.get("errors") if isinstance(results.get("errors"), dict) else {}
    for market in remaining:
        if (
            _has_native_publish_job_since_preloaded(
                preloaded_publish_jobs, row.conversation_id, market, row.scheduled_confirmed_at
            )
            if preloaded_publish_jobs is not None
            else _has_native_publish_job_since(db, row.conversation_id, market, row.scheduled_confirmed_at)
        ):
            return False
        rec = records.get(market) or {}
        if rec.get("job_id") or rec.get("state") == "failed":
            return False
        if errors:
            if market not in errors or not _is_chrome_disconnect_error(errors.get(market)):
                return False
        else:
            segments = [seg.strip() for seg in str(latest_log.error or "").split(";") if seg.strip()]
            if not segments or not all(_is_chrome_disconnect_error(seg) for seg in segments):
                return False
    return True


def has_due_or_abandoned_publishes(
    db: Session,
    moment: datetime,
    *,
    include_chrome_failed: bool = False,
) -> bool:
    """Return True when any scheduled draft is due or an abandoned publishing claim needs recovery."""
    cutoff = _as_naive_utc(moment)
    abandoned_cutoff = cutoff - ABANDONED_PUBLISH_GRACE
    statuses = ("scheduled", "failed") if include_chrome_failed else ("scheduled",)
    return (
        db.query(Listing.conversation_id)
        .filter(
            (
                (Listing.ready_to_list.is_(True))
                & (Listing.scheduled_status.in_(statuses))
                & (Listing.scheduled_publish_at.isnot(None))
                & (Listing.scheduled_publish_at <= cutoff)
                & (Listing.scheduled_confirmed_at.isnot(None))
            )
            | (
                (Listing.scheduled_status == "publishing")
                & (Listing.updated_at.isnot(None))
                & (Listing.updated_at <= abandoned_cutoff)
            )
        )
        .first()
        is not None
    )


def _agent_can_publish(db: Session, ref: str) -> bool:
    """Whether the token or connected app that scheduled the draft may still publish."""
    from anteroom.models.mcp_token import McpOAuthConnection
    from anteroom.services import mcp_tokens

    kind, _, identifier = ref.partition(":")
    if kind == "token":
        permissions = mcp_tokens.permissions_for(db, identifier)
    elif kind == "oauth":
        row = db.query(McpOAuthConnection).filter(McpOAuthConnection.client_id == identifier).first()
        if row is None or row.revoked_at is not None:
            return False
        permissions = mcp_tokens.stored_permissions(row.permissions)
    else:
        return True
    return bool(permissions) and mcp_tokens.allows(permissions, "marketplaces", "publish")


def _mark_agent_access_removed(db: Session, row: Listing, moment: datetime) -> None:
    reason = "Scheduled publish skipped because this agent's Marketplaces access was removed."
    result = db.execute(
        update(Listing)
        .execution_options(synchronize_session=False)
        .where(
            Listing.conversation_id == row.conversation_id,
            Listing.scheduled_status == row.scheduled_status,
            Listing.scheduled_revision_id == row.scheduled_revision_id,
            Listing.scheduled_publish_at == row.scheduled_publish_at,
            Listing.scheduled_confirmed_at == row.scheduled_confirmed_at,
        )
        .values(scheduled_status="failed", scheduled_error=reason, updated_at=moment)
    )
    if getattr(result, "rowcount", 0) != 1:
        return
    db.add(ScheduledPublishLog(
        id=new_id(),
        conversation_id=row.conversation_id,
        revision_id=row.scheduled_revision_id or row.current_revision_id or "",
        marketplaces=list(row.scheduled_marketplaces or []),
        scheduled_for=row.scheduled_publish_at or moment,
        status="failed",
        error=reason,
        created_at=moment,
        finished_at=moment,
    ))


def _claim_due_drafts(
    db: Session,
    moment: datetime,
    *,
    check_chrome: bool = False,
    include_chrome_failed: bool = False,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Atomically claim due drafts whose confirmation, revision, sold state, and content digest still match."""
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.extension_connection import chrome_unavailable_for
    from anteroom.services.marketplace_delist import known_listings, listings_for, reported_sales
    from anteroom.services.pricing_rules import active_rules

    # Prioritize active ``scheduled`` rows ahead of ``failed`` Chrome-reconnect candidates,
    # and paginate past skipped rows so older deferred/non-retriable drafts never starve ready ones.
    status_order = ("scheduled", "failed") if include_chrome_failed else ("scheduled",)
    seen_ids: set[str] = set(exclude_ids or ())
    claimed: list[dict[str, Any]] = []
    batch_size = 50
    max_scanned = 500
    scanned = 0

    rules_loaded = False
    current_rules: dict | None = None
    chrome_unavail_cache: dict[str, bool] = {}
    agent_can_publish_cache: dict[str, bool] = {}

    def _is_chrome_unavailable(market: str) -> bool:
        if market not in chrome_unavail_cache:
            chrome_unavail_cache[market] = chrome_unavailable_for(market, db=db, allow_cloud=True)
        return chrome_unavail_cache[market]

    def _can_agent_publish(ref: str) -> bool:
        if ref not in agent_can_publish_cache:
            agent_can_publish_cache[ref] = _agent_can_publish(db, ref)
        return agent_can_publish_cache[ref]

    for target_status in status_order:
        while not claimed and scanned < max_scanned:
            query = db.query(Listing).filter(
                Listing.ready_to_list.is_(True),
                Listing.scheduled_status == target_status,
                Listing.scheduled_confirmed_at.isnot(None),
                Listing.scheduled_publish_at.isnot(None),
                Listing.scheduled_publish_at <= moment,
            )
            if seen_ids:
                query = query.filter(Listing.conversation_id.notin_(seen_ids))
            candidates = (
                query.order_by(Listing.scheduled_publish_at.asc())
                .limit(batch_size)
                .with_for_update(skip_locked=True)
                .all()
            )
            if not candidates:
                break

            if not rules_loaded:
                current_rules = active_rules()
                rules_loaded = True

            # Pre-filter in memory on Listing fields before batch-prefetching read-only tables.
            markets_by_conv: dict[str, list[str]] = {}
            eligible_rows: list[Listing] = []
            digest_rows: list[Listing] = []
            for row in candidates:
                row_markets = [m for m in (row.scheduled_marketplaces or []) if m in SCHEDULABLE_MARKETPLACES]
                markets_by_conv[row.conversation_id] = row_markets
                if row_markets and row.scheduled_confirmed_at and row.scheduled_revision_id:
                    eligible_rows.append(row)
                    if (
                        not row.draft_hold_reason
                        and row.current_revision_id == row.scheduled_revision_id
                        and row.scheduled_content_digest
                    ):
                        digest_rows.append(row)

            eligible_ids = [row.conversation_id for row in eligible_rows]
            digest_ids = [row.conversation_id for row in digest_rows]

            convs_by_id: dict[str, Conversation] = {}
            sales_by_conv: dict[str, list[MarketplaceSale]] = {}
            revs_by_id: dict[str, ListingRevision] = {}
            if eligible_ids:
                for conv in db.query(Conversation).filter(Conversation.id.in_(eligible_ids)).all():
                    convs_by_id[conv.id] = conv
                for sale in (
                    db.query(MarketplaceSale)
                    .filter(
                        MarketplaceSale.conversation_id.in_(eligible_ids),
                        MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending")),
                    )
                    .all()
                ):
                    if sale.conversation_id is not None:
                        sales_by_conv.setdefault(sale.conversation_id, []).append(sale)
                rev_ids = list({row.current_revision_id for row in eligible_rows if row.current_revision_id})
                if rev_ids:
                    for rev in db.query(ListingRevision).filter(ListingRevision.id.in_(rev_ids)).all():
                        revs_by_id[rev.id] = rev

            photos_by_conv: dict[str, list[Photo]] = {}
            videos_by_conv: dict[str, list[ListingVideo]] = {}
            records_by_conv: dict[str, dict[str, dict[str, Any]]] = {}
            known_by_conv: dict[str, dict[str, Any]] = {}
            publish_jobs_max_created: dict[tuple[str, str], datetime] = {}
            failed_logs_by_key: dict[tuple[str, str | None, datetime | None], ScheduledPublishLog] = {}
            if digest_ids:
                for photo in (
                    db.query(Photo)
                    .filter(Photo.conversation_id.in_(digest_ids))
                    .order_by(Photo.conversation_id, Photo.display_order, Photo.created_at, Photo.id)
                    .all()
                ):
                    photos_by_conv.setdefault(photo.conversation_id, []).append(photo)
                for video in (
                    db.query(ListingVideo)
                    .filter(ListingVideo.conversation_id.in_(digest_ids))
                    .order_by(ListingVideo.conversation_id, ListingVideo.id)
                    .all()
                ):
                    videos_by_conv.setdefault(video.conversation_id, []).append(video)
                records_by_conv = MarketplaceListingRepo(db).for_conversations(digest_ids)
                convs_with_paid_sales: list[Conversation] = []
                for cid in digest_ids:
                    conv_obj = convs_by_id.get(cid)
                    if conv_obj is None:
                        known_by_conv[cid] = {}
                        continue
                    conv_sales = sales_by_conv.get(cid) or []
                    if any(sale.order_status in PAID_STATUSES for sale in conv_sales):
                        convs_with_paid_sales.append(conv_obj)
                    else:
                        notes = parse_notes(conv_obj.notes)
                        known_by_conv[cid] = known_listings(
                            notes, records_by_conv.get(cid, {}), reported_sales(notes)
                        )
                if convs_with_paid_sales:
                    known_by_conv.update(listings_for(db, convs_with_paid_sales, native=records_by_conv))

                confirmed_times = [
                    row.scheduled_confirmed_at
                    for row in digest_rows
                    if row.scheduled_confirmed_at is not None
                ]
                if confirmed_times:
                    min_confirmed_at = min(confirmed_times)
                    for j_conv_id, j_step, j_max_created in (
                        db.query(Job.conversation_id, Job.current_step, func.max(Job.created_at))
                        .filter(
                            Job.conversation_id.in_(digest_ids),
                            Job.current_step.in_(_NATIVE_PUBLISH_STEPS),
                            Job.created_at >= min_confirmed_at,
                        )
                        .group_by(Job.conversation_id, Job.current_step)
                        .all()
                    ):
                        if j_conv_id is not None and j_step is not None and j_max_created is not None:
                            publish_jobs_max_created[(j_conv_id, j_step)] = j_max_created

                if target_status == "failed":
                    for log_entry in (
                        db.query(ScheduledPublishLog)
                        .filter(
                            ScheduledPublishLog.conversation_id.in_(digest_ids),
                            ScheduledPublishLog.status == "failed",
                        )
                        .order_by(ScheduledPublishLog.created_at.desc())
                        .all()
                    ):
                        key = (log_entry.conversation_id, log_entry.revision_id, log_entry.scheduled_for)
                        if key not in failed_logs_by_key:
                            failed_logs_by_key[key] = log_entry

            for row in candidates:
                scanned += 1
                seen_ids.add(row.conversation_id)
                from_failed = row.scheduled_status == "failed"
                markets = markets_by_conv[row.conversation_id]
                # Re-check confirm, revision match, sold state, content digest, and explicit marketplace list before execution.
                if not markets or not row.scheduled_confirmed_at or not row.scheduled_revision_id:
                    if not from_failed:
                        _clear_schedule(db, row, reason="Scheduled publish refused: missing confirmation or marketplaces.")
                    continue
                if row.scheduled_agent_ref and not _can_agent_publish(row.scheduled_agent_ref):
                    if not from_failed:
                        _mark_agent_access_removed(db, row, moment)
                    continue
                conv = convs_by_id.get(row.conversation_id)
                if conv is None:
                    if not from_failed:
                        _clear_schedule(db, row, reason="Scheduled publish refused: listing not found.")
                    continue
                current_rev = revs_by_id.get(row.current_revision_id) if row.current_revision_id else None
                is_sold = (
                    _is_sold_or_has_sale_preloaded(
                        db, conv, row, current_rev, sales_by_conv.get(row.conversation_id, [])
                    )
                    if _is_sold_or_has_sale is is_sold_or_has_sale
                    else _is_sold_or_has_sale(db, conv)
                )
                if is_sold:
                    if not from_failed:
                        _clear_schedule(db, row, reason="Scheduled publish cancelled because this item already sold.")
                    continue
                if row.draft_hold_reason:
                    _clear_schedule(db, row, reason=f"Scheduled publish refused: {held_message(row.draft_hold_reason)}")
                    row.ready_to_list = False
                    continue
                if row.current_revision_id != row.scheduled_revision_id:
                    if not from_failed:
                        _clear_schedule(db, row, reason="Draft changed after scheduling; review and reschedule before publishing.")
                    continue
                if "ebay" in markets:
                    revision = revs_by_id.get(row.scheduled_revision_id)
                    if revision is None:
                        if not from_failed:
                            _clear_schedule(db, row, reason="Scheduled draft is missing; review and reschedule before publishing.")
                        continue
                    try:
                        _confirmed_ebay_rate(revision.listing_json, markets, row.scheduled_ebay_ad_rate)
                    except SchedulePublishError as exc:
                        if not from_failed:
                            _clear_schedule(db, row, reason=f"Scheduled publish refused: {exc.detail}")
                        continue
                if not row.scheduled_content_digest:
                    if not from_failed:
                        _clear_schedule(db, row, reason="Schedule has no verified content; review and reschedule before publishing.")
                    continue
                digest, rules = _schedule_content_digest(
                    db,
                    row.conversation_id,
                    markets,
                    rules=current_rules,
                    use_given_rules=True,
                    photos=photos_by_conv.get(row.conversation_id, []),
                    videos=videos_by_conv.get(row.conversation_id, []),
                )
                if row.scheduled_content_digest != digest:
                    if not from_failed:
                        _clear_schedule(
                            db,
                            row,
                            reason="Photos, video, or pricing rules changed after scheduling; review and reschedule before publishing.",
                        )
                    continue

                _already_live, unsettled, already_attempted, remaining, records = _partition_scheduled_markets(
                    db,
                    row.conversation_id,
                    markets,
                    confirmed_at=row.scheduled_confirmed_at,
                    preloaded_records=records_by_conv.get(row.conversation_id, {}),
                    preloaded_known=known_by_conv.get(row.conversation_id, {}),
                    preloaded_publish_jobs=publish_jobs_max_created,
                )
                if unsettled:
                    continue
                if from_failed and already_attempted:
                    # A non-live channel already had a publish attempt under this schedule: leave for manual review.
                    continue
                if not remaining:
                    if already_attempted:
                        # Every channel was already attempted (e.g. seller delisted an earlier published channel);
                        # clear the schedule without re-publishing anything.
                        _clear_schedule(
                            db,
                            row,
                            reason="Every scheduled marketplace was already attempted for this schedule.",
                        )
                    else:
                        # Every confirmed marketplace on this schedule is already live; settle without re-listing.
                        db.execute(
                            update(Listing)
                            .execution_options(synchronize_session=False)
                            .where(
                                Listing.conversation_id == row.conversation_id,
                                Listing.scheduled_status == row.scheduled_status,
                                Listing.scheduled_revision_id == row.scheduled_revision_id,
                                Listing.scheduled_publish_at == row.scheduled_publish_at,
                                Listing.scheduled_confirmed_at == row.scheduled_confirmed_at,
                            )
                            .values(
                                scheduled_status="published",
                                scheduled_error=None,
                                scheduled_publish_at=None,
                                scheduled_confirmed_at=None,
                                scheduled_mode=None,
                                scheduled_queue_position=None,
                                ready_to_list=False,
                                updated_at=moment,
                            )
                        )
                    continue
                if from_failed and not _never_attempted_chrome_failed_markets(
                    db,
                    row,
                    remaining,
                    records,
                    preloaded_publish_jobs=publish_jobs_max_created,
                    preloaded_failed_logs=failed_logs_by_key,
                ):
                    continue

                if check_chrome:
                    ready_now: list[str] = []
                    waiting_chrome: list[str] = []
                    for m in remaining:
                        if _is_chrome_unavailable(m):
                            waiting_chrome.append(m)
                        else:
                            ready_now.append(m)
                    if not ready_now:
                        # Chrome is disconnected for all remaining channels: keep confirmed schedule for reconnect.
                        continue
                else:
                    ready_now = list(remaining)
                    waiting_chrome = []

                result = db.execute(
                    update(Listing)
                    .execution_options(synchronize_session=False)
                    .where(
                        Listing.conversation_id == row.conversation_id,
                        Listing.scheduled_status == row.scheduled_status,
                        Listing.scheduled_revision_id == row.scheduled_revision_id,
                        Listing.current_revision_id == row.scheduled_revision_id,
                        Listing.scheduled_confirmed_at == row.scheduled_confirmed_at,
                        Listing.scheduled_publish_at == row.scheduled_publish_at,
                        Listing.ready_to_list.is_(True),
                        Listing.draft_hold_reason.is_(None),
                    )
                    .values(scheduled_status="publishing", scheduled_error=None, updated_at=moment)
                )
                if getattr(result, "rowcount", 0) != 1:
                    continue
                claimed.append({
                    "conversation_id": row.conversation_id,
                    "revision_id": row.scheduled_revision_id,
                    "marketplaces": markets,
                    "dispatch_marketplaces": ready_now,
                    "deferred_marketplaces": waiting_chrome,
                    "scheduled_for": row.scheduled_publish_at,
                    "scheduled_confirmed_at": row.scheduled_confirmed_at,
                    "pricing_rules": rules,
                    "content_digest": digest,
                    "requested_by": row.scheduled_requested_by,
                    "confirmed_ebay_ad_rate": row.scheduled_ebay_ad_rate,
                })
                break
            if len(candidates) < batch_size:
                break
    db.commit()
    return claimed


def _defer_for_chrome(db: Session, entry: dict[str, Any], moment: datetime) -> None:
    """Restore a pre-dispatch claim to ``scheduled`` when Chrome disconnected before anything ran."""
    db.execute(
        update(Listing)
        .execution_options(synchronize_session=False)
        .where(
            Listing.conversation_id == entry["conversation_id"],
            Listing.scheduled_status == "publishing",
            Listing.scheduled_revision_id == entry["revision_id"],
            Listing.scheduled_publish_at == entry["scheduled_for"],
            Listing.scheduled_confirmed_at == entry.get("scheduled_confirmed_at"),
        )
        .values(scheduled_status="scheduled", scheduled_error=None, updated_at=moment)
    )
    db.commit()


def _settle_publish(db: Session, entry: dict[str, Any], outcome: dict[str, Any], moment: datetime,
                    *, recovery: bool = False) -> dict[str, Any] | None:
    ok = bool(outcome.get("ok"))
    status_override = outcome.get("status_override")
    error = None if ok else str(outcome.get("error") or "Scheduled publish did not confirm.")
    status = "published" if ok else (str(status_override) if status_override else "failed")
    values: dict[str, Any] = {
        "scheduled_status": status,
        "scheduled_error": error,
        "updated_at": moment,
    }
    if ok:
        values["scheduled_publish_at"] = None
        values["scheduled_confirmed_at"] = None
        values["scheduled_mode"] = None
        values["scheduled_queue_position"] = None
        values["ready_to_list"] = False
    # Guard by the exact claimed schedule identity so a replacement schedule saved
    # while this publish was in flight is never overwritten.
    result = db.execute(
        update(Listing)
        .execution_options(synchronize_session=False)
        .where(
            Listing.conversation_id == entry["conversation_id"],
            Listing.scheduled_status == "publishing",
            Listing.scheduled_revision_id == entry["revision_id"],
            Listing.scheduled_publish_at == entry["scheduled_for"],
            Listing.scheduled_confirmed_at == entry.get("scheduled_confirmed_at"),
        )
        .values(**values)
    )
    # Only a real dispatch has an outcome to audit after a seller replaced the claim.
    if recovery and getattr(result, "rowcount", 0) != 1:
        return None
    audit = ScheduledPublishLog(
        id=new_id(),
        conversation_id=entry["conversation_id"],
        revision_id=entry["revision_id"],
        marketplaces=entry["marketplaces"],
        scheduled_for=entry["scheduled_for"] or moment,
        status=status,
        results=outcome,
        error=error,
        created_at=moment,
        finished_at=moment,
    )
    db.add(audit)
    if not recovery:
        db.commit()
    if not ok:
        from anteroom.services.ebay_client import is_ebay_account_limit_error
        failed_markets = outcome.get("failed")
        market_errors = outcome.get("errors")
        account_limit_only = (
            status == "failed"
            and isinstance(failed_markets, list)
            and bool(failed_markets)
            and isinstance(market_errors, dict)
            and all(
                market == "ebay" and is_ebay_account_limit_error(market_errors.get(market))
                for market in failed_markets
            )
        )
        (log.info if account_limit_only else log.error)(
            "Scheduled publish %s for item %s on %s: %s",
            status,
            entry["conversation_id"],
            ", ".join(entry["marketplaces"]),
            error,
        )
    return {
        "conversation_id": entry["conversation_id"],
        "marketplaces": entry["marketplaces"],
        "ok": ok,
        "status": status,
        "error": error,
    }


def _inspect_marketplace_outcome(db: Session, conv_id: str, markets: list[str]) -> dict[str, Any]:
    """Check persisted MarketplaceListing states for an interrupted/abandoned publish claim."""
    if not markets:
        return {
            "ok": False,
            "status_override": "needs_review",
            "error": "Scheduled publish stopped before confirming outcome. Review each marketplace before rescheduling.",
        }
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

    records = MarketplaceListingRepo(db).for_conversation(conv_id)
    summary = {
        market: {
            "state": records[market].get("state") if market in records else None,
            "listing_id": records[market].get("listing_id") if market in records else None,
            "error": records[market].get("error") if market in records else None,
        }
        for market in markets
    }
    if all(market in records and records[market].get("state") in LIVE_PUBLISH_STATES for market in markets):
        return {"ok": True, "recovered": True, "marketplaces": summary}
    return {
        "ok": False,
        "status_override": "needs_review",
        "recovered": True,
        "marketplaces": summary,
        "error": "Scheduled publish stopped before confirming every marketplace. Check each marketplace before rescheduling.",
    }


def _recover_entry(db: Session, entry: dict[str, Any], moment: datetime) -> dict[str, Any] | None:
    """Reconcile an interrupted in-flight publish claim without retrying publication."""
    active_job = (
        db.query(Job.id)
        .filter(Job.conversation_id == entry["conversation_id"], Job.status.in_(ACTIVE_JOB_STATUSES))
        .first()
    )
    if active_job is not None:
        return None
    listing = (
        db.query(Listing)
        .filter(
            Listing.conversation_id == entry["conversation_id"],
            Listing.scheduled_status == "publishing",
            Listing.scheduled_revision_id == entry["revision_id"],
            Listing.scheduled_publish_at == entry["scheduled_for"],
            Listing.scheduled_confirmed_at == entry.get("scheduled_confirmed_at"),
        )
        .with_for_update(skip_locked=True)
        .first()
    )
    if listing is None:
        return None
    outcome = _inspect_marketplace_outcome(db, entry["conversation_id"], list(entry.get("marketplaces") or []))
    settled = _settle_publish(db, entry, outcome, moment, recovery=True)
    db.commit()
    return settled


def _recover_abandoned_publishes(db: Session, moment: datetime) -> list[dict[str, Any]]:
    """Recover abandoned ``publishing`` claims older than the grace window with no active job."""
    cutoff = moment - ABANDONED_PUBLISH_GRACE
    stuck = (
        db.query(Listing)
        .filter(
            Listing.scheduled_status == "publishing",
            Listing.updated_at.isnot(None),
            Listing.updated_at <= cutoff,
        )
        .with_for_update(skip_locked=True)
        .all()
    )
    recovered: list[dict[str, Any]] = []
    for row in stuck:
        active_job = (
            db.query(Job.id)
            .filter(Job.conversation_id == row.conversation_id, Job.status.in_(ACTIVE_JOB_STATUSES))
            .first()
        )
        if active_job is not None:
            continue
        markets = [m for m in (row.scheduled_marketplaces or []) if m in SCHEDULABLE_MARKETPLACES]
        entry = {
            "conversation_id": row.conversation_id,
            "revision_id": row.scheduled_revision_id,
            "marketplaces": markets,
            "scheduled_for": row.scheduled_publish_at,
            "scheduled_confirmed_at": row.scheduled_confirmed_at,
        }
        outcome = _inspect_marketplace_outcome(db, row.conversation_id, markets)
        settled = _settle_publish(db, entry, outcome, moment, recovery=True)
        if settled is not None:
            recovered.append(settled)
    # Hold every claimed row lock until the whole batch and its audit logs are durable.
    db.commit()
    return recovered


async def run_due_scheduled_publishes(
    *,
    now: datetime | None = None,
    publisher=None,
    include_chrome_failed: bool = False,
) -> list[dict[str, Any]]:
    """Publish due drafts whose seller confirmation and revision are still valid.

    Recovers any abandoned ``publishing`` claims before permitting new attempts,
    and releases DB connections before any external marketplace await.
    """
    from anteroom.services import pricing_rules

    moment = _as_naive_utc(now) if now is not None else _now()
    await in_worker_session(_recover_abandoned_publishes, moment)
    check_chrome = publisher is None
    if publisher is None:
        from anteroom.services.automation_actions import publish_revision

        publisher = publish_revision
    outcomes: list[dict[str, Any]] = []
    deferred_ids: set[str] = set()
    for _ in range(20):
        if process_handoff.draining():
            # This Machine is stopping: leave the rest for the one that takes the lease.
            break
        due = await in_worker_session(
            lambda db: _claim_due_drafts(
                db,
                moment,
                check_chrome=check_chrome,
                include_chrome_failed=include_chrome_failed,
                exclude_ids=deferred_ids,
            )
        )
        if not due:
            break
        entry = due[0]
        dispatch_markets = list(entry.get("dispatch_marketplaces") or entry["marketplaces"])
        deferred_markets = list(entry.get("deferred_marketplaces") or [])
        settled_done = False
        try:
            try:
                token = _active_claim.set(entry)
                try:
                    with pricing_rules.freeze_active_rules(entry.get("pricing_rules")):
                        result = await publisher(entry["conversation_id"], dispatch_markets, entry["revision_id"])
                finally:
                    _active_claim.reset(token)
            except Exception as exc:  # noqa: BLE001 - isolate one draft's publish failure
                result = {"ok": False, "error": str(exc) or "Scheduled publish failed."}
            should_defer = (
                (bool(result.get("ok")) and bool(deferred_markets))
                or (not result.get("ok") and result.get("chrome_deferred") is True)
            )
            if should_defer:
                await asyncio.shield(in_worker_session(_defer_for_chrome, entry, _now()))
                settled_done = True
                deferred_ids.add(entry["conversation_id"])
                if result.get("ok") and deferred_markets:
                    outcomes.append({
                        "conversation_id": entry["conversation_id"],
                        "marketplaces": dispatch_markets,
                        "deferred_marketplaces": deferred_markets,
                        "ok": True,
                        "status": "deferred_chrome",
                        "error": None,
                    })
                continue
            settled = await asyncio.shield(in_worker_session(_settle_publish, entry, result, _now()))
            settled_done = True
            if settled is not None:
                outcomes.append(settled)
        except BaseException:
            if not settled_done:
                with contextlib.suppress(BaseException):
                    await asyncio.shield(in_worker_session(_recover_entry, entry, _now()))
            raise
    return outcomes
