"""Marketplace actions called only after a seller confirms a specific proposal.

The scheduler never calls these writes. One explicit confirmation makes one
attempt per named marketplace; a failed result stays visible for recovery.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager

from sqlalchemy.orm import Session

from anteroom.database import in_worker_session
from anteroom.repositories.queries import JobRepo
from anteroom.services.automation_scheduler import db_slot
from anteroom.services.automations import DOWN_STATE, AutomationBusy, AutomationError

log = logging.getLogger("anteroom.automations")

# How long one item waits for the Bridge slot to clear before this run steps aside.
IDLE_TIMEOUT_S = 8 * 60

# Every database step below runs on a worker thread with its own short session
# (``in_worker_session``). Nothing here keeps a connection while it waits on
# Chrome, a marketplace or a model.


async def _db_work(work, /, *args):
    async with db_slot():
        return await in_worker_session(work, *args)


def _active_job(db: Session) -> bool:
    return bool(JobRepo(db).get_active())


async def perform(item: dict, action: dict, marketplaces: list[str], revision_id: str | None, *, confirm: bool = False,
                  confirmed_ebay_ad_rate: str | None = None) -> dict:
    from anteroom import sandbox

    kind = action["type"]
    if kind in {"delist", "relist", "update"}:
        if sandbox.enabled():
            raise AutomationError(sandbox.LISTING_DETAIL, 403)
        if confirm is not True:
            return {"ok": False, "error": "Review and confirm this item’s marketplace action first."}
    if await _db_work(_active_job):
        raise AutomationBusy()
    if kind == "delist":
        return await _delist(item["conversation_id"], marketplaces)
    if kind == "relist":
        return await _relist(item["conversation_id"], marketplaces, revision_id, confirmed_ebay_ad_rate=confirmed_ebay_ad_rate)
    if kind == "update":
        return await update_revision(item["conversation_id"], marketplaces, revision_id,
                                     confirmed_ebay_ad_rate=confirmed_ebay_ad_rate)
    if kind == "regenerate":
        return await _regenerate(item["conversation_id"])
    return {"ok": True, "skipped": kind}


async def _delist(conv_id: str, marketplaces: list[str]) -> dict:
    from anteroom.services.marketplace_delist import DelistError, delist

    try:
        result = await delist(conv_id, marketplaces, True)
    except DelistError as exc:
        if exc.status_code == 403:
            raise AutomationError(str(exc), 403) from exc
        if exc.status_code == 409 and "another automation" in str(exc).lower():
            raise AutomationBusy() from exc
        return {"ok": False, "error": str(exc)}
    if not await _wait_until_idle():
        return {"ok": False, "error": "The delist was still running when this automation stopped waiting."}
    failed = {name: (result.get(name) or {}).get("error") or "The marketplace did not confirm deletion."
              for name in marketplaces if (result.get(name) or {}).get("state") != "deleted"}
    if failed:
        return {"ok": False, "error": "; ".join(f"{name}: {error}" for name, error in failed.items()), "errors": failed, "detail": result}
    return {"ok": True, "detail": result}


async def _relist(conv_id: str, marketplaces: list[str], revision_id: str | None, *,
                  confirmed_ebay_ad_rate: str | None = None) -> dict:
    """Take the named listings down, then list those same items again.

    A marketplace that fails to list does not stop the others. Each is tried
    once. Anything still down is reported as ``down, needs relist``
    and is not treated as a reason to skip the marketplaces that already succeeded.
    A delist that itself fails returns before anything is marked down, because
    the listings may still be up.
    """
    if "ebay" in marketplaces:
        from anteroom.services.listing_result import ListingProblem

        try:
            await _db_work(_check_ebay_relist, conv_id, revision_id, confirmed_ebay_ad_rate)
        except (ListingProblem, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
    taken_down = await _delist(conv_id, marketplaces)
    if not taken_down.get("ok"):
        confirmed = [name for name in marketplaces if (taken_down.get("detail", {}).get(name) or {}).get("state") == "deleted"]
        if confirmed:
            return {**taken_down, "state": DOWN_STATE, "down": confirmed}
        return taken_down
    detail = taken_down.get("detail") or {}
    ended = [name for name in marketplaces if (detail.get(name) or {}).get("ended_by_sale")]
    if ended:
        # The marketplace refused the delete because the old listing sold there;
        # relisting it automatically could double-list an item that already sold.
        sold_errors = {
            name: f"The old {_MARKET_NAMES.get(name, name.title())} listing has sold there. Check it before relisting."
            for name in ended
        }
        remaining = [name for name in marketplaces if name not in ended]
        listed = (
            await _list_remaining(conv_id, remaining, revision_id, confirmed_ebay_ad_rate=confirmed_ebay_ad_rate)
            if remaining else {"ok": True, "detail": []}
        )
        down = [*(listed.get("down") or []), *ended]
        errors = {**sold_errors, **(listed.get("errors") or {})}
        return {
            "ok": False,
            "state": DOWN_STATE,
            "down": down,
            "errors": errors,
            "error": "; ".join(f"{name}: {errors.get(name) or _down_message([name])}" for name in down),
            "detail": listed.get("detail") or [],
        }
    from anteroom.services import subscriptions

    with subscriptions.exempt_listed_item_count():
        return await _list_remaining(conv_id, marketplaces, revision_id, confirmed_ebay_ad_rate=confirmed_ebay_ad_rate)


def _check_ebay_relist(db: Session, conv_id: str, revision_id: str | None, rate: str | None) -> None:
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services.ebay_listing_promotion import confirmed_selection, selection

    repo = ListingRepo(db)
    current = repo.get_current(conv_id)
    revision = repo.get_revision(revision_id) if revision_id else None
    if not current or current.current_revision_id != revision_id or not revision:
        raise ValueError("The listing changed. Review it before relisting.")
    if rate is None:
        selection(revision.listing_json)
    else:
        confirmed_selection(revision.listing_json, rate)


def _is_sold(db: Session, conv_id: str) -> bool:
    from anteroom.models.conversation import Conversation
    from anteroom.services.draft_scheduling import _is_sold_or_has_sale

    conv = db.get(Conversation, conv_id)
    return _is_sold_or_has_sale(db, conv) if conv is not None else False


async def publish_revision(conv_id: str, marketplaces: list[str], revision_id: str | None, *,
                           confirmed_ebay_ad_rate: str | None = None) -> dict:
    """List a saved revision on named marketplaces after explicit approval.

    An existing live listing needs a separate Relist approval; List never
    takes it down as a side effect. Sold items are refused outright.
    """
    from anteroom import sandbox

    if sandbox.enabled():
        raise AutomationError(sandbox.LISTING_DETAIL, 403)
    if not marketplaces:
        return {"ok": False, "error": "Name the marketplaces. An automation does not publish everywhere by default."}
    if not revision_id:
        return {"ok": False, "error": "Publish needs the listing that was just saved."}
    if await _db_work(_is_sold, conv_id):
        return {"ok": False, "error": "This item is already sold and cannot be published."}
    live, fresh = await _db_work(_partition, conv_id, marketplaces)
    detail: list[dict] = []
    failed: list[str] = []
    errors: dict[str, str] = {}
    hard_error = None
    chrome_deferred = False
    if live:
        return {"ok": False, "error": "Already listed on " + ", ".join(live) + ". Choose and approve Relist explicitly."}
    if fresh:
        listed = await _list_remaining(conv_id, fresh, revision_id, confirmed_ebay_ad_rate=confirmed_ebay_ad_rate)
        detail.extend(listed.get("detail") or [])
        failed.extend(listed.get("down") or [])
        errors.update(listed.get("errors") or {})
        chrome_deferred = bool(listed.get("chrome_deferred"))
        if not listed.get("ok") and not listed.get("down"):
            hard_error = hard_error or listed.get("error") or "Publish failed."
    if failed:
        result_out = {
            "ok": False,
            "failed": failed,
            "error": _publish_failure_message(failed, errors),
            "detail": detail,
            "errors": errors,
        }
        if chrome_deferred:
            result_out["chrome_deferred"] = True
        return result_out
    if hard_error:
        return {"ok": False, "error": hard_error, "detail": detail}
    return {"ok": True, "detail": detail}


def _partition(db: Session, conv_id: str, marketplaces: list[str]) -> tuple[list[str], list[str]]:
    """Classify live and fresh targets, excluding marketplaces where the item sold."""
    from anteroom.services.marketplace_delist import DelistError, listings

    try:
        known = listings(db, conv_id)
    except DelistError:
        known = {}
    live = []
    fresh = []
    for name in marketplaces:
        entry = known.get(name) or {}
        if entry.get("sold_here"):
            continue
        if entry.get("listing_id") and entry.get("state") != "deleted":
            live.append(name)
        else:
            fresh.append(name)
    return live, fresh


async def _list_remaining(conv_id: str, marketplaces: list[str], revision_id: str | None, *,
                          confirmed_ebay_ad_rate: str | None = None) -> dict:
    if not revision_id:
        return {"ok": False, "error": "Relist needs the listing that was just saved."}
    pending = list(marketplaces)
    detail: list[dict] = []
    errors: dict[str, str] = {}
    still = []
    # Every marketplace starts at once; each waits only for its own turn.
    outcomes = await asyncio.gather(*(
        _list_one(conv_id, name, revision_id) if confirmed_ebay_ad_rate is None else
        _native_one(conv_id, name, revision_id, "list", confirmed_ebay_ad_rate=confirmed_ebay_ad_rate)
        for name in pending
    ))
    pre_dispatch_chrome: list[str] = []
    for name, outcome in zip(pending, outcomes, strict=True):
        if outcome.get("ok"):
            detail.append(outcome)
        else:
            errors[name] = outcome.get("error") or "Relist failed."
            still.append(name)
            if outcome.get("error_code") == "chrome_unavailable" and outcome.get("pre_dispatch") is True:
                pre_dispatch_chrome.append(name)
    pending = still
    if pending:
        out = {
            "ok": False,
            "state": DOWN_STATE,
            "down": pending,
            "error": _down_message(pending),
            "detail": detail,
            "errors": errors,
        }
        if len(pre_dispatch_chrome) == len(pending):
            out["chrome_deferred"] = True
        return out
    return {"ok": True, "detail": detail}


async def _list_one(conv_id: str, name: str, revision_id: str) -> dict:
    return await _native_one(conv_id, name, revision_id, "list")


def _job_outcome(db: Session, job_id: str) -> tuple[str | None, str | None] | None:
    job = JobRepo(db).get(job_id)
    return (job.status, job.last_error) if job is not None else None


def _ebay_promotion_enabled(db: Session, revision_id: str) -> bool:
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services.ebay_listing_promotion import choice

    revision = ListingRepo(db).get_revision(revision_id)
    return revision is not None and choice(revision.listing_json).get("enabled") is True


async def _native_one(conv_id: str, name: str, revision_id: str, kind: str, *,
                      confirmed_ebay_ad_rate: str | None = None) -> dict:
    """One List or Update on one marketplace, waited on until the marketplace answers. Never retried."""
    from typing import cast

    from anteroom.services.native_marketplaces import BUSY, ListRequest, Marketplace, NativeMarketplaceError, list_now, update_live
    from anteroom.services.subscriptions import PlanLimitError

    verb = "relist" if kind == "list" else "update"
    start = list_now if kind == "list" else update_live
    stalled = {"ok": False, "marketplace": name, "error": f"The {name} {verb} was still running when this automation stopped waiting."}
    # Items listed together take turns on each marketplace, so neither is refused as busy.
    async with _turn(name):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + IDLE_TIMEOUT_S
        while loop.time() < deadline and await _wait_until_free(name, deadline=deadline):
            try:
                from anteroom.services.draft_scheduling import scheduled_ebay_ad_rate, scheduled_requester

                # This call follows the seller's consumed item-specific approval.
                target = cast(Marketplace, name)
                rate = (confirmed_ebay_ad_rate or scheduled_ebay_ad_rate()) if name == "ebay" else None
                body = ListRequest(revision_id=revision_id, confirm=True, confirmed_ebay_ad_rate=rate)
                leave_ad = name == "ebay" and rate is None and (
                    kind == "list" or await _db_work(_ebay_promotion_enabled, revision_id)
                )
                # A publish an MCP agent scheduled names it on its jobs, as one it started would.
                if agent := scheduled_requester():
                    result = await start(conv_id, target, body, requested_by=agent,
                                         promotion_mode="leave" if leave_ad else "confirm")
                elif leave_ad:
                    result = await start(conv_id, target, body, promotion_mode="leave")
                else:
                    result = await start(conv_id, target, body)
            except NativeMarketplaceError as exc:
                if exc.status_code == 403:
                    raise AutomationError(str(exc), 403) from exc
                if exc.reason == BUSY:
                    # The job gate refused before any job was created or marketplace write started.
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return stalled
                    await asyncio.sleep(min(0.5, remaining))
                    continue
                failed = {"ok": False, "marketplace": name, "error": str(exc)}
                if exc.reason == "chrome_unavailable":
                    failed["error_code"] = "chrome_unavailable"
                    failed["pre_dispatch"] = True
                return failed
            except PlanLimitError as exc:
                return {"ok": False, "marketplace": name, "error": str(exc.detail)}
            else:
                break
        else:
            return stalled
        if result.get("job_id") and not await _wait_for_job(result["job_id"]):
            return stalled
    job = await _db_work(_job_outcome, result["job_id"]) if result.get("job_id") else None
    # A refused start keeps the record's state (a live listing stays published), so its error decides.
    refused = job is None and (result.get("error") or result.get("state") not in {"published", "pending_review"})
    if (job is not None and job[0] != "completed") or refused:
        fallback = "The marketplace did not confirm publication." if kind == "list" else "The marketplace did not confirm the update."
        return {"marketplace": name, "ok": False, "error": (job[1] if job else result.get("error")) or fallback}
    detail = _brief(result)
    if name == "ebay" and job is not None:
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
        from anteroom.services.ebay_listing_promotion import WARNING_CODE

        final = await _db_work(lambda db: MarketplaceListingRepo(db).get(conv_id, "ebay"))
        if final.get("job_id") == result["job_id"] and final.get("error_code") == WARNING_CODE:
            detail.update(state=final["state"], warning=final["error"])
    return {"marketplace": name, "ok": True, "detail": detail}


async def wait_for_native_result(conv_id: str, marketplace: str, started: dict, *, session_factory=None) -> dict:
    """Resolve a dispatch to the record written by that exact native job.

    If waiting times out while the job is still running, requests cancellation
    of the in-flight job and re-reads once so a late completion is reconciled
    instead of leaving a stale failure or triggering a duplicate relist.
    """
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services import native_marketplaces

    job_id = started.get("job_id")
    if not job_id or started.get("error"):
        return started

    async def _run_db(fn, *args):
        sf = session_factory
        if sf is None:
            return await _db_work(fn, *args)

        def _call():
            with sf() as db:
                return fn(db, *args)

        return await asyncio.to_thread(_call)

    timed_out = False
    if session_factory is None:
        if not await _wait_for_job(job_id):
            timed_out = True
    else:
        deadline = asyncio.get_running_loop().time() + IDLE_TIMEOUT_S
        while await _run_db(_job_running, job_id):
            if asyncio.get_running_loop().time() > deadline:
                timed_out = True
                break
            await asyncio.sleep(0.5)

    def read_record(db: Session) -> dict:
        return MarketplaceListingRepo(db).get(conv_id, marketplace)

    if timed_out:
        record = await _run_db(read_record)
        try:
            if record.get("job_id") != job_id:
                pass  # A replacement operation must never receive this cancellation.
            elif session_factory is None:
                await native_marketplaces.request_cancel(job_id, {**record, "marketplace": marketplace})
            else:
                if await _run_db(native_marketplaces._record_cancel, job_id, marketplace) and record.get("operation_id"):
                    if record.get("executor") == "cloud":
                        from anteroom.services import cloud_marketplace

                        await cloud_marketplace.cancel(record["operation_id"])
                    else:
                        await native_marketplaces._send_cancel(record["operation_id"])
        except Exception:  # noqa: BLE001 - best-effort cancel before reporting timeout
            pass

    def read(db: Session) -> dict:
        job = _job_outcome(db, job_id)
        if timed_out and (not job or job[0] != "completed"):
            return {
                "error": "The marketplace job was still running when Anteroom stopped waiting; cancellation was requested.",
                "timed_out": True,
                "job_id": job_id,
            }
        if not job or job[0] != "completed":
            return {"error": (job[1] if job else None) or "The marketplace job did not complete."}
        record = MarketplaceListingRepo(db).get(conv_id, marketplace)
        if record.get("job_id") != job_id:
            return {"error": "The marketplace record changed after this job."}
        return record

    return await _run_db(read)


async def update_revision(conv_id: str, marketplaces: list[str], revision_id: str | None, *,
                          confirmed_ebay_ad_rate: str | None = None) -> dict:
    """Write a saved revision onto listings already live, after explicit approval.

    Each named marketplace is tried once, all at the same time. A failed update leaves that
    live listing as it was; nothing is listed, delisted or retried.
    """
    from anteroom import sandbox

    if sandbox.enabled():
        raise AutomationError(sandbox.LISTING_DETAIL, 403)
    if not marketplaces:
        return {"ok": False, "error": "Name the marketplaces. An update never goes everywhere by default."}
    if not revision_id:
        return {"ok": False, "error": "Update needs the listing that was reviewed."}
    detail: list[dict] = []
    errors: dict[str, str] = {}
    outcomes = await asyncio.gather(*(
        _native_one(conv_id, name, revision_id, "update") if confirmed_ebay_ad_rate is None else
        _native_one(conv_id, name, revision_id, "update", confirmed_ebay_ad_rate=confirmed_ebay_ad_rate)
        for name in marketplaces
    ))
    for name, outcome in zip(marketplaces, outcomes, strict=True):
        if outcome.get("ok"):
            detail.append(outcome)
        else:
            errors[name] = outcome.get("error") or "The marketplace did not confirm the update."
    if errors:
        return {"ok": False, "error": "; ".join(f"{name}: {error}" for name, error in errors.items()), "errors": errors, "detail": detail}
    return {"ok": True, "detail": detail}


_MARKET_NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}


def _down_message(names: list[str]) -> str:
    return f"{', '.join(names)}: {DOWN_STATE}"


def _publish_failure_message(failed: list[str], errors: dict[str, str]) -> str:
    parts: list[str] = []
    for name in failed:
        label = _MARKET_NAMES.get(name, name.title())
        detail = str(errors.get(name) or "").strip()
        if not detail or detail == "Relist failed.":
            parts.append(f"{label} didn't list.")
        else:
            parts.append(f"{label} didn't list: {detail}")
    return "; ".join(parts) if parts else "Publish did not confirm."


async def _regenerate(conv_id: str) -> dict:
    """Start a new draft from the photos, as the editor's Generate does."""
    from fastapi import HTTPException

    from anteroom.services.service_context import current

    if current() is not None:
        return await _regenerate_queued(conv_id)

    from anteroom.routes.chat import generate_listing
    from anteroom.services.streaming import active_generation

    try:
        await generate_listing(conv_id)
    except HTTPException as exc:
        return {"ok": False, "error": str(exc.detail)}
    except Exception as exc:  # noqa: BLE001 - recorded on the item, the rest of the run continues
        log.exception("automation regenerate failed for %s", conv_id)
        return {"ok": False, "error": str(exc) or "Regenerate did not start."}
    deadline = asyncio.get_running_loop().time() + IDLE_TIMEOUT_S
    while active_generation(conv_id) is not None:
        if asyncio.get_running_loop().time() > deadline:
            return {"ok": False, "error": "Regenerate was still running when this automation stopped waiting."}
        await asyncio.sleep(0.5)
    return {"ok": True}


