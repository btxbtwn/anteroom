from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import threading

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, TypeAdapter
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

from anteroom.routes.api_contract import (
    CONFLICT,
    NOT_FOUND,
    REFUSED,
    Conversation,
    ConversationSummary,
    DeleteConversationResult,
    EditFlagResult,
    EditFlagsInput,
    FavoriteInput,
    FavoriteResult,
    ListingPhoto,
)
from anteroom.services.pending_edits import pending_edit_ids
from anteroom.services import inventory_facets
from anteroom.services import listing_persistence
from anteroom.database import get_db, in_worker_session
from anteroom.repositories.queries import (
    BUSY_LISTING_STATUSES,
    ConversationRepo,
    ListingRepo,
)
from anteroom.models.conversation import utcnow
from anteroom.models.marketplace_listing import LIVE_STATES
from anteroom.services.listing_copy import CopyRequest
from anteroom.services.listing_delete import ListingBusy, delete_listing, wipe_contents
from anteroom.services.photos import cover_thumb_url, delete_photo_files, photo_url

router = APIRouter(prefix="/api/conversations", tags=["conversations"])

# Sidebar thumbnails render at 40px, so 96px covers high-DPI screens.


class ConversationCreate(BaseModel):
    title: str | None = None
    notes: str | None = None
    # Transition window through 2027-01-07: accept and ignore box_id from older clients.
    box_id: str | None = None
    stock_location_id: str | None = None


@router.post("", response_model=Conversation, responses=NOT_FOUND)
def create_conversation(body: ConversationCreate, db: Session = Depends(get_db)):
    repo = ConversationRepo(db)
    if body.stock_location_id:
        from anteroom.services import stock_locations

        if stock_locations.get_location(db, body.stock_location_id) is None:
            raise HTTPException(404, "Location not found")
    conv = repo.create(title=body.title, notes=body.notes)
    if body.stock_location_id:
        conv.stock_location_id = body.stock_location_id
        db.commit()
        db.refresh(conv)
    return _conv_response(conv)


_DESKTOP_INVENTORY_LOCK = threading.Lock()
_DESKTOP_DB_COMMIT_EPOCH = 0
_DESKTOP_INVENTORY_CACHE: tuple[tuple, str, bytes] | None = None
_SQLITE_OBSERVERS: dict[str, tuple[int, sqlite3.Connection]] = {}
_SUMMARY_LIST_ADAPTER = TypeAdapter(list[ConversationSummary])


@event.listens_for(Session, "after_commit")
def _bump_desktop_commit_epoch(_session: Session) -> None:
    global _DESKTOP_DB_COMMIT_EPOCH
    with _DESKTOP_INVENTORY_LOCK:
        _DESKTOP_DB_COMMIT_EPOCH += 1


