"""``read_size_tag`` and ``read_measurements``: Item Details' read buttons, for AI assistants.

Each runs the same reader the buttons use (``size_tag_read``, ``measure_read``)
on the listing's saved photos, in their order. The handler only checks the
listing and gathers its photo keys inside the call's database session; the
photos are fetched and read after that session closes (``routes/mcp.py``),
because a reading waits on a photo model. With ``save`` (the default) the
reading then fills Item Details the way the buttons' Fill does: a size or a
measurement already there always stays, only blanks take a reading, and a
missing, unreadable or conflicting tag is reported, never saved. Generation
reads Item Details, so the listing it writes uses them word for word.

Nothing here reaches a marketplace.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Any

from fastapi import HTTPException
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services.general_measurements import (
    GARMENT_SPECS,
    active_garment,
    normalize_garment,
    note_changes_for_measurement_updates,
    stored_measurements,
)
from anteroom.services.seller_overrides import is_locked
from anteroom.services.vendoo_import import merge_note_changes, parse_notes

log = logging.getLogger(__name__)

# A reading asks a photo model twice (three times for a split measurement), so
# these calls get longer than the MCP's usual 30 s. The app's own read buttons
# wait as long as the model takes; every provider call keeps its own deadline.
CALL_DEADLINE_SECONDS = 120.0
_PLACEHOLDER = "_anteroom_photo_reading"
_GARMENTS = [garment for garment, _label, _fields in GARMENT_SPECS]
_FIELDS = {garment: fields for garment, _label, fields in GARMENT_SPECS}

_CONVERSATION_SCHEMA = {"type": "string", "description": "Listing / conversation ID."}
_SAVE_SCHEMA = {
    "type": "boolean",
    "default": True,
    "description": "Fill blank Item Details fields with what was read (default true). false only reports the reading.",
}
_ANNOTATIONS = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "review_draft_photos",
        "title": "Review a saved draft against its photos",
        "description": "Explicitly ask the photo model to check saved draft claims against this item's general photos. "
                       "Returns the reviewed revision, field verdicts, photo IDs, consistency issues and whether "
                       "the evidence changed. Can incur model usage. Never edits a draft or reaches a marketplace.",
        "annotations": {**_ANNOTATIONS, "readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {"conversation_id": _CONVERSATION_SCHEMA},
                        "required": ["conversation_id"], "additionalProperties": False},
    },
    {
        "name": "read_size_tag",
        "title": "Read the size tag",
        "description": (
            "Read the clothing size off the size tag in a listing's saved photos, like Read size tags in "
            "Item Details. Two independent reads must agree; otherwise the status is not_found, unreadable "
            "or conflict and nothing is saved. With save (default), an agreed size fills Item Details Size "
            "only when it is blank: a size already set stays, and the result says when the tag disagrees "
            "with it. Generation uses Item Details Size. Run it before generating. Can take up to two "
            "minutes. Never reaches a marketplace."
        ),
        "annotations": _ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {"conversation_id": _CONVERSATION_SCHEMA, "save": _SAVE_SCHEMA},
            "required": ["conversation_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_measurements",
        "title": "Read measurements",
        "description": (
            "Read the measurements from the yardstick photos among a listing's saved photos, like Read "
            "measurements in Item Details: top (pitToPit, length, sleeve), pants or shorts (waist, rise, "
            "inseam, legOpening) or skirt (waist, hip, length), in inches. A value is accepted only when "
            "independent reads agree. With save (default), accepted values fill only blank Item Details "
            "measurements for that garment; the result lists the ones to measure by hand. Generation "
            "writes Item Details measurements into the description word for word. Run it before "
            "generating. Can take up to two minutes. Never reaches a marketplace."
        ),
        "annotations": _ANNOTATIONS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": _CONVERSATION_SCHEMA,
                "garment": {
                    "type": "string",
                    "enum": _GARMENTS,
                    "description": "Which measurements to read. Default: the garment Item Details shows for this listing.",
                },
                "save": _SAVE_SCHEMA,
            },
            "required": ["conversation_id"],
            "additionalProperties": False,
        },
    },
]

# Saving changes the listing's Item Details, so both need Listings write access.
PERMISSIONS: dict[str, tuple[str, str]] = {
    "review_draft_photos": ("listings", "read"),
    "read_size_tag": ("listings", "write"),
    "read_measurements": ("listings", "write"),
}


class ReadingToolError(ValueError):
    """A refusal the agent reads, as an MCP tool error."""


# --- in the call's database session -------------------------------------------


def _conversation_id(args: dict[str, Any]) -> str:
    value = args.get("conversation_id")
    if not isinstance(value, str) or not value.strip():
        raise ReadingToolError("conversation_id is required.")
    return value.strip()


def _save(args: dict[str, Any]) -> bool:
    value = args.get("save", True)
    if not isinstance(value, bool):
        raise ReadingToolError("save must be true or false.")
    return value


def _photo_keys(db: Session, conv_id: str) -> list[str]:
    repo = ConversationRepo(db)
    if repo.get(conv_id) is None:
        raise ReadingToolError("Listing not found.")
    keys = [photo.stored_filename for photo in repo.get_photos(conv_id)]
    if not keys:
        raise ReadingToolError("This listing has no photos to read. Add its photos first.")
    return keys


def _photo_provider(what: str):
    from anteroom.services.listing_provider import get_photo_provider

    provider = get_photo_provider()
    if provider is None or not callable(getattr(provider, "vision_chat", None)):
        raise ReadingToolError(f"Connect a model in Settings to read {what} from photos.")
    return provider


def _current_listing(db: Session, conv_id: str) -> dict[str, Any]:
    repo = ListingRepo(db)
    current = repo.get_current(conv_id)
    revision = repo.get_revision(current.current_revision_id) if current and current.current_revision_id else None
    return revision.listing_json if revision is not None and isinstance(revision.listing_json, dict) else {}


def _read_size_tag(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    conv_id = _conversation_id(args)
    save = _save(args)
    keys = _photo_keys(db, conv_id)
    provider = _photo_provider("size tags")
    return {"_after": [{_PLACEHOLDER: {
        "kind": "size_tag", "conversation_id": conv_id, "save": save, "keys": keys, "provider": provider,
    }}]}


def _read_measurements(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services.listing_provider import managed_task_provider

    conv_id = _conversation_id(args)
    save = _save(args)
    garment = None
    if args.get("garment") is not None:
        garment = normalize_garment(args.get("garment"))
        if garment is None:
            raise ReadingToolError(f"garment must be one of: {', '.join(_GARMENTS)}.")
    keys = _photo_keys(db, conv_id)
    if garment is None:
        conv = ConversationRepo(db).get(conv_id)
        garment = active_garment(_current_listing(db, conv_id), parse_notes(conv.notes if conv else None))
    provider = managed_task_provider("measurement") or _photo_provider("measurements")
    return {"_after": [{_PLACEHOLDER: {
        "kind": "measurements", "conversation_id": conv_id, "save": save, "keys": keys,
        "garment": garment, "provider": provider,
    }}]}


def _review_draft(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services import draft_photo_review

    return {"_after": [{_PLACEHOLDER: draft_photo_review.prepare(db, _conversation_id(args))}]}


HANDLERS = {
    "review_draft_photos": _review_draft,
    "read_size_tag": _read_size_tag,
    "read_measurements": _read_measurements,
}


# --- after the session closes -------------------------------------------------


def call_timeout(payload: Any, default: float) -> float:
    """The deadline for one MCP request: longer when it calls a reading tool."""
    calls = payload if isinstance(payload, list) else [payload]
    for call in calls:
        params = call.get("params") if isinstance(call, dict) and call.get("method") == "tools/call" else None
        if isinstance(params, dict) and params.get("name") in HANDLERS:
            return max(default, CALL_DEADLINE_SECONDS)
    return default


def pending_reads(body: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(tool result, reading) for each reading tool call that still has to read."""
    reads = []
    for response in body if isinstance(body, list) else [body]:
        result = response.get("result") if isinstance(response, dict) else None
        if isinstance(result, dict):
            for item in result.get("content", []):
                if isinstance(item, dict) and _PLACEHOLDER in item:
                    reads.append((result, item[_PLACEHOLDER]))
    return reads


