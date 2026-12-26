"""The durable automation clock.

Same shape as T3 Code's server scheduler (a loop with a manual tick tests
can call): due tasks are read from the database, a slot is claimed once,
and a crash resumes that claim instead of inserting another. Missed times
coalesce into one run. Only one automation runs at a time, and it will not
start while a marketplace job already holds the Bridge.
"""
from __future__ import annotations

import asyncio
import copy
import logging
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session

from anteroom.database import SessionLocal, end_read, in_worker_session
from anteroom.models.automation import (
    Automation,
    AutomationApplication,
    AutomationApproval,
    AutomationRun,
    ItemPriceBaseline,
)
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_video import ListingVideo
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import JobRepo
from anteroom.services import process_handoff
from anteroom.services.automation_schedule import as_utc
from anteroom.services.automations import (
    STALE_RUN,
    WAITING_APPROVAL,
    DOWN_STATE,
    AutomationBusy,
    actions_for_run,
    apply_local,
    claim_scheduled_run,
    enqueue_approval,
    finish_run,
    log_item_job,
    mark_retry,
    mark_waiting,
    record_application,
    select_items,
    update_approval_marketplaces,
)

log = logging.getLogger("anteroom.automations")

TICK_SECONDS = 30.0
# How long one tick may spend starting Auto-Relist relists (see _run_auto_relist).
RELIST_PASS_BUDGET = timedelta(minutes=2)
# Batch size for local-only / dry-run automation item chunks.
ITEM_CHUNK_SIZE = 25
_task: asyncio.Task | None = None
# Runs this process is inside. A restart starts empty, so a leftover "running" row is picked up again.
_inflight: set[str] = set()
_db_gate: ContextVar[asyncio.Semaphore | None] = ContextVar("automation_db_gate", default=None)


@contextmanager
def bind_db_gate(gate: asyncio.Semaphore | None):
    """Bound concurrent database-active automation steps in this async task tree."""
    token = _db_gate.set(gate)
    try:
        yield
    finally:
        _db_gate.reset(token)


@asynccontextmanager
async def db_slot():
    """Hold one hosted scheduler database slot for a short DB step, never across long waits."""
    gate = _db_gate.get()
    if gate is None:
        yield
        return
    async with gate:
        yield


async def _db_work(work, /, *args):
    async with db_slot():
        return await in_worker_session(work, *args)


async def tick(db: Session, *, now: datetime | None = None, executor=None) -> int:
    """Run every due automation that can start. Returns how many runs finished or stepped aside."""
    moment = as_utc(now or datetime.now(UTC))
    handled = 0
    recovered = False
    while True:
        async with db_slot():
            if not recovered:
                _recover_stale(db, moment)
                recovered = True
            if _bridge_busy(db):
                end_read(db)
                return handled
            run = _resume_waiting(db, moment)
            if run is None:
                run = _claim_next(db, moment)
            if run is None:
                due_drafts = _has_due_scheduled_drafts(db, moment)
                has_relist = _has_enabled_auto_relist(db, moment)
                end_read(db)
                break
            automation = db.get(Automation, run.automation_id)
            if automation is None or automation.status not in {"active", "paused"}:
                run.status = "failed"
                run.error = "The automation is no longer active."
                run.finished_at = _naive(moment)
                db.commit()
                handled += 1
                continue
            # A paused task still finishes a run that was already claimed. It does not start a new slot.
            run_id, automation_id = run.id, automation.id
            # End this read: the run's steps open their own short sessions and wait on the model without one.
            db.commit()
        try:
            await _execute(run_id, automation_id, moment, executor)
        except AutomationBusy:
            async with db_slot():
                db.expire_all()
                mark_waiting(db, run, moment)
                end_read(db)
            return handled + 1
        except Exception as exc:  # noqa: BLE001 - one bad run must not kill the clock
            async with db_slot():
                db.expire_all()
                log.exception("automation run %s failed", run_id)
                mark_retry(db, run, moment, str(exc) or "The run failed.")
                if run.origin == "schedule":
                    finish_schedule = run.status == "failed"
                    if finish_schedule:
                        finish_run(db, run, automation, moment, status="failed", error=run.error)
                end_read(db)
            return handled + 1
        db.expire_all()
        handled += 1
        moment = as_utc(now or datetime.now(UTC))

    if due_drafts:
        handled += await _run_scheduled_drafts(moment)
    if has_relist:
        handled += await _run_auto_relist(moment)
    return handled


