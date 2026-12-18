"""MCP tools that act on marketplaces: save a draft there, List, Update, Delist, and read their status.

Approved by the seller on 2026-11-24 (AGENTS.md, **Invariant**): an agent may
save marketplace drafts, publish, update live listings and delist only when the
seller has granted its access token or connected app the ``marketplaces``
permission (off by default, ``services/mcp_tokens.py``). Each call names its
marketplaces; publish, update and delist also carry ``confirm``. The seller's
own session and an agent on the Mac without a token never reach these tools:
they need that grant.

Each action runs the service the app's own buttons run, with the same checks:
``native_marketplaces`` (save draft, List, Update) and ``marketplace_delist``
(Delist), and Scheduled Draft Publishing for a later ``publish_at``. Nothing here
retries, queues or acts on every marketplace.

The MCP route runs a tool call inside one database session with a deadline.
These handlers check the call there, then hand back a pending action; the route
runs it after that session has closed (``run_pending``), because the services
wait on Chrome, a cloud session, eBay or Etsy. Whatever has not answered by the
call's deadline keeps running, and the result says so instead of guessing.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from time import monotonic
from typing import Any, cast

from fastapi import HTTPException
from sqlalchemy.orm import Session

from anteroom.models.mcp_token import McpAccessToken, McpOAuthConnection
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo
from anteroom.services.mcp_schema import CONV_ID_SCHEMA, READ_ANNOTATIONS, prop, tool_def

log = logging.getLogger("anteroom.mcp_marketplace_tools")

MARKETPLACES = ("ebay", "etsy", "poshmark", "mercari", "depop")
NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}
# Areas the seller must grant a token or app by name. The seller's own session
# and loopback on the Mac without a token reach every other tool, never these.
GRANTED_ONLY_AREAS = frozenset({"marketplaces"})
# Marks a tool result whose marketplace work runs after the call's database session closes.
PENDING_KEY = "_anteroom_marketplace_action"
# What a pending result says if it is never run: nothing was started.
NOT_STARTED = "Anteroom did not start this marketplace action. Nothing changed on any marketplace."
MAX_JOBS_SHOWN = 10
# A marketplace action starts only with at least this much of the call left to report on it.
MIN_START_SECONDS = 1.0

_MARKETPLACES_SCHEMA = prop(
    "array", "Each marketplace to act on, by name. There is no 'all'.",
    items=prop("string", enum=MARKETPLACES), min_items=1, max_items=len(MARKETPLACES), unique_items=True,
)
_CONFIRM_SCHEMA = prop("boolean", "Must be true: the seller asked for exactly this action on exactly these marketplaces.")
_REVISION_SCHEMA = prop("string", "current_revision_id from get_listing. Refused if the listing changed since.")
_AD_RATE_SCHEMA = prop("string", "The exact saved eBay percentage the seller confirmed, without a percent sign.")


def _annotations(*, destructive: bool) -> dict[str, bool]:
    # Open world: each reaches a marketplace. Clients ask the seller before running these.
    return {"readOnlyHint": False, "destructiveHint": destructive, "idempotentHint": False, "openWorldHint": True}


TOOLS: list[dict[str, Any]] = [
    tool_def(
        "save_marketplace_draft",
        "Save marketplace draft",
        "Save the listing as a private draft on each named marketplace where it is not listed yet. "
        "Never publishes. Needs the Marketplaces permission set to Save drafts or higher. "
        "Returns once each draft has started saving; call get_action_status for the result.",
        {"conversation_id": CONV_ID_SCHEMA, "marketplaces": _MARKETPLACES_SCHEMA, "expected_revision_id": _REVISION_SCHEMA},
        required=["conversation_id", "marketplaces", "expected_revision_id"],
        annotations=_annotations(destructive=False),
    ),
    tool_def(
        "publish_listing",
        "Publish listing",
        "Publish a saved listing to named marketplaces now, at publish_at, or on the daily cadence "
        "queue (schedule_mode='cadence'). Requires confirm=true and Marketplaces Publish permission. "
        "Check get_action_status for live results; editing a scheduled draft unschedules it. For "
        "eBay promotions, confirm and pass confirmed_ebay_ad_rate. A draft on hold "
        "(draft_hold_reason) is refused until cleared.",
        {
            "conversation_id": CONV_ID_SCHEMA,
            "marketplaces": _MARKETPLACES_SCHEMA,
            "expected_revision_id": _REVISION_SCHEMA,
            "confirm": _CONFIRM_SCHEMA,
            "confirmed_ebay_ad_rate": _AD_RATE_SCHEMA,
            "publish_at": prop("string", "Optional future time (ISO 8601 with a time zone) to publish instead of now. Mutually exclusive with schedule_mode='cadence'.", fmt="date-time"),
            "schedule_mode": prop("string", "Optional: 'cadence' appends the draft to the seller's daily publishing cadence queue (mutually exclusive with publish_at).", enum=["specific", "cadence"]),
            "timezone": prop("string", "Optional IANA timezone fallback when schedule_mode='cadence' and no cadence is configured yet."),
        },
        required=["conversation_id", "marketplaces", "expected_revision_id", "confirm"],
        annotations=_annotations(destructive=True),
    ),
    tool_def(
        "send_unsent_edits",
        "Send unsent edits",
        "Push saved Anteroom edits onto existing live listings on named marketplaces without "
        "relisting. Requires confirm=true and Marketplaces Publish permission. Check "
        "get_action_status for results; for eBay promotions, confirm and pass "
        "confirmed_ebay_ad_rate.",
        {
            "conversation_id": CONV_ID_SCHEMA,
            "marketplaces": _MARKETPLACES_SCHEMA,
            "expected_revision_id": _REVISION_SCHEMA,
            "confirm": _CONFIRM_SCHEMA,
            "confirmed_ebay_ad_rate": _AD_RATE_SCHEMA,
        },
        required=["conversation_id", "marketplaces", "expected_revision_id", "confirm"],
        annotations=_annotations(destructive=True),
    ),
    tool_def(
        "delist_listing",
        "Delist listing",
        "End the item's live listing on each named marketplace. Only when the seller asked for it: requires "
        "confirm=true and the Marketplaces permission set to Publish, update and delist. A listing that sold "
        "is never ended. Reports each delist the marketplace confirmed; anything still running is reported "
        "as running, to check with get_action_status.",
        {"conversation_id": CONV_ID_SCHEMA, "marketplaces": _MARKETPLACES_SCHEMA, "confirm": _CONFIRM_SCHEMA},
        required=["conversation_id", "marketplaces", "confirm"],
        annotations=_annotations(destructive=True),
    ),
    tool_def(
        "get_action_status",
        "Get marketplace action status",
        "What each marketplace action on a listing is doing: running, published, draft saved, delisted, "
        "failed with the marketplace's reason, or unconfirmed with what the seller should check. Also its "
        "scheduled publish, whether the draft is on hold (schedule.draft_hold_reason), and recent jobs, "
        "with the agent that started each. Read-only.",
        {"conversation_id": CONV_ID_SCHEMA},
        required=["conversation_id"],
        annotations=READ_ANNOTATIONS,
    ),
    tool_def(
        "check_marketplace_status",
        "Check marketplace status",
        "Read-only check of an uncertain marketplace action: asks the named marketplace (via Chrome Bridge, "
        "Cloud, or API) what the last action did and settles Anteroom's status to draft, published, or not "
        "saved. Never lists, updates, saves a draft, or delists. Call this before asking the seller to check "
        "manually when get_action_status reports uncertain.",
        {
            "conversation_id": CONV_ID_SCHEMA,
            "marketplace": prop("string", "The marketplace to check.", enum=MARKETPLACES),
        },
        required=["conversation_id", "marketplace"],
        annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    ),
]

# The permission area and level each tool needs (``services/mcp_tokens.py``).
PERMISSIONS: dict[str, tuple[str, str]] = {
    "save_marketplace_draft": ("marketplaces", "draft"),
    "publish_listing": ("marketplaces", "publish"),
    "send_unsent_edits": ("marketplaces", "publish"),
    "delist_listing": ("marketplaces", "publish"),
    "get_action_status": ("listings", "read"),
    "check_marketplace_status": ("listings", "read"),
}


class MarketplaceToolError(ValueError):
    """A refusal the agent reads, as an MCP tool error."""


# --- who is asking ------------------------------------------------------------

def agent_label(db: Session, *, token_id: str | None, oauth_client_id: str | None) -> str | None:
    """How jobs an agent starts name it: ``mcp:`` and the token's or connected app's name."""
    name: str | None = None
    if oauth_client_id is not None:
        row = db.query(McpOAuthConnection).filter(McpOAuthConnection.client_id == oauth_client_id).first()
        name = (row.client_name if row else None) or "Connected app"
    elif token_id is not None:
        token = db.get(McpAccessToken, token_id)
        name = (token.name if token else None) or "MCP token"
    return f"mcp:{name}"[:120] if name else None


def agent_ref(*, token_id: str | None, oauth_client_id: str | None) -> str | None:
    """The exact token or app behind ``agent_label``, so a schedule can re-check its permission."""
    if oauth_client_id is not None:
        return f"oauth:{oauth_client_id}"[:180]
    if token_id is not None:
        return f"token:{token_id}"[:180]
    return None


def agent_name(requested_by: str | None) -> str | None:
    """The agent's name in a ``requested_by`` value, for the seller to read."""
    if not requested_by or not requested_by.startswith("mcp:"):
        return None
    return requested_by.removeprefix("mcp:") or "AI assistant"