async def finish_reads(reads: list[tuple[dict[str, Any], dict[str, Any]]], *, deadline: float, request=None) -> None:
    """Read each listing's photos, save what may be saved, and write the outcome into its result."""

    async def finish(result: dict[str, Any], spec: dict[str, Any]) -> None:
        try:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            if request is not None and spec["kind"] != "draft_review":
                from anteroom.services.hosted_limits import limit_seller_submissions

                # The hosted app's per-seller budget for new model work, as the buttons have.
                limit_seller_submissions(request)
            async with asyncio.timeout(remaining):
                if spec["kind"] == "draft_review":
                    data = await _review_photos(spec, remaining, request)
                else:
                    data = await _read_and_save(spec, remaining, deadline)
            result["content"] = [{"type": "text", "text": json.dumps(data, indent=2, default=str)}]
            result["isError"] = False
        except Exception as exc:  # noqa: BLE001 - each reading reports its own failure
            result["content"] = [{"type": "text", "text": _failure(spec, exc)}]
            result["isError"] = True

    await asyncio.gather(*(finish(result, spec) for result, spec in reads))


def _failure(spec: dict[str, Any], exc: Exception) -> str:
    from anteroom.services.provider_deadlines import provider_label, unwrap

    if spec["kind"] == "draft_review":
        return f"Photo review of revision {spec['revision_id']} unavailable. Freshness could not be verified."
    what = "size tag" if spec["kind"] == "size_tag" else "measurements"
    if isinstance(exc, TimeoutError):
        return f"Reading the {what} took too long, so nothing was saved. Try again."
    if isinstance(exc, HTTPException):
        return f"Nothing was read or saved: {exc.detail}"
    if isinstance(exc, ReadingToolError):
        return str(exc)
    if isinstance(exc, RuntimeError):
        # A provider that failed or stalled names itself (provider_deadlines.ProviderStalled).
        return f"{exc} Nothing was saved."
    log.exception("MCP %s reading failed", what, exc_info=exc)
    who = provider_label(getattr(unwrap(spec.get("provider")), "name", None))
    return f"{who} could not read the {what} in these photos. Nothing was saved."