def start_automation_scheduler() -> asyncio.Task:
    """Sweep now, then on an interval. Call from the running event loop."""
    global _task
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(_loop())
    return _task


def stop_automation_scheduler() -> None:
    global _task
    if _task is not None and not _task.done():
        _task.cancel()
    _task = None


async def _loop() -> None:
    from anteroom.services.mac_workspace import account_shown

    while True:
        db = SessionLocal()
        try:
            # The account runs them while this Mac's window shows it.
            if not account_shown():
                await tick(db)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("automation tick failed")
        finally:
            db.close()
        try:
            await asyncio.sleep(TICK_SECONDS)
        except asyncio.CancelledError:
            raise


def _recover_stale(db: Session, now: datetime) -> None:
    cutoff = _naive(now - STALE_RUN)
    stale = (
        db.query(AutomationRun)
        .filter(AutomationRun.status == "running", AutomationRun.started_at < cutoff)
        .all()
    )
    changed = False
    for run in stale:
        if run.id in _inflight or _bridge_busy(db):
            continue
        run.status = "waiting"
        run.next_attempt_at = _naive(now)
        run.error = "This run was still marked running after a restart. It will try again."
        log.info("requeued stale automation run %s", run.id)
        changed = True
    if changed:
        db.commit()


def _resume_waiting(db: Session, now: datetime) -> AutomationRun | None:
    waiting = (
        db.query(AutomationRun)
        .filter(AutomationRun.status == "waiting")
        .order_by(AutomationRun.next_attempt_at.asc())
        .all()
    )
    for run in waiting:
        due = as_utc(run.next_attempt_at)
        if due is not None and due > now:
            continue
        if run.id in _inflight:
            continue
        # Claimed once: another Machine reading the same waiting run moves on.
        claimed = db.execute(update(AutomationRun).execution_options(synchronize_session=False).where(
            AutomationRun.id == run.id, AutomationRun.status == "waiting").values(status="running"))
        if cast(CursorResult, claimed).rowcount != 1:
            db.rollback()
            continue
        db.commit()
        db.refresh(run)
        return run
    return None


def _claim_next(db: Session, now: datetime) -> AutomationRun | None:
    if db.query(AutomationRun).filter(AutomationRun.status.in_(("running", "waiting"))).first():
        return None
    due = [
        (when, row) for row in db.query(Automation).filter(Automation.status == "active").all()
        if (when := as_utc(row.next_run_at)) is not None and when <= now
    ]
    due.sort(key=lambda item: item[0])
    for _when, row in due:
        run = claim_scheduled_run(db, row, now)
        if run is not None:
            return run
        _skip_claimed_slot(db, row, now)
    return None


def _skip_claimed_slot(db: Session, row: Automation, now: datetime) -> None:
    """A slot that already has a finished run should not stay due forever."""
    from anteroom.services.automation_schedule import advance_after_run

    slot = as_utc(row.next_run_at)
    if slot is None:
        return
    existing = (
        db.query(AutomationRun)
        .filter(AutomationRun.automation_id == row.id, AutomationRun.scheduled_for == _naive(slot))
        .one_or_none()
    )
    if existing is None or existing.status not in {"completed", "failed"}:
        return
    next_run = advance_after_run(row.schedule, row.timezone, existing.scheduled_for, now)
    row.next_run_at = _naive(next_run) if next_run is not None else None
    if row.schedule.get("kind") == "once":
        row.status = "completed" if existing.status == "completed" else "paused"
    db.commit()


async def _execute(run_id: str, automation_id: str, now: datetime, executor) -> None:
    """Run one claimed run.

    Each database step opens its own short session on a worker thread
    (``in_worker_session``), so no connection is held while a regenerate
    waits on the model.
    """
    if executor is None:
        from anteroom.services.automation_actions import perform
        executor = perform
    _inflight.add(run_id)
    try:
        await _execute_items(run_id, automation_id, now, executor)
    finally:
        _inflight.discard(run_id)


