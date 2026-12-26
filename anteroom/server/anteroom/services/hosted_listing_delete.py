"""Removing, clearing or regenerating an item in a seller's account. Never contacts a marketplace.

Unsold drafts with no live marketplace listings and no active jobs or tasks can
be removed from the workspace, including drafts that were previously sent,
failed to publish, or were listed and later unlisted. Sold items are always
blocked so sales records stay intact. Clear still applies to unsent drafts only,
and Regenerate keeps photos, jobs and marketplace records so it may rewrite a
listed item.
"""
from sqlalchemy import delete, select

from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.diagnostics import DiagnosticRun, FieldObservation
from anteroom.models.fill_log import FillLogEntry
from anteroom.models.job import Job, JobEvent, VendooDraftCache
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_evidence import ListingCorrection, SaleSnapshot
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services.background_tasks import ACTIVE

NOT_REMOVABLE = 'Only an unsent draft can be removed from this workspace'


def blocker(db, identity, *, regenerate: bool = False, unsent_only: bool = False) -> str | None:
    """Why this owned item cannot be removed (or, with ``regenerate``, rewritten) right now, or None."""
    if regenerate or unsent_only:
        row = db.get(Conversation, identity)
        if row is None:
            return 'This item is no longer in Anteroom.'
        if db.scalar(select(BackgroundTask.id).where(
                BackgroundTask.conversation_id == identity, BackgroundTask.status.in_(ACTIVE)).limit(1)):
            return 'Wait for the draft task to finish, or stop it first.'
        if regenerate:
            return None
        if row.status != 'draft' or db.scalar(select(Job.id).where(Job.conversation_id == identity).limit(1)) or db.scalar(
                select(MarketplaceListing.id).where(MarketplaceListing.conversation_id == identity).limit(1)):
            return NOT_REMOVABLE
        return None
    from anteroom.services import bulk_delete

    return bulk_delete.review_row(db, identity, hosted=True)['skip_reason']


def _photo_keys(db, identity) -> set[str]:
    from anteroom.services.hosted_photos import check_key
    from anteroom.services.photo_edits import studio_key

    keys = set()
    for photo in db.scalars(select(Photo).where(Photo.conversation_id == identity)):
        for key in dict.fromkeys(k for k in (photo.stored_filename, photo.source_filename, studio_key(photo.edits)) if k):
            check_key(key, db.user_id, identity)
            keys.add(key)
    return keys


def _video_keys(db, identity) -> set[str]:
    from anteroom.models.listing_video import ListingVideo
    from anteroom.services.hosted_videos import check_key

    return {check_key(key, db.user_id, identity) for key in db.scalars(
        select(ListingVideo.stored_filename).where(ListingVideo.conversation_id == identity))}


def _attachment_keys(db, identity) -> set[str]:
    from anteroom.services.hosted_photos import check_key

    keys = set()
    attachments = [item for batch in db.scalars(select(Message.attachments).where(Message.conversation_id == identity))
                   for item in (batch or [])]
    for payload in db.scalars(select(BackgroundTask.payload).where(BackgroundTask.conversation_id == identity)):
        attachments.extend(payload.get('attachments', []))
    for item in attachments:
        check_key(item['id'], db.user_id, identity)
        keys.add(item['id'])
    return keys