async def _review_photos(spec, remaining, request):
    from anteroom.database import in_worker_session
    from anteroom.services import draft_photo_review as review
    from anteroom.services.hosted_limits import limit_seller_submissions

    reason = review.unavailable_reason(spec)
    answer = {}
    if reason is None:
        try:
            if request is not None:
                limit_seller_submissions(request)
            async with asyncio.timeout(max(0, remaining - 1)):
                provider = await asyncio.to_thread(_photo_provider, "draft fields")
                keys = [p[1] for p in spec["photos"]]
                with tempfile.TemporaryDirectory(prefix="draft-photo-review-") as workdir:
                    paths = await asyncio.to_thread(_download, keys, Path(workdir), remaining)
                    answer = await review.assess(provider, paths, spec["claims"], spec["hint"])
        except HTTPException as exc:
            reason = f"Photo review unavailable (HTTP {exc.status_code})."
        except Exception:
            # Provider and storage errors can contain signed URLs or filesystem paths.
            reason = "Photo evidence unavailable from storage or the configured photo reader."
    current = await in_worker_session(review.snapshot, spec["conversation_id"])
    return review.report(spec, answer, reason, current)


async def _read_and_save(spec: dict[str, Any], remaining: float, deadline: float) -> dict[str, Any]:
    from anteroom.database import in_worker_session
    from anteroom.services import measure_read, size_tag_read

    with tempfile.TemporaryDirectory(prefix="mcp-reading-") as workdir:
        paths = await asyncio.to_thread(_download, spec["keys"], Path(workdir), remaining)
        if spec["kind"] == "size_tag":
            reading = await size_tag_read.read_size_tag(spec["provider"], paths)
        else:
            reading = await measure_read.read_measurements(
                spec["provider"], paths, spec["garment"], conversation_id=spec["conversation_id"],
            )
    conv_id, save = spec["conversation_id"], spec["save"]
    if spec["kind"] == "size_tag":
        def fold(db: Session, conv: Conversation) -> tuple[dict[str, Any], str | None]:
            return _fold_size(db, conv, reading, save)
    else:
        def fold(db: Session, conv: Conversation) -> tuple[dict[str, Any], str | None]:
            return _fold_measurements(db, conv, spec["garment"], reading, save)
    return await in_worker_session(_settle, conv_id, fold, deadline)


SAVE_ATTEMPTS = 5


