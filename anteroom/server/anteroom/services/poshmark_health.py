"""Poshmark listing freshness timestamps and health alerts.

Only confirmed results from Anteroom's existing promotion, update and relist
paths write these timestamps. The Needs Attention collectors read local rows
only and never call a marketplace, Cloud or Chrome.
"""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, cast, func, literal, null, or_, select, union_all
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.models.promotion_automation import PromotionAutomation
from anteroom.services.marketplace_identity import listing_id as listing_id_from_url

INACTIVITY_ALERT_DAYS = 50
INACTIVITY_URGENT_DAYS = 55
POSHMARK_CLIFF_DAYS = 60
SHARING_PAUSE_ALERT_AFTER = timedelta(hours=24)

INACTIVITY_KIND = "poshmark_listing_inactive"
SHARING_PAUSED_KIND = "poshmark_sharing_paused"
INACTIVITY_KEY = "poshmark-inactive-listings"
SHARING_PAUSED_KEY = "poshmark-sharing-paused"

PAUSE_EXCLUDED_CODES = frozenset({"seller", "account_move"})
_INACTIVE_OBSERVATION_STATES = frozenset({"inactive", "expired", "edit", "not_for_sale"})
_SHARE_ACTIONS = frozenset({"share", "offer", "bundle_offer"})


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo is not None else value


def _iso(value: datetime | None) -> str | None:
    stamp = _naive(value)
    return stamp.replace(tzinfo=UTC).isoformat() if stamp is not None else None


def _fingerprint(*parts: object) -> str:
    joined = "\x1f".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:32]


def pause_code(value: str | None, default: str = "paused") -> str:
    cleaned = str(value or "").strip().lower()
    return (cleaned or default)[:32]


def mark_paused(row: PromotionAutomation, code: str | None, when: datetime | None = None) -> None:
    """Start or continue a pause without moving an earlier pause start forward."""
    moment = _naive(when) or _now()
    if row.paused_at is None:
        row.paused_at = moment
    row.pause_code = pause_code(code)


def clear_pause(row: PromotionAutomation) -> None:
    row.paused_at = None
    row.pause_code = None


def record_promotion_activity(db: Session, promotion: Any, when: datetime | None = None) -> bool:
    """Record a confirmed per-listing Poshmark promotion result on the matching live row."""
    if promotion.marketplace != "poshmark" or promotion.state != "done":
        return False
    if promotion.action not in _SHARE_ACTIONS:
        return False
    if not promotion.conversation_id or not promotion.listing_id or promotion.listing_id == "__account__":
        return False
    moment = _naive(when or promotion.sent_at or promotion.finished_at) or _now()
    candidates = (
        db.query(MarketplaceListing)
        .filter(
            MarketplaceListing.conversation_id == promotion.conversation_id,
            MarketplaceListing.marketplace == "poshmark",
            MarketplaceListing.state.in_(LIVE_STATES),
            or_(
                MarketplaceListing.listing_id == promotion.listing_id,
                MarketplaceListing.listing_id.is_(None),
            ),
        )
        .order_by(MarketplaceListing.updated_at.desc())
        .all()
    )
    row = next(
        (
            candidate for candidate in candidates
            if str(candidate.listing_id or listing_id_from_url("poshmark", candidate.listing_url) or "")
            == str(promotion.listing_id)
        ),
        None,
    )
    if row is None:
        return False
    current_activity = _naive(row.last_activity_at)
    if current_activity is None or moment > current_activity:
        row.last_activity_at = moment
    current_shared = _naive(row.last_shared_at)
    if promotion.action == "share" and (current_shared is None or moment > current_shared):
        row.last_shared_at = moment
    return True


