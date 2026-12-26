"""At-floor eligibility, seller budget reservations and marketplace execution fences."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import batched
from zoneinfo import ZoneInfo

from sqlalchemy import false, select, update
from sqlalchemy.orm import Session, aliased

from anteroom.database import in_worker_session
from anteroom.models.automation import (
    ListingRefresh, MarketplaceRefresh, MarketplaceRelistLog, MarketplaceRelistRule, RelistScheduleCadence,
)
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Photo, new_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import background_tasks, clock, refresh_research, subscriptions
from anteroom.services.cadence_schedule import local_date, local_day_bounds_utc
from anteroom.services.listing_generate import photo_fingerprint
from anteroom.services.pending_edits import classify_marketplace_changes, marketplace_changes
from anteroom.services.relist_candidate import RelistCandidate, digest, general_price_locked_by_seller
from anteroom.services.seller_overrides import locked_paths, price_for
from anteroom.services.service_context import current

KIND = "floor_refresh"
COPY_TTL = timedelta(days=30)
COMPS_TTL = timedelta(hours=24)
ACTIVE = {"queued", "preparing", "staged", "executing"}
_PRELOAD_CHUNK_SIZE = 400


@dataclass
class _RulePreload:
    market_refreshes: dict[str, MarketplaceRefresh]
    parents: dict[str, ListingRefresh]
    lives: dict[tuple[str, str], MarketplaceListing]
    revisions: dict[str, ListingRevision]
    photos: dict[str, list[Photo]]


def fingerprint(db: Session, item: str, listing: dict, *, photos: list[Photo] | None = None) -> str:
    fields = ("brand", "sku", "category_path", "size", "condition", "flaws", "measurements", "material",
              "primaryColor", "secondaryColor", "weight_lb", "weight_oz", "package_dimensions_in", "quantity")
    item_photos = ConversationRepo(db).get_photos(item) if photos is None else photos
    return digest([[listing.get(key) for key in fields], photo_fingerprint(item_photos)])


def enabled(rule: MarketplaceRelistRule | None) -> bool:
    from anteroom.services.auto_relist import effective_price_floor

    return bool(rule and rule.enabled and rule.refresh_enabled and effective_price_floor(rule) is not None)


def fresh(at: datetime | None, now: datetime, ttl: timedelta) -> bool:
    return at is not None and at <= now < at + ttl


def viable(rule: MarketplaceRelistRule, midpoint: float, price: float) -> bool:
    from anteroom.services.auto_relist import effective_price_floor

    floor = effective_price_floor(rule)
    return bool(floor and min(midpoint, price) >= max(floor * 1.20, floor + 3))


def review(row: MarketplaceRefresh, reason: str) -> None:
    row.status, row.reason = "review_needed", reason


def _rule(db: Session, market: str) -> MarketplaceRelistRule | None:
    return db.query(MarketplaceRelistRule).filter_by(marketplace=market).first()


def list_refreshes(db: Session) -> dict:
    items = db.query(MarketplaceRefresh, Conversation.title).join(
        Conversation, Conversation.id == MarketplaceRefresh.conversation_id,
    ).order_by(MarketplaceRefresh.updated_at.desc())
    return {"items": [{"id": r.id, "conversation_id": r.conversation_id, "title": title or "Untitled",
                       "marketplace": r.marketplace, "status": r.status, "reason": r.reason, "cycles": r.cycles}
                      for r, title in items]}


def staged_prices(db: Session, items: set[str]) -> dict[tuple[str, str], float]:
    """Show the estimated restart price in cadence and preview before final native preflight."""
    if not items:
        return {}
    row, parent = MarketplaceRefresh, ListingRefresh
    staged = db.query(row.conversation_id, row.marketplace, parent.price).join(
        parent, parent.id == row.refresh_id,
    ).filter(row.conversation_id.in_(items), row.status == "staged")
    return {(cid, market): float(price_for({"price": price}, market) or price)
            for cid, market, price in staged if price}


def extra_cycle(db: Session, refresh_id: str, *, confirm: bool, keep: bool = False) -> dict:
    from anteroom.services.auto_relist import AutoRelistError

    row = db.get(MarketplaceRefresh, refresh_id, with_for_update=True)
    if not confirm or not row or row.status != "review_needed" or not enabled(_rule(db, row.marketplace)):
        raise AutoRelistError("Confirm an active marketplace refresh awaiting review.", 409)
    if keep and row.reason in {"cycle_cap_reached", "comps_below_threshold"}:
        row.status = "keep_at_floor"
    elif not keep and row.reason == "cycle_cap_reached":
        row.extra_cycles += 1
        row.status = "queued"
    elif not keep and row.reason in {"comps_unavailable", "rewrite_failed", "preparation_stopped", "credit_limit",
                                     "listing_changed", "validation_failed"}:
        parent = db.get(ListingRefresh, row.refresh_id, with_for_update=True)
        if not parent or parent.status == "preparing":
            raise AutoRelistError("Wait for the active preparation to finish.", 409)
        parent.attempts, parent.next_attempt_at, parent.reason = 0, None, None
        parent.status = row.status = "queued"
    else:
        raise AutoRelistError("An extra cycle cannot bypass the price and readiness checks.", 409)
    row.reason = None
    db.commit()
    return {"ok": True}


def _bounds(db: Session, now: datetime) -> tuple[datetime, datetime]:
    from anteroom.services.auto_relist import effective_cadence

    zone = ZoneInfo(effective_cadence(db).timezone)
    return local_day_bounds_utc(local_date(now, zone), zone)


def remaining(db: Session, rule: MarketplaceRelistRule, now: datetime) -> int:
    start, end = _bounds(db, now)
    used = db.query(MarketplaceRelistLog.id).filter(
        MarketplaceRelistLog.marketplace == rule.marketplace,
        MarketplaceRelistLog.candidate.isnot(None),
        MarketplaceRelistLog.created_at >= start, MarketplaceRelistLog.created_at < end,
        MarketplaceRelistLog.status.in_(("completed", "relist_pending", "down_needs_relist")),
    ).count()
    return max(0, min(rule.daily_cap, rule.max_regenerations_per_day) - used)


def holds(db: Session, rule: MarketplaceRelistRule, now: datetime) -> dict[str, tuple[str, bool]]:
    # Ordinary relisting must not deliver new General copy to an unapproved
    # marketplace or bypass a scheduled refresh while it is waiting.
    ml, parent = MarketplaceListing, ListingRefresh
    sent, published = aliased(ListingRevision), aliased(ListingRevision)
    behind = db.query(ml.conversation_id, ml.listing_id, sent.listing_json, published.listing_json).join(
        parent, parent.conversation_id == ml.conversation_id,
    ).join(published, published.id == parent.published_revision_id).outerjoin(
        sent, sent.id == ml.revision_id,
    ).join(Listing, Listing.conversation_id == ml.conversation_id).filter(
        ml.marketplace == rule.marketplace, ml.state.in_(LIVE_STATES),
        ml.revision_id.is_distinct_from(Listing.current_revision_id),
        (sent.created_at.is_(None) | published.created_at.is_(None) | (sent.created_at <= published.created_at)),
        ml.revision_id.is_distinct_from(parent.published_revision_id),
    )
    held = {
        cid: (identity, False)
        for cid, identity, sent_json, published_json in behind
        if identity and (
            not isinstance(sent_json, dict) or not isinstance(published_json, dict)
            or marketplace_changes(sent_json, published_json, rule.marketplace)
        )
    }
    if not enabled(rule):
        return held
    proof = _proven(db, rule, now)
    if not proof:
        return held
    protected = set(held)
    held.update({cid: (identity, False) for cid, (identity, _) in proof.items()})
    available = remaining(db, rule, now)
    for row in db.query(MarketplaceRefresh).filter_by(marketplace=rule.marketplace):
        if row.status == "keep_at_floor" and row.conversation_id not in protected:
            held.pop(row.conversation_id, None)
        elif row.status == "staged" and available and proof.get(row.conversation_id) == (row.listing_id, True):
            held[row.conversation_id] = (row.listing_id, True)
    return held


def _proven(db: Session, rule: MarketplaceRelistRule, now: datetime, cid: str | None = None) -> dict[str, tuple[str, bool]]:
    """Only a confirmed replacement of the same live ID can start the floor clock."""
    from anteroom.services.auto_relist import DEFAULT_EBAY_GTC_MINUTES, EBAY_GTC_CYCLE, effective_price_floor

    floor = effective_price_floor(rule)
    if not floor:
        return {}
    ml, log = MarketplaceListing, MarketplaceRelistLog
    rows = db.query(ml.conversation_id, ml.listing_id, ml.price_recorded_at, log.created_at).join(
        log, (log.conversation_id == ml.conversation_id) & (log.marketplace == ml.marketplace)
        & (log.new_listing_id == ml.listing_id) & (log.user_id == ml.user_id),
    ).filter(ml.marketplace == rule.marketplace, ml.state.in_(LIVE_STATES), ml.listed_price > 0,
             ml.listed_price <= floor, log.status == "completed", log.new_price > 0, log.new_price <= floor,
             ml.listing_id.isnot(None)).order_by(log.created_at)
    if cid:
        rows = rows.filter(ml.conversation_id == cid)
    age = timedelta(days=rule.min_age_days)
    if rule.marketplace == "ebay":
        age = EBAY_GTC_CYCLE - timedelta(minutes=rule.ebay_recreate_before_gtc_minutes or DEFAULT_EBAY_GTC_MINUTES)
    return {item: (listing_id, max(at, recorded or at) + age <= now) for item, listing_id, recorded, at in rows if listing_id}


def _manual(
    db: Session,
    live: MarketplaceListing,
    source: ListingRevision,
    parent: ListingRefresh,
    *,
    revisions: dict[str, ListingRevision] | None = None,
) -> bool:
    if live.revision_id == source.id:
        return False
    sent = (
        revisions.get(live.revision_id) if revisions is not None else db.get(ListingRevision, live.revision_id)
    ) if live.revision_id else None
    if not sent:
        return True
    changes = marketplace_changes(sent.listing_json, source.listing_json, live.marketplace)
    generated = None
    if parent.published_revision_id and source.source in {"auto_relist", "auto_relist_refresh"}:
        published = (
            revisions.get(parent.published_revision_id)
            if revisions is not None
            else db.get(ListingRevision, parent.published_revision_id)
        )
        if published and published.parent_revision_id:
            before = (
                revisions.get(published.parent_revision_id)
                if revisions is not None
                else db.get(ListingRevision, published.parent_revision_id)
            )
            if before:
                generated = marketplace_changes(before.listing_json, published.listing_json, live.marketplace)
    return classify_marketplace_changes(changes, generated) == "manual_pending"


def _preload_rule_candidates(
    db: Session,
    market: str,
    candidates: list[dict],
    market_refreshes: dict[str, MarketplaceRefresh],
) -> _RulePreload:
    cids = list(dict.fromkeys(item["conversation_id"] for item in candidates))
    candidate_pairs = {(item["conversation_id"], item["listing_id"]) for item in candidates}

    parents: dict[str, ListingRefresh] = {}
    lives: dict[tuple[str, str], MarketplaceListing] = {}
    photos: dict[str, list[Photo]] = {cid: [] for cid in cids}

    for chunk in batched(cids, _PRELOAD_CHUNK_SIZE):
        for parent in db.query(ListingRefresh).filter(ListingRefresh.conversation_id.in_(chunk)):
            parents[parent.conversation_id] = parent
        for ml in db.query(MarketplaceListing).filter(
            MarketplaceListing.conversation_id.in_(chunk),
            MarketplaceListing.marketplace == market,
        ):
            if ml.listing_id is not None:
                key = (ml.conversation_id, ml.listing_id)
                if key in candidate_pairs:
                    lives.setdefault(key, ml)
        for photo in db.query(Photo).filter(
            Photo.conversation_id.in_(chunk),
            Photo.marketplace.is_(None),
        ).order_by(Photo.display_order):
            photos[photo.conversation_id].append(photo)

    revision_ids: set[str] = set()
    for item in candidates:
        rev_id = item.get("revision_id")
        if rev_id:
            revision_ids.add(rev_id)
        cid = item["conversation_id"]
        live = lives.get((cid, item["listing_id"]))
        if live and live.revision_id and live.revision_id != rev_id:
            revision_ids.add(live.revision_id)
            parent = parents.get(cid)
            if parent and parent.published_revision_id:
                revision_ids.add(parent.published_revision_id)

    revisions: dict[str, ListingRevision] = {}
    if revision_ids:
        for chunk in batched(revision_ids, _PRELOAD_CHUNK_SIZE):
            for rev in db.query(ListingRevision).filter(ListingRevision.id.in_(chunk)):
                revisions[rev.id] = rev

    before_ids: set[str] = set()
    for item in candidates:
        cid = item["conversation_id"]
        rev_id = item.get("revision_id")
        live = lives.get((cid, item["listing_id"]))
        parent = parents.get(cid)
        if not live or not rev_id or live.revision_id == rev_id or not parent or not parent.published_revision_id:
            continue
        source = revisions.get(rev_id)
        if source and source.source in {"auto_relist", "auto_relist_refresh"}:
            published = revisions.get(parent.published_revision_id)
            if published and published.parent_revision_id and published.parent_revision_id not in revisions:
                before_ids.add(published.parent_revision_id)

    if before_ids:
        for chunk in batched(before_ids, _PRELOAD_CHUNK_SIZE):
            for rev in db.query(ListingRevision).filter(ListingRevision.id.in_(chunk)):
                revisions[rev.id] = rev

    return _RulePreload(
        market_refreshes=market_refreshes,
        parents=parents,
        lives=lives,
        revisions=revisions,
        photos=photos,
    )


def _stage(
    db: Session,
    item: dict,
    rule: MarketplaceRelistRule,
    now: datetime,
    preload: _RulePreload | None = None,
) -> ListingRefresh | None:
    cid, market = item["conversation_id"], rule.marketplace
    rev_id = item["revision_id"]
    if preload is not None:
        source = preload.revisions.get(rev_id) if rev_id else None
        live = preload.lives.get((cid, item["listing_id"]))
    else:
        source = db.get(ListingRevision, rev_id) if rev_id else None
        live = db.query(MarketplaceListing).filter_by(
            conversation_id=cid, marketplace=market, listing_id=item["listing_id"],
        ).first()
    if not source or not live:
        return None
    if preload is not None:
        row = preload.market_refreshes.get(cid)
    else:
        row = db.query(MarketplaceRefresh).filter_by(conversation_id=cid, marketplace=market).first()
    if row and row.status in ("keep_at_floor", "executing"):
        return None
    if preload is not None:
        parent = preload.parents.get(cid)
        item_photos = preload.photos.get(cid, [])
    else:
        parent = db.query(ListingRefresh).filter_by(conversation_id=cid).first()
        item_photos = None
    facts: str | None = None
    if not parent:
        facts = fingerprint(db, cid, source.listing_json, photos=item_photos)
        parent = ListingRefresh(id=new_id(), conversation_id=cid, source_revision_id=source.id,
                                input_fingerprint=facts, status="queued")
        db.add(parent)
        db.flush()
        if preload is not None:
            preload.parents[cid] = parent
    if not row:
        row = MarketplaceRefresh(conversation_id=cid, marketplace=market, listing_id=item["listing_id"],
                                 refresh_id=parent.id, source_revision_id=source.id, status="queued",
                                 cycles=0, extra_cycles=0)
        db.add(row)
        if preload is not None:
            preload.market_refreshes[cid] = row
    if row.listing_id != item["listing_id"]:
        row.listing_id, row.status, row.attempt_id = item["listing_id"], "queued", None
    if row.cycles >= rule.max_refresh_cycles + row.extra_cycles:
        review(row, "cycle_cap_reached")
        return None
    if _manual(db, live, source, parent, revisions=preload.revisions if preload is not None else None):
        review(row, "manual_pending")
        return None
    if not rule.replace_locked_copy and locked_paths(source.listing_json) & {"title", "description", "tags"}:
        review(row, "locked_copy")
        return None
    if general_price_locked_by_seller(db, cid, market, item["listing_id"], source):
        review(row, "locked_price")
        return None
    if (row.status == "review_needed" and row.reason not in {"manual_pending", "locked_copy", "locked_price", "cycle_cap_reached"}
            and (row.source_revision_id == source.id or row.reason not in {"validation_failed", "listing_changed"})):
        return None
    if parent.source_revision_id != source.id:
        if parent.status == "preparing":
            return None
        if parent.published_revision_id != source.id:
            parent.copy_json = parent.comps_at = parent.copy_at = None
            parent.attempts, parent.next_attempt_at = 0, None
        parent.source_revision_id = source.id
    row.source_revision_id, row.reason = source.id, None
    if facts is None:
        facts = fingerprint(db, cid, source.listing_json, photos=item_photos)
    if facts != parent.input_fingerprint:
        parent.input_fingerprint, parent.copy_at, parent.comps_at = facts, None, None
    if fresh(parent.comps_at, now, COMPS_TTL) and parent.midpoint and parent.price:
        if not viable(rule, parent.midpoint, parent.price):
            review(row, "comps_below_threshold")
            return None
        if parent.copy_json and fresh(parent.copy_at, now, COPY_TTL):
            row.status = "staged"
            return None
    row.status = "preparing" if parent.status == "preparing" else "queued"
    return parent


def discover(db: Session, rules: list[MarketplaceRelistRule], now: datetime) -> None:
    """Reserve preparation work separately from marketplace slots. No outside calls here."""
    from anteroom.services.auto_relist import eligible_candidates, is_due_for_relist, lock_relist_cadence

    rules = [r for r in rules if enabled(r)]
    if not rules:
        return
    lock_relist_cadence(db)
    if db.get_bind().dialect.name == "sqlite":
        # Serialize desktop discovery with manual runs before reading the daily budget.
        db.execute(update(ListingRefresh).where(false()).values(status=ListingRefresh.status))
    cadence = db.query(RelistScheduleCadence).first()
    start, end = _bounds(db, now)
    left = (cadence.preparation_daily_cap if cadence else 10) - db.query(BackgroundTask.id).filter(
        BackgroundTask.kind == KIND, BackgroundTask.created_at >= start, BackgroundTask.created_at < end,
    ).count()
    for rule in rules:
        lead = timedelta(hours=23, minutes=30) if rule.marketplace == "ebay" else timedelta()
        proof = _proven(db, rule, now + lead)
        if not proof:
            continue
        items = eligible_candidates(db, rule, now, ignore_cap=True, discovery=True)
        budget = remaining(db, rule, now)
        market_refreshes = {
            row.conversation_id: row
            for row in db.query(MarketplaceRefresh).filter_by(marketplace=rule.marketplace)
        }
        reserved = {
            cid for cid, row in market_refreshes.items()
            if row.status in {"preparing", "staged"} and proof.get(cid) == (row.listing_id, True)
        }
        budget -= len(reserved)
        candidates = [
            item for item in items
            if proof.get(item["conversation_id"]) == (item["listing_id"], True)
            and not (rule.marketplace == "ebay" and is_due_for_relist("ebay", item["listed_at"], rule, now))
            and (budget > 0 or item["conversation_id"] in reserved)
        ]
        if not candidates:
            continue
        preload = _preload_rule_candidates(db, rule.marketplace, candidates, market_refreshes)
        for item in candidates:
            cid = item["conversation_id"]
            if budget <= 0 and cid not in reserved:
                continue
            parent = _stage(db, item, rule, now, preload)
            if not parent:
                row = market_refreshes.get(cid)
                if row and row.status == "staged" and cid not in reserved:
                    budget -= 1
                continue
            if parent.task_id and parent.status == "preparing":
                task = db.get(BackgroundTask, parent.task_id)
                if task and task.status in background_tasks.ACTIVE:
                    continue
                if (task and task.status == "cancelled") or parent.attempts >= 3:
                    parent.status, parent.reason = "review_needed", "preparation_stopped"
                    for peer in db.query(MarketplaceRefresh).filter(
                        MarketplaceRefresh.refresh_id == parent.id,
                        MarketplaceRefresh.status.in_(("preparing", "queued")),
                    ):
                        review(peer, "preparation_stopped")
                    continue
                parent.status = "queued"
            if left <= 0 or (parent.next_attempt_at and now < parent.next_attempt_at):
                continue
            # Serialize admission with manual generation and draft edits.
            db.query(Conversation.id).filter_by(id=cid).with_for_update().one()
            if db.query(BackgroundTask.id).filter(
                BackgroundTask.conversation_id == cid, BackgroundTask.status.in_(background_tasks.ACTIVE),
            ).first():
                continue
            prior = db.get(BackgroundTask, parent.task_id) if parent.task_id and parent.attempts else None
            reference = prior.payload["reference"] if prior else new_id()
            task = BackgroundTask(id=new_id(), conversation_id=cid, kind=KIND, status="queued", created_at=now,
                                  payload={"refresh_id": parent.id, "revision_id": parent.source_revision_id,
                                           "reference": reference})
            db.add(task)
            db.query(MarketplaceRefresh).filter_by(refresh_id=parent.id, status="queued").update({"status": "preparing"})
            parent.status, parent.task_id = "preparing", task.id
            if current() is not None:
                background_tasks._wake_worker_on_commit(db)
            left -= 1
            if cid not in reserved:
                budget -= 1
            db.flush()
        db.flush()


def _work(db: Session, task_id: str, token: str | None, now: datetime, step: str, value=None):
    """Fence every provider boundary against stopped tasks, edits, and changed seller rules."""
    from anteroom.services.listing_result import ListingProblem
    from anteroom.services.relist_candidate import require_available

    if token:
        background_tasks.check_write_lease(db, task_id, token)
    task = db.get(BackgroundTask, task_id)
    if not task or task.status != "running":
        return None
    parent = db.get(ListingRefresh, task.payload["refresh_id"], with_for_update=True)
    if not parent or parent.task_id != task_id or parent.status != "preparing":
        return None
    cid = parent.conversation_id
    rows = db.query(MarketplaceRefresh).filter(
        MarketplaceRefresh.refresh_id == parent.id, MarketplaceRefresh.status.in_(("preparing", "queued")),
    ).all()
    reason = None
    source = None
    try:
        source = require_available(db, cid, task.payload["revision_id"])
        if fingerprint(db, cid, source.listing_json) != parent.input_fingerprint:
            reason = "listing_changed"
    except ListingProblem:
        reason = "listing_changed"
    allowed = []
    for row in rows:
        rule = _rule(db, row.marketplace)
        live = db.query(MarketplaceListing).filter_by(
            conversation_id=cid, marketplace=row.marketplace, listing_id=row.listing_id,
        ).first()
        if reason or not rule or not enabled(rule) or not live or live.state not in LIVE_STATES:
            review(row, reason or "listing_changed")
        elif _proven(db, rule, now, cid).get(cid, (None, False))[0] != row.listing_id:
            review(row, "listing_changed")
        elif row.cycles >= rule.max_refresh_cycles + row.extra_cycles:
            review(row, "cycle_cap_reached")
        elif source and _manual(db, live, source, parent):
            review(row, "manual_pending")
        elif source and not rule.replace_locked_copy and locked_paths(source.listing_json) & {"title", "description", "tags"}:
            review(row, "locked_copy")
        elif source and general_price_locked_by_seller(db, cid, row.marketplace, row.listing_id, source):
            review(row, "locked_price")
        else:
            allowed.append((row, rule))
    ref = task.payload["reference"]
    if step == "begin":
        parent.attempts += 1
    if not allowed or not source:
        parent.status, parent.reason = "review_needed", reason or "listing_changed"
        db.commit()
        return None
    if step == "error":
        reason = str(value)
        terminal = parent.attempts >= 3 or reason == "credit_limit"
        parent.reason = reason
        parent.status = "review_needed" if terminal else "queued"
        parent.next_attempt_at = None if terminal else now + timedelta(minutes=30 * 2 ** (parent.attempts - 1))
        for row, _ in allowed:
            row.status, row.reason = parent.status, reason
        db.commit()
        return None
    if step == "begin" and not fresh(parent.comps_at, now, COMPS_TTL):
        charge = subscriptions.reserve_comps_refresh(db, cid, reference_id=ref)
        for row, _ in allowed:
            row.status = "preparing"
        db.commit()
        return ("comps", source.listing_json, charge, cid, parent.attempts)
    if step == "comps" and value is not None:
        parent.midpoint, parent.price = value
        parent.comps_at = now
    if step == "copy":
        parent.copy_json, parent.copy_at = value, now
    sufficient = []
    for row, rule in allowed:
        if not parent.midpoint or not parent.price or not viable(rule, parent.midpoint, parent.price):
            review(row, "comps_below_threshold")
        else:
            sufficient.append(row)
    if not sufficient:
        parent.status, parent.reason = "review_needed", "comps_below_threshold"
    elif not parent.copy_json or not fresh(parent.copy_at, now, COPY_TTL):
        db.commit()
        subscriptions.charge_ai_listing(db, cid, reference_id=ref)
        db.commit()
        return ("copy", source.listing_json, None, cid, parent.attempts)
    else:
        parent.status, parent.reason, parent.next_attempt_at = "staged", None, None
        parent.attempts = 0
        for row in sufficient:
            row.status, row.reason = "staged", None
    db.commit()
    return None


async def _prepare(task_id: str, token: str | None, moment: datetime | None) -> None:
    async def step(name, value=None):
        return await in_worker_session(_work, task_id, token, moment or clock.naive_utc_now(), name, value)

    try:
        work = await step("begin")
        if work and work[0] == "comps":
            _, listing, charge, cid, attempts = work
            result = await refresh_research.sold_prices(listing)
            if not result:
                if charge and attempts >= 3:
                    await in_worker_session(subscriptions.refund_comps_refresh, cid, charge)
                await step("error", "comps_unavailable")
                return
            work = await step("comps", result)
        if work and work[0] == "copy":
            try:
                copy = await refresh_research.rewrite(work[1])
            except (RuntimeError, ValueError, TimeoutError):
                await step("error", "rewrite_failed")
                return
            await step("copy", copy)
    except subscriptions.PlanLimitError:
        await step("error", "credit_limit")


async def hosted_handler(task_id, token, task):
    await _prepare(task_id, token, None)
    return False  # Let the worker settle the lease.


def _claim(db: Session, task_id: str, now: datetime) -> bool:
    claimed = db.execute(update(BackgroundTask).where(
        BackgroundTask.id == task_id, BackgroundTask.kind == KIND, BackgroundTask.status == "queued",
    ).values(status="running", leased_until=now + timedelta(minutes=20)).returning(BackgroundTask.id)).first()
    db.commit()
    return bool(claimed)


def _finish(db: Session, task_id: str, status: str) -> None:
    db.execute(update(BackgroundTask).where(
        BackgroundTask.id == task_id, BackgroundTask.status == "running",
    ).values(status=status, leased_until=None))
    db.commit()


async def run_desktop(task_id: str, moment: datetime | None = None) -> None:
    if not await in_worker_session(_claim, task_id, moment or clock.naive_utc_now()):
        return
    status = "failed"
    try:
        async with asyncio.timeout(1100):
            await _prepare(task_id, None, moment)
        status = "completed"
    finally:
        await in_worker_session(_finish, task_id, status)


def desktop_queue(db: Session, now: datetime) -> list[str]:
    db.execute(update(BackgroundTask).where(
        BackgroundTask.kind == KIND, BackgroundTask.status == "running", BackgroundTask.leased_until <= now,
    ).values(status="failed", leased_until=None))
    db.commit()
    return list(db.scalars(select(BackgroundTask.id).filter_by(kind=KIND, status="queued")))


def target(db: Session, cid: str, market: str) -> MarketplaceRefresh | None:
    return db.query(MarketplaceRefresh).filter_by(conversation_id=cid, marketplace=market).with_for_update().first()


def candidate_for(db: Session, entry: dict, now: datetime) -> RelistCandidate | None:
    rule = db.get(MarketplaceRelistRule, entry["rule_id"])
    row = target(db, entry["conversation_id"], entry["marketplace"])
    if (not row or not rule or not enabled(rule) or row.status != "staged" or not remaining(db, rule, now)
            or row.source_revision_id != entry["revision_id"] or row.listing_id != entry["listing_id"]
            or row.cycles >= rule.max_refresh_cycles + row.extra_cycles):
        return None
    parent = db.get(ListingRefresh, row.refresh_id)
    source = db.get(ListingRevision, row.source_revision_id)
    if rule.marketplace == "ebay" and parent and entry["listed_at"]:
        from anteroom.services.auto_relist import DEFAULT_EBAY_GTC_MINUTES, EBAY_GTC_CYCLE

        window = timedelta(minutes=rule.ebay_recreate_before_gtc_minutes or DEFAULT_EBAY_GTC_MINUTES)
        opening = now - (now - entry["listed_at"]) % EBAY_GTC_CYCLE + EBAY_GTC_CYCLE - window
        if not parent.copy_at or not parent.comps_at or max(parent.copy_at, parent.comps_at) > opening:
            return None
    if (not parent or not parent.copy_json or not parent.price or not parent.midpoint or not source
            or not fresh(parent.comps_at, now, COMPS_TTL) or not fresh(parent.copy_at, now, COPY_TTL)
            or parent.input_fingerprint != fingerprint(db, row.conversation_id, source.listing_json)
            or not viable(rule, parent.midpoint, parent.price)):
        return None
    copy = parent.copy_json
    return RelistCandidate(row.conversation_id, rule.marketplace, row.listing_id, row.source_revision_id,
                           row.id, copy["title"], copy["description"], parent.price, tuple(copy["tags"]),
                           rule.replace_locked_copy, managed=True)


def validate(db: Session, frozen: dict, rule: MarketplaceRelistRule, cid: str, revision_id: str,
             listing_id: str, now: datetime, *, reserve: bool = False) -> bool:
    if not frozen.get("managed"):
        return True
    row = target(db, cid, rule.marketplace)
    if (not row or not enabled(rule) or row.id != frozen["refresh_id"] or row.listing_id != listing_id
            or row.source_revision_id != revision_id or row.cycles >= rule.max_refresh_cycles + row.extra_cycles):
        return False
    parent = db.get(ListingRefresh, row.refresh_id)
    source = db.get(ListingRevision, revision_id)
    if (not parent or not source or not parent.midpoint or not parent.price
            or not fresh(parent.comps_at, now, COMPS_TTL) or not fresh(parent.copy_at, now, COPY_TTL)
            or not viable(rule, parent.midpoint, frozen["price"])
            or parent.input_fingerprint != fingerprint(db, cid, source.listing_json)
            or (not rule.replace_locked_copy and locked_paths(source.listing_json) & {"title", "description", "tags"})
            or general_price_locked_by_seller(db, cid, rule.marketplace, listing_id, source)):
        return False
    if reserve:
        if row.status != "staged" or not remaining(db, rule, now) or _proven(db, rule, now, cid).get(cid) != (listing_id, True):
            return False
        row.status, row.attempt_id = "executing", frozen["attempt_id"]
        return True
    return row.status == "executing" and row.attempt_id == frozen["attempt_id"]


def release(db: Session, log: MarketplaceRelistLog) -> None:
    if log.candidate and log.candidate.get("managed"):
        row = db.get(MarketplaceRefresh, log.candidate["refresh_id"])
        if row and row.attempt_id == log.id:
            row.status, row.attempt_id = "staged", None


def settle(db: Session, log: MarketplaceRelistLog) -> None:
    if not log.candidate or not log.candidate.get("managed") or log.status == "relist_pending":
        return
    row = target(db, log.conversation_id, log.marketplace)
    if not row or row.attempt_id != log.id or row.status == "completed":
        return
    if log.status != "completed" or not log.new_listing_id or not log.price_revision_id:
        from anteroom.services.auto_relist import is_chrome_disconnect_relist_reason

        if log.status != "down_needs_relist" or log.native_job_id or not is_chrome_disconnect_relist_reason(log.reason):
            review(row, "replacement_failed")
        return
    row.status, row.completed_at, row.reason = "completed", log.created_at, None
    row.cycles += 1
    parent = db.get(ListingRefresh, row.refresh_id)
    if not parent:
        return
    parent.published_revision_id = log.price_revision_id
    parent.source_revision_id = log.price_revision_id
    # Another opted-in marketplace may still be aging at its verified floor.
    # Record that intent without starting its preparation or moving its sent pointer.
    peers = {peer.marketplace: peer for peer in db.query(MarketplaceRefresh).filter_by(refresh_id=parent.id)}
    for rule in db.query(MarketplaceRelistRule).filter_by(enabled=True, refresh_enabled=True):
        if rule.marketplace in peers or not enabled(rule):
            continue
        proof = _proven(db, rule, log.created_at, log.conversation_id).get(log.conversation_id)
        if not proof:
            continue
        original = db.get(ListingRevision, log.original_revision_id) if log.original_revision_id else None
        if (not original
                or (not rule.replace_locked_copy and locked_paths(original.listing_json) & {"title", "description", "tags"})
                or general_price_locked_by_seller(db, log.conversation_id, rule.marketplace, proof[0], original)):
            continue
        live = db.query(MarketplaceListing).filter_by(conversation_id=log.conversation_id, marketplace=rule.marketplace,
                                                      listing_id=proof[0]).first()
        if not live or live.revision_id != original.id:
            continue
        db.add(MarketplaceRefresh(conversation_id=log.conversation_id, marketplace=rule.marketplace,
                                  listing_id=proof[0], refresh_id=parent.id, source_revision_id=log.price_revision_id,
                                  status="queued"))
    for peer in peers.values():
        if peer.id != row.id and peer.status in ("queued", "staged", "preparing"):
            if peer.source_revision_id == log.original_revision_id:
                peer.source_revision_id = log.price_revision_id