def _settle(
    db: Session, conv_id: str, fold: Callable[[Session, Conversation], tuple[dict[str, Any], str | None]],
    deadline: float, stopped: Callable[[], bool] = lambda: False,
) -> dict[str, Any]:
    """Fold a reading into Item Details as they are now, and save it only if they have not changed since.

    The row is locked where the database can (Postgres). On the Mac's SQLite the
    lock does nothing, so the notes are written only where they still match what
    was read, and read again otherwise: a size and a measurement reading of one
    listing, or a seller's edit, never overwrite each other. Nothing is committed
    once the call's deadline has passed, since the call has already answered
    that nothing was saved.
    """
    for _attempt in range(SAVE_ATTEMPTS):
        conv = db.get(Conversation, conv_id, populate_existing=True, with_for_update=True)
        if conv is None:
            raise ReadingToolError("Listing not found.")
        before = conv.notes
        data, notes = fold(db, conv)
        if notes is None or notes == before:
            db.rollback()
            return data
        same = Conversation.notes.is_(None) if before is None else Conversation.notes == before
        lease = db.info.get("background_lease")
        if lease is not None:
            # A hosted draft task's read: the bulk update below skips the session's flush
            # check, so check (and lock) the task's lease in this transaction first. A
            # Stop or a replaced worker then saves nothing.
            from anteroom.services.background_tasks import check_write_lease

            check_write_lease(db, *lease)
        try:
            written = db.query(Conversation).filter(Conversation.id == conv_id, same).update(
                {"notes": notes}, synchronize_session=False)
        except OperationalError:
            # SQLite refuses a write from a read that another save has since overtaken: read again.
            db.rollback()
            continue
        if monotonic() >= deadline or stopped():
            db.rollback()
            raise TimeoutError
        if written == 1:
            db.commit()
            return data
        db.rollback()
    raise ReadingToolError("Item Details kept changing while this was saving, so nothing was saved. Try again.")


def _download(keys: list[str], folder: Path, remaining: float) -> list[Path]:
    """The listing's photos, in their order, as files the readers open."""
    from anteroom.services.mcp_http import read_photo

    started = monotonic()
    paths = []
    for index, key in enumerate(keys):
        path = folder / f"{index:02d}{Path(key).suffix.lower() or '.jpg'}"
        path.write_bytes(read_photo(key, timeout=max(1.0, remaining - (monotonic() - started))))
        paths.append(path)
    return paths


def _same_size(a: str, b: str) -> bool:
    """One size however it is spaced or cased, and 32 x 30 is 32×30, as ``size_tag_read`` compares."""
    def key(size: str) -> str:
        return re.sub(r"\s*[x×]\s*", "×", " ".join(size.split()).casefold())

    return key(a) == key(b)


def _set_size(db: Session, conv: Conversation) -> str:
    """The size the seller already set: Item Details Size, or a Size they set on the listing."""
    notes = parse_notes(conv.notes)
    typed = str(notes.get("size") if notes.get("size") is not None else "").strip()
    if typed:
        return typed
    listing = _current_listing(db, conv.id)
    if is_locked(listing, "size") and str(listing.get("size") or "").strip():
        return str(listing.get("size")).strip()
    return ""


def _fold_size(
    db: Session, conv: Conversation, reading: dict[str, Any], save: bool,
) -> tuple[dict[str, Any], str | None]:
    """A size-tag reading folded into Item Details as the button's Fill does (``sizeTagReading.ts``),
    with the notes to save (None when nothing changes)."""
    conv_id = conv.id
    typed = _set_size(db, conv)
    notes: str | None = None
    status, sizes = reading.get("status"), list(reading.get("sizes") or [])
    size = str(reading.get("size") or "").strip()
    accepted = status == "accepted" and size != ""
    saved = False
    if accepted and typed:
        note = ("Size matches the tag." if _same_size(typed, size) else
                f"The tag reads {size}. Item Details Size is {typed}; it was kept. Check it.")
    elif accepted and save:
        notes = merge_note_changes(conv.notes, {"size": size})
        saved = True
        note = "Size saved to Item Details from the tag."
    elif accepted:
        note = "Size read from the tag. Not saved (save was false)."
    elif status == "conflict" and len(sizes) > 1:
        note = f"The photos show different sizes ({', '.join(sizes)}). Nothing was saved; check the tag."
    elif status == "not_found":
        note = "No size tag found in the photos. Nothing was saved; add a clear tag photo or set the size."
    else:
        note = "The size tag could not be read. Nothing was saved; add a clearer tag photo or set the size."
    return {
        "conversation_id": conv_id,
        "photos_read": reading.get("photos_read", 0),
        "status": status,
        "size": size if accepted else None,
        "sizes": sizes,
        "saved": saved,
        "item_details_size": size if saved else (typed or None),
        "note": note,
        "pushed_to_marketplaces": False,
    }, notes