def _stat_sig(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _sqlite_external_version(db: Session, engine) -> tuple | None:
    """Database-wide SQLite change signature using a stable read-only observer connection.

    ``PRAGMA data_version`` is connection-local, so reading it from a pooled
    SQLAlchemy session misses or collides with writes on other connections.
    Reading it from a dedicated read-only observer connection per DB path
    guarantees it advances on every commit from any connection or process.
    """
    db_path = engine.url.database
    if not db_path or db_path == ":memory:":
        try:
            return (db.execute(text("PRAGMA data_version")).scalar(),)
        except Exception:
            return None
    try:
        st = os.stat(db_path)
    except OSError:
        return None
    wal_sig = _stat_sig(f"{db_path}-wal")
    shm_sig = _stat_sig(f"{db_path}-shm")
    with _DESKTOP_INVENTORY_LOCK:
        entry = _SQLITE_OBSERVERS.get(db_path)
        if entry is None or entry[0] != st.st_ino:
            if entry is not None:
                try:
                    entry[1].close()
                except Exception:
                    pass
                _SQLITE_OBSERVERS.pop(db_path, None)
            if len(_SQLITE_OBSERVERS) >= 8:
                oldest_path, (_old_ino, old_conn) = next(iter(_SQLITE_OBSERVERS.items()))
                try:
                    old_conn.close()
                except Exception:
                    pass
                _SQLITE_OBSERVERS.pop(oldest_path, None)
            try:
                conn = sqlite3.connect(
                    f"file:{db_path}?mode=ro",
                    uri=True,
                    check_same_thread=False,
                    timeout=1.0,
                )
            except sqlite3.Error:
                return None
            _SQLITE_OBSERVERS[db_path] = (st.st_ino, conn)
        else:
            conn = entry[1]
        try:
            row = conn.execute("PRAGMA data_version").fetchone()
            data_version = row[0] if row is not None else None
        except sqlite3.Error:
            try:
                conn.close()
            except Exception:
                pass
            _SQLITE_OBSERVERS.pop(db_path, None)
            return None
    return (st.st_ino, data_version, wal_sig, shm_sig)


def _desktop_inventory_key(db: Session) -> tuple | None:
    """Cheap invalidation key for desktop SQLite inventory polls, or None when uncacheable."""
    if db.new or db.dirty or db.deleted:
        return None
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        return None
    engine = bind.engine
    ext_version = _sqlite_external_version(db, engine)
    if ext_version is None:
        return None
    from anteroom.services.user_settings import settings_path
    from anteroom.version import app_version

    settings_sig = _stat_sig(str(settings_path()))
    with _DESKTOP_INVENTORY_LOCK:
        epoch = _DESKTOP_DB_COMMIT_EPOCH
    return (app_version(), id(engine), str(engine.url), epoch, ext_version, settings_sig)


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag.strip()
    if target.startswith("W/"):
        target = target[2:].strip()
    for candidate in if_none_match.split(","):
        tag = candidate.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:].strip()
        if tag == target:
            return True
    return False


@router.get("", response_model=list[ConversationSummary])
def list_conversations(db: Session = Depends(get_db), request: Request = None):  # type: ignore[assignment]
    global _DESKTOP_INVENTORY_CACHE
    cache_key = _desktop_inventory_key(db) if request is not None else None
    if cache_key is not None:
        with _DESKTOP_INVENTORY_LOCK:
            cached = _DESKTOP_INVENTORY_CACHE
        if cached is not None and cached[0] == cache_key:
            _key, etag, payload = cached
            headers = {"ETag": etag, "Cache-Control": "no-store", "Vary": "Accept-Encoding"}
            if _etag_matches(request.headers.get("if-none-match"), etag):
                return Response(status_code=304, headers=headers)
            return Response(content=payload, media_type="application/json", headers=headers)

    from dataclasses import replace

    from anteroom.models.marketplace_listing import LIVE_STATES
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services import bundles
    from anteroom.services.inventory_analytics import read_analytics_inputs, rows_from_inputs
    from anteroom.services.price_consistency import DriftReader
    from anteroom.services.price_floor import PriceFloorReader
    from anteroom.services.sales_records import missing_from_paid_lines
    from anteroom.services.vendoo_import import parse_notes

    repo = ConversationRepo(db)
    analytics = read_analytics_inputs(db)
    conversations = repo.list_all()
    parsed_notes = {conv_id: notes for conv_id, _title, _status, notes in analytics.conversations}
    for conv in conversations:
        if conv.id not in parsed_notes:
            parsed_notes[conv.id] = parse_notes(conv.notes)
    repaired = repo.reconcile_item_statuses(
        [conv for conv in conversations if conv.id in analytics.statuses],
        parsed_notes,
        analytics.statuses,
    )
    if repaired:
        conversations = repo.list_all()
        reconciled = {conv.id: conv.status for conv in conversations}
        analytics = replace(
            analytics,
            conversations=[
                (identity, title, reconciled.get(identity, status), notes)
                for identity, title, status, notes in analytics.conversations
            ],
        )

    covers = repo.cover_photos()
    facets, revisions = inventory_facets.listing_facets_and_revisions(repo.db)
    direct, live_revs = MarketplaceListingRepo(db).summaries_and_live_revisions()
    unsent = pending_edit_ids(db, conversations, revisions, commit_backfill=True, preloaded_live_revisions=live_revs)
    with_sales = set(analytics.sales)
    sold = {conv_id: st for conv_id, st in analytics.statuses.items() if conv_id in with_sales}
    financials_cache: dict[str, tuple[dict | None, bool]] = {}
    analytics_rows = rows_from_inputs(analytics, financials_cache=financials_cache)
    missing = missing_from_paid_lines(analytics.paid, analytics_rows, financials_cache=financials_cache)

    live_conv_ids = {
        c.id for c in conversations
        if any(
            isinstance(record, dict) and record.get("state") in LIVE_STATES
            for record in direct.get(c.id, {}).values()
        )
    }
    floor_conv_ids = {
        c.id for c in conversations
        if any(
            isinstance(record, dict) and record.get("state") in LIVE_STATES and not record.get("inactive")
            for record in direct.get(c.id, {}).values()
        )
    }
    base_prices = {conv_id: facet.get("price") for conv_id, facet in facets.items()}
    drift = DriftReader(db, live_conv_ids=live_conv_ids, base_prices=base_prices)
    floor_hits = PriceFloorReader(db, conv_ids=floor_conv_ids)
    bundle_info = bundles.bundle_summaries(db, {c.id for c in conversations})
    result = [
        _conv_response(c, {
            **_extras(
                _cover_photo_url(covers.get(c.id)), facets.get(c.id), revisions.get(c.id), c.id in unsent,
                direct.get(c.id, {}), sold.get(c.id), missing.get(c.id, []), drift.drift(c.id, direct.get(c.id, {})),
                floor_hits.hits(
                    c.id, direct.get(c.id, {}),
                    sold_marketplaces=sold[c.id].sold_on if c.id in sold else (),
                ),
            ),
            **(bundle_info.get(c.id) or {}),
        }, parsed_notes=parsed_notes.get(c.id))
        for c in conversations
    ]
    if request is None:
        return result
    payload = _SUMMARY_LIST_ADAPTER.dump_json(_SUMMARY_LIST_ADAPTER.validate_python(result))
    etag = f'"{hashlib.sha256(payload).hexdigest()[:24]}"'
    after_key = _desktop_inventory_key(db)
    if cache_key is not None and after_key is not None and after_key == cache_key:
        with _DESKTOP_INVENTORY_LOCK:
            _DESKTOP_INVENTORY_CACHE = (after_key, etag, payload)
    headers = {"ETag": etag, "Cache-Control": "no-store", "Vary": "Accept-Encoding"}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=payload, media_type="application/json", headers=headers)