async def _regenerate_queued(conv_id: str) -> dict:
    """On the web, generation runs as the seller's durable draft task, as the editor's does."""
    from fastapi import HTTPException

    from anteroom.models.background_task import BackgroundTask
    from anteroom.repositories.queries import ConversationRepo
    from anteroom.services import background_tasks as queue
    from anteroom.services.listing_provider import get_listing_provider

    def enqueue(db: Session) -> dict:
        if get_listing_provider() is None:
            return {"ok": False, "error": "Connect an AI provider in Settings first."}
        if not ConversationRepo(db).get_photos(conv_id):
            return {"ok": False, "error": "Upload product photos before generating a listing."}
        try:
            task = queue.enqueue(db, conv_id, "generate", queue.draft_payload(db, conv_id))
        except HTTPException as exc:
            db.rollback()
            return {"ok": False, "error": str(exc.detail)}
        task_id = task.id
        db.commit()
        return {"task_id": task_id}

    def task_state(db: Session) -> tuple[str | None, str | None]:
        task = db.get(BackgroundTask, task_id)
        return (task.status, task.error) if task else ("failed", None)

    queued = await _db_work(enqueue)
    if "task_id" not in queued:
        return queued
    task_id = queued["task_id"]
    deadline = asyncio.get_running_loop().time() + IDLE_TIMEOUT_S
    while True:
        status, error = await _db_work(task_state)
        if status not in queue.ACTIVE:
            return {"ok": True} if status == "completed" else {"ok": False, "error": error or "Regenerate did not finish."}
        if asyncio.get_running_loop().time() > deadline:
            return {"ok": False, "error": "Regenerate was still running when this automation stopped waiting."}
        await asyncio.sleep(1)