def _fold_measurements(
    db: Session, conv: Conversation, garment: str, reading: dict[str, Any], save: bool,
) -> tuple[dict[str, Any], str | None]:
    """A yardstick reading folded into Item Details as the button's Fill does (``measurementReading.ts``),
    with the notes to save (None when nothing changes)."""
    conv_id = conv.id
    typed = stored_measurements(parse_notes(conv.notes))[garment]
    notes: str | None = None
    readings = reading.get("measurements") or {}
    fills: dict[str, str] = {}
    by_hand: list[str] = []
    for key, label in _FIELDS[garment]:
        read = readings.get(key) or {}
        if typed.get(key):
            continue
        if read.get("status") == "accepted" and read.get("value") is not None:
            fills[key] = f"{read['value']:g}" if isinstance(read["value"], float) else str(read["value"])
        else:
            by_hand.append(label)
    saved: dict[str, str] = {}
    if save and fills:
        changes, applied = note_changes_for_measurement_updates(
            [(f"measurements.{garment}.{key}", value, False) for key, value in fills.items()],
            conv.notes, _current_listing(db, conv_id),
        )
        changes["garment"] = garment
        notes = merge_note_changes(conv.notes, changes)
        saved = {path.rsplit(".", 1)[1]: value for path, value in applied.items() if value}
    if not reading.get("photos_read"):
        note = "No yardstick photo found. Nothing was saved."
    elif saved:
        note = "Saved to Item Details from the photos."
    elif fills:
        note = "Read from the photos. Not saved (save was false)."
    elif not any(read.get("status") == "accepted" for read in readings.values()):
        note = "The yardstick could not be read. Nothing was saved."
    else:
        note = "Nothing new could be read from the photos: Item Details already has these measurements."
    if by_hand and reading.get("photos_read"):
        note += f" Measure by hand: {', '.join(by_hand)}."
    return {
        "conversation_id": conv_id,
        "garment": garment,
        "photos_read": reading.get("photos_read", 0),
        "readings": {key: {k: v for k, v in read.items() if k in ("status", "value")} for key, read in readings.items()},
        "read": fills,
        "saved": saved,
        "item_details_measurements": {**typed, **saved},
        "measure_by_hand": by_hand if reading.get("photos_read") else [label for _key, label in _FIELDS[garment]],
        "note": note,
        "pushed_to_marketplaces": False,
    }, notes


# --- before generating (generate_listings with read_size_tag / read_measurements) ---

# Shown while a draft's photos are read before it generates (activity, the Mac).
READING_LABEL = "Reading the size tag and measurements…"
# Each read keeps its provider's own deadlines; this bounds the whole step, saves included.
READ_BEFORE_GENERATING_SECONDS = 600.0


def _reading_inputs(
    db: Session, conv_id: str, size_tag: bool, measurements: bool, garment: str | None,
) -> dict[str, Any]:
    """The listing's photo keys and, per requested read, its provider (or why it cannot run)."""
    from anteroom.services.listing_provider import managed_task_provider

    keys = _photo_keys(db, conv_id)
    out: dict[str, Any] = {"keys": keys, "providers": {}, "refused": {}}
    if size_tag:
        try:
            out["providers"]["size_tag"] = _photo_provider("size tags")
        except ReadingToolError as exc:
            out["refused"]["size_tag"] = str(exc)
    if measurements:
        if garment is None:
            conv = ConversationRepo(db).get(conv_id)
            garment = active_garment(_current_listing(db, conv_id), parse_notes(conv.notes if conv else None))
        out["garment"] = garment
        try:
            out["providers"]["measurements"] = managed_task_provider("measurement") or _photo_provider("measurements")
        except ReadingToolError as exc:
            out["refused"]["measurements"] = str(exc)
    db.rollback()
    return out