@router.get("/{conv_id}", response_model=Conversation, responses=NOT_FOUND)
def get_conversation(conv_id: str, db: Session = Depends(get_db)):
    repo = ConversationRepo(db)
    conv = repo.get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return _conv_response(conv, _extras_for(db, conv_id))


@router.get("/{conv_id}/copy-preview")
def preview_copy(conv_id: str, response: Response, db: Session = Depends(get_db, scope="function")):
    from anteroom.services import listing_copy

    response.headers["Cache-Control"] = "no-store"
    try:
        return listing_copy.preview(db, conv_id)
    except listing_copy.CopyError as exc:
        raise HTTPException(exc.status, str(exc), headers={"Cache-Control": "no-store"}) from exc


@router.post("/{conv_id}/copy", response_model=Conversation)
def copy_conversation(conv_id: str, body: CopyRequest, db: Session = Depends(get_db, scope="function")):
    from anteroom.services import listing_copy

    try:
        new_id = listing_copy.create_copy(db, conv_id, body)
    except listing_copy.CopyError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return _conv_response(ConversationRepo(db).get(new_id), _extras_for(db, new_id))


@router.get("/{conv_id}/copy-result/{request_id}", response_model=Conversation)
def copy_result(conv_id: str, request_id: str, response: Response, db: Session = Depends(get_db, scope="function")):
    from anteroom.services import listing_copy

    response.headers["Cache-Control"] = "no-store"
    try:
        new_id = listing_copy.copy_result(db, conv_id, request_id)
    except listing_copy.CopyError as exc:
        raise HTTPException(exc.status, str(exc), headers={"Cache-Control": "no-store"}) from exc
    return _conv_response(ConversationRepo(db).get(new_id), _extras_for(db, new_id))


