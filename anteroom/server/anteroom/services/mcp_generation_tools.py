"""``generate_listings``: Generate for drafts an AI assistant names, as Bulk upload's "Create and generate".

Generation writes the listing from the draft's photos and Item Details and stops
at a saved draft: it never publishes or reaches a marketplace. Only drafts are
generated; an item live on a marketplace or sold is skipped, so nothing buyers
see is rewritten.

On the hosted app each draft is queued as the seller's durable ``generate``
draft task, as the editor's Generate and automations do; a worker runs it
whether or not anyone is watching. On the Mac the handler only checks the
drafts inside the call's database session; the route starts each generation
once that session is closed (``routes/mcp.py``), and the run keeps going after
the call answers.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from contextvars import ContextVar
from collections import OrderedDict
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation, Photo
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.repositories.queries import ConversationRepo
from anteroom.services.service_context import current

_PLACEHOLDER = "_anteroom_generation"
_QUERY_CHUNK_SIZE = 400
# The hosted app's per-seller budget for new background work, set by the route:
# each draft queued here takes from it, as each Generate in the app does.
submission_limit: ContextVar[Callable[[], None] | None] = ContextVar("mcp_submission_limit", default=None)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "generate_listings",
        "title": "Generate drafts",
        "description": (
            "Start generating drafts from their photos and Item Details (set SKU, labels, and notes "
            "first). Optionally enable read_size_tag and/or read_measurements to fill blank fields "
            "before generating. Skips drafts without photos or already generating/live/sold. Poll "
            "get_listing's generation field for status. Stops at a saved draft; never publishes."
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "uniqueItems": True,
                    "description": "The drafts to generate (listing / conversation IDs).",
                },
                "read_size_tag": {
                    "type": "boolean",
                    "default": False,
                    "description": "First read each draft's size tag from its saved photos into blank Item Details Size.",
                },
                "read_measurements": {
                    "type": "boolean",
                    "default": False,
                    "description": "First read each draft's yardstick measurements into blank Item Details measurements.",
                },
                "garment": {
                    "type": "string",
                    "enum": ["top", "pants", "skirt"],
                    "description": "With read_measurements: which measurements to read. Default: the garment Item Details shows for each draft.",
                },
            },
            "required": ["conversation_ids"],
            "additionalProperties": False,
        },
    },
]

# Generation rewrites the draft, so it needs Listings write access.
PERMISSIONS: dict[str, tuple[str, str]] = {"generate_listings": ("listings", "write")}

_NOTE = (
    "Generating in Anteroom. Each draft is saved when it finishes, and nothing is published. "
    "Follow each with get_listing: its generation field says queued, reading, running, completed, cancelled "
    "or failed, with each requested read's outcome (read, not_found, ambiguous or failed)."
)
# Each Mac draft's read outcomes, kept until its next generate_listings (the hosted app journals them).
_mac_reads: OrderedDict[str, dict[str, Any]] = OrderedDict()
_MAC_READS_KEEP = 512
READING_EVENT = "reading"


class GenerationToolError(ValueError):
    """A refusal the agent reads, as an MCP tool error."""


def _conversation_ids(args: dict[str, Any]) -> list[str]:
    raw = args.get("conversation_ids")
    if not isinstance(raw, list) or not raw:
        raise GenerationToolError("conversation_ids must list at least one draft.")
    ids: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            raise GenerationToolError("Each conversation_id must be a listing ID.")
        if value.strip() not in ids:
            ids.append(value.strip())
    return ids


def _reads(args: dict[str, Any]) -> dict[str, Any] | None:
    """The reads asked for before generating, or None for none."""
    from anteroom.services.general_measurements import normalize_garment

    wanted = {}
    for key, kind in (("read_size_tag", "size_tag"), ("read_measurements", "measurements")):
        value = args.get(key, False)
        if not isinstance(value, bool):
            raise GenerationToolError(f"{key} must be true or false.")
        wanted[kind] = value
    garment = args.get("garment")
    if garment is not None:
        garment = normalize_garment(garment)
        if garment is None:
            raise GenerationToolError("garment must be one of: top, pants, skirt.")
        if not wanted["measurements"]:
            raise GenerationToolError("garment is only used with read_measurements.")
    if not any(wanted.values()):
        return None
    return {**wanted, "garment": garment}


def _preload_readiness(
    db: Session, ids: list[str],
) -> tuple[dict[str, Conversation], set[str], dict[str, list[Photo]]]:
    """Batch-load conversations, live-marketplace flags, and item photos (marketplace is None)."""
    convs: dict[str, Conversation] = {}
    live_ids: set[str] = set()
    photos_by_conv: dict[str, list[Photo]] = {cid: [] for cid in ids}
    for start in range(0, len(ids), _QUERY_CHUNK_SIZE):
        chunk = ids[start:start + _QUERY_CHUNK_SIZE]
        for conv in db.scalars(select(Conversation).where(Conversation.id.in_(chunk))):
            convs[conv.id] = conv
        live_ids.update(db.scalars(
            select(MarketplaceListing.conversation_id)
            .where(MarketplaceListing.conversation_id.in_(chunk), MarketplaceListing.state.in_(LIVE_STATES))
            .distinct()
        ))
        for photo in db.scalars(
            select(Photo)
            .where(Photo.conversation_id.in_(chunk), Photo.marketplace.is_(None))
            .order_by(Photo.display_order)
        ):
            photos_by_conv.setdefault(photo.conversation_id, []).append(photo)
    return convs, live_ids, photos_by_conv


def _why_not(
    conv_id: str,
    conv: Conversation | None,
    *,
    is_live: bool,
    has_photos: bool,
) -> str | None:
    """Why this item is not generated, or None when it is a draft with photos."""
    if conv is None:
        return "Listing not found."
    if conv.status == "in_progress" or _reading_on_the_mac(conv_id):
        return "Already generating."
    if conv.status != "draft":
        return f"Not a draft (it is {conv.status}): generating would rewrite a listing buyers see."
    if is_live:
        return "Live on a marketplace: generating would rewrite a listing buyers see."
    if not has_photos:
        return "No photos to generate from. Add its photos first."
    return None


def _generate_listings(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    from anteroom.services.listing_provider import get_listing_provider

    ids = _conversation_ids(args)
    reads = _reads(args)
    if get_listing_provider() is None:
        raise GenerationToolError("Connect an AI provider in Settings to generate listings.")
    skipped: list[dict[str, str]] = []
    ready: list[str] = []
    warnings: list[dict[str, str]] = []
    from anteroom.services.photo_roles import roles_for_conversations, warning_for_roles

    convs, live_ids, photos_by_conv = _preload_readiness(db, ids)
    for conv_id in ids:
        reason = _why_not(
            conv_id,
            convs.get(conv_id),
            is_live=conv_id in live_ids,
            has_photos=bool(photos_by_conv.get(conv_id)),
        )
        if reason is not None:
            skipped.append({"conversation_id": conv_id, "reason": reason})
        else:
            ready.append(conv_id)

    roles_by_conv = roles_for_conversations(db, ready, photos_by_conv=photos_by_conv)
    for conv_id in ready:
        if message := warning_for_roles(roles_by_conv.get(conv_id, ())):
            warnings.append({"conversation_id": conv_id, "field": "photos", "message": message})
    db.rollback()
    if current() is None:
        # On the Mac generation runs in this process: start it once the session is closed.
        return ({"_after": [{_PLACEHOLDER: {"ready": ready, "skipped": skipped, "reads": reads,
                                             "warnings": warnings}}]}
                if ready else _result([], skipped, warnings))
    started = []
    take = submission_limit.get()
    for conv_id in ready:
        try:
            if take is not None:
                take()
            _queue(db, conv_id, reads)
        except HTTPException as exc:
            db.rollback()
            skipped.append({"conversation_id": conv_id, "reason": _reason(exc)})
        else:
            started.append(conv_id)
    return _result(started, skipped, warnings)


def _queue(db: Session, conv_id: str, reads: dict[str, Any] | None) -> None:
    """The seller's durable draft task, as the hosted editor's Generate queues it.

    Reads asked for ride in its payload: the worker runs them before generating.
    """
    from anteroom.services import background_tasks as queue

    payload = queue.draft_payload(db, conv_id)
    if reads:
        payload["reads"] = reads
    queue.enqueue(db, conv_id, "generate", payload)


def _reading_on_the_mac(conv_id: str) -> bool:
    if current() is not None:
        return False
    from anteroom.services import activity
    from anteroom.services.mcp_reading_tools import READING_LABEL

    return READING_LABEL in activity.running(conv_id)


def _reason(exc: HTTPException) -> str:
    if exc.status_code == 409:
        return "Already generating."
    if exc.status_code == 429:
        return "Not started: too many drafts started in a short time. Try this one again in a moment."
    return str(exc.detail)


def _result(started: list[str], skipped: list[dict[str, str]],
            warnings: list[dict[str, str]] | None = None) -> dict[str, Any]:
    started_set = set(started)
    return {
        "started": started,
        "skipped": skipped,
        "warnings": [warning for warning in (warnings or []) if warning["conversation_id"] in started_set],
        "published": False,
        "pushed_to_marketplaces": False,
        "note": _NOTE if started else "Nothing was started.",
    }


HANDLERS = {"generate_listings": _generate_listings}


def generation_state(db: Session, conv_id: str) -> dict[str, Any]:
    """Where this listing's generation is, for get_listing.

    Hosted generation is the seller's durable draft task: a queued one leaves the
    listing a draft until a worker starts it, so the task says what is happening
    and why it failed; the reads asked for before it are journaled with it. On
    the Mac a run is in this process while it lasts, including the reads before
    it and the marketplace fields it prepares after its stream ends; how the last
    one ended (completed, failed with why, or cancelled) is kept until the next
    one starts.
    """
    if current() is not None:
        return _hosted_state(db, conv_id)
    from anteroom.services import activity
    from anteroom.services.listing_generation import FINISHING_LABEL
    from anteroom.services.mcp_reading_tools import READING_LABEL
    from anteroom.services.streaming import active_generation, generation_outcome, runs_started

    if READING_LABEL in activity.running(conv_id):
        return {"state": "reading"}
    reads = _mac_reads.get(conv_id)
    if reads is not None and reads["run"] != runs_started(conv_id):
        # A newer run (Generate in Anteroom, or generate_listings without reads) replaced it.
        reads = None
    extra = {"reads": reads["reads"]} if reads and reads.get("reads") else {}
    conv = ConversationRepo(db).get(conv_id)
    if active_generation(conv_id) is not None or (conv is not None and conv.status == "in_progress"):
        return {"state": "running", **extra}
    # The pump can register finishing work between the reading and active-run checks.
    if FINISHING_LABEL in activity.running(conv_id):
        return {"state": "running", **extra}
    if reads and reads.get("cancelled"):
        # Stopped while reading, or before its generation started.
        return {"state": "cancelled", **extra}
    if reads and reads.get("error"):
        # The reads settled but generation did not start after them.
        return {"state": "failed", "error": reads["error"], **extra}
    return {**(generation_outcome(conv_id) or {"state": "idle"}), **extra}


def _hosted_state(db: Session, conv_id: str) -> dict[str, Any]:
    from anteroom.models.background_task import BackgroundTask, BackgroundTaskEvent

    task = db.scalar(select(BackgroundTask).where(
        BackgroundTask.conversation_id == conv_id, BackgroundTask.kind == "generate",
    ).order_by(BackgroundTask.created_at.desc()).limit(1))
    if task is None:
        return {"state": "idle"}
    state: dict[str, Any] = {"state": task.status, "error": task.error, "updated_at": task.updated_at}
    asked = isinstance(task.payload, dict) and bool(task.payload.get("reads"))
    if not asked:
        return state
    frame = db.scalar(select(BackgroundTaskEvent.data).where(
        BackgroundTaskEvent.task_id == task.id,
        BackgroundTaskEvent.data.startswith(f"event: {READING_EVENT}\n"),
    ).order_by(BackgroundTaskEvent.sequence.desc()).limit(1))
    if frame is None:
        if task.status == "running":
            state["state"] = "reading"
        return state
    try:
        state["reads"] = json.loads(frame.split("data: ", 1)[1])
    except (IndexError, ValueError):
        pass
    return state


def reading_frame(reads: dict[str, Any]) -> str:
    """The journal frame that records a draft's read outcomes (clients skip events they do not know)."""
    return f"event: {READING_EVENT}\ndata: {json.dumps(reads, default=str)}\n\n"


