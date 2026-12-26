"""Create, preview, and run scheduled automations.

A confirmed schedule prepares local changes and item-specific marketplace
proposals. Each marketplace write still needs a fresh seller confirmation.

Listing age is the earliest real listed date: the first successful publish,
the date on the Vendoo job, then the item's own listed timestamp.
``marketplace_listings.created_at`` counts only when nothing earlier exists,
because a backfill stamp is not when the item was listed.

Runs are claimed by ``(automation, scheduled slot)`` so a restart cannot
fire the same slot twice. Missed slots catch up once. One run is in
progress at a time, and it waits while any marketplace job is already
using the Bridge. Each item's outcome is a row in ``jobs``. A dry run is
recorded as ``dry_run``, not as a completed send.
"""
from __future__ import annotations
from typing import cast as type_cast
from sqlalchemy.engine import CursorResult

import copy
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, overload

from sqlalchemy import String, cast, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.services.marketplace_connections import NAMES as MARKETPLACE_DISPLAY_NAMES
from anteroom.services import listing_persistence
from anteroom.models.automation import (
    Automation,
    AutomationApplication,
    AutomationApproval,
    AutomationRelistGap,
    AutomationRun,
    ItemPriceBaseline,
)
from anteroom.models.conversation import Conversation, new_id, utcnow
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo, RevisionConflict
from anteroom.services.automation_age import (
    ListedIndex,
    listed_markets,
    resolve_listed_at,
)
from anteroom.services.automation_pricing import PriceError, drop_price
from anteroom.services.automation_prompt import MARKETPLACES, draft_from_prompt
from anteroom.services.automation_schedule import (
    ScheduleError,
    advance_after_run,
    as_utc,
    describe,
    first_due,
    normalize_schedule,
    require_timezone,
)
from anteroom.services.vendoo_import import parse_notes

log = logging.getLogger("anteroom.automations")

ACTION_ORDER = ("regenerate", "update_fields", "price", "delist", "relist")
DOWN_STATE = "down, needs relist"
WAITING_APPROVAL = "waiting for approval"
FIELD_NAMES = {"title", "description", "brand", "condition", "size", "sku", "department", "category_path"}
MAX_ATTEMPTS = 3
UPDATE_FIELDS = ("schedule", "filters", "actions", "marketplaces", "price_repeat")
RETRY_WAIT = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
BUSY_WAIT = timedelta(seconds=30)
STALE_RUN = timedelta(minutes=20)


class AutomationError(ValueError):
    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class AutomationBusy(RuntimeError):
    """Another marketplace job holds the single Bridge slot."""


def list_automations(db: Session) -> list[dict]:
    rows = db.query(Automation).order_by(Automation.created_at.desc()).all()
    return [view(row) for row in rows]


def get_automation(db: Session, automation_id: str) -> Automation:
    row = db.get(Automation, automation_id)
    if row is None:
        raise AutomationError("That automation is gone.", 404)
    return row


def create_automation(db: Session, body: dict, *, now: datetime | None = None, commit: bool = True) -> dict:
    spec = compile_spec(body, now=now)
    if body.get("activate"):
        _require_ready(spec)
    row = _insert(db, spec, activate=bool(body.get("activate")), now=now or utcnow(), commit=commit)
    return view(row)


def update_automation(db: Session, automation_id: str, body: dict, *, now: datetime | None = None, commit: bool = True) -> dict:
    row = get_automation(db, automation_id)
    merged = {
        "name": body.get("name", row.name),
        "prompt": body.get("prompt", row.prompt),
        "timezone": body.get("timezone", row.timezone),
        "schedule": body.get("schedule", row.schedule),
        "filters": body.get("filters", row.filters),
        "actions": body.get("actions", row.actions),
        "marketplaces": body.get("marketplaces", row.marketplaces),
        "price_repeat": body.get("price_repeat", row.price_repeat),
        "activate": body.get("activate", False),
    }
    # A prompt on an update replaces the structured task, then explicit fields win.
    if body.get("prompt") and not any(body.get(key) for key in ("schedule", "actions", "filters", "marketplaces")):
        spec = compile_spec({
            "prompt": body["prompt"],
            "timezone": merged["timezone"],
            "name": merged["name"],
            "price_repeat": merged["price_repeat"],
        }, now=now)
    else:
        spec = compile_spec(merged, now=now)
    activating = bool(body.get("activate")) or row.status == "active"
    if activating:
        _require_ready(spec)
    row.name = spec["name"]
    row.prompt = spec["prompt"]
    row.timezone = spec["timezone"]
    row.schedule = spec["schedule"]
    row.filters = spec["filters"]
    row.actions = spec["actions"]
    row.marketplaces = spec["marketplaces"]
    row.price_repeat = spec.get("price_repeat")
    moment = now or utcnow()
    if body.get("activate"):
        row.status = "active"
        row.confirmed_at = _naive(moment)
        row.next_run_at = _naive(first_due(spec["schedule"], spec["timezone"], moment))
    elif row.status == "active":
        row.next_run_at = _naive(first_due(spec["schedule"], spec["timezone"], moment))
    row.updated_at = _naive(moment)
    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(row)
    return view(row)


def pause_automation(db: Session, automation_id: str, *, commit: bool = True) -> dict:
    row = get_automation(db, automation_id)
    if row.status != "active":
        raise AutomationError("Only a running automation can be paused.")
    row.status = "paused"
    if commit:
        db.commit()
    else:
        db.flush()
    return view(row)


def resume_automation(db: Session, automation_id: str, *, now: datetime | None = None) -> dict:
    row = get_automation(db, automation_id)
    if row.status != "paused":
        raise AutomationError("That automation is not paused.")
    moment = now or utcnow()
    row.status = "active"
    if row.next_run_at is None or as_utc(row.next_run_at) is None:
        row.next_run_at = _naive(first_due(row.schedule, row.timezone, moment))
    db.commit()
    return view(row)


def delete_automation(db: Session, automation_id: str) -> dict:
    row = get_automation(db, automation_id)
    db.delete(row)
    db.commit()
    return {"ok": True, "id": automation_id}


def draft_prompt(prompt: str, *, timezone: str = "UTC", now: datetime | None = None) -> dict:
    draft = draft_from_prompt(prompt, timezone=timezone or "UTC", now=now)
    draft["summary"] = _summary(draft) if draft.get("schedule") else ""
    return draft


def preview(db: Session, body: dict, *, now: datetime | None = None) -> dict:
    spec = compile_spec(body, now=now, allow_incomplete=True)
    moment = now or utcnow()
    items = select_items(db, spec, moment)
    affected = [item for item in items if item["include"]]
    return {
        "ready": spec["ready"],
        "issues": spec["issues"],
        "summary": _summary(spec) if spec.get("schedule") else "",
        "count": len(affected),
        "items": items,
    }


def history(db: Session, automation_id: str) -> dict:
    row = get_automation(db, automation_id)
    runs = (
        db.query(AutomationRun)
        .filter(AutomationRun.automation_id == row.id)
        .order_by(AutomationRun.started_at.desc())
        .limit(50)
        .all()
    )
    return {"automation_id": row.id, "runs": [run_view(item) for item in runs]}


def proposal_from_block(db: Session, block: str, *, question: str = "", now: datetime | None = None) -> dict:
    """The assistant tool: a fenced JSON block becomes a draft the seller still has to confirm.

    A SKU is the seller's: one neither in ``question``, their own words, nor
    already saved on the automation leaves nothing to confirm.
    """
    from anteroom.services.sku_guard import typed_verbatim

    proposal = _proposal_from_block(db, block, now=now)
    task = db.get(Automation, proposal["id"]) if proposal.get("op") == "update" and proposal.get("id") else None
    saved = {action["fields"]["sku"] for action in (task.actions if task else []) if (action.get("fields") or {}).get("sku")}
    for action in proposal.get("actions") or []:
        sku = str((action.get("fields") or {}).get("sku") or "")
        if sku and sku not in saved and not typed_verbatim(sku, question):
            return {"op": proposal.get("op"), "ready": False, "actions": [],
                    "issues": ["Type the SKU yourself. Anteroom does not make one up."]}
    return proposal


def _proposal_from_block(db: Session, block: str, *, now: datetime | None = None) -> dict:
    try:
        data = json.loads(block)
    except ValueError:
        return {"op": "create", "ready": False, "issues": ["The automation block was not valid JSON."], "actions": []}
    if not isinstance(data, dict):
        return {"op": "create", "ready": False, "issues": ["The automation block must be an object."], "actions": []}
    op = str(data.get("op") or "create").lower()
    if op == "pause":
        task = _find_named(db, data)
        return {
            "op": "pause",
            "id": task.id if task else data.get("id"),
            "name": task.name if task else None,
            "ready": task is not None and task.status == "active",
            "issues": [] if task and task.status == "active" else ["That automation is not an active task you can pause."],
            "actions": [],
        }
    if op == "update":
        task = _find_named(db, data)
        if task is None:
            return {"op": "update", "ready": False, "issues": ["That automation was not found."], "actions": []}
        named = [key for key in UPDATE_FIELDS if data.get(key) is not None]
        if not data.get("prompt") and not named:
            return {"op": "update", "id": task.id, "ready": False, "issues": ["Say what to change."], "actions": []}
        body = {"prompt": data.get("prompt"), "timezone": data.get("timezone") or task.timezone, "name": data.get("name") or task.name}
        if named:
            # The proposal is the whole task after the change: what the model left out stays as saved.
            body.update(schedule=task.schedule, filters=task.filters, actions=task.actions,
                        marketplaces=task.marketplaces, price_repeat=task.price_repeat)
            body.update({key: data[key] for key in named})
        spec = compile_spec(body, now=now, allow_incomplete=True)
        # The card is the whole task as of now; confirming it later must not undo an edit made since.
        spec.update(op="update", id=task.id, base_updated_at=task.updated_at.isoformat())
        return spec
    body = dict(data)
    body.setdefault("op", "create")
    return compile_spec(body, now=now, allow_incomplete=True)