@dataclass
class _ChunkContext:
    """Batch-preloaded per-chunk state so local-only automation runs avoid per-item N+1 queries."""

    has_revisions: bool = False
    revisions: dict[str, ListingRevision | None] = field(default_factory=dict)
    has_revision_ids: bool = False
    revision_ids: dict[str, str | None] = field(default_factory=dict)
    has_baselines: bool = False
    baselines: dict[str, float] = field(default_factory=dict)
    convs: dict[str, Conversation] = field(default_factory=dict)
    has_known: bool = False
    known: dict[str, dict] = field(default_factory=dict)
    has_approval_media: bool = False
    images: dict[str, list[tuple]] = field(default_factory=dict)
    videos: dict[str, list[tuple]] = field(default_factory=dict)
    pending_approvals: dict[str, list[AutomationApproval]] = field(default_factory=dict)
    has_applications: bool = False
    applications: dict[str, AutomationApplication | None] = field(default_factory=dict)


async def _execute_per_item(
    run_id: str, automation_id: str, item: dict, now: datetime, executor, step: dict | None = None,
) -> None:
    current: dict = await _db_work(_start_item, run_id, automation_id, item, now) if step is None else step
    if "outcome" not in current:
        action = current["remote"]
        # Scheduled marketplace writes become approval proposals; only a regenerate runs here.
        if action["type"] != "regenerate":
            raise ValueError("Scheduled marketplace writes must become approval proposals.")
        result = await executor(item, action, current["markets"], None)
        error = None if result.get("ok") else (result.get("error") or f"{action['type']} failed.")
        stepped = {"remote": {"type": action["type"], **result}, "error": error}
        current = await _db_work(_settle_after_remote, run_id, automation_id, item, now, stepped)
    if not current.get("recorded"):
        await _db_work(_record_outcome, run_id, current["outcome"])


async def _execute_items(run_id: str, automation_id: str, now: datetime, executor) -> None:
    items = await _db_work(_pending_items, run_id, automation_id, now)
    if items:
        step = await _db_work(_start_item, run_id, automation_id, items[0], now)
        if step.get("local_only"):
            if not step.get("recorded"):
                await _db_work(_record_outcome, run_id, step["outcome"])
            remaining = items[1:]
            for offset in range(0, len(remaining), ITEM_CHUNK_SIZE):
                chunk = remaining[offset:offset + ITEM_CHUNK_SIZE]
                if not await _db_work(_settle_chunk, run_id, automation_id, chunk, now):
                    for item in remaining[offset:]:
                        await _execute_per_item(run_id, automation_id, item, now, executor)
                    break
        else:
            for index, item in enumerate(items):
                await _execute_per_item(
                    run_id, automation_id, item, now, executor, step=step if index == 0 else None,
                )
    await _db_work(_finish_completed, run_id, automation_id, now)


def _loaded(db: Session, run_id: str, automation_id: str) -> tuple[AutomationRun, Automation]:
    run, automation = db.get(AutomationRun, run_id), db.get(Automation, automation_id)
    if run is None or automation is None:
        raise RuntimeError("The automation run is gone.")
    return run, automation


def _summary(run: AutomationRun) -> dict:
    summary = copy.deepcopy(run.summary or {"items": [], "job_ids": []})
    summary.setdefault("items", [])
    summary.setdefault("job_ids", [])
    return summary


def _append_outcomes(run: AutomationRun, outcomes: list[dict]) -> None:
    summary = _summary(run)
    for outcome in outcomes:
        summary["items"].append(outcome)
        if outcome.get("job_id"):
            summary["job_ids"].append(outcome["job_id"])
    run.summary = summary


def _pending_items(db: Session, run_id: str, automation_id: str, now: datetime) -> list[dict]:
    run, automation = _loaded(db, run_id, automation_id)
    spec = {
        "filters": automation.filters or {},
        "actions": actions_for_run(automation),
        "marketplaces": automation.marketplaces or [],
    }
    items = select_items(db, spec, now, automation_id=automation.id)
    done = {item.get("conversation_id") for item in _summary(run)["items"] if item.get("acted")}
    return [item for item in items if item["include"] and item["conversation_id"] not in done]


def _needs_remote_step(run: AutomationRun, actions: list[dict]) -> dict | None:
    """Return the regenerate action requiring a per-item executor step, or ``None`` if chunk-eligible."""
    if run.dry_run:
        return None
    return next((action for action in actions if action["type"] == "regenerate"), None)