def forget_mac_reads(conv_id: str) -> None:
    """A new generate_listings forgets this draft's earlier read outcomes."""
    _mac_reads.pop(conv_id, None)


def record_mac_reads(
    conv_id: str, reads: dict[str, Any], *, error: str | None = None, cancelled: bool = False,
) -> None:
    """How a draft's reads went, tied to the run that followed them (or none, if none started).

    Called once its generation has started or could not: a newer run then makes it stale.
    """
    from anteroom.services.streaming import runs_started

    _mac_reads[conv_id] = {"reads": reads, "run": runs_started(conv_id),
                           **({"error": error} if error else {}), **({"cancelled": True} if cancelled else {})}
    _mac_reads.move_to_end(conv_id)
    while len(_mac_reads) > _MAC_READS_KEEP:
        _mac_reads.popitem(last=False)


def pending_generations(body: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(tool result, drafts to start) for each call that still has to start generating (the Mac)."""
    found = []
    for response in body if isinstance(body, list) else [body]:
        result = response.get("result") if isinstance(response, dict) else None
        if isinstance(result, dict):
            for item in result.get("content", []):
                if isinstance(item, dict) and _PLACEHOLDER in item:
                    found.append((result, item[_PLACEHOLDER]))
    return found


def finish(result: dict[str, Any], spec: dict[str, Any], started: list[str], skipped: list[dict[str, str]]) -> None:
    """Write what actually started into the call's result."""
    data = _result(started, [*spec["skipped"], *skipped], spec.get("warnings"))
    result["content"] = [{"type": "text", "text": json.dumps(data, indent=2)}]
    result["isError"] = False