def confirm_proposal(db: Session, proposal: dict, *, now: datetime | None = None, commit: bool = True) -> dict:
    """Save a draft the seller just confirmed. Refuses anything still ambiguous."""
    op = proposal.get("op") or "create"
    if op == "pause":
        return pause_automation(db, str(proposal.get("id") or ""), commit=commit)
    body = {key: proposal.get(key) for key in ("name", "prompt", "timezone", "schedule", "filters", "actions", "marketplaces", "price_repeat")}
    if op == "update":
        # Saves the task as the card showed it; a paused task stays paused. updated_at moves only
        # when the task's settings are edited, so a run or a pause since the card does not refuse it.
        task = get_automation(db, str(proposal["id"]))
        if proposal.get("base_updated_at") != task.updated_at.isoformat():
            raise AutomationError("This automation changed after the assistant suggested this. Ask again.", 409)
        return update_automation(db, task.id, body, now=now, commit=commit)
    body["activate"] = True
    return create_automation(db, body, now=now, commit=commit)


def brief_lines(db: Session) -> str:
    rows = db.query(Automation).order_by(Automation.created_at.desc()).limit(20).all()
    if not rows:
        return "--- Scheduled automations ---\nNone yet."
    lines = [f"- {row.id}: {row.name} ({row.status})" for row in rows]
    return "--- Scheduled automations ---\n" + "\n".join(lines)


def compile_spec(body: dict, *, now: datetime | None = None, allow_incomplete: bool = False) -> dict:
    """Merge a prompt and any structured fields into one spec. Invalid shapes raise; gaps are ``issues``."""
    prompt = str(body.get("prompt") or "").strip()
    timezone = str(body.get("timezone") or "").strip()
    base: dict[str, Any] = {
        "name": "", "prompt": prompt, "timezone": timezone or "UTC", "schedule": None,
        "filters": {}, "actions": [], "marketplaces": [], "issues": [], "ready": False, "op": "create",
    }
    if prompt and not body.get("actions") and not body.get("schedule"):
        base = draft_from_prompt(prompt, timezone=base["timezone"], now=now)
    elif prompt:
        drafted = draft_from_prompt(prompt, timezone=base["timezone"], now=now)
        base.update(name=drafted["name"], filters=drafted["filters"], actions=drafted["actions"],
                    marketplaces=drafted["marketplaces"], schedule=drafted["schedule"], issues=list(drafted["issues"]))
    if body.get("name"):
        base["name"] = str(body["name"]).strip()[:120]
    if body.get("timezone"):
        base["timezone"] = str(body["timezone"]).strip()
    if body.get("schedule") is not None:
        base["schedule"] = body["schedule"]
    if body.get("filters") is not None:
        base["filters"] = body["filters"] if isinstance(body["filters"], dict) else {}
    if body.get("actions") is not None:
        base["actions"] = body["actions"]
    if body.get("marketplaces") is not None:
        base["marketplaces"] = body["marketplaces"]
    issues = []
    try:
        require_timezone(base["timezone"])
    except ScheduleError as exc:
        raise AutomationError(str(exc)) from exc
    try:
        schedule = normalize_schedule(base["schedule"]) if base.get("schedule") else None
    except ScheduleError as exc:
        if allow_incomplete:
            schedule = None
            issues.append(str(exc))
        else:
            raise AutomationError(str(exc)) from exc
    try:
        actions = _normalize_actions(base.get("actions") or [], schedule)
    except AutomationError:
        if allow_incomplete:
            actions = []
            issues.append("The actions could not be read.")
        else:
            raise
    marketplaces = _normalize_marketplaces(base.get("marketplaces") or [])
    filters = _normalize_filters(base.get("filters") or {})
    try:
        price_repeat = _task_price_repeat(body.get("price_repeat"), actions, schedule)
    except AutomationError as exc:
        if allow_incomplete:
            price_repeat = None
            issues.append(str(exc))
        else:
            raise
    actions = _stamp_price_repeat(actions, price_repeat)
    if not base["name"]:
        base["name"] = _fallback_name(actions, filters)
    issues.extend(_readiness(actions, marketplaces, schedule, filters))
    # Drop parser issues that the structured fields have since answered.
    issues = list(dict.fromkeys(issues))
    return {
        "op": base.get("op") or "create",
        "name": base["name"],
        "prompt": prompt or base.get("prompt") or "",
        "timezone": base["timezone"],
        "schedule": schedule,
        "filters": filters,
        "actions": actions,
        "marketplaces": marketplaces,
        "price_repeat": price_repeat,
        "issues": issues,
        "ready": not issues and schedule is not None and bool(actions),
        "summary": describe(schedule, base["timezone"]) if schedule else "",
    }


def select_items(db: Session, spec: dict, now: datetime, *, automation_id: str | None = None) -> list[dict]:
    """Every listing the filters can see, with whether this run would touch it and why not."""
    moment = as_utc(now)
    wanted = set(spec.get("marketplaces") or [])
    filters = spec.get("filters") or {}
    actions = spec.get("actions") or []
    needs_live = any(action["type"] in {"delist", "relist"} for action in actions)
    has_price_action = any(action["type"] == "price" for action in actions)
    needs_listing = any(action["type"] in {"price", "update_fields", "regenerate", "relist"} for action in actions)
    conv_id_filter = set(filters["conversation_ids"]) if filters.get("conversation_ids") else None
    status_filter = filters.get("status")

    conversations = db.execute(
        select(Conversation.id, Conversation.title, Conversation.status, Conversation.notes)
    ).all()
    need_haystack = bool(filters.get("department") or filters.get("category") or filters.get("brand"))
    haystack_conv_ids: set[str] | None = None
    if need_haystack:
        haystack_conv_ids = {
            conv.id
            for conv in conversations
            if (conv.status or "") != "sold"
            and (not status_filter or (conv.status or "") == status_filter)
            and (conv_id_filter is None or conv.id in conv_id_filter)
        }
    listings = _listings_by_conversation(db, need_haystack=need_haystack, haystack_conv_ids=haystack_conv_ids)
    rows = db.execute(
        select(
            MarketplaceListing.conversation_id,
            MarketplaceListing.marketplace,
            MarketplaceListing.state,
            MarketplaceListing.created_at,
            MarketplaceListing.listed_at,
        )
    ).all()
    by_item: dict[str, list[Any]] = {}
    for row in rows:
        by_item.setdefault(row.conversation_id, []).append(row)
    listed = ListedIndex()
    listed.load(db, (conv.id for conv in conversations))

    # Batch-preload per-item state (eliminates 4x N+1 queries across the shop).
    sold_by_conv = _sold_marketplaces_batch(db)
    baselines, first_prices = _preload_original_prices(db, [conv.id for conv in conversations])
    applied_by_conv = (
        _preload_applications(db, automation_id)
        if automation_id and filters.get("min_age_days") is not None
        else None
    )

    items = []
    for conv in conversations:
        listing = listings.get(conv.id) or {}
        notes = parse_notes(conv.notes)
        live = [row for row in by_item.get(conv.id, []) if row.state in LIVE_STATES]
        sold_on = sold_by_conv.get(conv.id, set())
        if wanted:
            live_here = [row for row in live if row.marketplace in wanted and row.marketplace not in sold_on]
        else:
            live_here = [row for row in live if row.marketplace not in sold_on]
        markets = sorted(
            name for name in listed_markets(notes, live_here)
            if (not wanted or name in wanted) and name not in sold_on
        )
        listed_at, listed_source = resolve_listed_at(listed, conv, live_here, wanted, notes=notes)
        age = _age_days(listed_at, moment)
        price = _number(listing.get("price"))
        if conv.id in baselines:
            original: float | None = baselines[conv.id]
        else:
            original = first_prices.get(conv.id)
            if original is None:
                original = price
        planned = _plan_price(actions, original, price)
        item = {
            "conversation_id": conv.id,
            "title": (listing.get("title") or conv.title or "Untitled listing"),
            "status": conv.status,
            "listed_at": listed_at.isoformat() if listed_at else None,
            "listed_source": listed_source,
            "age_days": age,
            "marketplaces": markets,
            "sold_marketplaces": sorted(sold_on & wanted) if wanted else sorted(sold_on),
            "price": price,
            "original_price": original,
            "next_price": planned.get("next_price"),
            "floor": planned.get("floor"),
            "include": False,
            "skip_reason": None,
        }
        reason = _skip_reason(
            conv, listing, item, filters, wanted, needs_live, moment, actions, planned,
            conv_id_filter=conv_id_filter,
            has_price_action=has_price_action,
            needs_listing=needs_listing,
            applied_by_conv=applied_by_conv,
        )
        item["skip_reason"] = reason
        item["include"] = reason is None
        items.append(item)
    items.sort(key=lambda item: (not item["include"], item["title"].lower()))
    return items


