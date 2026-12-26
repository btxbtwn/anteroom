"""Save price drops onto Studio listings, one at a time or as a batch markdown.

A drop is a ``price_drop`` revision and nothing else: it never calls Vendoo,
queues a send, lists or delists. The listing then carries unsent edits until
the seller presses Update Vendoo on it.

The batch preview uses only the seller's own sales and prior drops. Sold comps
are a web search that takes minutes per listing, so they stay on the
single-listing dialog.
"""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.services import listing_persistence
from anteroom.services.validation import normalize_listing_dropdowns, validate_listing
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo, RevisionConflict
from anteroom.services.price_drop import (
    PRICE_DROP_SOURCE,
    PRICE_RESTART_SOURCE,
    apply_price_to_listing,
    build_preview,
    listing_price,
    whole_dollars,
)

NO_PRICE = "Listing has no price to drop"
NOT_LOWER = "New price must be lower than the current price"
UNCHANGED = "New price matches the current price"
BUSY = "Anteroom is generating or sending this listing"
CHANGED = "This listing changed since you reviewed it"
NOT_FOUND = "Conversation not found"


class PriceDropError(ValueError):
    """A listing that cannot take this drop; ``status`` is the HTTP status a route should use."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def listing_busy(conv_id: str, db: Session) -> bool:
    """Whether Studio is generating, answering about, or sending this listing right now."""
    from anteroom.models.job import ACTIVE_JOB_STATUSES
    from anteroom.services import activity
    from anteroom.services.streaming import active_generation
    from anteroom.models.background_task import BackgroundTask

    return bool(db.scalar(select(BackgroundTask.id).where(
        BackgroundTask.conversation_id == conv_id, BackgroundTask.status.in_(("queued", "running"))).limit(1))
        or active_generation(conv_id) or activity.running(conv_id) or any(
        job.status in ACTIVE_JOB_STATUSES for job in JobRepo(db).list_by_conversation(conv_id)
    ))


def current_listing(conv_id: str, db: Session) -> tuple[dict, list]:
    """The newest revision's listing and every revision, newest first."""
    if not ConversationRepo(db).get(conv_id):
        raise PriceDropError(NOT_FOUND, 404)
    revisions = ListingRepo(db).get_revisions(conv_id)
    if not revisions or not isinstance(revisions[0].listing_json, dict):
        raise PriceDropError(NO_PRICE)
    listing = copy.deepcopy(revisions[0].listing_json)
    if listing_price(listing) is None:
        raise PriceDropError(NO_PRICE)
    return listing, revisions


def _current_listing_revision(conv_id: str, db: Session) -> tuple[Any, Any, dict[str, Any]]:
    """The current Listing row, its current ListingRevision, and a mutable copy of its listing_json."""
    listing_repo = ListingRepo(db)
    current_row = listing_repo.get_current(conv_id)
    revision = (
        listing_repo.get_revision(current_row.current_revision_id)
        if current_row is not None and current_row.current_revision_id
        else None
    )
    if revision is None or not isinstance(revision.listing_json, dict):
        raise PriceDropError(NO_PRICE)
    listing = copy.deepcopy(revision.listing_json)
    if listing_price(listing) is None:
        raise PriceDropError(NO_PRICE)
    return current_row, revision, listing