def _start_item(db: Session, run_id: str, automation_id: str, item: dict, now: datetime) -> dict:
    """Settle the item here, or name the regenerate it waits on (``remote``)."""
    run, automation = _loaded(db, run_id, automation_id)
    if not run.dry_run and JobRepo(db).get_active():
        run.summary = _summary(run)
        db.commit()
        raise AutomationBusy()
    actions = actions_for_run(automation)
    regenerate = _needs_remote_step(run, actions)
    if regenerate is None:
        outcome = _settle_item(db, run, automation, item, actions, now, None, commit=False)
        _append_outcomes(run, [outcome])
        db.commit()
        return {"outcome": outcome, "recorded": True, "local_only": True}
    return {"remote": regenerate, "markets": list(automation.marketplaces or [])}


def _settle_after_remote(db: Session, run_id: str, automation_id: str, item: dict, now: datetime, stepped: dict) -> dict:
    run, automation = _loaded(db, run_id, automation_id)
    outcome = _settle_item(db, run, automation, item, actions_for_run(automation), now, stepped, commit=False)
    _append_outcomes(run, [outcome])
    db.commit()
    return {"outcome": outcome, "recorded": True}


def _preload_chunk(
    db: Session,
    run: AutomationRun,
    automation: Automation,
    chunk: list[dict],
    actions: list[dict],
) -> tuple[_ChunkContext, bool]:
    from anteroom.services import marketplace_delist

    unique_ids = sorted({item["conversation_id"] for item in chunk})
    local_actions = [action for action in actions if action["type"] in {"price", "update_fields"}]
    has_price_action = any(action["type"] == "price" for action in local_actions)
    regenerate = next((action for action in actions if action["type"] == "regenerate"), None)
    publish_actions = [action for action in actions if action["type"] in {"delist", "relist"}]
    markets = list(automation.marketplaces or [])
    hold = bool(publish_actions) or (regenerate is not None and bool(markets))
    needs_live = bool(local_actions and not hold and markets)
    may_enqueue_approval = (not run.dry_run) and (hold or needs_live)
    needs_applications = (not run.dry_run) and bool((automation.filters or {}).get("min_age_days"))

    ctx = _ChunkContext()
    if not unique_ids:
        return ctx, may_enqueue_approval

    if local_actions:
        ctx.has_revisions = True
        ctx.revisions = {cid: None for cid in unique_ids}
        for cid, rev in (
            db.query(Listing.conversation_id, ListingRevision)
            .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
            .filter(Listing.conversation_id.in_(unique_ids))
            .all()
        ):
            ctx.revisions[cid] = rev
    else:
        ctx.has_revision_ids = True
        ctx.revision_ids = {cid: None for cid in unique_ids}
        for cid, rid in (
            db.query(Listing.conversation_id, Listing.current_revision_id)
            .filter(Listing.conversation_id.in_(unique_ids))
            .all()
        ):
            ctx.revision_ids[cid] = rid

    if has_price_action:
        ctx.has_baselines = True
        ctx.baselines = {
            cid: float(price)
            for cid, price in (
                db.query(ItemPriceBaseline.conversation_id, ItemPriceBaseline.original_price)
                .filter(ItemPriceBaseline.conversation_id.in_(unique_ids))
                .all()
            )
        }

    if needs_live or may_enqueue_approval:
        convs = db.query(Conversation).filter(Conversation.id.in_(unique_ids)).all()
        ctx.convs = {conv.id: conv for conv in convs}
        ctx.has_known = True
        if convs:
            native_by_conv = MarketplaceListingRepo(db).for_conversations([conv.id for conv in convs])
            ctx.known = marketplace_delist.listings_for(db, convs, native=native_by_conv)

    if may_enqueue_approval:
        ctx.has_approval_media = True
        ctx.images = {cid: [] for cid in unique_ids}
        for cid, pid, checksum, stored, order in db.execute(
            select(Photo.conversation_id, Photo.id, Photo.checksum, Photo.stored_filename, Photo.display_order)
            .where(Photo.conversation_id.in_(unique_ids))
            .order_by(Photo.display_order, Photo.id)
        ):
            ctx.images[cid].append((pid, checksum, stored, order))
        ctx.videos = {cid: [] for cid in unique_ids}
        for cid, vid, checksum, stored in db.execute(
            select(ListingVideo.conversation_id, ListingVideo.id, ListingVideo.checksum, ListingVideo.stored_filename)
            .where(ListingVideo.conversation_id.in_(unique_ids))
            .order_by(ListingVideo.id)
        ):
            ctx.videos[cid].append((vid, checksum, stored))
        ctx.pending_approvals = {cid: [] for cid in unique_ids}
        for approval in (
            db.query(AutomationApproval)
            .filter(
                AutomationApproval.automation_id == automation.id,
                AutomationApproval.conversation_id.in_(unique_ids),
                AutomationApproval.status == "pending",
            )
            .all()
        ):
            ctx.pending_approvals[approval.conversation_id].append(approval)

    if needs_applications:
        ctx.has_applications = True
        ctx.applications = {cid: None for cid in unique_ids}
        for app_row in (
            db.query(AutomationApplication)
            .filter(
                AutomationApplication.automation_id == automation.id,
                AutomationApplication.conversation_id.in_(unique_ids),
            )
            .all()
        ):
            ctx.applications[app_row.conversation_id] = app_row

    return ctx, may_enqueue_approval