def _outcome(kind: str, data: dict[str, Any]) -> str:
    """read, not_found or ambiguous, from what a reading saved or reported."""
    if kind == "size_tag":
        if data.get("status") == "accepted":
            return "read"
        return "not_found" if data.get("status") == "not_found" else "ambiguous"
    if not data.get("photos_read"):
        return "not_found"
    if any(read.get("status") == "accepted" for read in (data.get("readings") or {}).values()):
        return "read"
    return "ambiguous"


async def read_before_generating(
    conv_id: str, *, size_tag: bool, measurements: bool, garment: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Read the requested size tag and measurements off the listing's saved photos, then save them.

    The same readers and the same saves as ``read_size_tag`` and ``read_measurements``
    with save on: only blank Item Details fields are filled, and a conflicting or
    unreadable tag writes nothing. Each requested read ends in an outcome (read,
    not_found, ambiguous or failed) and never stops the others or the generation
    after it, except a Stop or a lost hosted task lease, which end the draft's work.
    """
    from anteroom.database import in_worker_session
    from anteroom.services import measure_read, size_tag_read
    from anteroom.services.background_tasks import TaskLeaseExpired

    import threading

    requested = [kind for kind, wanted in (("size_tag", size_tag), ("measurements", measurements)) if wanted]
    if not requested:
        return {}
    deadline = monotonic() + READ_BEFORE_GENERATING_SECONDS
    # Set once this work is cancelled (Stop on the Mac): a save already handed to a
    # worker thread then commits nothing, since cancelling does not stop the thread.
    stop = threading.Event()
    outcomes: dict[str, dict[str, Any]] = {}
    try:
        inputs = await in_worker_session(_reading_inputs, conv_id, size_tag, measurements, garment)
    except ReadingToolError as exc:
        return {kind: {"outcome": "failed", "note": str(exc)} for kind in requested}
    for kind, why in inputs["refused"].items():
        outcomes[kind] = {"outcome": "failed", "note": why}
    to_read = [kind for kind in requested if kind in inputs["providers"]]
    if not to_read:
        return outcomes

    async def one(kind: str, paths: list[Path]) -> None:
        spec = {"kind": kind, "conversation_id": conv_id, "save": True, "provider": inputs["providers"][kind],
                "garment": inputs.get("garment")}
        try:
            async with asyncio.timeout(max(1.0, deadline - monotonic())):
                if kind == "size_tag":
                    reading = await size_tag_read.read_size_tag(spec["provider"], paths)

                    def fold(db: Session, conv: Conversation) -> tuple[dict[str, Any], str | None]:
                        return _fold_size(db, conv, reading, True)
                else:
                    reading = await measure_read.read_measurements(
                        spec["provider"], paths, spec["garment"], conversation_id=conv_id,
                    )

                    def fold(db: Session, conv: Conversation) -> tuple[dict[str, Any], str | None]:
                        return _fold_measurements(db, conv, spec["garment"], reading, True)
                data = await in_worker_session(_settle, conv_id, fold, deadline, stop.is_set)
        except (TaskLeaseExpired, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 - one read that fails must not stop the other or generation
            outcomes[kind] = {"outcome": "failed", "note": _failure(spec, exc)}
            return
        data.pop("conversation_id", None)
        data.pop("pushed_to_marketplaces", None)
        outcomes[kind] = {"outcome": _outcome(kind, data), **data}

    with tempfile.TemporaryDirectory(prefix="mcp-read-before-generating-") as workdir:
        try:
            paths = await asyncio.to_thread(_download, inputs["keys"], Path(workdir), deadline - monotonic())
        except Exception as exc:  # noqa: BLE001 - the photos could not be fetched: every read failed
            log.warning("photos for reading %s could not be fetched (%s)", conv_id, type(exc).__name__)
            for kind in to_read:
                outcomes[kind] = {"outcome": "failed", "note": "The listing's photos could not be fetched. Nothing was saved."}
            return outcomes
        try:
            await asyncio.gather(*(one(kind, paths) for kind in to_read))
        except asyncio.CancelledError:
            stop.set()
            raise
    return {kind: outcomes[kind] for kind in requested if kind in outcomes}