def apply_price_drop(
    conv_id: str,
    price: float,
    db: Session,
    *,
    expected_revision_id: str,
    allow_increase: bool = False,
) -> dict[str, Any]:
    """Save a confirmed whole-dollar price as a ``price_drop`` (or ``price_restart``) revision and commit."""
    from anteroom.services.listing_generate import (
        propagate_general_size,
        sanitize_listing_sizes,
    )
    from anteroom.models.conversation import Conversation
    from anteroom.models.background_task import BackgroundTask

    # Serialize with draft submission before reading the reviewed revision.
    if db.scalar(select(Conversation.id).where(Conversation.id == conv_id).with_for_update()) is None:
        raise PriceDropError(NOT_FOUND, 404)
    if db.scalar(select(BackgroundTask.id).where(
            BackgroundTask.conversation_id == conv_id,
            BackgroundTask.status.in_(("queued", "running"))).limit(1)):
        raise PriceDropError(BUSY, 409)

    current_row, revision, listing = _current_listing_revision(conv_id, db)
    if not expected_revision_id or revision.id != expected_revision_id:
        raise PriceDropError(CHANGED, 409)
    current = listing_price(listing)
    target = whole_dollars(price)
    if current is not None:
        if not allow_increase and target >= current:
            raise PriceDropError(NOT_LOWER)
        if allow_increase and round(current, 2) == float(target):
            raise PriceDropError(UNCHANGED)
    source = PRICE_RESTART_SOURCE if (allow_increase and current is not None and target > current) else PRICE_DROP_SOURCE

    updated = apply_price_to_listing(listing, target)
    sanitize_listing_sizes(updated)
    propagate_general_size(updated)
    normalize_listing_dropdowns(updated)

    from anteroom.services.photo_roles import roles_for_conversation

    photos = ConversationRepo(db).get_photos(conv_id)
    validation = validate_listing(updated, len(photos), require_photos=True,
                                  photo_roles=roles_for_conversation(db, conv_id, photos))
    try:
        saved_revision = listing_persistence.save_revision(
            db,
            conv_id=conv_id,
            listing_json=updated,
            source=source,
            parent_revision_id=expected_revision_id,
            expected_revision_id=expected_revision_id,
            commit=False,
        )
    except RevisionConflict as exc:
        db.rollback()
        raise PriceDropError(CHANGED, 409) from exc
    if current_row:
        current_row.validation_status = "valid" if validation.valid else "error"
        current_row.validation_errors = validation.errors + validation.warnings

    db.commit()
    return {
        "revision_id": saved_revision.id,
        "price": target,
        "previous_price": current,
        "validation": validation,
    }


def _cover_url(conv, covers: dict[str, tuple[str, str | None]]) -> str | None:
    from anteroom.services.photos import cover_thumb_url
    from anteroom.services.vendoo_import import parse_notes

    cover = covers.get(conv.id)
    if cover:
        return cover_thumb_url(*cover)
    return str(parse_notes(conv.notes).get("vendooCoverUrl") or "") or None


def _batch_reads(db: Session, conv_ids: list[str]) -> tuple[dict, dict, set[str]]:
    """Everything the review reads for a batch, in a fixed number of queries.

    Each query is a network round trip on the hosted database, so the batch
    never reads per listing. Revisions carry only their small stored fields
    (``inventory_fields``): price, brand and category are all a markdown needs,
    and the full marketplace forms can be hundreds of KB each.
    """
    from types import SimpleNamespace

    from anteroom.models.background_task import BackgroundTask
    from anteroom.models.conversation import Conversation
    from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
    from anteroom.models.listing import ListingRevision

    convs: dict[str, Any] = {}
    revisions: dict[str, list[Any]] = {conv_id: [] for conv_id in conv_ids}
    busy: set[str] = set()
    for start in range(0, len(conv_ids), _ID_BATCH):
        batch = conv_ids[start : start + _ID_BATCH]
        for row in db.execute(select(Conversation.id, Conversation.title, Conversation.notes)
                              .where(Conversation.id.in_(batch))):
            convs[row.id] = row
        for row in db.execute(select(ListingRevision.id, ListingRevision.conversation_id, ListingRevision.source,
                                     ListingRevision.parent_revision_id, ListingRevision.created_at,
                                     ListingRevision.inventory_fields)
                              .where(ListingRevision.conversation_id.in_(batch))
                              .order_by(ListingRevision.created_at.desc())):
            revisions[row.conversation_id].append(SimpleNamespace(
                id=row.id, source=row.source, parent_revision_id=row.parent_revision_id,
                created_at=row.created_at, listing_json=row.inventory_fields))
        busy.update(conv_id for conv_id in db.scalars(select(BackgroundTask.conversation_id).where(
            BackgroundTask.conversation_id.in_(batch), BackgroundTask.status.in_(("queued", "running")))) if conv_id)
        busy.update(conv_id for conv_id in db.scalars(select(Job.conversation_id).where(
            Job.conversation_id.in_(batch), Job.status.in_(ACTIVE_JOB_STATUSES))) if conv_id)
    return convs, revisions, busy


# SQLite binds each id in an IN clause as its own variable; older builds stop at 999.
_ID_BATCH = 500