def _settle_chunk(db: Session, run_id: str, automation_id: str, chunk: list[dict], now: datetime) -> bool:
    """Settle a chunk of local-only / dry-run items in one transaction and single commit.

    Returns ``False`` without mutating any items when the reloaded automation actions
    now require a per-item remote step (such as a newly added ``regenerate`` action).
    """
    from anteroom.services.pricing_rules import freeze_active_rules

    run, automation = _loaded(db, run_id, automation_id)
    if not run.dry_run and JobRepo(db).get_active():
        run.summary = _summary(run)
        db.commit()
        raise AutomationBusy()
    actions = actions_for_run(automation)
    if _needs_remote_step(run, actions) is not None:
        return False
    preloaded, may_enqueue_approval = _preload_chunk(db, run, automation, chunk, actions)
    # Lock and write items in deterministic conversation_id order to avoid deadlocks,
    # then append outcomes in the original chunk order.
    indexed = sorted(enumerate(chunk), key=lambda pair: (pair[1]["conversation_id"], pair[0]))
    outcomes_by_index: dict[int, dict] = {}
    with freeze_active_rules() if may_enqueue_approval else nullcontext():
        for orig_idx, item in indexed:
            outcomes_by_index[orig_idx] = _settle_item(
                db, run, automation, item, actions, now, None,
                commit=False,
                preloaded=preloaded,
            )
    ordered_outcomes = [outcomes_by_index[i] for i in range(len(chunk))]
    _append_outcomes(run, ordered_outcomes)
    db.commit()
    return True


def _record_outcome(db: Session, run_id: str, outcome: dict) -> None:
    run = db.get(AutomationRun, run_id)
    if run is None:
        raise RuntimeError("The automation run is gone.")
    _append_outcomes(run, [outcome])
    db.commit()


def _finish_completed(db: Session, run_id: str, automation_id: str, now: datetime) -> None:
    run, automation = _loaded(db, run_id, automation_id)
    finish_run(db, run, automation, now, status="completed")