class ConversationUpdate(BaseModel):
    """Title, notes and box only: a listing's status follows its marketplaces."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    notes: str | None = None
    # Item Details' changed keys, merged into the notes as they are now.
    note_changes: dict | None = None
    # Transition window through 2027-01-07: accept and ignore box_id from older clients.
    box_id: str | None = None
    # Where the item is stocked. Null clears it; leaving it out changes nothing.
    stock_location_id: str | None = None


@router.post("/{conv_id}/settle", response_model=Conversation)
def settle_conversation(conv_id: str, db: Session = Depends(get_db)):
    repo = ConversationRepo(db)
    conv = repo.get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    if conv.status in BUSY_LISTING_STATUSES:
        raise HTTPException(409, "Cannot settle a listing that is still in progress")
    return _conv_response(repo.settle(conv_id), _extras_for(db, conv_id))


@router.post("/{conv_id}/unsettle", response_model=Conversation)
def unsettle_conversation(conv_id: str, db: Session = Depends(get_db)):
    repo = ConversationRepo(db)
    conv = repo.get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return _conv_response(repo.unsettle(conv_id), _extras_for(db, conv_id))


@router.patch("/{conv_id}", response_model=Conversation, responses={**REFUSED, **NOT_FOUND, **CONFLICT})
def update_conversation(conv_id: str, body: ConversationUpdate, db: Session = Depends(get_db)):
    repo = ConversationRepo(db)
    conv = repo.get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    if body.note_changes:
        # Lock and reload before changing anything: note changes merge into the
        # notes as they are now, and a reload after the title or notes were set
        # would throw those away.
        db.refresh(conv, with_for_update=True)
    changed = False
    renamed = False
    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(400, "Title cannot be empty")
        renamed = title != (conv.title or "")
        if renamed:
            conv.title = title
            conv.updated_at = utcnow()
            changed = True
    if body.notes is not None:
        from anteroom.services.vendoo_import import merge_notes, parse_notes
        incoming = parse_notes(body.notes)
        if incoming:
            conv.notes = merge_notes(conv.notes, incoming)
        else:
            conv.notes = body.notes
        changed = True
    if body.note_changes:
        from anteroom.services.vendoo_import import merge_note_changes

        conv.notes = merge_note_changes(conv.notes, body.note_changes)
        changed = True
    if renamed:
        from anteroom.services.vendoo_import import merge_notes

        # A listing the seller renamed keeps that name when the listing saves
        # or regenerates, instead of following the listing's title.
        conv.notes = merge_notes(conv.notes, {"titlePinned": True})
    if "stock_location_id" in body.model_fields_set and body.stock_location_id != conv.stock_location_id:
        from anteroom.services import stock_locations

        try:
            stock_locations.assign_location(db, conv, body.stock_location_id)
        except LookupError as exc:
            raise HTTPException(404, "Location not found") from exc
        changed = True
    if changed:
        db.commit()
        db.refresh(conv)
    return _conv_response(conv, _extras_for(db, conv_id))


@router.put("/{conv_id}/favorite", response_model=FavoriteResult, responses=NOT_FOUND)
def set_favorite(conv_id: str, body: FavoriteInput, db: Session = Depends(get_db)):
    if not ConversationRepo(db).set_favorites([conv_id], body.favorite):
        raise HTTPException(404, "Conversation not found")
    return FavoriteResult(id=conv_id, favorite=body.favorite)


@router.put("/edit-flags", response_model=list[EditFlagResult])
def set_edit_flags(body: EditFlagsInput, db: Session = Depends(get_db)):
    return ConversationRepo(db).set_edit_flags(body.ids, body.flagged, body.reason)


@router.get("/{conv_id}/messages")
def get_messages(conv_id: str, db: Session = Depends(get_db)):
    repo = ConversationRepo(db)
    msgs = repo.get_messages(conv_id)
    return [_msg_response(m) for m in msgs]


class ActivityResponse(BaseModel):
    busy: bool
    # Something is changing the listing itself (generation, field fills, a Vendoo
    # job). A direct marketplace action holds only its marketplace, so it is busy
    # but not writing: List stays open on the other marketplaces.
    writing: bool
    items: list[str]
    message_count: int
    last_message_id: str | None
    # The current listing revision. A background save (generation's finishing
    # writes, a field fill, Vendoo sync) can finish between two activity polls;
    # an open page compares this with the revision it loaded instead of relying
    # only on seeing busy go true then false.
    listing_revision_id: str | None = None
    # The latest state of each parallel agent in this listing's current
    # generation, in the same shape as the generate stream's ``agent`` events.
    # Marketplace fields are filled after that stream ends; this is how the
    # client still sees those agents.
    agents: list[dict] = []
    locked_fields: list[str] = []


def _job_activity_label(current_step: str | None) -> str:
    from anteroom.services.native_marketplaces import step_label

    return step_label(str(current_step or "")) or "Working in Chrome…"


@router.get("/{conv_id}/activity", response_model=ActivityResponse)
def get_activity(conv_id: str, db: Session = Depends(get_db)):
    """Everything still running for this listing — chat is only done when this is empty."""
    from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
    from anteroom.models.conversation import Message
    from anteroom.services import activity
    from anteroom.services.native_marketplaces import is_direct_action
    from anteroom.services.streaming import active_generation

    items: list[str] = []
    run = active_generation(conv_id)
    if run is not None:
        items.append(run.last_status or "Generating listing…")
    items.extend(activity.running(conv_id))
    # Polled about once a second per open listing: read only the columns named
    # here and keep the statement count independent of how many jobs exist.
    writing = bool(items)
    jobs = db.query(Job.status, Job.current_step).filter(Job.conversation_id == conv_id).all()
    for status, current_step in jobs:
        if status in ACTIVE_JOB_STATUSES:
            items.append(_job_activity_label(current_step))
            writing = writing or not is_direct_action(str(current_step or ""))
    items = list(dict.fromkeys(items))

    latest_id = (
        select(Message.id)
        .where(Message.conversation_id == conv_id)
        .order_by(Message.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    message_count, last_id = db.execute(
        select(func.count(Message.id), latest_id).where(Message.conversation_id == conv_id)
    ).one()
    return ActivityResponse(
        busy=bool(items),
        writing=writing,
        items=items,
        message_count=message_count or 0,
        last_message_id=last_id,
        listing_revision_id=ConversationRepo(db).current_revision_id(conv_id),
        agents=activity.agents(conv_id),
        locked_fields=activity.locked_fields(conv_id),
    )


@router.get("/{conv_id}/generation-timings")
def get_generation_timings(conv_id: str, limit: int = 20, db: Session = Depends(get_db)):
    """Seconds per stage of this listing's recent generations, newest first."""
    from anteroom.services.generation_timing import for_conversation

    if not ConversationRepo(db).get(conv_id):
        raise HTTPException(404, "Conversation not found")
    return for_conversation(db, conv_id, limit=max(1, min(limit, 100)))