def remove_draft(db, identity) -> tuple[set[str], int]:
    """Delete the locked, idle draft's rows and return (Storage keys, deleted_jobs). The caller commits."""
    from anteroom.services import draft_scheduling
    from anteroom.services.background_tasks import delete_history

    reason = blocker(db, identity)
    if reason:
        raise ValueError(reason)
    was_scheduled = (
        db.scalar(
            select(Listing.conversation_id).where(
                Listing.conversation_id == identity,
                Listing.scheduled_status == "scheduled",
            )
        )
        is not None
    )
    from anteroom.models.automation import MarketplaceRelistSchedule
    from anteroom.services import auto_relist

    was_relist_scheduled = (
        db.scalar(
            select(MarketplaceRelistSchedule.id).where(
                MarketplaceRelistSchedule.conversation_id == identity,
                MarketplaceRelistSchedule.status == "scheduled",
            )
        )
        is not None
    )
    keys = _photo_keys(db, identity) | _attachment_keys(db, identity) | _video_keys(db, identity)
    delete_history(db, identity)
    db.execute(delete(MarketplaceListing).where(MarketplaceListing.conversation_id == identity))
    job_ids = list(db.scalars(select(Job.id).where(Job.conversation_id == identity)))
    if job_ids:
        diag_ids = select(DiagnosticRun.id).where(DiagnosticRun.job_id.in_(job_ids))
        db.execute(delete(FieldObservation).where(FieldObservation.diagnostic_run_id.in_(diag_ids)))
        db.execute(delete(DiagnosticRun).where(DiagnosticRun.job_id.in_(job_ids)))
        db.execute(delete(FillLogEntry).where(FillLogEntry.job_id.in_(job_ids)))
        db.execute(delete(JobEvent).where(JobEvent.job_id.in_(job_ids)))
        db.execute(delete(VendooDraftCache).where(VendooDraftCache.job_id.in_(job_ids)))
        db.execute(delete(Job).where(Job.id.in_(job_ids)))
    # Evidence rows reference the item without a cascade, as on the Mac (listing_delete.py).
    for model in (Listing, ListingRevision, Photo, Message, ListingCorrection, SaleSnapshot):
        db.execute(delete(model).where(model.conversation_id == identity))
    if was_relist_scheduled:
        auto_relist.lock_relist_cadence(db)
    db.execute(delete(Conversation).where(Conversation.id == identity))
    if was_scheduled or was_relist_scheduled:
        db.flush()
    if was_scheduled:
        draft_scheduling.reflow_cadence(db, commit=False)
    if was_relist_scheduled:
        auto_relist.reflow_relist_cadence(db, commit=False)
    return keys, len(job_ids)


def carried_notes(db, identity, notes):
    """The Item Details Regenerate starts from: the latest listing's seller facts merged in."""
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services.listing_carryover import notes_with_carryover

    latest = ListingRepo(db).latest_revision(identity)
    return notes_with_carryover(notes, dict(latest.listing_json) if latest else None)


def reset_unsent_draft(db, identity, *, keep_inputs: bool) -> set[str]:
    """Clear the locked, idle draft's generated listing and chat, as desktop Clear does.

    ``keep_inputs`` is Regenerate: photos stay, and the facts that only lived on
    the listing move into Item Details first. Returns Storage keys to release
    after the caller commits; the caller then clears the listing's hidden fields.
    """
    from anteroom.models.conversation import utcnow
    from anteroom.services.background_tasks import delete_history
    from anteroom.services.listing_generate import regenerate_reading, restamp_reading
    from anteroom.services.vendoo_import import parse_notes

    reason = blocker(db, identity, regenerate=keep_inputs, unsent_only=not keep_inputs)
    if reason:
        raise ValueError(reason)
    row = db.get(Conversation, identity)
    notes = row.notes
    reading = None
    if keep_inputs:
        # Regenerate keeps the photo reading of these photos and Item Details.
        reading = regenerate_reading(db, identity)
        notes = carried_notes(db, identity, notes)
    keys = _attachment_keys(db, identity) | (set() if keep_inputs else _photo_keys(db, identity))
    delete_history(db, identity)
    for model in (Listing, ListingRevision) + (() if keep_inputs else (Photo, ListingCorrection)):
        db.execute(delete(model).where(model.conversation_id == identity))
    messages = delete(Message).where(Message.conversation_id == identity)
    db.execute(messages if reading is None else messages.where(Message.id != reading))
    if reading is not None:
        restamp_reading(db, reading, notes)
    # A name the seller gave the listing outlives Regenerate; Clear drops it.
    if not (keep_inputs and parse_notes(notes).get('titlePinned')):
        row.title = 'New Listing'
    row.notes = notes if keep_inputs else None
    row.status, row.settled_at, row.unsettled_at, row.updated_at = 'draft', None, None, utcnow()
    return keys


def release(keys, token) -> None:
    """Delete committed removals from Storage.

    The durable deletion wins. A temporary Storage outage may leave a private
    orphan for cleanup; it cannot resurrect the item or delete another owner.
    """
    from fastapi import HTTPException

    from anteroom.services.hosted_photos import storage_call

    for key in keys:
        try:
            storage_call('DELETE', key, token)
        except HTTPException:
            continue