_LOCAL_REVISION_RETRIES = 3


def _ensure_sqlite_outer_transaction(db: Session) -> None:
    """Start an explicit SQLite transaction before opening a savepoint.

    ``database.make_engine`` leaves pysqlite's legacy transaction handling
    enabled, so read-only queries before ``apply_local`` do not emit ``BEGIN``.
    Without an outer transaction, SQLite treats ``SAVEPOINT`` as an implicit
    outer transaction and commits immediately on ``RELEASE SAVEPOINT``,
    defeating a later outer rollback (e.g. a failed batched chunk).
    """
    conn = db.connection()
    if conn.dialect.name != "sqlite":
        return
    if not getattr(conn.connection, "in_transaction", True):
        conn.exec_driver_sql("BEGIN")


def apply_local(
    db: Session,
    conv_id: str,
    actions: list[dict],
    *,
    dry_run: bool,
    commit: bool = True,
    current_revision: ListingRevision | None = None,
    has_preloaded_revision: bool = False,
    original_price: float | None = None,
    has_baseline: bool = False,
) -> dict:
    """Regenerate is not local. Price and field edits are saved as a new revision and do not publish."""
    revision: ListingRevision | None = None

    for attempt in range(_LOCAL_REVISION_RETRIES):
        retried = attempt > 0
        if has_preloaded_revision and not retried:
            revision = current_revision
            listing = revision.listing_json if revision is not None and isinstance(revision.listing_json, dict) else None
        elif retried:
            conv_status = db.query(Conversation.status).filter(Conversation.id == conv_id).scalar()
            if (conv_status or "") == "sold":
                revision, _ = _reload_current(db, conv_id)
                return {
                    "ok": False,
                    "error": "Sold items are never changed.",
                    "revision_id": revision.id if revision else None,
                    "retried": True,
                }
            revision, listing = _reload_current(db, conv_id)
        else:
            revision, listing = _current(db, conv_id)

        if listing is None or revision is None:
            return {"ok": False, "error": "It has no listing yet.", "revision_id": None}

        updated = copy.deepcopy(listing)
        notes: list[str] = []
        price_error: str | None = None
        missing_price = False

        if dry_run:
            for action in actions:
                if action["type"] == "update_fields":
                    for key, value in (action.get("fields") or {}).items():
                        if key in FIELD_NAMES and value is not None:
                            updated[key] = value
                            notes.append(f"set {key}")
                elif action["type"] == "price":
                    current = _number(updated.get("price"))
                    if current is None:
                        missing_price = True
                        break
                    original = _original_price(
                        db,
                        conv_id,
                        current,
                        persist=False,
                        commit=False,
                        preloaded=original_price if not retried else None,
                        has_baseline=has_baseline and not retried,
                    )
                    try:
                        _basis, target = drop_price(
                            original, current, mode=action["mode"], value=action["value"],
                            floor=action.get("floor"), floor_percent=action.get("floor_percent"),
                            repeat=action.get("repeat") or "once",
                        )
                    except PriceError as exc:
                        price_error = str(exc)
                        break
                    updated["price"] = target
                    notes.append(f"price {current:g} -> {target:g} from original {original:g}")
            if missing_price:
                return {"ok": False, "error": "It has no price.", "revision_id": revision.id, "retried": retried}
            if price_error is not None:
                return {"ok": False, "error": price_error, "revision_id": revision.id, "retried": retried}
            if updated == listing:
                return {
                    "ok": True,
                    "revision_id": revision.id,
                    "changed": False,
                    "notes": notes,
                    "price": updated.get("price"),
                    "retried": retried,
                }
            # Normalization may make the raw change a no-op. Run the real save in a
            # savepoint and discard it, so a dry run reports what a real run would do.
            nested = db.begin_nested()
            try:
                saved_dry = listing_persistence.save_revision(
                    db,
                    conv_id,
                    updated,
                    "automation",
                    revision.id,
                    expected_revision_id=revision.id,
                    commit=False,
                )
                actually_changed = saved_dry.id != revision.id
            except RevisionConflict:
                nested.rollback()
                continue
            else:
                nested.rollback()
            return {
                "ok": True,
                "revision_id": revision.id,
                "changed": actually_changed,
                "notes": notes,
                "price": updated.get("price"),
                "retried": retried,
            }

        # Run baseline persistence + optimistic save inside a savepoint so a
        # RevisionConflict rolls back only this item's attempt, never earlier
        # items in a batched chunk transaction.
        saved: ListingRevision | None = None
        try:
            _ensure_sqlite_outer_transaction(db)
            with db.begin_nested():
                for action in actions:
                    if action["type"] == "update_fields":
                        for key, value in (action.get("fields") or {}).items():
                            if key in FIELD_NAMES and value is not None:
                                updated[key] = value
                                notes.append(f"set {key}")
                    elif action["type"] == "price":
                        current = _number(updated.get("price"))
                        if current is None:
                            missing_price = True
                            break
                        original = _original_price(
                            db,
                            conv_id,
                            current,
                            persist=True,
                            commit=False,
                            preloaded=original_price if not retried else None,
                            has_baseline=has_baseline and not retried,
                        )
                        try:
                            _basis, target = drop_price(
                                original, current, mode=action["mode"], value=action["value"],
                                floor=action.get("floor"), floor_percent=action.get("floor_percent"),
                                repeat=action.get("repeat") or "once",
                            )
                        except PriceError as exc:
                            price_error = str(exc)
                            break
                        updated["price"] = target
                        notes.append(f"price {current:g} -> {target:g} from original {original:g}")
                if missing_price:
                    return {"ok": False, "error": "It has no price.", "revision_id": revision.id, "retried": retried}
                if price_error is not None:
                    return {"ok": False, "error": price_error, "revision_id": revision.id, "retried": retried}
                if updated == listing:
                    result = {
                        "ok": True,
                        "revision_id": revision.id,
                        "changed": False,
                        "notes": notes,
                        "price": updated.get("price"),
                        "retried": retried,
                    }
                else:
                    saved = listing_persistence.save_revision(
                        db,
                        conv_id,
                        updated,
                        "automation",
                        revision.id,
                        expected_revision_id=revision.id,
                        commit=False,
                    )
                    result = {
                        "ok": True,
                        "revision_id": saved.id,
                        "changed": saved.id != revision.id,
                        "notes": notes,
                        "price": updated.get("price"),
                        "retried": retried,
                    }
        except RevisionConflict:
            continue

        if commit:
            db.commit()
            if saved is not None:
                db.refresh(saved)
        return result

    return {
        "ok": False,
        "error": "This listing changed while the automation was saving it.",
        "revision_id": revision.id if revision else None,
        "retried": True,
    }


def log_item_job(
    db: Session,
    conv_id: str,
    revision_id: str | None,
    payload: dict,
    *,
    ok: bool,
    error: str | None,
    commit: bool = True,
) -> str:
    """One terminal job per item. It is not queued, so it never takes the Bridge slot."""
    if payload.get("dry_run"):
        status = "dry_run"
    else:
        status = "completed" if ok else "failed"
    repo = JobRepo(db)
    job = repo.create(
        conv_id,
        revision_id or "automation",
        payload,
        status=status,
        current_step="automation",
        last_error=error[:500] if error and not ok else None,
        commit=False,
    )
    repo.add_event(
        job.id,
        "automation_item",
        "automation",
        {
            "automation_id": payload.get("automation_id"),
            "run_id": payload.get("run_id"),
            "ok": ok,
            "error": error,
            "dry_run": payload.get("dry_run"),
            "actions": payload.get("actions"),
            "price": payload.get("price"),
            "next_price": payload.get("next_price"),
            "original_price": payload.get("original_price"),
        },
        commit=commit,
        sequence=0,
    )
    return job.id


def record_application(
    db: Session,
    automation_id: str,
    conv_id: str,
    listed_at: datetime | None,
    when: datetime,
    *,
    commit: bool = True,
    existing: AutomationApplication | None = None,
    has_preloaded: bool = False,
) -> None:
    if has_preloaded:
        row = existing
    else:
        row = (
            db.query(AutomationApplication)
            .filter(AutomationApplication.automation_id == automation_id, AutomationApplication.conversation_id == conv_id)
            .one_or_none()
        )
    if row is None:
        row = AutomationApplication(automation_id=automation_id, conversation_id=conv_id)
        db.add(row)
    row.listed_at = _naive(listed_at) if listed_at else None
    row.applied_at = _naive(when)
    if commit:
        db.commit()
    else:
        db.flush()


def actions_for_run(row: Automation) -> list[dict]:
    """Price actions use the task's drop mode when the seller has set one."""
    repeat = row.price_repeat if row.price_repeat in {"once", "step"} else _repeat_on_actions(row.actions or [])
    return _stamp_price_repeat([dict(action) for action in (row.actions or [])], repeat)


def note_relist_result(db: Session, automation_id: str, run_id: str | None, item: dict, result: dict) -> None:
    """Remember marketplaces that came back, and the ones that stayed down."""
    detail = result.get("detail") or []
    if not isinstance(detail, list):
        detail = []
    succeeded = [
        entry["marketplace"] for entry in detail
        if isinstance(entry, dict) and entry.get("ok") and entry.get("marketplace")
    ]
    if succeeded:
        resolve_relist_gaps(db, item["conversation_id"], succeeded)
    if result.get("down"):
        record_relist_gaps(db, automation_id, run_id, item, list(result["down"]), result.get("errors") or {})