def _settle_item(
    db: Session, run: AutomationRun, automation: Automation, item: dict, actions: list[dict], now: datetime,
    stepped: dict | None,
    *,
    commit: bool = True,
    preloaded: _ChunkContext | None = None,
) -> dict:
    """The item's local changes and approval proposals. ``stepped`` is the regenerate that already ran."""
    conv_id = item["conversation_id"]
    local_actions = [action for action in actions if action["type"] in {"price", "update_fields"}]
    regenerate = next((action for action in actions if action["type"] == "regenerate"), None)
    publish_actions = [action for action in actions if action["type"] in {"delist", "relist"}]
    markets = list(automation.marketplaces or [])
    hold = bool(publish_actions) or (regenerate is not None and bool(markets))
    live_entries: dict = {}
    if local_actions and not hold and markets:
        if preloaded is not None and preloaded.has_known and conv_id in preloaded.convs:
            live_entries = preloaded.known.get(conv_id, {})
        else:
            from anteroom.services.marketplace_delist import listings

            live_entries = listings(db, conv_id)
    remote: list[dict] = []
    error = None
    state = None
    down = None
    local: dict = {"ok": True, "revision_id": None, "notes": []}

    has_preloaded_rev = bool(preloaded is not None and preloaded.has_revisions)
    preloaded_rev = preloaded.revisions.get(conv_id) if has_preloaded_rev and preloaded is not None else None
    has_baseline = bool(preloaded is not None and preloaded.has_baselines and conv_id in preloaded.baselines)
    if has_baseline and preloaded is not None:
        preloaded_original: float | None = preloaded.baselines[conv_id]
    elif preloaded is not None and preloaded.has_baselines and item.get("original_price") is not None:
        preloaded_original = float(item["original_price"])
    else:
        preloaded_original = None

    def _current_rev_id() -> str | None:
        if preloaded is not None:
            if preloaded.has_revisions:
                rev = preloaded.revisions.get(conv_id)
                return rev.id if rev is not None else None
            if preloaded.has_revision_ids:
                return preloaded.revision_ids.get(conv_id)
        return _revision_id(db, conv_id)

    if run.dry_run:
        if local_actions:
            local = apply_local(
                db, conv_id, local_actions, dry_run=True, commit=commit,
                current_revision=preloaded_rev, has_preloaded_revision=has_preloaded_rev,
                original_price=preloaded_original, has_baseline=has_baseline,
            )
        if local.get("ok") and not local.get("revision_id"):
            local["revision_id"] = _current_rev_id()
        kinds = []
        if regenerate:
            kinds.append("regenerate")
        kinds.extend(action["type"] for action in publish_actions)
        remote = [{"type": kind, "ok": True, "dry_run": True} for kind in kinds]
        update_markets = update_approval_marketplaces(
            markets, live_entries, local_actions=bool(local_actions), hold=hold,
            local_ok=bool(local.get("ok")), changed=bool(local.get("changed")),
        )
        if hold:
            state = WAITING_APPROVAL
        elif update_markets:
            state = WAITING_APPROVAL
            remote.append({"type": "update", "ok": True, "dry_run": True, "marketplaces": update_markets})
        error = None if local.get("ok") else local.get("error")
        return _finish_item(
            db, run, automation, item, local, remote,
            error=error, state=state, down=down, now=now, commit=commit, preloaded=preloaded,
        )

    if stepped is not None:
        remote.append(stepped["remote"])
        error = stepped.get("error")

    if error is None and local_actions:
        local = apply_local(
            db, conv_id, local_actions, dry_run=False, commit=commit,
            current_revision=preloaded_rev, has_preloaded_revision=has_preloaded_rev,
            original_price=preloaded_original, has_baseline=has_baseline,
        )
        if not local.get("ok"):
            error = local.get("error")
        elif local.get("retried") and preloaded is not None and conv_id in preloaded.convs:
            # Refresh the preloaded Conversation so approval_snapshot hashes the
            # seller's concurrent title/notes/status updates alongside our save.
            db.refresh(preloaded.convs[conv_id])
    if error is None and not local.get("revision_id"):
        local["revision_id"] = _current_rev_id()

    update_markets = [] if error is not None else update_approval_marketplaces(
        markets, live_entries, local_actions=bool(local_actions), hold=hold,
        local_ok=bool(local.get("ok")), changed=bool(local.get("changed")),
    )
    approval_kwargs: dict = {"commit": commit}
    if preloaded is not None and preloaded.has_approval_media:
        approval_kwargs.update(
            conv=preloaded.convs.get(conv_id),
            known=preloaded.known.get(conv_id, {}) if preloaded.has_known and conv_id in preloaded.convs else None,
            current_revision_id=local.get("revision_id"),
            has_preloaded_revision=True,
            images=preloaded.images.get(conv_id, []),
            videos=preloaded.videos.get(conv_id, []),
            pending_approvals=preloaded.pending_approvals.get(conv_id, []),
        )
    if error is None and hold:
        if not markets:
            error = "Name the marketplaces. An automation does not publish a regenerated listing everywhere by default."
        elif not local.get("revision_id") and (not publish_actions or publish_actions[0]["type"] != "delist"):
            error = "Save a listing before proposing a publish or relist."
        else:
            approval = enqueue_approval(
                db, automation, run.id, item, local["revision_id"], markets,
                publish_actions[0]["type"] if publish_actions else "publish",
                **approval_kwargs,
            )
            state = WAITING_APPROVAL
            remote.append({"type": "approval", "ok": True, "approval_id": approval.id, "state": state})
    elif error is None and update_markets:
        if not local.get("revision_id"):
            error = "Save a listing before proposing an update."
        else:
            approval = enqueue_approval(
                db, automation, run.id, item, local["revision_id"], update_markets, "update",
                **approval_kwargs,
            )
            state = WAITING_APPROVAL
            remote.append({"type": "approval", "ok": True, "approval_id": approval.id, "state": state})

    return _finish_item(
        db, run, automation, item, local, remote,
        error=error, state=state, down=down, now=now, commit=commit, preloaded=preloaded,
    )