def job_starter(job) -> str:
    """Who started a job: the agent, Anteroom automation, or the seller."""
    agent = agent_name(getattr(job, "requested_by", None))
    if agent:
        return agent
    snapshot = getattr(job, "listing_snapshot", None) or {}
    return "Anteroom" if isinstance(snapshot, dict) and snapshot.get("_started_by") == "automation" else "seller"


# --- argument checks (in the call's database session) --------------------------

def _require_str(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MarketplaceToolError(f"{key} is required.")
    return value.strip()[:500]


def _marketplaces(args: dict[str, Any]) -> list[str]:
    raw = args.get("marketplaces")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise MarketplaceToolError(f"Name each marketplace to act on: {', '.join(MARKETPLACES)}.")
    names: list[str] = []
    for value in raw:
        name = str(value or "").strip().lower()
        if name in {"all", "every", "everywhere", "*"}:
            raise MarketplaceToolError("Name each marketplace. Anteroom never acts on every marketplace at once.")
        if name not in MARKETPLACES:
            raise MarketplaceToolError(f"Unknown marketplace: {value}. Use: {', '.join(MARKETPLACES)}.")
        if name not in names:
            names.append(name)
    return names


def _require_confirm(args: dict[str, Any], action: str) -> None:
    if args.get("confirm") is not True:
        raise MarketplaceToolError(
            f"Set confirm=true only once the seller has asked you to {action} on these marketplaces. Nothing changed."
        )


def _conversation(db: Session, conv_id: str):
    conv = ConversationRepo(db).get(conv_id)
    if conv is None:
        raise MarketplaceToolError("Listing not found.")
    return conv


def _require_revision(db: Session, conv_id: str, args: dict[str, Any]) -> str:
    expected = _require_str(args, "expected_revision_id")
    listing = ListingRepo(db).get_current(conv_id)
    if listing is None or not listing.current_revision_id:
        raise MarketplaceToolError("This listing has no saved version yet. Nothing changed.")
    if listing.current_revision_id != expected:
        raise MarketplaceToolError(
            "The listing changed since you read it. Call get_listing, check it again, and use its "
            "current_revision_id. Nothing changed."
        )
    return expected


def _refuse_in_sandbox() -> None:
    from anteroom import sandbox

    if sandbox.enabled():
        raise MarketplaceToolError(sandbox.LISTING_DETAIL)


def _pending(kind: str, conv_id: str, names: list[str], agent: str | None, revision_id: str | None = None) -> dict:
    return {PENDING_KEY: {"kind": kind, "conversation_id": conv_id, "marketplaces": names,
                          "revision_id": revision_id, "agent": agent}}


def _ebay_confirmation(db: Session, names: list[str], revision_id: str, args: dict) -> str | None:
    if "ebay" not in names:
        return None
    from anteroom.services.ebay_listing_promotion import confirmed_selection
    from anteroom.services.listing_result import ListingProblem

    revision = ListingRepo(db).get_revision(revision_id)
    rate = args.get("confirmed_ebay_ad_rate")
    if rate is not None and not isinstance(rate, str):
        raise MarketplaceToolError("confirmed_ebay_ad_rate must be a percentage string.")
    try:
        selected = confirmed_selection(revision.listing_json if revision else {}, rate)
    except ListingProblem as exc:
        raise MarketplaceToolError(f"{exc} Pass the rate as confirmed_ebay_ad_rate after the seller confirms it.") from exc
    return str(selected[1]) if selected else None


# --- handlers -------------------------------------------------------------------

def _save_marketplace_draft(db: Session, args: dict[str, Any], *, agent: str | None, agent_ref: str | None = None) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    names = _marketplaces(args)
    _conversation(db, conv_id)
    revision_id = _require_revision(db, conv_id, args)
    return _pending("save_draft", conv_id, names, agent, revision_id)


def _publish_listing(db: Session, args: dict[str, Any], *, agent: str | None, agent_ref: str | None = None) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    names = _marketplaces(args)
    _require_confirm(args, "publish this listing")
    conv = _conversation(db, conv_id)
    revision_id = _require_revision(db, conv_id, args)
    rate = _ebay_confirmation(db, names, revision_id, args)
    _refuse_held(db, conv_id, "Nothing was published or scheduled.")
    publish_at = args.get("publish_at")
    raw_mode = args.get("schedule_mode")
    schedule_mode = str(raw_mode).strip().lower() if isinstance(raw_mode, str) and raw_mode.strip() else None
    if raw_mode is not None and not isinstance(raw_mode, str):
        raise MarketplaceToolError("schedule_mode must be 'specific' or 'cadence'.")
    if schedule_mode is not None and schedule_mode not in {"specific", "cadence"}:
        raise MarketplaceToolError("schedule_mode must be 'specific' or 'cadence'.")
    if schedule_mode == "cadence" and publish_at is not None:
        raise MarketplaceToolError("Pass either schedule_mode='cadence' or publish_at, not both.")
    if schedule_mode == "specific" and publish_at is None:
        raise MarketplaceToolError("publish_at is required when schedule_mode='specific'.")
    if publish_at is None and schedule_mode is None:
        _refuse_in_sandbox()
        pending = _pending("list", conv_id, names, agent, revision_id)
        pending[PENDING_KEY]["confirmed_ebay_ad_rate"] = rate
        return pending
    from anteroom.services import draft_scheduling

    when: datetime | None = None
    tz_arg: str | None = None
    if schedule_mode == "cadence":
        raw_tz = args.get("timezone")
        if raw_tz is not None and not isinstance(raw_tz, str):
            raise MarketplaceToolError("timezone must be an IANA timezone string.")
        tz_arg = raw_tz.strip() if isinstance(raw_tz, str) and raw_tz.strip() else None
    else:
        if not isinstance(publish_at, str) or not publish_at.strip():
            raise MarketplaceToolError("publish_at must be an ISO 8601 date and time, e.g. 2026-12-01T09:00:00-05:00.")
        try:
            when = datetime.fromisoformat(publish_at.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise MarketplaceToolError("publish_at must be an ISO 8601 date and time, e.g. 2026-12-01T09:00:00-05:00.") from exc
        if when.tzinfo is None:
            raise MarketplaceToolError("publish_at needs a time zone, e.g. 2026-12-01T09:00:00-05:00 or ...Z for UTC.")
    try:
        view = draft_scheduling.schedule_draft(
            db, conv_id, publish_at=when, marketplaces=names, confirm=True, requested_by=agent,
            requested_agent_ref=agent_ref, confirmed_ebay_ad_rate=rate,
            mode=schedule_mode or "specific", timezone=tz_arg,
        )
    except draft_scheduling.SchedulePublishError as exc:
        raise MarketplaceToolError(f"{exc.detail} Nothing was scheduled.") from exc
    return {
        "ok": True,
        "conversation_id": conv.id,
        "outcome": "scheduled",
        "message": (
            f"Scheduled to list on {_names(names)} at {view['scheduled_publish_at']} (UTC). Nothing is published "
            "yet. Editing the listing before then unschedules it; call get_action_status to follow it."
        ),
        "schedule": view,
        **({"confirmed_ebay_ad_rate": rate} if rate is not None else {}),
    }


def _refuse_held(db: Session, conv_id: str, outcome: str) -> None:
    """An agent never lists a draft the seller put on hold, now or on a schedule."""
    from anteroom.services import draft_scheduling

    try:
        draft_scheduling.refuse_held(ListingRepo(db).get_current(conv_id))
    except draft_scheduling.SchedulePublishError as exc:
        raise MarketplaceToolError(f"{exc.detail} {outcome}") from exc


def _send_unsent_edits(db: Session, args: dict[str, Any], *, agent: str | None, agent_ref: str | None = None) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    names = _marketplaces(args)
    _require_confirm(args, "update the live listings")
    _conversation(db, conv_id)
    revision_id = _require_revision(db, conv_id, args)
    _refuse_in_sandbox()
    pending = _pending("update", conv_id, names, agent, revision_id)
    pending[PENDING_KEY]["confirmed_ebay_ad_rate"] = _ebay_confirmation(db, names, revision_id, args)
    return pending


def _delist_listing(db: Session, args: dict[str, Any], *, agent: str | None, agent_ref: str | None = None) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    names = _marketplaces(args)
    _require_confirm(args, "delist this item")
    _conversation(db, conv_id)
    _refuse_in_sandbox()
    return _pending("delist", conv_id, names, agent)


def _get_action_status(db: Session, args: dict[str, Any], *, agent: str | None = None, agent_ref: str | None = None) -> dict[str, Any]:
    from anteroom.services import marketplace_delist
    from anteroom.services import native_marketplaces as native

    conv_id = _require_str(args, "conversation_id")
    conv = _conversation(db, conv_id)
    records = native.status(conv_id, db, conv=conv)
    live = marketplace_delist.listings(db, conv_id, conv=conv)
    jobs = JobRepo(db).list_summaries(conv_id)[:MAX_JOBS_SHOWN]
    return {
        "conversation_id": conv_id,
        "item_status": conv.status,
        "marketplaces": {
            name: summary for name in MARKETPLACES
            if (summary := marketplace_status(name, records.get(name) or {}, live.get(name)))
        },
        "schedule": _schedule(db, conv),
        "recent_jobs": [
            {
                "job_id": job.id,
                "action": _job_label(job.current_step),
                "status": job.status,
                "error": job.last_error,
                "started_by": job_starter(job),
                "created_at": job.created_at,
                "updated_at": job.updated_at,
            }
            for job in jobs
        ],
    }


def _schedule(db: Session, conv) -> dict[str, Any]:
    from anteroom.services import draft_scheduling

    view = draft_scheduling.get_schedule_view(db, conv.id, conv)
    listing = ListingRepo(db).get_current(conv.id)
    scheduled_by = getattr(listing, "scheduled_requested_by", None) if view["scheduled_status"] else None
    return {**view, "scheduled_by": agent_name(scheduled_by) or ("seller" if view["scheduled_status"] else None)}


def _check_marketplace_status(db: Session, args: dict[str, Any], *, agent: str | None, agent_ref: str | None = None) -> dict[str, Any]:
    conv_id = _require_str(args, "conversation_id")
    raw = args.get("marketplace")
    marketplace = raw.strip().lower() if isinstance(raw, str) else ""
    if marketplace not in MARKETPLACES:
        raise MarketplaceToolError(f"Choose one marketplace to check: {', '.join(MARKETPLACES)}.")
    _conversation(db, conv_id)
    _refuse_in_sandbox()
    return _pending("check", conv_id, [marketplace], agent)


HANDLERS = {
    "save_marketplace_draft": _save_marketplace_draft,
    "publish_listing": _publish_listing,
    "send_unsent_edits": _send_unsent_edits,
    "delist_listing": _delist_listing,
    "get_action_status": _get_action_status,
    "check_marketplace_status": _check_marketplace_status,
}


# --- status -----------------------------------------------------------------------

def _names(names: list[str]) -> str:
    return ", ".join(NAMES[name] for name in names)


def _job_label(step: str | None) -> str:
    from anteroom.services.native_marketplaces import step_label

    if step == "native_delist":
        return "Delisting"
    return (step_label(step or "") or step or "").removesuffix("…")


def _check_text(name: str) -> str:
    return (f"Anteroom could not confirm what happened on {name}. Call check_marketplace_status for {name} "
            f"first; if it stays uncertain, ask the seller to look for this item in their {name} listings and "
            f"drafts, then press Check on the {name} row in Anteroom. Do not try again before that.")


def marketplace_status(marketplace: str, record: dict, live: dict | None) -> dict[str, Any] | None:
    """One marketplace's state for an agent, in a fixed vocabulary; None when nothing is known there."""
    name = NAMES[marketplace]
    state = record.get("state")
    error = {key: record.get(key) for key in ("error", "error_code", "marketplace_message", "error_fields") if record.get(key)}
    if live and live.get("state") == "deleting":
        return {"status": "delisting", "message": f"Delisting on {name} is running."}
    if live and live.get("state") == "failed":
        return {"status": "delist_failed", "url": live.get("url"), "error": live.get("error"),
                "marketplace_message": live.get("marketplace_message"),
                "message": f"The {name} delist did not finish; the listing may still be live. Delisting again is safe."}
    if record.get("running"):
        progress = record.get("progress") or {}
        return {"status": "running", "action": record.get("action"), "step": progress.get("label"),
                "message": f"{name}: {progress.get('label') or 'working'}. Not finished yet."}
    if state == "unknown":
        return {"status": "uncertain", "action": record.get("action"), **error, "what_to_check": _check_text(name)}
    if live and live.get("sold_here"):
        return {"status": "sold", "url": live.get("url")}
    if live and live.get("state") == "deleted":
        return {"status": "delisted", "url": live.get("url"), **error,
                "message": f"{name} confirmed the listing is gone." if not live.get("already_gone")
                else f"{name} reports the listing was already gone."}
    if state in {"published", "pending_review"} or (live and live.get("state") == "live"):
        status = "pending_review" if state == "pending_review" else "published"
        return {"status": status, "url": (live or {}).get("url") or record.get("listing_url"), **error,
                "message": f"{name} is still reviewing the listing." if status == "pending_review"
                else f"Live on {name}."}
    if state == "draft":
        return {"status": "draft_saved", "draft_url": record.get("draft_url"), **error,
                "message": f"A private draft is saved on {name}. Nothing is published there."}
    if error:
        return {"status": "failed", "action": record.get("action"), **error,
                "message": f"The last {name} action did not go through. Fix what the error names, then try again."}
    return None


# --- running the marketplace work (after the call's session closes) ---------------

def pending_actions(body: Any) -> list[dict[str, Any]]:
    """The tool results in a JSON-RPC reply that still have marketplace work to run."""
    messages = body if isinstance(body, list) else [body]
    found = []
    for message in messages:
        result = message.get("result") if isinstance(message, dict) else None
        if isinstance(result, dict) and isinstance(result.get(PENDING_KEY), dict):
            found.append(result)
    return found


def pending_result(spec: dict[str, Any]) -> dict[str, Any]:
    """A tool result whose work has not run yet. Until it runs it says nothing started."""
    return {"content": [{"type": "text", "text": NOT_STARTED}], "isError": True, PENDING_KEY: spec}


async def run_pending(results: list[dict[str, Any]], *, deadline: float) -> None:
    """Run each pending marketplace action, filling in its result. ``deadline`` is a ``time.monotonic()`` value."""
    from anteroom.services import item_events

    for result in results:
        spec = result.pop(PENDING_KEY)
        if deadline - monotonic() < MIN_START_SECONDS:
            # Too little of the call is left to say what happened: start nothing.
            continue
        try:
            with item_events.use_surface("mcp"), item_events.use_actor_override("mcp", spec.get("agent") or "mcp"):
                payload, started = await _run(spec, deadline)
        except Exception:  # noqa: BLE001 - the agent is told nothing was confirmed, never success
            log.exception("MCP marketplace action %s failed before it could report", spec.get("kind"))
            payload, started = {"ok": False, "message": (
                "Anteroom could not report what this action did. Call get_action_status before trying again.")}, False
        result["content"] = [{"type": "text", "text": json.dumps(payload, indent=2, default=str)}]
        result["isError"] = not started


def _refusal(exc: BaseException) -> str | None:
    """The seller-facing reason a service refused, or None for an unexpected failure."""
    from anteroom.services.marketplace_delist import DelistError
    from anteroom.services.native_marketplaces import NativeMarketplaceError

    if isinstance(exc, NativeMarketplaceError | DelistError):
        return str(exc)
    if isinstance(exc, HTTPException):
        return exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return None


async def _wait(tasks: list[asyncio.Task], deadline: float) -> None:
    # Never cancels: work still running at the deadline keeps going, and is reported as running.
    remaining = deadline - monotonic()
    if remaining > 0 and tasks:
        await asyncio.wait(tasks, timeout=remaining)


async def _run(spec: dict[str, Any], deadline: float) -> tuple[dict[str, Any], bool]:
    if spec["kind"] == "delist":
        return await _run_delist(spec, deadline)
    if spec["kind"] == "check":
        return await _run_check(spec, deadline)
    return await _run_native(spec, deadline)


async def _run_check(spec: dict[str, Any], deadline: float) -> tuple[dict[str, Any], bool]:
    from anteroom.services import native_marketplaces as native
    from anteroom.services.streaming import spawn

    conv_id = spec["conversation_id"]
    name = spec["marketplaces"][0]
    marketplace = cast(native.Marketplace, name)
    task = spawn(native.check_result(conv_id, marketplace, requested_by=spec["agent"]))
    await _wait([task], deadline)
    if not task.done():
        task.add_done_callback(_consume)
        return {
            "ok": True, "conversation_id": conv_id, "marketplace": name, "status": "running",
            "message": f"Checking {NAMES[name]} is still running. Call get_action_status for the result.",
        }, True
    if (exc := task.exception()) is not None:
        reason = _refusal(exc)
        if reason is None:
            log.error("MCP check on %s failed: %r", name, exc)
            reason = f"Anteroom hit an error checking {NAMES[name]}. Call get_action_status before trying again."
        return {
            "ok": False, "conversation_id": conv_id, "marketplace": name, "status": "refused",
            "error": reason, "message": f"Could not check {NAMES[name]}.",
        }, False
    record = task.result()
    settled = marketplace_status(name, record, None) or {
        "status": "not_saved", "message": f"Nothing is saved on {NAMES[name]}.",
    }
    return {"ok": True, "conversation_id": conv_id, "marketplace": name, **settled}, True


_STARTED = {
    "save_draft": "Saving a private draft on {name} started. Nothing is published.",
    "list": "Listing on {name} started. It is not live until get_action_status reports it published.",
    "update": "Updating the live {name} listing started. It is not updated until get_action_status says so.",
}


async def _run_native(spec: dict[str, Any], deadline: float) -> tuple[dict[str, Any], bool]:
    from anteroom.services import native_marketplaces as native
    from anteroom.services.streaming import spawn

    kind, conv_id, agent = spec["kind"], spec["conversation_id"], spec["agent"]
    rate = spec.get("confirmed_ebay_ad_rate")

    def start(name: str):
        # Checked against MARKETPLACES when the call came in.
        marketplace = cast(native.Marketplace, name)
        if kind == "save_draft":
            return native.save_draft(conv_id, marketplace, spec["revision_id"], requested_by=agent)
        body = native.ListRequest(revision_id=spec["revision_id"], confirm=True,
                                  confirmed_ebay_ad_rate=rate if name == "ebay" else None)
        if kind == "update":
            return native.update_live(conv_id, marketplace, body, requested_by=agent)
        return native.list_now(conv_id, marketplace, body, requested_by=agent)

    # Each marketplace starts side by side, as the app's own buttons do; each keeps its own slot.
    tasks = {marketplace: spawn(start(marketplace)) for marketplace in spec["marketplaces"]}
    await _wait(list(tasks.values()), deadline)
    outcomes: dict[str, dict[str, Any]] = {}
    for marketplace, task in tasks.items():
        name = NAMES[marketplace]
        if not task.done():
            task.add_done_callback(_consume)
            outcomes[marketplace] = {"status": "unconfirmed", "message": (
                f"{name} had not answered when this call's time ran out. It may still start. Call "
                "get_action_status before trying again.")}
        elif (exc := task.exception()) is not None:
            reason = _refusal(exc)
            if reason is None:
                log.error("MCP %s on %s failed: %r", kind, marketplace, exc)
                outcomes[marketplace] = {"status": "error", "message": (
                    f"Anteroom hit an error starting this on {name}. Call get_action_status to see whether "
                    "anything started before trying again.")}
            else:
                outcomes[marketplace] = {"status": "refused", "error": reason,
                                         "message": f"Nothing was started on {name}."}
        else:
            record = task.result()
            outcomes[marketplace] = {"status": "started", "state": record.get("state"), "job_id": record.get("job_id"),
                                     "message": _STARTED[kind].format(name=name)}
            if marketplace == "ebay" and rate is not None:
                outcomes[marketplace]["confirmed_ebay_ad_rate"] = rate
    started = any(outcome["status"] in {"started", "unconfirmed"} for outcome in outcomes.values())
    return {"ok": started, "conversation_id": conv_id, "action": kind, "marketplaces": outcomes}, started


async def _run_delist(spec: dict[str, Any], deadline: float) -> tuple[dict[str, Any], bool]:
    from anteroom.services import marketplace_delist
    from anteroom.services.streaming import spawn

    conv_id, names = spec["conversation_id"], spec["marketplaces"]
    task = spawn(marketplace_delist.delist(conv_id, names, True, requested_by=spec["agent"]))
    await _wait([task], deadline)
    if not task.done():
        task.add_done_callback(_consume)
        return {"ok": True, "conversation_id": conv_id, "action": "delist", "outcome": "running", "message": (
            f"The delist on {_names(names)} is still running; nothing is confirmed yet. Call get_action_status "
            "for each marketplace's result before trying again.")}, True
    if (exc := task.exception()) is not None:
        reason = _refusal(exc)
        if reason is None:
            log.error("MCP delist failed: %r", exc)
            reason = "Anteroom hit an error. Call get_action_status to see whether anything was delisted."
        return {"ok": False, "conversation_id": conv_id, "action": "delist", "error": reason,
                "message": "The delist did not run to the end."}, False
    listings = task.result()
    outcomes = {}
    for name in names:
        entry = listings.get(name) or {}
        state = entry.get("state")
        if state == "deleted":
            outcomes[name] = {"status": "delisted", "message": f"{NAMES[name]} confirmed the listing is gone."}
        elif state == "failed":
            outcomes[name] = {"status": "failed", "error": entry.get("error"),
                              "marketplace_message": entry.get("marketplace_message"),
                              "message": f"{NAMES[name]} did not confirm the delist; the listing may still be live."}
        elif not entry:
            outcomes[name] = {"status": "delisted", "message": f"{NAMES[name]} no longer has the listing."}
        else:
            outcomes[name] = {"status": "unconfirmed", "message": (
                f"Anteroom could not confirm the {NAMES[name]} delist. Call get_action_status.")}
    confirmed = any(outcome["status"] == "delisted" for outcome in outcomes.values())
    return {"ok": confirmed, "conversation_id": conv_id, "action": "delist", "marketplaces": outcomes}, confirmed


def _consume(task: asyncio.Task) -> None:
    """Read a detached task's failure, so it is logged once instead of as an unretrieved exception."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None and _refusal(exc) is None:
        log.error("MCP marketplace action failed after the call returned: %r", exc)