def record_relist_gaps(db: Session, automation_id: str, run_id: str | None, item: dict, down: list[str], errors: dict) -> None:
    for name in down:
        row = (
            db.query(AutomationRelistGap)
            .filter(
                AutomationRelistGap.conversation_id == item["conversation_id"],
                AutomationRelistGap.marketplace == name,
                AutomationRelistGap.resolved_at.is_(None),
            )
            .one_or_none()
        )
        if row is None:
            row = AutomationRelistGap(
                automation_id=automation_id,
                conversation_id=item["conversation_id"],
                marketplace=name,
                created_at=_naive(utcnow()),
            )
            db.add(row)
        row.automation_id = automation_id
        row.run_id = run_id
        row.title = item.get("title")
        row.error = (errors.get(name) or DOWN_STATE)[:500]
        row.state = DOWN_STATE
    db.commit()


def resolve_relist_gaps(db: Session, conv_id: str, marketplaces: list[str]) -> None:
    if not marketplaces:
        return
    rows = (
        db.query(AutomationRelistGap)
        .filter(
            AutomationRelistGap.conversation_id == conv_id,
            AutomationRelistGap.marketplace.in_(marketplaces),
            AutomationRelistGap.resolved_at.is_(None),
        )
        .all()
    )
    if not rows:
        return
    moment = _naive(utcnow())
    for row in rows:
        row.resolved_at = moment
    db.commit()


def list_open_gaps(db: Session) -> list[dict]:
    rows = (
        db.query(AutomationRelistGap)
        .filter(AutomationRelistGap.resolved_at.is_(None))
        .order_by(AutomationRelistGap.created_at.desc())
        .all()
    )
    return [_gap_view(row) for row in rows]


def approval_snapshot(
    db: Session,
    conv_id: str,
    marketplaces: list[str],
    *,
    includes_prices: bool = True,
    conv: Conversation | None = None,
    known: dict | None = None,
    current_revision_id: str | None = None,
    has_preloaded_revision: bool = False,
    images: list[tuple] | None = None,
    videos: list[tuple] | None = None,
) -> tuple[str, dict]:
    from anteroom.models.conversation import Photo
    from anteroom.models.listing_video import ListingVideo
    from anteroom.services.marketplace_delist import listings

    if conv is None:
        conv = ConversationRepo(db).get(conv_id)
    if conv is None:
        raise AutomationError("This item is no longer in Anteroom.", 404)
    from anteroom.services.marketplace_identity import listing_reference

    known_map = known if known is not None else listings(db, conv_id)
    targets = {}
    for name in marketplaces:
        entry = known_map.get(name) or {}
        reference = listing_reference(name, entry.get("url"))
        targets[name] = {key: entry.get(key) for key in ("listing_id", "state", "sold_here")}
        targets[name]["url"] = reference[1] if reference else None
    image_tuples = (
        images
        if images is not None
        else [
            (image.id, image.checksum, image.stored_filename, image.display_order)
            for image in db.query(Photo).filter(Photo.conversation_id == conv_id).order_by(Photo.display_order, Photo.id).all()
        ]
    )
    video_tuples = (
        videos
        if videos is not None
        else [
            (video.id, video.checksum, video.stored_filename)
            for video in db.query(ListingVideo).filter_by(conversation_id=conv_id).order_by(ListingVideo.id).all()
        ]
    )
    rev_id = current_revision_id if has_preloaded_revision else _current_revision(db, conv_id)
    snapshot = [rev_id, conv.title, conv.notes, conv.status, conv.settled_at,
                image_tuples, video_tuples, targets]
    if includes_prices:
        from anteroom.services.pricing_rules import active_rules

        snapshot.append(active_rules())
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest(), targets


def update_approval_marketplaces(
    marketplaces: list[str],
    live: dict,
    *,
    local_actions: bool,
    hold: bool,
    local_ok: bool,
    changed: bool,
) -> list[str]:
    """Named live marketplaces an Update approval should cover, in seller order."""
    if not (local_actions and not hold and local_ok and changed):
        return []
    result: list[str] = []
    for name in marketplaces:
        if name in result:
            continue
        entry = live.get(name)
        if (
            isinstance(entry, dict)
            and entry.get("state") == "live"
            and entry.get("listing_id")
            and not entry.get("sold_here")
        ):
            result.append(name)
    return result


def _current_revision(db: Session, conv_id: str) -> str | None:
    row = ListingRepo(db).get_current(conv_id)
    return row.current_revision_id if row else None


def enqueue_approval(
    db: Session,
    automation: Automation,
    run_id: str | None,
    item: dict,
    revision_id: str | None,
    marketplaces: list[str],
    action: str = "publish",
    *,
    commit: bool = True,
    conv: Conversation | None = None,
    known: dict | None = None,
    current_revision_id: str | None = None,
    has_preloaded_revision: bool = False,
    images: list[tuple] | None = None,
    videos: list[tuple] | None = None,
    pending_approvals: list[AutomationApproval] | None = None,
) -> AutomationApproval:
    token, targets = approval_snapshot(
        db,
        item["conversation_id"],
        marketplaces,
        conv=conv,
        known=known,
        current_revision_id=current_revision_id,
        has_preloaded_revision=has_preloaded_revision,
        images=images,
        videos=videos,
    )
    pending = (
        pending_approvals
        if pending_approvals is not None
        else db.query(AutomationApproval)
        .filter(
            AutomationApproval.automation_id == automation.id,
            AutomationApproval.conversation_id == item["conversation_id"],
            AutomationApproval.status == "pending",
        )
        .all()
    )
    for previous in pending:
        if (previous.revision_id == revision_id and previous.action == action and previous.marketplaces == marketplaces
                and previous.review_basis == token):
            return previous
        previous.status = "superseded"
        previous.decided_at = _naive(utcnow())
    row = AutomationApproval(automation_id=automation.id, run_id=run_id, conversation_id=item["conversation_id"],
        title=item.get("title"), revision_id=revision_id, marketplaces=list(marketplaces), action=action, targets=targets,
        review_basis=token, status="pending", created_at=_naive(utcnow()))
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def approval_token(row: AutomationApproval) -> str:
    return hashlib.sha256(json.dumps([row.id, row.action, row.revision_id, row.marketplaces, row.targets, row.review_basis], sort_keys=True).encode()).hexdigest()


def claim_approval(db: Session, row: AutomationApproval, *, review_token: str, action: str, marketplaces: list[str], revision_id: str | None) -> None:
    if action != row.action or marketplaces != row.marketplaces or revision_id != row.revision_id or review_token != approval_token(row):
        raise AutomationError("This request differs from the reviewed action. Reload approvals.", 409)
    current, _targets = approval_snapshot(db, row.conversation_id, row.marketplaces)
    if current != row.review_basis:
        raise AutomationError("The item, its photos, marketplace links or pricing rules changed. Review a new proposal.", 409)
    from anteroom.services import item_events

    _actor_uid, _actor_type, actor_label, _surface = item_events.resolve_actor()
    result = db.execute(update(AutomationApproval).where(AutomationApproval.id == row.id, AutomationApproval.status == "pending")
                        .values(status="executing", decided_at=_naive(utcnow()), decided_by=actor_label))
    if type_cast(CursorResult, result).rowcount != 1:
        db.rollback()
        raise AutomationError("This action was already decided.", 409)
    item_events.record_event(
        db,
        row.conversation_id,
        "approval_decided",
        payload={"approval_id": row.id, "decision": "executing", "marketplaces": row.marketplaces},
    )
    db.commit()


def list_pending_approvals(db: Session) -> list[dict]:
    rows = (
        db.query(AutomationApproval)
        .filter(AutomationApproval.status == "pending")
        .order_by(AutomationApproval.created_at.asc())
        .all()
    )
    return _approval_views(db, rows)


def get_approval(db: Session, approval_id: str) -> AutomationApproval:
    row = db.get(AutomationApproval, approval_id)
    if row is None:
        raise AutomationError("That approval is gone.", 404)
    if row.status != "pending":
        raise AutomationError("That listing was already decided.", 409)
    return row


def mark_approval(db: Session, row: AutomationApproval, status: str) -> dict:
    from anteroom.services import item_events

    _actor_uid, _actor_type, actor_label, _surface = item_events.resolve_actor()
    row.status = status
    row.decided_at = _naive(utcnow())
    row.decided_by = actor_label
    item_events.record_event(
        db,
        row.conversation_id,
        "approval_decided",
        payload={"approval_id": row.id, "decision": status, "marketplaces": row.marketplaces},
    )
    db.commit()
    db.refresh(row)
    return _approval_view(row, db=db)


def _record_dismissals(db: Session, rows: list[AutomationApproval]) -> None:
    """Mark pending approval outcomes in the run history in one batched query, without any marketplace attempt."""
    if not rows:
        return
    automation_ids = {row.automation_id for row in rows}
    runs = (
        db.query(AutomationRun)
        .filter(
            AutomationRun.automation_id.in_(automation_ids),
            or_(*(cast(AutomationRun.summary, String).contains(row.id) for row in rows)),
        )
        .all()
    )
    by_auto_and_conv: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        by_auto_and_conv.setdefault((row.automation_id, row.conversation_id), set()).add(row.id)
    for run in runs:
        if not isinstance(run.summary, dict):
            continue
        summary = copy.deepcopy(run.summary)
        changed = False
        for item in summary.get("items") or []:
            conv_id = item.get("conversation_id")
            if not conv_id:
                continue
            dismissed_ids = by_auto_and_conv.get((run.automation_id, conv_id))
            if not dismissed_ids:
                continue
            matching = [
                remote for remote in item.get("remote") or []
                if remote.get("approval_id") in dismissed_ids
            ]
            if not matching:
                continue
            item["state"] = "dismissed"
            for remote in matching:
                if remote.get("type") == "approval":
                    remote["state"] = "dismissed"
            changed = True
        if changed:
            run.summary = summary