async def cancel_conversation_jobs(conv_id: str) -> int:
    """Cancel this listing's running direct marketplace jobs."""
    from anteroom.services import native_marketplaces

    live = await in_worker_session(_stop_conversation_jobs, conv_id)
    for job_id, record in live["requests"]:
        # Stops at its next safe point; the record says what happened.
        await native_marketplaces.request_cancel(job_id, record)
    return live["count"]


def _stop_conversation_jobs(db: Session, conv_id: str) -> dict:
    """End the jobs nothing runs any more; return the live direct jobs that still need a cancel request."""
    from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
    from anteroom.repositories.queries import JobRepo
    from anteroom.services import native_marketplaces

    jobs = db.query(Job).filter(Job.conversation_id == conv_id, Job.status.in_(ACTIVE_JOB_STATUSES)).all()
    requests: list[tuple[str, dict]] = []
    for job in jobs:
        if str(job.current_step or "").startswith("native_"):
            job_id = job.id
            if (record := native_marketplaces.stop_job(db, job)) is not None:
                requests.append((job_id, record))
            continue
        job.status = "cancelled"
        job.current_step = None
        db.commit()
        JobRepo(db).add_event(job.id, "cancelled")
    return {"count": len(jobs), "requests": requests}


@router.get("/{conv_id}/photos", response_model=list[ListingPhoto], responses=NOT_FOUND)
def get_photos(conv_id: str, marketplace: str | None = None, db: Session = Depends(get_db)):
    """The item's photos, or with ``marketplace`` the photos added on that marketplace's form only."""
    repo = ConversationRepo(db)
    photos = repo.get_photos(conv_id) if marketplace is None else [
        p for p in repo.get_all_photos(conv_id) if p.marketplace == marketplace]
    return [_photo_response(p) for p in photos]