def batch_preview(conv_ids: list[str], db: Session) -> list[dict[str, Any]]:
    """One review row per listing, in the order asked, with its suggested markdown.

    A listing that cannot be marked down comes back with ``skip_reason`` set
    rather than failing the batch.
    """
    from anteroom.services import activity
    from anteroom.services.sell_through import collect_outcomes, listing_age_days
    from anteroom.services.streaming import active_generation

    ids = list(dict.fromkeys(conv_ids))
    covers = ConversationRepo(db).cover_photos(ids)
    outcomes = collect_outcomes(db)
    convs, revisions_by_id, busy = _batch_reads(db, ids)
    direct = MarketplaceListingRepo(db).summaries(ids)
    rows: list[dict[str, Any]] = []
    for conv_id in ids:
        conv = convs.get(conv_id)
        row: dict[str, Any] = {
            "conversation_id": conv_id,
            "title": ((conv.title or "").strip() or "Untitled") if conv else "Untitled",
            "cover_photo_url": _cover_url(conv, covers) if conv else None,
            "revision_id": None,
            "current_price": None,
            "suggested_price": None,
            "suggested_effective_percent": None,
            "suggested_mode": None,
            "suggested_reason": "",
            "age_days": None,
            "skip_reason": None,
        }
        rows.append(row)
        if conv is None:
            row["skip_reason"] = "It is no longer in Anteroom"
            continue
        revisions = revisions_by_id.get(conv_id) or []
        if not revisions or listing_price(revisions[0].listing_json) is None:
            row["skip_reason"] = NO_PRICE
            continue
        age_days = listing_age_days(conv.notes, direct.get(conv_id, {}))
        preview = build_preview(revisions[0].listing_json, revisions, sold_outcomes=outcomes, age_days=age_days)
        row.update(
            revision_id=revisions[0].id,
            current_price=preview["current_price"],
            suggested_price=preview["suggested_price"],
            suggested_effective_percent=preview["suggested_effective_percent"],
            suggested_mode=preview["suggested_mode"],
            suggested_reason=preview["suggested_reason"],
            age_days=age_days,
        )
        if conv_id in busy or active_generation(conv_id) or activity.running(conv_id):
            row["skip_reason"] = BUSY
        elif preview["suggested_price"] >= preview["current_price"]:
            row["skip_reason"] = "The price is already as low as it goes"
    return rows


def _batch_apply_reads(
    db: Session,
    sorted_ids: list[str],
) -> tuple[set[str], set[str], dict[str, Any], dict[str, Any]]:
    """Lock target conversations in sorted order and preload busy flags, Listings, and current revisions."""
    from anteroom.models.background_task import BackgroundTask
    from anteroom.models.conversation import Conversation
    from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
    from anteroom.models.listing import Listing, ListingRevision

    existing: set[str] = set()
    busy: set[str] = set()
    listings: dict[str, Any] = {}
    revisions: dict[str, Any] = {}
    for start in range(0, len(sorted_ids), _ID_BATCH):
        batch = sorted_ids[start : start + _ID_BATCH]
        # Lock in ascending conversation_id order to prevent AB-BA deadlocks across concurrent batches.
        locked = list(
            db.scalars(
                select(Conversation.id)
                .where(Conversation.id.in_(batch))
                .order_by(Conversation.id)
                .with_for_update()
            )
        )
        if not locked:
            continue
        existing.update(locked)
        busy.update(
            conv_id
            for conv_id in db.scalars(
                select(BackgroundTask.conversation_id).where(
                    BackgroundTask.conversation_id.in_(locked),
                    BackgroundTask.status.in_(("queued", "running")),
                )
            )
            if conv_id
        )
        busy.update(
            conv_id
            for conv_id in db.scalars(
                select(Job.conversation_id).where(
                    Job.conversation_id.in_(locked),
                    Job.status.in_(ACTIVE_JOB_STATUSES),
                )
            )
            if conv_id
        )
        for listing_row, rev_row in db.execute(
            select(Listing, ListingRevision)
            .outerjoin(ListingRevision, ListingRevision.id == Listing.current_revision_id)
            .where(Listing.conversation_id.in_(locked))
        ):
            listings[listing_row.conversation_id] = listing_row
            if rev_row is not None:
                revisions[listing_row.conversation_id] = rev_row
    return existing, busy, listings, revisions


def _batch_item_photos(db: Session, conv_ids: list[str]) -> dict[str, list[Any]]:
    """Item-only photos for each conversation, in display_order, in batched queries."""
    from anteroom.models.conversation import Photo

    photos_by_conv: dict[str, list[Any]] = {}
    for start in range(0, len(conv_ids), _ID_BATCH):
        batch = conv_ids[start : start + _ID_BATCH]
        for photo in db.scalars(
            select(Photo)
            .where(Photo.conversation_id.in_(batch), Photo.marketplace.is_(None))
            .order_by(Photo.conversation_id, Photo.display_order)
        ):
            photos_by_conv.setdefault(photo.conversation_id, []).append(photo)
    return photos_by_conv