def apply_confirmed_listing_result(
    marketplace: str,
    action: str,
    record: dict[str, Any],
    values: dict[str, Any],
    result: dict[str, Any] | None,
    when: datetime | None = None,
) -> dict[str, Any]:
    """Add internal Poshmark freshness fields before a native result is stored."""
    if marketplace != "poshmark" or not isinstance(result, dict) or result.get("ok") is not True:
        return values
    if values.get("state") not in LIVE_STATES:
        return values
    moment = _naive(when) or _now()
    if action in {"publish", "list"}:
        values["last_activity_at"] = moment
        values["last_shared_at"] = None
        derived = listing_id_from_url("poshmark", values.get("listing_url"))
        if derived:
            values["listing_id"] = derived
    elif action == "update":
        old_price = record.get("listed_price")
        new_price = values.get("listed_price")
        if (
            isinstance(old_price, (int, float)) and not isinstance(old_price, bool)
            and isinstance(new_price, (int, float)) and not isinstance(new_price, bool)
            and float(new_price) < float(old_price)
        ):
            values["last_activity_at"] = moment
    return values


def reset_for_relist(row: MarketplaceListing, when: datetime | None = None) -> None:
    """A relist is a new listing ID: start its activity clock and clear the old share time."""
    row.last_activity_at = _naive(when) or _now()
    row.last_shared_at = None


def _activity_anchor(row: Any) -> datetime | None:
    for value in (row.last_activity_at, row.last_shared_at, row.listed_at, row.created_at):
        stamp = _naive(value)
        if stamp is not None:
            return stamp
    return None


def _observation_excluded(observation: Any, listing_id: str | None) -> bool:
    if not isinstance(observation, dict) or not listing_id:
        return False
    if str(observation.get("listing_id") or "") != str(listing_id):
        return False
    state = str(observation.get("state") or "")
    if state in _INACTIVE_OBSERVATION_STATES or state == "sold_out":
        return True
    return state == "active" and observation.get("quantity") == 0


def _inactivity_select(clock: datetime):
    cutoff = clock - timedelta(days=INACTIVITY_ALERT_DAYS)
    anchor_expr = func.coalesce(
        MarketplaceListing.last_activity_at,
        MarketplaceListing.last_shared_at,
        MarketplaceListing.listed_at,
        MarketplaceListing.created_at,
    )
    sold_units = func.coalesce(
        select(
            func.coalesce(func.sum(func.coalesce(MarketplaceSale.quantity, 1)), 0)
        )
        .where(
            MarketplaceSale.conversation_id == MarketplaceListing.conversation_id,
            MarketplaceSale.marketplace == "poshmark",
            MarketplaceSale.order_status.in_(PAID_STATUSES),
            or_(
                MarketplaceSale.listing_id == MarketplaceListing.listing_id,
                MarketplaceSale.listing_id.is_(None),
                MarketplaceListing.listing_id.is_(None),
            ),
        )
        .scalar_subquery(),
        0,
    )
    return (
        select(
            literal("listing").label("source"),
            MarketplaceListing.conversation_id.label("conversation_id"),
            MarketplaceListing.listing_id.label("listing_id"),
            MarketplaceListing.listing_url.label("listing_url"),
            Conversation.title.label("title"),
            MarketplaceListing.last_activity_at.label("last_activity_at"),
            MarketplaceListing.last_shared_at.label("last_shared_at"),
            MarketplaceListing.listed_at.label("listed_at"),
            MarketplaceListing.created_at.label("created_at"),
            MarketplaceListing.listed_quantity.label("listed_quantity"),
            MarketplaceListing.inventory_observation.label("observation"),
            sold_units.label("sold_units"),
            cast(null(), String).label("rule_id"),
            cast(null(), DateTime).label("paused_at"),
            cast(null(), String).label("pause_code"),
            cast(null(), JSON).label("share_modes"),
            cast(null(), String).label("paused_reason"),
        )
        .join(Conversation, Conversation.id == MarketplaceListing.conversation_id)
        .where(
            MarketplaceListing.marketplace == "poshmark",
            MarketplaceListing.state.in_(LIVE_STATES),
            or_(Conversation.status.is_(None), Conversation.status != "sold"),
            MarketplaceListing.listed_quantity.is_(None) | (MarketplaceListing.listed_quantity > 0),
            anchor_expr <= cutoff,
        )
    )