@router.delete("/{conv_id}/photos/{photo_id}")
def delete_photo(conv_id: str, photo_id: str, db: Session = Depends(get_db)):
    repo = ConversationRepo(db)
    photos = repo.get_all_photos(conv_id)
    target = next((p for p in photos if p.id == photo_id), None)
    if not target:
        raise HTTPException(404, "Photo not found")

    delete_photo_files(target)
    listing_persistence.delete_photo(repo.db, conv_id, photo_id)
    return {"ok": True}


@router.get("/{conv_id}/regenerate-details")
def regenerate_details(conv_id: str, db: Session = Depends(get_db)):
    """The Item Details Regenerate will start from, for the bulk review. Nothing is saved."""
    conv = ConversationRepo(db).get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return {"notes": _carried_notes(db, conv_id, conv.notes)}


class ResetRequest(BaseModel):
    # Regenerate: drop chat, jobs and generated fields but keep photos and item
    # details, so the next generate starts from the same inputs as a new listing.
    keep_inputs: bool = False


@router.post("/{conv_id}/reset", response_model=Conversation)
async def reset_conversation(conv_id: str, body: ResetRequest | None = None):
    keep_inputs = bool(body and body.keep_inputs)
    notes = await in_worker_session(_reset_check, conv_id)

    from anteroom.services.streaming import stop_generation
    from anteroom.services.hidden_fields import clear_listing_hidden_fields

    from anteroom.services import activity

    stop_generation(conv_id, discard=True)
    # Post-generate field fills would otherwise write into the cleared chat.
    activity.cancel(conv_id)

    if keep_inputs:
        notes = await in_worker_session(_carried_notes, conv_id, notes)

    # Stop running marketplace jobs before the wipe.
    await cancel_conversation_jobs(conv_id)

    await in_worker_session(_wipe, conv_id, keep_inputs, notes)
    await asyncio.to_thread(clear_listing_hidden_fields, conv_id)
    return await in_worker_session(_conversation_view, conv_id)


def _reset_check(db: Session, conv_id: str) -> str | None:
    conv = ConversationRepo(db).get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    from anteroom.services.native_marketplaces import running_marketplace

    busy = running_marketplace(db, conv_id)
    if busy:
        # The marketplace record outlives Clear; the action writing it has to finish first.
        raise HTTPException(409, f"Wait for the {busy} listing to finish, or cancel it, before clearing.")
    return conv.notes


def _carried_notes(db: Session, conv_id: str, notes: str | None) -> str | None:
    """Regenerate starts from Item Details, so the facts that only lived on the listing (cost of
    goods, labels, internal notes, and the measurements and flaws in the description) move there first."""
    from anteroom.services.listing_carryover import notes_with_carryover

    revisions = ListingRepo(db).get_revisions(conv_id)
    return notes_with_carryover(notes, dict(revisions[0].listing_json) if revisions else None)


def _wipe(db: Session, conv_id: str, keep_inputs: bool, notes: str | None) -> None:
    from anteroom.services.listing_generate import regenerate_reading, restamp_reading
    from anteroom.services.vendoo_import import parse_notes

    # Regenerate keeps the photo reading of these photos and Item Details, so
    # the photos are not paid for again.
    reading = regenerate_reading(db, conv_id) if keep_inputs else None
    # Marketplace records survive Clear and Regenerate, with the jobs they name.
    wipe_contents(db, conv_id, keep_photos=keep_inputs, keep_marketplace_listings=True, keep_message_id=reading)
    if reading is not None:
        restamp_reading(db, reading, notes)
    db.expire_all()
    conv = ConversationRepo(db).get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    # A name the seller gave the listing outlives Regenerate; Clear drops it.
    if not (keep_inputs and parse_notes(notes).get("titlePinned")):
        conv.title = "New Listing"
    if keep_inputs:
        conv.notes = notes
    else:
        conv.notes = None
        # Clear removes this item's facts as well as its visible form. Otherwise
        # generation and chat reuse corrections from the listing just erased.
        from anteroom.models.listing_evidence import ListingCorrection

        db.query(ListingCorrection).filter_by(conversation_id=conv_id).delete(synchronize_session=False)
    conv.status = "draft"
    conv.settled_at = None
    conv.settled_by_seller = False
    conv.unsettled_at = None
    conv.updated_at = utcnow()
    db.commit()