def _finish_item(
    db, run, automation, item, local, remote, *, error, state, down, now,
    commit: bool = True,
    preloaded: _ChunkContext | None = None,
) -> dict:
    ok = error is None
    payload = {
        "automation_id": automation.id,
        "run_id": run.id,
        "dry_run": bool(run.dry_run),
        "title": item.get("title"),
        "actions": [action["type"] for action in (automation.actions or [])],
        "marketplaces": item.get("marketplaces"),
        "price": item.get("price"),
        "next_price": local.get("price", item.get("next_price")),
        "original_price": item.get("original_price"),
        "notes": local.get("notes") or [],
        "remote": remote,
        "state": state,
        "down": down or [],
    }
    job_id = log_item_job(
        db, item["conversation_id"], local.get("revision_id"), payload,
        ok=ok, error=error, commit=commit,
    )
    if (ok and not run.dry_run and state != DOWN_STATE and (automation.filters or {}).get("min_age_days")
            and (state != WAITING_APPROVAL or any(action["type"] in {"price", "update_fields", "regenerate"} for action in automation.actions or []))):
        listed = _parse_time(item.get("listed_at"))
        # The run's own time, so the cooldown counts from when this run happened.
        has_preloaded_app = bool(preloaded is not None and preloaded.has_applications)
        existing_app = preloaded.applications.get(item["conversation_id"]) if has_preloaded_app and preloaded is not None else None
        record_application(
            db, automation.id, item["conversation_id"], listed, now,
            commit=commit, existing=existing_app, has_preloaded=has_preloaded_app,
        )
    return _outcome(item, local, remote, error=error, job_id=job_id, dry_run=bool(run.dry_run), state=state, down=down)


def _revision_id(db: Session, conv_id: str) -> str | None:
    from anteroom.services.automations import _current

    revision, _listing = _current(db, conv_id)
    return revision.id if revision is not None else None


def _outcome(item, local, remote, *, error, job_id=None, dry_run=False, state=None, down=None) -> dict:
    return {
        "conversation_id": item["conversation_id"],
        "title": item.get("title"),
        "ok": error is None,
        "error": error,
        "state": state,
        "down": list(down or []),
        "acted": True,
        "job_id": job_id,
        "price": item.get("price"),
        "next_price": local.get("price", item.get("next_price")) if isinstance(local, dict) else item.get("next_price"),
        "original_price": item.get("original_price"),
        "notes": local.get("notes") if isinstance(local, dict) else [],
        "remote": remote,
        "dry_run": bool(dry_run),
    }


def _bridge_busy(db: Session) -> bool:
    return bool(JobRepo(db).get_active())


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed


def _naive(value: datetime) -> datetime:
    return as_utc(value).replace(tzinfo=None)


def _has_due_scheduled_drafts(db: Session, moment: datetime) -> bool:
    from anteroom.services.draft_scheduling import has_due_or_abandoned_publishes

    return has_due_or_abandoned_publishes(db, moment)


def _has_enabled_auto_relist(db: Session, moment: datetime | None = None) -> bool:
    from anteroom.services.auto_relist import has_due_relist_rules

    return has_due_relist_rules(db, moment)


async def _run_scheduled_drafts(moment: datetime) -> int:
    from anteroom.services.draft_scheduling import run_due_scheduled_publishes

    try:
        # A stopping Machine lets the publish in flight finish (process_handoff.DRAIN_GRACE_S).
        with process_handoff.marketplace_work():
            results = await run_due_scheduled_publishes(now=moment)
        return len(results)
    except Exception:  # noqa: BLE001
        log.exception("scheduled draft publish sweep failed")
        return 0


async def _run_auto_relist(moment: datetime) -> int:
    from anteroom.services.auto_relist import run_auto_relist

    try:
        # Relists run one at a time inside the tick, so scheduled publishes and
        # automations never wait more than one pass's budget plus one relist.
        with process_handoff.marketplace_work():
            results = await run_auto_relist(now=moment, scheduled=True, time_budget=RELIST_PASS_BUDGET)
        return sum(1 for item in results if item.get("status") in {"completed", "failed"})
    except Exception:  # noqa: BLE001
        log.exception("auto-relist sweep failed")
        return 0