def batch_apply(drops: list[dict[str, Any]], db: Session) -> dict[str, list[dict[str, Any]]]:
    """Save each confirmed drop; report the ones that could not be saved instead of stopping.

    Each drop is ``{"conversation_id", "price", "expected_revision_id"}``.
    """
    from anteroom.services import activity
    from anteroom.services.listing_generate import (
        propagate_general_size,
        sanitize_listing_sizes,
    )
    from anteroom.services.photo_roles import roles_for_conversations
    from anteroom.services.streaming import active_generation

    unique_drops: list[dict[str, Any]] = []
    seen: set[str] = set()
    for drop in drops:
        conv_id = drop["conversation_id"]
        if conv_id in seen:
            continue
        seen.add(conv_id)
        unique_drops.append(drop)
    if not unique_drops:
        return {"applied": [], "skipped": []}

    order = {drop["conversation_id"]: idx for idx, drop in enumerate(unique_drops)}
    existing, busy, listings, revisions = _batch_apply_reads(db, sorted(seen))

    candidates: list[tuple[dict[str, Any], Any, dict[str, Any], float, int]] = []
    skipped: list[dict[str, Any]] = []
    for drop in unique_drops:
        conv_id = drop["conversation_id"]
        if conv_id in busy or active_generation(conv_id) or activity.running(conv_id):
            skipped.append({"conversation_id": conv_id, "reason": BUSY})
            continue
        if conv_id not in existing:
            skipped.append({"conversation_id": conv_id, "reason": NOT_FOUND})
            continue
        rev = revisions.get(conv_id)
        if rev is None or not isinstance(rev.listing_json, dict):
            skipped.append({"conversation_id": conv_id, "reason": NO_PRICE})
            continue
        listing = copy.deepcopy(rev.listing_json)
        current = listing_price(listing)
        if current is None:
            skipped.append({"conversation_id": conv_id, "reason": NO_PRICE})
            continue
        expected_revision_id = drop["expected_revision_id"]
        if not expected_revision_id or rev.id != expected_revision_id:
            skipped.append({"conversation_id": conv_id, "reason": CHANGED})
            continue
        target = whole_dollars(drop["price"])
        if target >= current:
            skipped.append({"conversation_id": conv_id, "reason": NOT_LOWER})
            continue
        candidates.append((drop, listings.get(conv_id), listing, current, target))

    applied: list[dict[str, Any]] = []
    savepoint_skipped = False
    if candidates:
        candidate_ids = [drop["conversation_id"] for drop, *_ in candidates]
        photos_by_conv = _batch_item_photos(db, candidate_ids)
        roles_by_conv = roles_for_conversations(db, candidate_ids, photos_by_conv)
        for drop, current_row, listing, current, target in candidates:
            conv_id = drop["conversation_id"]
            expected_revision_id = drop["expected_revision_id"]
            updated = apply_price_to_listing(listing, target)
            sanitize_listing_sizes(updated)
            propagate_general_size(updated)
            normalize_listing_dropdowns(updated)
            photos = photos_by_conv.get(conv_id, [])
            validation = validate_listing(
                updated,
                len(photos),
                require_photos=True,
                photo_roles=roles_by_conv.get(conv_id, []),
            )
            try:
                with db.begin_nested():
                    saved_revision = listing_persistence.save_revision(
                        db,
                        conv_id=conv_id,
                        listing_json=updated,
                        source=PRICE_DROP_SOURCE,
                        parent_revision_id=expected_revision_id,
                        expected_revision_id=expected_revision_id,
                        commit=False,
                    )
                    if current_row is not None:
                        current_row.validation_status = "valid" if validation.valid else "error"
                        current_row.validation_errors = validation.errors + validation.warnings
            except RevisionConflict:
                skipped.append({"conversation_id": conv_id, "reason": CHANGED})
                savepoint_skipped = True
                continue
            except PriceDropError as exc:
                skipped.append({"conversation_id": conv_id, "reason": str(exc)})
                savepoint_skipped = True
                continue
            applied.append({
                "conversation_id": conv_id,
                "revision_id": saved_revision.id,
                "price": target,
                "previous_price": current,
                "valid": validation.valid,
            })

    if applied:
        db.commit()
    else:
        db.rollback()
    if savepoint_skipped:
        skipped.sort(key=lambda row: order[row["conversation_id"]])
    return {"applied": applied, "skipped": skipped}