class _TurnEntry:
    __slots__ = ("lock", "waiters")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.waiters = 0


_turns_guard = threading.Lock()
_turns: dict[tuple[int, str, str], _TurnEntry] = {}


def _turn_owner() -> str:
    from anteroom.services.service_context import current

    context = current()
    return context.seller_id if context is not None else "local"


@asynccontextmanager
async def _turn(marketplace: str):
    """Serialize automation marketplace actions per (event loop, seller, marketplace)."""
    key = (id(asyncio.get_running_loop()), _turn_owner(), marketplace)
    with _turns_guard:
        entry = _turns.get(key)
        if entry is None:
            entry = _TurnEntry()
            _turns[key] = entry
        entry.waiters += 1
    try:
        async with entry.lock:
            yield
    finally:
        with _turns_guard:
            entry.waiters -= 1
            if entry.waiters == 0 and not entry.lock.locked() and _turns.get(key) is entry:
                del _turns[key]


def _blocked(db: Session, marketplace: str) -> bool:
    from anteroom.services.native_marketplaces import blocking_job

    return blocking_job(JobRepo(db), marketplace) is not None


def _job_running(db: Session, job_id: str) -> bool:
    from anteroom.models.job import ACTIVE_JOB_STATUSES

    job = JobRepo(db).get(job_id)
    return job is not None and job.status in ACTIVE_JOB_STATUSES


async def _wait_while(check, *args, deadline: float | None = None) -> bool:
    """Poll ``check(db, *args)`` until it is false. Each poll has its own short session."""
    loop = asyncio.get_running_loop()
    if deadline is None:
        deadline = loop.time() + IDLE_TIMEOUT_S
    while await _db_work(check, *args):
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.5)
    return True


async def _wait_until_free(marketplace: str, *, deadline: float | None = None) -> bool:
    """Wait until nothing stops an action on this marketplace (see ``blocking_job``)."""
    return await _wait_while(_blocked, marketplace, deadline=deadline)


async def _wait_for_job(job_id: str) -> bool:
    return await _wait_while(_job_running, job_id)


async def _wait_until_idle() -> bool:
    return await _wait_while(_active_job)


def _brief(result: dict) -> dict:
    if not isinstance(result, dict):
        return {}
    return {key: result.get(key) for key in ("ok", "state", "job_id", "status") if key in result}