def _load_notes(db: Session, rows) -> dict[str, dict[str, Any]]:
    from anteroom.services.vendoo_import import parse_notes

    conv_ids = {str(row.conversation_id) for row in rows if row.source == "listing" and row.conversation_id}
    if not conv_ids:
        return {}
    return {
        str(conv_id): parse_notes(raw)
        for conv_id, raw in db.query(Conversation.id, Conversation.notes).filter(Conversation.id.in_(conv_ids))
    }


def _inactivity_items(
    rows, clock: datetime, conversation_notes: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    from anteroom.services import marketplace_delist

    cutoff = clock - timedelta(days=INACTIVITY_ALERT_DAYS)
    stale: list[tuple[str, str, datetime, str]] = []
    for row in rows:
        if row.source != "listing":
            continue
        listing_id = str(row.listing_id or listing_id_from_url("poshmark", row.listing_url) or "")
        if not listing_id:
            continue
        if int(row.sold_units or 0) >= max(1, row.listed_quantity or 1):
            continue
        notes = (conversation_notes or {}).get(str(row.conversation_id)) or {}
        marks = notes.get("marketplaceMarks")
        mark = marks.get("poshmark") if isinstance(marks, dict) else None
        if isinstance(mark, dict) and mark.get("state") in {"sold", "not_listed"}:
            continue
        urls = {"poshmark": str(row.listing_url)} if row.listing_url else {}
        if "poshmark" in marketplace_delist.removed_marketplaces(notes, urls):
            continue
        if "poshmark" in marketplace_delist.reported_sales(notes):
            continue
        if _observation_excluded(row.observation, listing_id):
            continue
        anchor = _activity_anchor(row)
        if anchor is None or anchor > cutoff:
            continue
        stale.append((
            str(row.conversation_id),
            listing_id,
            anchor,
            str(row.title or "Untitled listing"),
        ))
    if not stale:
        return []
    stale.sort(key=lambda entry: (entry[2], entry[0], entry[1]))
    oldest_conv, _oldest_listing_id, oldest_anchor, oldest_title = stale[0]
    count = len(stale)
    age_days = max(0, int((clock - oldest_anchor).total_seconds() // 86_400))
    priority = "high" if oldest_anchor <= clock - timedelta(days=INACTIVITY_URGENT_DAYS) else "medium"
    remaining = max(0, POSHMARK_CLIFF_DAYS - age_days)
    detail = (
        f"Oldest: “{oldest_title}” — {age_days} days without a recorded Poshmark share or update."
    )
    if remaining:
        detail += f" It reaches the 60-day limit in {remaining} {'day' if remaining == 1 else 'days'}."
    else:
        detail += " It is already past the 60-day limit."
    detail += " Share or update them to reset Anteroom’s clock."
    samples = tuple(
        f"{conv_id}:{listing_id}:{anchor.isoformat()}"
        for conv_id, listing_id, anchor, _title in stale
    )
    return [{
        "key": INACTIVITY_KEY,
        "kind": INACTIVITY_KIND,
        "priority": priority,
        "title": f"{count} Poshmark {'listing' if count == 1 else 'listings'} need a share or update",
        "detail": detail[:240],
        "action_label": "Review Poshmark listings",
        "target": {"view": "listings", "conversation_id": oldest_conv},
        "occurred_at": _iso(oldest_anchor),
        "fingerprint": _fingerprint(priority, count, oldest_anchor.isoformat(), *samples),
    }]


def inactivity_attention_items(db: Session, *, now_utc: datetime) -> list[dict[str, Any]]:
    """One aggregate alert for active Poshmark listings approaching the 60-day cliff."""
    clock = _naive(now_utc) or _now()
    rows = db.execute(_inactivity_select(clock)).all()
    return _inactivity_items(rows, clock, _load_notes(db, rows))


def _pause_explanation(code: str) -> str:
    if code == "challenge":
        return "Poshmark asked for a verification check. Open Poshmark in Chrome, finish the check, then turn sharing back on."
    if code in {"signed_out", "cloud_disconnected"}:
        return "Poshmark needs to be reconnected in Settings → Connections, then turn sharing back on."
    if code == "rate_limited":
        return "Poshmark is limiting shares. Review the activity, then turn sharing back on when it is allowed."
    if code == "unconfirmed":
        return "A Poshmark share was not confirmed. Check the activity log, then turn sharing back on."
    if code == "schema_drift":
        return "Poshmark’s share flow changed. Anteroom needs an update before sharing can continue."
    return "Review the pause reason in Automations, then turn sharing back on."


def _sharing_modes(raw: Any) -> list[str]:
    if isinstance(raw, list) and raw:
        return [str(mode).strip().lower() for mode in raw]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip().lower()]
    return ["self"]


def _paused_select(clock: datetime):
    cutoff = clock - SHARING_PAUSE_ALERT_AFTER
    return (
        select(
            literal("paused").label("source"),
            cast(null(), String).label("conversation_id"),
            cast(null(), String).label("listing_id"),
            cast(null(), String).label("listing_url"),
            PromotionAutomation.name.label("title"),
            cast(null(), DateTime).label("last_activity_at"),
            cast(null(), DateTime).label("last_shared_at"),
            cast(null(), DateTime).label("listed_at"),
            cast(null(), DateTime).label("created_at"),
            cast(null(), Integer).label("listed_quantity"),
            cast(null(), JSON).label("observation"),
            literal(0).label("sold_units"),
            PromotionAutomation.id.label("rule_id"),
            PromotionAutomation.paused_at.label("paused_at"),
            PromotionAutomation.pause_code.label("pause_code"),
            PromotionAutomation.share_modes.label("share_modes"),
            PromotionAutomation.paused_reason.label("paused_reason"),
        )
        .where(
            PromotionAutomation.marketplace == "poshmark",
            PromotionAutomation.action == "share",
            PromotionAutomation.enabled.is_(False),
            PromotionAutomation.paused_at.isnot(None),
            PromotionAutomation.paused_at <= cutoff,
            PromotionAutomation.pause_code.is_(None)
            | ~PromotionAutomation.pause_code.in_(tuple(PAUSE_EXCLUDED_CODES)),
        )
    )


def _paused_items(rows, clock: datetime) -> list[dict[str, Any]]:
    paused = [
        row for row in rows
        if row.source == "paused" and "self" in _sharing_modes(row.share_modes)
    ]
    if not paused:
        return []
    paused.sort(key=lambda row: _naive(row.paused_at) or clock)
    oldest = paused[0]
    oldest_at = _naive(oldest.paused_at)
    if oldest_at is None:
        return []
    hours = max(1, int((clock - oldest_at).total_seconds() // 3600))
    code = pause_code(oldest.pause_code)
    explanation = _pause_explanation(code)
    count = len(paused)
    if count > 1:
        detail = (
            f"{count} Poshmark sharing rules are paused; longest: {oldest.title} ({hours} hours). "
            f"{explanation}"
        )
        title = f"{count} Poshmark sharing rules paused for {hours}+ hours"
    else:
        detail = f"{oldest.title} has been paused for {hours} hours. {explanation}"
        title = f"Poshmark sharing paused for {hours} hours"
    fingerprint = _fingerprint(*(
        f"{row.rule_id}:{pause_code(row.pause_code)}:{_iso(row.paused_at)}"
        for row in paused
    ))
    return [{
        "key": SHARING_PAUSED_KEY,
        "kind": SHARING_PAUSED_KIND,
        "priority": "high",
        "title": title[:200],
        "detail": detail[:240],
        "action_label": "Review sharing",
        "target": {"view": "automations"},
        "occurred_at": _iso(oldest_at),
        "fingerprint": fingerprint,
    }]


def paused_sharing_attention_items(db: Session, *, now_utc: datetime) -> list[dict[str, Any]]:
    """One high-priority alert when Poshmark self-sharing stays automatically paused over 24h."""
    clock = _naive(now_utc) or _now()
    return _paused_items(db.execute(_paused_select(clock)).all(), clock)


def attention_items(
    db: Session, *, now_utc: datetime, conversation_notes: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    clock = _naive(now_utc) or _now()
    rows = db.execute(union_all(_inactivity_select(clock), _paused_select(clock))).all()
    notes = conversation_notes if conversation_notes is not None else _load_notes(db, rows)
    return [*_inactivity_items(rows, clock, notes), *_paused_items(rows, clock)]