def dismiss_approval(db: Session, approval_id: str) -> dict:
    """Dismiss a pending proposal locally. Never calls a marketplace."""
    row = _dismiss_pending_approvals(db, [approval_id])[0]
    return _approval_views(db, [row])[0]


def bulk_dismiss_approvals(db: Session, approval_ids: list[str]) -> list[dict]:
    """Dismiss several pending proposals together; refuse all if any is no longer pending."""
    ids = list(dict.fromkeys(approval_ids))
    rows = _dismiss_pending_approvals(db, ids)
    return _approval_views(db, rows)


def _dismiss_pending_approvals(db: Session, approval_ids: list[str]) -> list[AutomationApproval]:
    """Atomically move pending rows to dismissed so a concurrent claim cannot be overwritten."""
    if not approval_ids:
        raise AutomationError("Choose approvals to dismiss.", 422)
    from anteroom.services import item_events

    _actor_uid, _actor_type, actor_label, _surface = item_events.resolve_actor()
    now = _naive(utcnow())
    result = db.execute(
        update(AutomationApproval)
        .where(AutomationApproval.id.in_(approval_ids), AutomationApproval.status == "pending")
        .values(status="dismissed", decided_at=now, decided_by=actor_label)
        .execution_options(synchronize_session=False)
    )
    if type_cast(CursorResult, result).rowcount != len(approval_ids):
        db.rollback()
        existing = db.query(AutomationApproval.id).filter(AutomationApproval.id.in_(approval_ids)).all()
        if len(existing) < len(approval_ids):
            raise AutomationError("That approval is gone.", 404)
        raise AutomationError("This approval was already decided.", 409)
    loaded = (
        db.query(AutomationApproval)
        .filter(AutomationApproval.id.in_(approval_ids))
        .populate_existing()
        .all()
    )
    rows_by_id = {row.id: row for row in loaded}
    rows = [rows_by_id[row_id] for row_id in approval_ids if row_id in rows_by_id]
    _record_dismissals(db, rows)
    for row in rows:
        item_events.record_event(
            db,
            row.conversation_id,
            "approval_decided",
            payload={"approval_id": row.id, "decision": "dismissed", "marketplaces": row.marketplaces},
        )
    db.commit()
    refreshed = (
        db.query(AutomationApproval)
        .filter(AutomationApproval.id.in_(approval_ids))
        .all()
    )
    refreshed_by_id = {row.id: row for row in refreshed}
    return [refreshed_by_id[row_id] for row_id in approval_ids if row_id in refreshed_by_id]


def record_approval_result(db: Session, row: AutomationApproval, result: dict) -> None:
    runs = db.query(AutomationRun).filter(AutomationRun.automation_id == row.automation_id, cast(AutomationRun.summary, String).contains(row.id)).all()
    for run in runs:
        summary = copy.deepcopy(run.summary)
        for item in summary.get("items") or []:
            approved = any(remote.get("approval_id") == row.id for remote in item.get("remote") or [])
            if item.get("conversation_id") != row.conversation_id or not approved:
                continue
            item.update(ok=bool(result.get("ok")), state=result.get("state") or row.status,
                        down=list(result.get("down") or []), error=result.get("error"))
            item.setdefault("remote", []).append({"type": row.action, "approval_id": row.id, **result})
            if item.get("job_id"):
                job = db.get(Job, item["job_id"])
                if job:
                    job.status = "completed" if result.get("ok") else "failed"
                    job.last_error = result.get("error")
                    JobRepo(db).add_event(job.id, "automation_approval", "automation", {"approval_id": row.id, "action": row.action, "ok": bool(result.get("ok")), "state": item["state"]})
        run.summary = summary
    automation = db.get(Automation, row.automation_id)
    if result.get("ok") and automation and (automation.filters or {}).get("min_age_days"):
        record_application(db, row.automation_id, row.conversation_id, None, utcnow())
    db.commit()


def _gap_view(row: AutomationRelistGap) -> dict:
    return {
        "id": row.id,
        "state": row.state or DOWN_STATE,
        "title": row.title,
        "marketplace": row.marketplace,
        "automation_id": row.automation_id,
        "run_id": row.run_id,
        "conversation_id": row.conversation_id,
        "error": row.error,
        "created_at": _iso(row.created_at),
    }


_APPROVAL_FIELDS = ("title", "description", "brand", "condition", "size", "sku", "department", "category_path")
_UNSET_RULES = object()