def _conversation_view(db: Session, conv_id: str) -> Conversation:
    conv = ConversationRepo(db).get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return _conv_response(conv, _extras_for(db, conv_id))


@router.delete("/{conv_id}", response_model=DeleteConversationResult, responses={**REFUSED, **NOT_FOUND, **CONFLICT})
def delete_conversation(conv_id: str, db: Session = Depends(get_db)):
    from anteroom.services import bulk_delete

    if ConversationRepo(db).get(conv_id) is None:
        raise HTTPException(404, "Conversation not found")
    review = bulk_delete.review_row(db, conv_id)
    if review["skip_reason"]:
        raise HTTPException(409, review["skip_reason"])
    try:
        deleted_jobs, deleted_photos = delete_listing(db, conv_id)
    except ListingBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return DeleteConversationResult(ok=True, deleted_jobs=deleted_jobs, deleted_photos=deleted_photos)


class DiscardBlankResponse(BaseModel):
    discarded: bool


@router.post("/{conv_id}/discard-blank", response_model=DiscardBlankResponse)
def discard_blank_conversation(conv_id: str, db: Session = Depends(get_db)):
    """Delete a new listing the seller left without adding anything; keep it otherwise."""
    from anteroom.services import blank_drafts

    conv = ConversationRepo(db).get(conv_id)
    if conv is None:
        raise HTTPException(404, "Conversation not found")
    if not blank_drafts.is_blank(db, conv):
        return DiscardBlankResponse(discarded=False)
    delete_listing(db, conv_id)
    return DiscardBlankResponse(discarded=True)


def _msg_response(msg) -> dict:
    return {
        "id": msg.id,
        "conversation_id": msg.conversation_id,
        "role": msg.role,
        "text": msg.text,
        "provider": msg.provider,
        "model": msg.model,
        "created_at": msg.created_at.isoformat() if msg.created_at else "",
        "attachments": msg.attachments or [],
    }


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _cover_photo_url(cover: tuple[str, str | None] | None) -> str | None:
    return cover_thumb_url(*cover) if cover else None


def _extras(
    cover_photo_url: str | None,
    facet: dict | None,
    revision_id: str | None = None,
    unsent_edits: bool = False,
    direct: dict[str, dict] | None = None,
    sold=None,
    missing_sale_data: list[str] | None = None,
    price_drift: list[dict] | None = None,
    price_floor_hits: list[dict] | None = None,
) -> dict:
    """The per-row fields the sidebar needs alongside the conversation itself."""
    return {
        "price_drift": price_drift or [],
        "price_floor_hits": price_floor_hits or [],
        "cover_photo_url": cover_photo_url,
        "sku": (facet or {}).get("sku"),
        "price": (facet or {}).get("price"),
        "scheduled_publish_at": (facet or {}).get("scheduled_publish_at"),
        "draft_hold_reason": (facet or {}).get("draft_hold_reason"),
        "current_revision_id": revision_id,
        "unsent_edits": unsent_edits,
        "etsy_eligible": (facet or {}).get("etsy_eligible", True),
        "direct_marketplaces": [market for market, record in (direct or {}).items() if record["state"] in LIVE_STATES],
        "direct_records": dict(direct or {}),
        "sold_marketplaces": list(sold.sold_on) if sold else [],
        "units_sold": sold.units_sold if sold else 0,
        "quantity": sold.quantity if sold else (facet or {}).get("quantity"),
        "sold_at": _iso(sold.sold_at) if sold else None,
        "missing_sale_data": missing_sale_data or [],
    }


