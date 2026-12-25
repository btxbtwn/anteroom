"""Create an independent local draft from saved listing fields and photos."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Photo, new_id as new_conversation_id
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_copy import ListingCopyReceipt
from anteroom.models.schema import ListingSchema
from anteroom.services.validation import validate_listing
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import photos
from anteroom.services.photo_edits import studio_key
from anteroom.services.photo_store import photo_store
from anteroom.services.api_job_lock import start_gate
from anteroom.services.native_marketplaces import running_marketplace
from anteroom.services.price_markdown import listing_busy
from anteroom.services.vendoo_import import parse_notes

# Seller-entered inputs, never imported state, account bindings or history.
INPUT_KEYS = ("sellerNotes", "knownFlaws", "descriptionMeasurements", "garment", "measurements", "packageDimensions", "categoryOverride")
CATEGORY_KEYS = ("marketplace_categories", "marketplace_category_ids", "marketplace_category_objects", "direct_category_ids")
# Form answers may include custom category aspects, so preserve their keys while
# dropping operational identity that is not a reusable field answer.
OPERATIONAL_KEYS = frozenset(("listingid", "itemid", "draftid", "orderid", "lineid", "conversationid", "jobid", "offerid",
                              "listingurl", "drafturl", "vendooitemid", "vendoourl", "sku", "images", "photos", "media", "imageurls",
                              "status", "state", "video", "videos", "videoid", "videourl", "sellernotes", "privatenotes", "internalnotes",
                              "sellerprivateinfo", "sellerinventoryprivateinfo", "accesstoken", "refreshtoken", "token", "cookie", "authorization"))


class CopyError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class CopyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    expected_basis: str = Field(pattern=r"^[a-f0-9]{64}$")
    title: str = Field(min_length=1, max_length=200)
    sku: str = Field(default="", max_length=120)
    quantity: int = Field(default=1, ge=1, le=1000000)
    include_photos: bool = True
    include_cost: bool = False

    @field_validator("title", "sku", mode="before")
    @classmethod
    def trimmed(cls, value):
        return value.strip() if isinstance(value, str) else value


def _clean_answers(value):
    if isinstance(value, dict):
        return {key: _clean_answers(answer) for key, answer in value.items()
                if "".join(char for char in key.casefold() if char.isalnum()) not in OPERATIONAL_KEYS
                and not key.casefold().endswith("sku")}
    if isinstance(value, list):
        return [_clean_answers(answer) for answer in value]
    return copy.deepcopy(value)


def reusable_listing(raw: dict) -> dict:
    """Known contract fields plus saved category selections; no job snapshot metadata."""
    fields = {*ListingSchema.model_fields, *CATEGORY_KEYS, "material", "_native_forms", "_native_field_evidence"}
    copied = {}
    for key, value in raw.items():
        if key not in fields:
            continue
        copied[key] = (_clean_answers(value) if key.endswith("_specifics") or key in CATEGORY_KEYS
                       else copy.deepcopy(value))
    return copied


def read_source(db: Session, conv_id: str):
    from anteroom.services.service_context import current
    if current() is not None:
        from fastapi import HTTPException
        from anteroom.services.background_tasks import require_idle
        try:
            require_idle(db, conv_id)
        except HTTPException as error:
            raise CopyError(str(error.detail), error.status_code) from None
    db.expire_all()
    conv = db.get(Conversation, conv_id)
    if conv is None:
        raise CopyError("Listing not found.", 404)
    if listing_busy(conv_id, db) or running_marketplace(db, conv_id):
        raise CopyError("Wait for this listing’s current action to finish before copying it.")
    listing = ListingRepo(db).get_current(conv_id)
    revision = ListingRepo(db).get_revision(listing.current_revision_id) if listing else None
    images = ConversationRepo(db).get_photos(conv_id)
    basis = hashlib.sha256(json.dumps([conv.id, conv.title, conv.notes, conv.status, conv.settled_at,
        revision.id if revision else None, [(image.id, image.stored_filename, image.checksum, image.display_order) for image in images]], default=str).encode()).hexdigest()
    return conv, revision, images, basis


def preview(db: Session, conv_id: str) -> dict:
    conv, revision, images, basis = read_source(db, conv_id)
    return {"source_id": conv.id, "source_title": conv.title or "Untitled", "expected_basis": basis,
            "photo_count": len(images), "has_listing": revision is not None,
            "title": f"Copy of {conv.title or 'Untitled'}"[:200]}


class BatchPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_ids: list[str] = Field(min_length=1, max_length=300)


def batch_preview(db: Session, body: BatchPreviewRequest) -> dict:
    """Batch-preload copy preview state in constant queries without loading listing_json blobs."""
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services import activity
    from anteroom.services.background_tasks import ACTIVE as ACTIVE_TASK_STATUSES
    from anteroom.services.native_marketplaces import (
        _running as _marketplace_running,
        running_marketplace as _default_running_marketplace,
    )
    from anteroom.services.service_context import current
    from anteroom.services.streaming import active_generation

    use_custom_running = running_marketplace is not _default_running_marketplace

    unique_ids = list(dict.fromkeys(body.conversation_ids))
    if not unique_ids:
        return {"rows": []}

    db.expire_all()
    hosted = current() is not None
    convs = {
        conv.id: conv
        for conv in db.query(Conversation).filter(Conversation.id.in_(unique_ids)).populate_existing().all()
    }
    present_ids = list(convs)
    if not present_ids:
        return {
            "rows": [
                {"source_id": cid, "source_title": f"Missing item ({cid})", "skip_reason": "Listing not found."}
                for cid in unique_ids
            ]
        }

    active_tasks = {
        row[0] for row in db.execute(
            select(BackgroundTask.conversation_id)
            .where(BackgroundTask.conversation_id.in_(present_ids), BackgroundTask.status.in_(ACTIVE_TASK_STATUSES))
            .distinct()
        )
    }
    active_jobs = {
        row[0] for row in db.execute(
            select(Job.conversation_id)
            .where(Job.conversation_id.in_(present_ids), Job.status.in_(ACTIVE_JOB_STATUSES))
            .distinct()
        )
    }
    records_by_conv = MarketplaceListingRepo(db).for_conversations(present_ids)
    # Only check ListingRevision.id existence (never load full listing_json blobs).
    rev_id_by_conv = {
        conv_id: rev_id
        for conv_id, rev_id in db.execute(
            select(Listing.conversation_id, ListingRevision.id)
            .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
            .where(Listing.conversation_id.in_(present_ids))
        )
    }
    photos_by_conv: dict[str, list[tuple]] = {cid: [] for cid in present_ids}
    for conv_id, pid, stored, checksum, order in db.execute(
        select(Photo.conversation_id, Photo.id, Photo.stored_filename, Photo.checksum, Photo.display_order)
        .where(Photo.conversation_id.in_(present_ids), Photo.marketplace.is_(None))
        .order_by(Photo.display_order, Photo.id)
    ):
        photos_by_conv[conv_id].append((pid, stored, checksum, order))

    rows = []
    for conv_id in unique_ids:
        conv = convs.get(conv_id)
        if conv is None:
            rows.append({"source_id": conv_id, "source_title": f"Missing item ({conv_id})", "skip_reason": "Listing not found."})
            continue
        title = conv.title or "Untitled"
        if hosted and conv_id in active_tasks:
            rows.append({"source_id": conv_id, "source_title": title,
                         "skip_reason": "Wait for the draft task to finish, or stop it first."})
            continue
        is_busy = (
            conv_id in active_tasks
            or conv_id in active_jobs
            or active_generation(conv_id)
            or activity.running(conv_id)
            or (
                bool(running_marketplace(db, conv_id))
                if use_custom_running
                else any(_marketplace_running(db, rec) for rec in records_by_conv.get(conv_id, {}).values())
            )
        )
        if is_busy:
            rows.append({"source_id": conv_id, "source_title": title,
                         "skip_reason": "Wait for this listing’s current action to finish before copying it."})
            continue
        rev_id = rev_id_by_conv.get(conv_id)
        images = photos_by_conv.get(conv_id, [])
        basis = hashlib.sha256(json.dumps(
            [conv.id, conv.title, conv.notes, conv.status, conv.settled_at, rev_id, images],
            default=str,
        ).encode()).hexdigest()
        rows.append({
            "source_id": conv.id,
            "source_title": title,
            "expected_basis": basis,
            "photo_count": len(images),
            "has_listing": rev_id is not None,
            "title": f"Copy of {title}"[:200],
            "skip_reason": None,
        })
    return {"rows": rows}


def copy_result(db: Session, source_id: str, request_id: str, *, source_kind: str = "listing") -> str:
    receipt = db.query(ListingCopyReceipt).filter_by(request_id=request_id).populate_existing().one_or_none()
    if receipt is None or receipt.source_id != source_id or receipt.source_kind != source_kind:
        raise CopyError("No completed copy was found for this request.", 404)
    if not receipt.conversation_id or db.get(Conversation, receipt.conversation_id) is None:
        raise CopyError("This copy was already created and then removed. Start a new copy if needed.", 410)
    return receipt.conversation_id


def completed_copy(db: Session, source_kind: str, source_id: str, request_id: str, fingerprint: str) -> str | None:
    receipt = db.query(ListingCopyReceipt).filter_by(request_id=request_id).populate_existing().one_or_none()
    if receipt is None:
        return None
    if receipt.source_kind != source_kind or receipt.source_id != source_id or receipt.fingerprint != fingerprint:
        raise CopyError("This request already created a different draft. Check its result or start a new review.")
    return copy_result(db, source_id, request_id, source_kind=source_kind)


def _copy_file(name: str, mime_type: str, created_files: list[str], target_id: str) -> dict:
    try:
        meta = photos.process_bytes(photo_store().read(name), Path(name).name, mime_type, collection_id=target_id)
        created_files.append(meta['stored_filename'])
    except (OSError, ValueError) as exc:
        raise CopyError("A saved photo is unavailable. Restore it or copy without photos.", 422) from exc
    return meta


def add_draft(db: Session, title: str, notes: dict, listing: dict, images: list[dict], source: str, *, identity: str) -> str:
    """Stage a clean local draft. The caller commits it with its creation receipt."""
    conv = Conversation(id=identity, title=title, notes=json.dumps(notes), status="draft")
    db.add(conv)
    db.flush()
    for index, image in enumerate(images):
        db.add(Photo(conversation_id=conv.id, display_order=index, **image))
    from anteroom.services.etsy_fields import etsy_eligible
    from anteroom.services.unsent_edits import normalized_listing_hash

    revision = ListingRevision(
        conversation_id=conv.id, listing_json=listing,
        normalized_hash=normalized_listing_hash(listing),
        etsy_eligible=etsy_eligible(listing),
        source=source,
    )
    db.add(revision)
    db.flush()
    from anteroom.services.photo_roles import roles_for_conversation

    photos = (db.query(Photo)
              .filter(Photo.conversation_id == conv.id, Photo.marketplace.is_(None))
              .order_by(Photo.display_order).all())
    validation = validate_listing(listing, len(photos), require_photos=True,
                                  photo_roles=roles_for_conversation(db, conv.id, photos))
    db.add(Listing(conversation_id=conv.id, current_revision_id=revision.id,
                   validation_status="valid" if validation.valid else "error", validation_errors=validation.errors + validation.warnings))
    return conv.id


def create_copy(db: Session, conv_id: str, body: CopyRequest) -> str:
    created_files = []
    target_id = new_conversation_id()
    fingerprint = hashlib.sha256(json.dumps([conv_id, body.model_dump(exclude={"request_id"})], sort_keys=True).encode()).hexdigest()
    with start_gate():
        existing = completed_copy(db, "listing", conv_id, body.request_id, fingerprint)
        if existing:
            return existing
        source, revision, images, basis = read_source(db, conv_id)
        if basis != body.expected_basis:
            raise CopyError("The source listing or its photos changed. Reload the review before copying.")
        raw = revision.listing_json if revision and isinstance(revision.listing_json, dict) else {}
        data = reusable_listing(raw)
        data.update(sku=body.sku, quantity=body.quantity)
        if not body.include_cost:
            data.pop("cost", None)
        source_notes = parse_notes(source.notes)
        notes = {key: copy.deepcopy(source_notes[key]) for key in INPUT_KEYS if key in source_notes}
        notes.update(sku=body.sku, titlePinned=True)
        if isinstance(data.get("labels"), list):
            notes["vendooLabels"] = ", ".join(str(label) for label in data["labels"])
        if body.include_cost and data.get("cost") is not None:
            notes["cog"] = str(data["cost"])
        elif body.include_cost and source_notes.get("cog"):
            notes["cog"] = source_notes["cog"]
        if body.include_photos and len(images) > 20:
            raise CopyError("A copied listing can have at most 20 photos.", 422)
        try:
            copied_images = []
            for image in images if body.include_photos else []:
                meta = _copy_file(image.stored_filename, image.mime_type, created_files, target_id)
                if image.source_filename:
                    # The copy keeps the original under its edits, so it can be reset too.
                    meta["source_filename"] = _copy_file(image.source_filename, image.mime_type, created_files, target_id)["stored_filename"]
                    meta["edits"] = copy.deepcopy(image.edits)
                    if studio := studio_key(image.edits):
                        # The AI Studio result its edits render from comes along too.
                        meta["edits"]["studio"]["key"] = _copy_file(studio, image.mime_type, created_files, target_id)["stored_filename"]
                meta["original_filename"] = image.original_filename
                copied_images.append(meta)
            new_id = add_draft(db, body.title, notes, data, copied_images, "copy", identity=target_id)
            db.add(ListingCopyReceipt(request_id=body.request_id, fingerprint=fingerprint, source_kind="listing", source_id=conv_id, conversation_id=new_id))
            db.commit()
            return new_id
        except BaseException:
            db.rollback()
            for key in created_files:
                photo_store().delete(key)
            raise