def _brief_field(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= 160 else text[:159] + "…"


def _approval_changes(
    db: Session,
    row: AutomationApproval,
    rules: Any = _UNSET_RULES,
    *,
    records_by_conv: dict[str, dict[str, dict[str, Any]]] | None = None,
    revisions_by_id: dict[str, ListingRevision] | None = None,
) -> dict | None:
    """What the reviewed Update changes from each marketplace's last-sent revision.

    Comparing against the last-sent revision rather than the new revision's local
    parent makes hidden unsent edits and earlier scheduled runs visible before the
    seller approves an Update.
    """
    if row.action != "update" or not row.revision_id:
        return None
    revision = (
        revisions_by_id.get(row.revision_id)
        if revisions_by_id is not None
        else ListingRepo(db).get_revision(row.revision_id)
    )
    if revision is None or not isinstance(revision.listing_json, dict):
        return None
    if revision.parent_revision_id:
        parent = (
            revisions_by_id.get(revision.parent_revision_id)
            if revisions_by_id is not None
            else ListingRepo(db).get_revision(revision.parent_revision_id)
        )
    else:
        parent = None
    parent_json = parent.listing_json if parent is not None and isinstance(parent.listing_json, dict) else None
    after = revision.listing_json

    if records_by_conv is not None:
        records = records_by_conv.get(row.conversation_id) or {}
    else:
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        records = MarketplaceListingRepo(db).for_conversation(row.conversation_id)
    baselines: dict[str, dict | None] = {}
    known_baselines: list[tuple[datetime, dict]] = []
    for name in row.marketplaces or []:
        record = records.get(name) or {}
        sent_id = record.get("revision_id")
        if sent_id:
            sent = (
                revisions_by_id.get(sent_id)
                if revisions_by_id is not None
                else ListingRepo(db).get_revision(sent_id)
            )
        else:
            sent = None
        body = sent.listing_json if sent is not None and isinstance(sent.listing_json, dict) else None
        if body is None:
            body = parent_json
        baselines[name] = body
        if body is not None and sent is not None:
            known_baselines.append((sent.created_at or datetime.min, body))
    if known_baselines:
        before = min(known_baselines, key=lambda item: item[0])[1]
    else:
        before = parent_json
    if before is None:
        return None

    before_price = _number(before.get("price"))
    after_price = _number(after.get("price"))
    price = {"before": before_price, "after": after_price} if before_price != after_price else None

    def before_summary(entries: list[tuple[str, Any]]) -> str | None:
        first = entries[0][1]
        if all(value == first for _name, value in entries):
            return _brief_field(first)
        return "; ".join(
            f"{MARKETPLACE_DISPLAY_NAMES.get(name, name)}: "
            f"{_brief_field(value) if _brief_field(value) is not None else 'blank'}"
            for name, value in entries
        )

    fields: list[dict] = []
    for field in _APPROVAL_FIELDS:
        new = after.get(field)
        differing = [
            (name, baseline.get(field))
            for name, baseline in baselines.items()
            if baseline is not None and baseline.get(field) != new
        ]
        if differing:
            fields.append({"field": field, "before": before_summary(differing), "after": _brief_field(new)})
    from anteroom.services.pending_edits import marketplace_changes

    extra: dict[str, dict[str, Any]] = {}
    for name, baseline in baselines.items():
        if baseline is None:
            continue
        for change in marketplace_changes(baseline, after, name):
            path = str(change.get("field") or "")
            if not path or path == "price" or path in _APPROVAL_FIELDS:
                continue
            entry = extra.setdefault(path, {"new": change.get("new"), "before": []})
            entry["before"].append((name, change.get("live")))
    for path in sorted(extra):
        entry = extra[path]
        fields.append({"field": path, "before": before_summary(entry["before"]), "after": _brief_field(entry["new"])})
    if rules is _UNSET_RULES:
        from anteroom.services.pricing_rules import active_rules

        rules = active_rules()
    from anteroom.services.seller_overrides import price_for

    marketplaces = []
    for name in (row.marketplaces or []):
        baseline = baselines.get(name) or before
        marketplaces.append({
            "marketplace": name,
            "before": price_for(baseline, name, rules=rules),
            "after": price_for(after, name, rules=rules),
        })
    return {"price": price, "fields": fields, "marketplaces": marketplaces}


def _approval_views(db: Session, rows: list[AutomationApproval]) -> list[dict]:
    if not rows:
        return []
    update_rows = [row for row in rows if row.action == "update" and row.revision_id]
    rules: Any = _UNSET_RULES
    records_by_conv: dict[str, dict[str, dict[str, Any]]] | None = None
    revisions_by_id: dict[str, ListingRevision] | None = None
    if update_rows:
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
        from anteroom.services.pricing_rules import active_rules

        rules = active_rules()
        conv_ids = {row.conversation_id for row in update_rows}
        records_by_conv = MarketplaceListingRepo(db).for_conversations(conv_ids)
        rev_ids: set[str] = {row.revision_id for row in update_rows if row.revision_id}
        for row in update_rows:
            records = records_by_conv.get(row.conversation_id) or {}
            for name in row.marketplaces or []:
                sent_id = (records.get(name) or {}).get("revision_id")
                if sent_id:
                    rev_ids.add(sent_id)
        revisions_by_id = {}
        if rev_ids:
            loaded = db.query(ListingRevision).filter(ListingRevision.id.in_(rev_ids)).all()
            revisions_by_id.update({rev.id: rev for rev in loaded})
        parent_ids = {
            rev.parent_revision_id
            for row in update_rows
            if row.revision_id
            and (rev := revisions_by_id.get(row.revision_id)) is not None
            and rev.parent_revision_id
            and rev.parent_revision_id not in revisions_by_id
        }
        if parent_ids:
            loaded_parents = db.query(ListingRevision).filter(ListingRevision.id.in_(parent_ids)).all()
            revisions_by_id.update({rev.id: rev for rev in loaded_parents})
    return [
        _approval_view(
            row,
            db=db,
            rules=rules,
            records_by_conv=records_by_conv,
            revisions_by_id=revisions_by_id,
        )
        for row in rows
    ]


def _approval_view(
    row: AutomationApproval,
    *,
    db: Session | None = None,
    rules: Any = _UNSET_RULES,
    records_by_conv: dict[str, dict[str, dict[str, Any]]] | None = None,
    revisions_by_id: dict[str, ListingRevision] | None = None,
) -> dict:
    return {
        "id": row.id,
        "automation_id": row.automation_id,
        "run_id": row.run_id,
        "conversation_id": row.conversation_id,
        "title": row.title,
        "revision_id": row.revision_id,
        "action": row.action,
        "targets": row.targets,
        "review_token": approval_token(row),
        "marketplaces": row.marketplaces or [],
        "status": row.status,
        "state": WAITING_APPROVAL if row.status == "pending" else row.status,
        "changes": _approval_changes(
            db,
            row,
            rules,
            records_by_conv=records_by_conv,
            revisions_by_id=revisions_by_id,
        ) if db is not None else None,
        "created_at": _iso(row.created_at),
        "decided_at": _iso(row.decided_at),
    }


def view(row: Automation) -> dict:
    schedule = row.schedule or {}
    return {
        "id": row.id,
        "name": row.name,
        "prompt": row.prompt,
        "status": row.status,
        "timezone": row.timezone,
        "schedule": schedule,
        "filters": row.filters or {},
        "actions": row.actions or [],
        "marketplaces": row.marketplaces or [],
        "price_repeat": row.price_repeat or _repeat_on_actions(row.actions or []),
        "summary": describe(schedule, row.timezone) if schedule.get("kind") else "",
        "confirmed_at": _iso(row.confirmed_at),
        "next_run_at": _iso(row.next_run_at),
        "last_run_at": _iso(row.last_run_at),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def run_view(row: AutomationRun) -> dict:
    summary = row.summary or {}
    return {
        "id": row.id,
        "automation_id": row.automation_id,
        "origin": row.origin,
        "status": row.status,
        "dry_run": bool(row.dry_run),
        "attempt_count": row.attempt_count,
        "scheduled_for": _iso(row.scheduled_for),
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
        "next_attempt_at": _iso(row.next_attempt_at),
        "error": row.error,
        "items": summary.get("items") or [],
        "job_ids": summary.get("job_ids") or [],
    }


def open_manual_run(db: Session, row: Automation, *, dry_run: bool, now: datetime) -> AutomationRun:
    if row.status == "draft":
        raise AutomationError("Confirm the automation before it runs.", 409)
    moment = as_utc(now)
    for _ in range(5):
        run = AutomationRun(
            id=new_id(), automation_id=row.id, scheduled_for=_naive(moment), origin="manual",
            status="running", dry_run=dry_run, attempt_count=1, started_at=_naive(moment), summary={"items": [], "job_ids": []},
        )
        db.add(run)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            moment = moment + timedelta(microseconds=1000)
            continue
        db.refresh(run)
        return run
    raise AutomationError("Could not start a run. Try again.")


def claim_scheduled_run(db: Session, row: Automation, now: datetime) -> AutomationRun | None:
    slot = as_utc(row.next_run_at)
    if slot is None:
        return None
    run = AutomationRun(
        id=new_id(), automation_id=row.id, scheduled_for=_naive(slot), origin="schedule",
        status="running", dry_run=False, attempt_count=1, started_at=_naive(now), summary={"items": [], "job_ids": []},
    )
    db.add(run)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        log.info("automation %s slot %s already claimed", row.id, slot.isoformat())
        return None
    db.refresh(run)
    return run


def finish_run(db: Session, run: AutomationRun, automation: Automation, now: datetime, *, status: str, error: str | None = None) -> None:
    run.status = status
    run.error = error
    run.finished_at = _naive(now) if status in {"completed", "failed"} else None
    automation.last_run_at = _naive(now)
    if status == "completed" and run.origin == "schedule":
        nxt = advance_after_run(automation.schedule, automation.timezone, run.scheduled_for, now)
        automation.next_run_at = _naive(nxt)
        if automation.schedule.get("kind") == "once":
            automation.status = "completed"
    elif status == "failed" and run.attempt_count >= MAX_ATTEMPTS and run.origin == "schedule":
        nxt = advance_after_run(automation.schedule, automation.timezone, run.scheduled_for, now)
        automation.next_run_at = _naive(nxt)
        if automation.schedule.get("kind") == "once":
            automation.status = "paused"
    db.commit()


def mark_waiting(db: Session, run: AutomationRun, now: datetime) -> None:
    run.status = "waiting"
    run.next_attempt_at = _naive(as_utc(now) + BUSY_WAIT)
    run.error = "Another marketplace job is running. This one will start when that finishes."
    db.commit()


def mark_retry(db: Session, run: AutomationRun, now: datetime, error: str) -> None:
    """Count this failure. The claim itself was attempt 1; each failure after the last allowed one stops."""
    current = int(run.attempt_count or 1)
    run.error = error[:500]
    if current >= MAX_ATTEMPTS:
        run.status = "failed"
        run.finished_at = _naive(now)
    else:
        run.attempt_count = current + 1
        run.status = "waiting"
        wait = RETRY_WAIT[min(current - 1, len(RETRY_WAIT) - 1)]
        run.next_attempt_at = _naive(as_utc(now) + wait)
    db.commit()


# --- internals ---


def _insert(db: Session, spec: dict, *, activate: bool, now: datetime, commit: bool = True) -> Automation:
    moment = as_utc(now)
    row = Automation(
        name=spec["name"], prompt=spec["prompt"] or None, status="active" if activate else "draft",
        timezone=spec["timezone"], schedule=spec["schedule"] or {}, filters=spec["filters"],
        actions=spec["actions"], marketplaces=spec["marketplaces"],
        confirmed_at=_naive(moment) if activate else None,
        next_run_at=_naive(first_due(spec["schedule"], spec["timezone"], moment)) if activate else None,
        price_repeat=spec.get("price_repeat"),
        created_at=_naive(moment), updated_at=_naive(moment),
    )
    db.add(row)
    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(row)
    return row


def _require_ready(spec: dict) -> None:
    if not spec.get("ready"):
        detail = " ".join(spec.get("issues") or ["This automation is not ready to confirm."])
        raise AutomationError(detail)


def _readiness(actions: list[dict], marketplaces: list[str], schedule: dict | None, filters: dict) -> list[str]:
    issues = []
    if schedule is None:
        issues.append("Choose when it runs.")
    if not actions:
        issues.append("Choose at least one action.")
    if any(action["type"] in {"delist", "relist"} for action in actions) and not marketplaces:
        issues.append("Name the marketplaces. An automation does not run on every marketplace by default.")
    if filters.get("status") == "sold":
        issues.append("Sold items are never changed.")
    for action in actions:
        if action["type"] == "price" and not action.get("value"):
            issues.append("Say how much to drop the price, as an amount or a percent.")
    return issues


def _normalize_actions(actions: list, schedule: dict | None = None) -> list[dict]:
    if not isinstance(actions, list):
        raise AutomationError("Actions must be a list.")
    found: dict[str, dict] = {}
    for raw in actions:
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump(exclude_none=True)
        if not isinstance(raw, dict):
            raise AutomationError("Each action must be an object.")
        kind = str(raw.get("type") or "").lower()
        if kind not in ACTION_ORDER:
            raise AutomationError(f"Unknown action {kind or '(blank)'}.")
        action: dict[str, object] = {"type": kind}
        if kind == "price":
            mode = str(raw.get("mode") or "").lower()
            if mode not in {"amount", "percent"}:
                raise AutomationError("A price change is an amount or a percent.")
            action["mode"] = mode
            action["value"] = raw.get("value")
            if raw.get("floor") is not None:
                action["floor"] = float(raw["floor"])
            if raw.get("floor_percent") is not None:
                action["floor_percent"] = float(raw["floor_percent"])
            action["repeat"] = _price_repeat(raw.get("repeat"), schedule)
        if kind == "update_fields":
            fields = raw.get("fields") or {}
            if not isinstance(fields, dict):
                raise AutomationError("Field updates must be an object of field names.")
            clean = {key: str(value) for key, value in fields.items() if key in FIELD_NAMES and str(value).strip()}
            if not clean:
                raise AutomationError("Name a field to update: title, description, brand, condition, size, sku, department, or category.")
            action["fields"] = clean
        found[kind] = action
    # Relist already takes the listing down. Doing both would delist twice.
    if "relist" in found:
        found.pop("delist", None)
    return [found[name] for name in ACTION_ORDER if name in found]


def _price_repeat(raw, schedule: dict | None) -> str:
    text = str(raw or "").strip().lower().replace("-", "_")
    if text in {"once", "one", "one_time", "single"}:
        return "once"
    if text in {"step", "stepped", "recurring", "each"}:
        return "step"
    if text:
        raise AutomationError("A price drop happens once, or it steps down each cycle.")
    if schedule and schedule.get("kind") in {"daily", "weekly"}:
        return "step"
    return "once"


def _task_price_repeat(raw, actions: list[dict], schedule: dict | None) -> str | None:
    """The task setting wins. Otherwise the price action, otherwise the schedule default."""
    if raw not in (None, ""):
        return _price_repeat(raw, schedule)
    for action in actions:
        if action.get("type") == "price" and action.get("repeat") in {"once", "step"}:
            return action["repeat"]
    if any(action.get("type") == "price" for action in actions):
        return _price_repeat(None, schedule)
    return None


def _stamp_price_repeat(actions: list[dict], repeat: str | None) -> list[dict]:
    if repeat not in {"once", "step"}:
        return actions
    stamped = []
    for action in actions:
        action = dict(action)
        if action.get("type") == "price":
            action["repeat"] = repeat
        stamped.append(action)
    return stamped


def _repeat_on_actions(actions: list[dict]) -> str | None:
    for action in actions:
        if action.get("type") == "price" and action.get("repeat") in {"once", "step"}:
            return action["repeat"]
    return None


def _normalize_marketplaces(values) -> list[str]:
    if isinstance(values, str):
        values = [part.strip() for part in values.split(",") if part.strip()]
    if not isinstance(values, list):
        raise AutomationError("Marketplaces must be a list.")
    names = []
    for value in values:
        name = str(value or "").strip().lower()
        if not name:
            continue
        if name not in MARKETPLACES:
            raise AutomationError(f"Unknown marketplace {name}.")
        if name not in names:
            names.append(name)
    return names


def _normalize_filters(raw: dict) -> dict:
    filters: dict[str, Any] = {}
    if raw.get("category"):
        filters["category"] = str(raw["category"]).strip().lower()
    if raw.get("department"):
        filters["department"] = str(raw["department"]).strip().lower()
    if raw.get("brand"):
        filters["brand"] = str(raw["brand"]).strip().lower()
    if raw.get("min_age_days") not in (None, ""):
        filters["min_age_days"] = int(raw["min_age_days"])
        if filters["min_age_days"] < 1:
            raise AutomationError("Age has to be at least one day.")
    if raw.get("max_age_days") not in (None, ""):
        filters["max_age_days"] = int(raw["max_age_days"])
    if raw.get("status"):
        filters["status"] = str(raw["status"]).strip().lower()
    ids = raw.get("conversation_ids") or []
    if isinstance(ids, str):
        ids = [part.strip() for part in ids.split(",") if part.strip()]
    if ids:
        filters["conversation_ids"] = [str(item) for item in ids if str(item).strip()]
    return filters


def _fallback_name(actions: list[dict], filters: dict) -> str:
    if filters.get("min_age_days"):
        return f"After {filters['min_age_days']} days listed"
    kinds = [action["type"].replace("_", " ") for action in actions]
    return ", ".join(kinds).capitalize() or "Automation"


def _summary(spec: dict) -> str:
    schedule = describe(spec["schedule"], spec["timezone"]) if spec.get("schedule") else "No schedule yet"
    actions = ", ".join(action["type"].replace("_", " ") for action in spec.get("actions") or []) or "no actions"
    markets = ", ".join(spec.get("marketplaces") or []) or "no marketplaces named"
    return f"{spec.get('name') or 'Automation'}: {schedule}. {actions}. {markets}."


_SPECIFICS_KEYS = ("ebay_specifics", "poshmark_specifics", "mercari_specifics", "depop_specifics", "etsy_specifics")


def _listings_by_conversation(
    db: Session,
    *,
    need_haystack: bool = False,
    haystack_conv_ids: set[str] | None = None,
) -> dict[str, dict]:
    """Read only the small projection automations need, never whole listing_json blobs (#2653)."""
    base_rows = (
        db.query(Listing.conversation_id, ListingRevision.inventory_fields)
        .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
        .all()
    )
    out = {conv_id: dict(fields) for conv_id, fields in base_rows if isinstance(fields, dict)}
    if not need_haystack:
        return out
    if haystack_conv_ids is not None and not haystack_conv_ids:
        return out

    lj = ListingRevision.listing_json
    extra_cols = [
        lj["department"],
        lj["category"],
        lj["tags"],
        *(lj[key]["categoryPath"] for key in _SPECIFICS_KEYS),
        *(lj[key]["category_path"] for key in _SPECIFICS_KEYS),
    ]
    extra_query = (
        db.query(Listing.conversation_id, *extra_cols)
        .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
    )
    if haystack_conv_ids is not None:
        ordered_ids = sorted(haystack_conv_ids)
        extra_rows = []
        for start in range(0, len(ordered_ids), 500):
            batch = ordered_ids[start:start + 500]
            extra_rows.extend(extra_query.filter(Listing.conversation_id.in_(batch)).all())
    else:
        extra_rows = extra_query.all()

    for row in extra_rows:
        conv_id, department, category, tags = row[0], row[1], row[2], row[3]
        body = out.get(conv_id)
        if body is None:
            continue
        if department is not None:
            body["department"] = department
        if category is not None:
            body["category"] = category
        if tags is not None:
            body["tags"] = tags
        camel_vals = row[4:4 + len(_SPECIFICS_KEYS)]
        snake_vals = row[4 + len(_SPECIFICS_KEYS):]
        for key, camel, snake in zip(_SPECIFICS_KEYS, camel_vals, snake_vals, strict=True):
            if camel is not None or snake is not None:
                spec: dict[str, Any] = {}
                if camel is not None:
                    spec["categoryPath"] = camel
                if snake is not None:
                    spec["category_path"] = snake
                body[key] = spec
    return out


def _preload_original_prices(db: Session, conv_ids: list[str]) -> tuple[dict[str, float], dict[str, float]]:
    """Batch-load price baselines and earliest revision prices without per-item queries."""
    baselines = {
        conv_id: float(price)
        for conv_id, price in db.query(ItemPriceBaseline.conversation_id, ItemPriceBaseline.original_price).all()
    }
    missing = [conv_id for conv_id in conv_ids if conv_id not in baselines]
    first_prices: dict[str, float] = {}
    if not missing:
        return baselines, first_prices
    price_col = ListingRevision.inventory_fields["price"]
    if len(missing) >= len(conv_ids) // 2:
        rev_rows = (
            db.query(ListingRevision.conversation_id, price_col)
            .order_by(ListingRevision.created_at.asc(), ListingRevision.id.asc())
            .all()
        )
        missing_set = set(missing)
        for conv_id, raw_price in rev_rows:
            if conv_id not in missing_set or conv_id in first_prices:
                continue
            num = _number(raw_price)
            if num:
                first_prices[conv_id] = num
    else:
        for start in range(0, len(missing), 500):
            batch = missing[start:start + 500]
            rev_rows = (
                db.query(ListingRevision.conversation_id, price_col)
                .filter(ListingRevision.conversation_id.in_(batch))
                .order_by(ListingRevision.created_at.asc(), ListingRevision.id.asc())
                .all()
            )
            for conv_id, raw_price in rev_rows:
                if conv_id in first_prices:
                    continue
                num = _number(raw_price)
                if num:
                    first_prices[conv_id] = num
    return baselines, first_prices


def _preload_applications(db: Session, automation_id: str) -> dict[str, datetime | None]:
    return dict(
        db.query(AutomationApplication.conversation_id, AutomationApplication.applied_at)
        .filter(AutomationApplication.automation_id == automation_id)
        .all()
    )


def _sold_marketplaces_batch(db: Session) -> dict[str, set[str]]:
    """Batch version of ``_sold_marketplaces`` using ``stocks_after_sales``."""
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services.sale_inventory import stocks_after_sales

    sale_rows = (
        db.query(MarketplaceSale.conversation_id, MarketplaceSale.marketplace, MarketplaceSale.listing_id)
        .filter(MarketplaceSale.conversation_id.is_not(None))
        .all()
    )
    if not sale_rows:
        return {}
    keys: list[tuple[str, str, str | None]] = list(
        dict.fromkeys((conv_id, marketplace, listing_id) for conv_id, marketplace, listing_id in sale_rows if conv_id is not None)
    )
    sold_by_conv: dict[str, set[str]] = {}
    for start in range(0, len(keys), 500):
        batch = keys[start:start + 500]
        try:
            stocks = stocks_after_sales(db, batch)
        except Exception:
            for conv_id in dict.fromkeys(key[0] for key in batch):
                sold = _sold_marketplaces(db, conv_id)
                if sold:
                    sold_by_conv[conv_id] = sold
            continue
        for key in batch:
            if stocks.get(key, {}).get("status") == "sold_out":
                sold_by_conv.setdefault(key[0], set()).add(key[1])
    return sold_by_conv


def _current(db: Session, conv_id: str) -> tuple[ListingRevision | None, dict | None]:
    listing = ListingRepo(db).get_current(conv_id)
    if listing is None or not listing.current_revision_id:
        return None, None
    revision = ListingRepo(db).get_revision(listing.current_revision_id)
    if revision is None or not isinstance(revision.listing_json, dict):
        return None, None
    return revision, revision.listing_json


def _reload_current(db: Session, conv_id: str) -> tuple[ListingRevision | None, dict | None]:
    """Read the latest current revision from DB, bypassing stale identity-map rows."""
    listing = (
        db.query(Listing)
        .filter(Listing.conversation_id == conv_id)
        .populate_existing()
        .first()
    )
    if listing is None or not listing.current_revision_id:
        return None, None
    revision = (
        db.query(ListingRevision)
        .filter(ListingRevision.id == listing.current_revision_id)
        .populate_existing()
        .first()
    )
    if revision is None or not isinstance(revision.listing_json, dict):
        return None, None
    return revision, revision.listing_json


@overload
def _original_price(
    db: Session,
    conv_id: str,
    current: float,
    *,
    persist: bool,
    commit: bool = True,
    preloaded: float | None = None,
    has_baseline: bool = False,
) -> float: ...


@overload
def _original_price(
    db: Session,
    conv_id: str,
    current: None,
    *,
    persist: bool,
    commit: bool = True,
    preloaded: float | None = None,
    has_baseline: bool = False,
) -> float | None: ...


def _original_price(
    db: Session,
    conv_id: str,
    current: float | None,
    *,
    persist: bool,
    commit: bool = True,
    preloaded: float | None = None,
    has_baseline: bool = False,
) -> float | None:
    if has_baseline and preloaded is not None:
        return float(preloaded)
    if preloaded is not None:
        original: float | None = float(preloaded)
    else:
        row = db.get(ItemPriceBaseline, conv_id)
        if row is not None:
            return float(row.original_price)
        first = (
            db.query(ListingRevision.inventory_fields)
            .filter(ListingRevision.conversation_id == conv_id)
            .order_by(ListingRevision.created_at.asc(), ListingRevision.id.asc())
            .all()
        )
        original = None
        for (fields,) in first:
            if isinstance(fields, dict) and _number(fields.get("price")):
                original = _number(fields.get("price"))
                break
        if original is None:
            original = current
    if original is None:
        return None
    if persist:
        db.add(ItemPriceBaseline(conversation_id=conv_id, original_price=original, created_at=_naive(utcnow())))
        if commit:
            db.commit()
        else:
            db.flush()
    return original


def _plan_price(actions: list[dict], original: float | None, current: float | None) -> dict:
    action = next((item for item in actions if item["type"] == "price"), None)
    if action is None or original is None or current is None or not action.get("value"):
        return {}
    try:
        basis, target = drop_price(
            original, current, mode=action["mode"], value=float(action["value"]),
            floor=action.get("floor"), floor_percent=action.get("floor_percent"),
            repeat=action.get("repeat") or "once",
        )
    except PriceError as exc:
        return {"error": str(exc)}
    return {"original_price": basis, "next_price": target, "floor": action.get("floor")}


def _skip_reason(
    conv, listing, item, filters, wanted, needs_live, now, actions, planned,
    *,
    conv_id_filter: set[str] | None = None,
    has_price_action: bool | None = None,
    needs_listing: bool | None = None,
    applied_by_conv: dict[str, datetime | None] | None,
) -> str | None:
    if (conv.status or "") == "sold":
        return "Sold items are never changed."
    if filters.get("status") and (conv.status or "") != filters["status"]:
        return f"Status is {conv.status or 'unset'}, not {filters['status']}."
    if conv_id_filter is not None:
        if conv.id not in conv_id_filter:
            return "Not one of the items this automation names."
    elif filters.get("conversation_ids") and conv.id not in filters["conversation_ids"]:
        return "Not one of the items this automation names."
    if filters.get("department") or filters.get("category") or filters.get("brand"):
        haystack = _haystack(conv, listing)
        if filters.get("department") and not _department_matches(haystack, filters["department"]):
            return f"Department is not {filters['department']}."
        if filters.get("category") and not _category_matches(haystack, filters["category"]):
            return f"Category is not {filters['category']}."
        if filters.get("brand") and filters["brand"] not in haystack:
            return f"Brand is not {filters['brand']}."
    if needs_live and wanted and not item["marketplaces"]:
        if item.get("sold_marketplaces"):
            return "It sold on " + ", ".join(item["sold_marketplaces"]) + ". Sold listings are left as they are."
        return "It is not listed on " + ", ".join(wanted) + "."
    if filters.get("min_age_days") is not None:
        min_days = int(filters["min_age_days"])
        if item["age_days"] is None:
            return "It has no listed date."
        if item["age_days"] < min_days:
            return f"Listed {item['age_days']} days, under {filters['min_age_days']}."
        if applied_by_conv is not None:
            applied_at = applied_by_conv.get(conv.id)
            if applied_at is not None and as_utc(applied_at) + timedelta(days=min_days) > as_utc(now):
                return f"Already handled in the last {filters['min_age_days']} days."
    if filters.get("max_age_days") is not None and item["age_days"] is not None and item["age_days"] > int(filters["max_age_days"]):
        return f"Listed {item['age_days']} days, over {filters['max_age_days']}."
    if has_price_action if has_price_action is not None else any(action["type"] == "price" for action in actions):
        if item["price"] is None:
            return "It has no price."
        if planned.get("error"):
            return planned["error"]
    if (needs_listing if needs_listing is not None else any(action["type"] in {"price", "update_fields", "regenerate", "relist"} for action in actions)) and not listing:
        return "It has no listing yet."
    return None


def _sold_marketplaces(db: Session, conv_id: str) -> set[str]:
    """Marketplaces where this item is sold out. Those listings are never delisted or relisted."""
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services.sale_inventory import stock_after_sale

    sold = set()
    for sale in db.query(MarketplaceSale).filter(MarketplaceSale.conversation_id == conv_id).all():
        try:
            stock = stock_after_sale(db, conv_id, sale.marketplace, sale.listing_id)
        except Exception:
            # Unknown stock after a sale is treated as sold, so no proposal
            # delists or relists a listing that may have just sold.
            log.exception("could not read stock after a %s sale of %s; treating it as sold", sale.marketplace, conv_id)
            sold.add(sale.marketplace)
            continue
        if stock.get("status") == "sold_out":
            sold.add(sale.marketplace)
    return sold


def _haystack(conv: Conversation, listing: dict) -> str:
    parts = [conv.title or "", listing.get("title"), listing.get("brand"), listing.get("department"), listing.get("category_path"), listing.get("category")]
    for key in _SPECIFICS_KEYS:
        spec = listing.get(key)
        if isinstance(spec, dict):
            path = spec.get("categoryPath") or spec.get("category_path")
            if isinstance(path, list):
                parts.extend(str(piece) for piece in path)
            elif path:
                parts.append(str(path))
    tags = listing.get("tags") or []
    if isinstance(tags, list):
        parts.extend(str(tag) for tag in tags)
    return " ".join(str(part) for part in parts if part).lower()


_RE_MEN = re.compile(r"\bmens?\b|men's|\bmale\b")
_RE_WOMEN = re.compile(r"\bwomens?\b|women's")
_RE_WOMEN_OR_FEMALE = re.compile(r"\bwomens?\b|women's|\bfemale\b")
_RE_TSHIRT = re.compile(r"t-?\s*shirts?|\btees?\b")


def _department_matches(text: str, want: str) -> bool:
    want = want.lower()
    if want in {"men", "mens", "men's", "male"}:
        return bool(_RE_MEN.search(text)) and not _RE_WOMEN.search(text)
    if want in {"women", "womens", "women's", "female"}:
        return bool(_RE_WOMEN_OR_FEMALE.search(text))
    return want in text


def _category_matches(text: str, want: str) -> bool:
    want = want.lower()
    if want in {"t-shirt", "tshirt", "tee", "tees"}:
        return bool(_RE_TSHIRT.search(text))
    return want in text


def _age_days(listed_at: datetime | None, now: datetime) -> int | None:
    if listed_at is None:
        return None
    return max(0, (as_utc(now) - as_utc(listed_at)).days)


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _find_named(db: Session, data: dict) -> Automation | None:
    if data.get("id"):
        return db.get(Automation, str(data["id"]))
    name = str(data.get("name") or "").strip()
    if not name:
        return None
    return db.query(Automation).filter(Automation.name == name).order_by(Automation.created_at.desc()).first()


@overload
def _naive(value: datetime) -> datetime: ...


@overload
def _naive(value: None) -> None: ...


def _naive(value: datetime | None) -> datetime | None:
    """SQLite drops timezone info. Store UTC wall time and put the zone back when reading."""
    if value is None:
        return None
    return as_utc(value).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    stamp = as_utc(value)
    return stamp.isoformat() if stamp else None