def _extras_for(db: Session, conv_id: str) -> dict:
    repo = ConversationRepo(db)
    conv = repo.get(conv_id)
    revision_id = repo.current_revision_id(conv_id)
    unsent = pending_edit_ids(db, [conv] if conv else [], {conv_id: revision_id} if revision_id else {}, commit_backfill=True)
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

    from anteroom.services.item_status import sold_units
    from anteroom.services.price_consistency import DriftReader
    from anteroom.services.price_floor import PriceFloorReader
    from anteroom.services.sales_records import missing_by_conversation

    direct = MarketplaceListingRepo(db).summaries(conv_id).get(conv_id, {})
    sold = sold_units(db, [conv] if conv else []).get(conv_id)
    from anteroom.services import bundles

    return {
        **_extras(
            _cover_photo_url(repo.cover_photo(conv_id)),
            inventory_facets.listing_facet(repo.db, conv_id),
            revision_id,
            conv_id in unsent,
            direct,
            sold,
            missing_by_conversation(db, conv_id).get(conv_id, []),
            DriftReader(db, conv_id).drift(conv_id, direct),
            PriceFloorReader(db, conv_id).hits(
                conv_id, direct, sold_marketplaces=sold.sold_on if sold else (),
            ),
        ),
        **(bundles.bundle_summaries(db, {conv_id}).get(conv_id) or {}),
    }


def _inactive(direct: dict[str, dict]) -> list[str]:
    return [market for market, record in direct.items() if record.get("inactive")]


def _conv_response(conv, extras: dict | None = None, *, parsed_notes: dict | None = None) -> Conversation:
    from anteroom.services.imported_listing import imported_fields
    from anteroom.services.vendoo_import import parse_notes

    row = extras or {}
    notes_dict = parsed_notes if parsed_notes is not None else parse_notes(conv.notes)
    return Conversation(
        id=conv.id,
        title=conv.title,
        notes=conv.notes,
        status=conv.status,
        scheduled_publish_at=row.get("scheduled_publish_at"),
        draft_hold_reason=row.get("draft_hold_reason"),
        stock_location_id=conv.stock_location_id,
        settled_at=_iso(conv.settled_at),
        unsettled_at=_iso(conv.unsettled_at),
        created_at=conv.created_at.isoformat() if conv.created_at else "",
        updated_at=conv.updated_at.isoformat() if conv.updated_at else "",
        cover_photo_url=row.get("cover_photo_url"),
        sku=row.get("sku"),
        price=row.get("price"),
        direct_marketplaces=[str(m) for m in row.get("direct_marketplaces") or []],
        direct_records=row.get("direct_records") or {},
        sold_marketplaces=[str(m) for m in row.get("sold_marketplaces") or []],
        units_sold=int(row.get("units_sold") or 0),
        quantity=row.get("quantity"),
        sold_at=row.get("sold_at"),
        missing_sale_data=row.get("missing_sale_data", []),
        unsent_edits=bool(row.get("unsent_edits")),
        etsy_eligible=bool(row.get("etsy_eligible", True)),
        inactive_marketplaces=_inactive(row.get("direct_records") or {}),
        price_drift=row.get("price_drift") or [],
        price_floor_hits=row.get("price_floor_hits") or [],
        favorite=bool(conv.favorite),
        edit_flag_reason=conv.edit_flag_reason,
        bundle_id=row.get("bundle_id"),
        bundle_title=row.get("bundle_title"),
        is_bundle=bool(row.get("is_bundle")),
        bundle_component_count=int(row.get("bundle_component_count") or 0),
        **imported_fields(notes_dict, row.get("direct_records") or {}),
    )


def _photo_response(photo) -> ListingPhoto:
    return ListingPhoto(
        id=photo.id,
        conversation_id=photo.conversation_id,
        original_filename=photo.original_filename,
        mime_type=photo.mime_type,
        size_bytes=photo.size_bytes,
        display_order=photo.display_order,
        width=photo.width,
        height=photo.height,
        created_at=photo.created_at.isoformat() if photo.created_at else "",
        url=photo_url(photo.id, photo.checksum),
        edits=photo.edits,
        marketplace=photo.marketplace,
    )
