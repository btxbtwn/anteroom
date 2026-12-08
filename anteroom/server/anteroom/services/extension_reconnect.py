"""Unified reconnect catch-up once the Anteroom Bridge extension reconnects.

When Chrome / Anteroom Bridge transitions from disconnected to connected (on
either the Mac WebSocket or the Hosted BrowserRelay), this module runs:
1. Read-only reconciliation of unsettled Chrome listings and ``waiting_for_chrome``
   delete checks (never blindly re-dispatches uncertain mid-flight actions).
2. Opt-in background catch-up work within the AGENTS.md publishing invariant:
   - Post-sale auto-delists (bypassing ``chrome_unavailable`` backoff/throttle)
     and post-sale auto-adjust quantity / Mercari relist retries.
   - Due scheduled draft publishes whose confirmation and digest still match.
   - Due unattended Auto-Relist rules.
   - Due Chrome order-history sale checks and promotion automation rounds.

Normal ad-hoc manual actions and MCP calls are never queued or retried here.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from weakref import WeakKeyDictionary

from anteroom.database import in_worker_session
from anteroom.services import process_handoff
from anteroom.services.extension_connection import MARKETPLACE_ACTIONS

log = logging.getLogger("anteroom.extension_reconnect")

MARKETPLACE_PROMOTIONS = "marketplace.promotions"
SALES_HISTORY = "marketplace.sales_history"
ACTIONABLE_CAPABILITIES = frozenset({MARKETPLACE_ACTIONS, MARKETPLACE_PROMOTIONS, SALES_HISTORY})

# Bound concurrent reconnect catch-ups across hosted sellers so a deploy
# reconnect burst never crowds out interactive requests or exhausts the DB pool.
MAX_CONCURRENT_HOSTED_RECONNECTS = 2

_active_sellers: set[str] = set()
_pending_rerun: set[str] = set()
_hosted_tasks: set[asyncio.Task] = set()
_loop_semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()


def _hosted_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _loop_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(MAX_CONCURRENT_HOSTED_RECONNECTS)
        _loop_semaphores[loop] = sem
    return sem


def _seller_key() -> str:
    from anteroom.services.service_context import current

    context = current()
    return context.seller_id if context is not None else ""


def _has_due_scheduled_drafts(db, moment: datetime) -> bool:
    from anteroom.services.draft_scheduling import has_due_or_abandoned_publishes

    return has_due_or_abandoned_publishes(db, moment, include_chrome_failed=True)


def _has_due_auto_relist(db, moment: datetime) -> bool:
    from anteroom.services.auto_relist import has_due_relist_rules

    return has_due_relist_rules(db, moment, ignore_throttle=True)


async def run_reconnect_catchup(
    *,
    capabilities: frozenset[str] | None = None,
    hosted: bool = False,
) -> None:
    """Reconcile unsettled Chrome work, then resume eligible opt-in retry queues."""
    from anteroom import sandbox
    from anteroom.services import (
        auto_relist,
        chrome_sales,
        draft_scheduling,
        mac_workspace,
        marketplace_delist,
        native_marketplaces,
        promotion_automations,
        sale_delist_followup,
    )
    from anteroom.services.automation_scheduler import RELIST_PASS_BUDGET

    key = _seller_key()
    if key in _active_sellers:
        _pending_rerun.add(key)
        return
    _active_sellers.add(key)
    rerun_after = False
    try:
        # 1. Read-only check of unsettled direct listings first.
        try:
            await native_marketplaces.reconcile_after_reconnect()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Reconnect listing reconcile failed")

        can_act = capabilities is None or MARKETPLACE_ACTIONS in capabilities
        can_sales = capabilities is None or SALES_HISTORY in capabilities
        can_promote = capabilities is None or MARKETPLACE_PROMOTIONS in capabilities

        # 2. Read-only verification of unconfirmed deletes waiting for Chrome,
        # BEFORE post-sale delists retry, so already-gone items are settled first.
        if can_act:
            try:
                await marketplace_delist.reconcile_removals(force_chrome_waiting=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Reconnect removal verification failed")

        if sandbox.enabled() or process_handoff.draining():
            return
        if not hosted and await asyncio.to_thread(mac_workspace.account_shown):
            return

        # 3. Opt-in post-sale delists + auto-adjust quantity / Mercari relist retries.
        if can_act:
            try:
                await sale_delist_followup.run(chrome_reconnected=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Reconnect post-sale follow-up failed")

            # 4. Opt-in scheduled draft publishes that waited for Chrome.
            moment = datetime.now(UTC)
            try:
                if not process_handoff.draining() and await in_worker_session(_has_due_scheduled_drafts, moment):
                    with process_handoff.marketplace_work():
                        await draft_scheduling.run_due_scheduled_publishes(now=moment, include_chrome_failed=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Reconnect scheduled draft publish sweep failed")

            # 5. Opt-in unattended Auto-Relist rules (and pre-dispatch Chrome-interrupted
            # replacement publishes) that waited for Chrome.
            try:
                if not process_handoff.draining() and await in_worker_session(_has_due_auto_relist, moment):
                    with process_handoff.marketplace_work():
                        await auto_relist.run_auto_relist(
                            now=moment,
                            scheduled=True,
                            ignore_throttle=True,
                            chrome_reconnected=True,
                            time_budget=RELIST_PASS_BUDGET,
                        )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Reconnect auto-relist sweep failed")

        # 6. Chrome order-history sale checks.
        if can_sales and not process_handoff.draining():
            try:
                await chrome_sales.check_due()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Reconnect Chrome sale check failed")

        # 7. Backfill recent likes for automatic offers, then resume due or
        # Chrome-interrupted seller-enabled promotion automation rounds.
        if can_promote and not process_handoff.draining():
            try:
                await promotion_automations.check_new_likes(skip_cloud=hosted)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Reconnect recent-like offer backfill failed")
            try:
                await promotion_automations.tick(skip_cloud=hosted, chrome_reconnected=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Reconnect promotion automation tick failed")
    finally:
        _active_sellers.discard(key)
        if key in _pending_rerun:
            _pending_rerun.discard(key)
            rerun_after = True
    if rerun_after and not process_handoff.draining():
        await run_reconnect_catchup(capabilities=capabilities, hosted=hosted)


def schedule_hosted_reconnect(
    seller_id: str,
    capabilities: frozenset[str],
    *,
    relay=None,
) -> asyncio.Task | None:
    """Schedule a flap-settled, concurrency-bounded reconnect catch-up for one hosted seller."""
    if not seller_id or not (capabilities & ACTIONABLE_CAPABILITIES) or process_handoff.draining():
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    from anteroom.services import extension_connection
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    settled_now = relay.note_reconnect_handshake() if relay is not None and hasattr(relay, "note_reconnect_handshake") else True

    async def _run() -> None:
        if not settled_now:
            await asyncio.sleep(extension_connection.RECONNECT_SETTLE_SEC)
            if process_handoff.draining():
                return
            if relay is not None and not relay.is_locally_active():
                return
        async with _hosted_semaphore():
            if process_handoff.draining():
                return
            if relay is not None and not (relay.capabilities & ACTIONABLE_CAPABILITIES):
                return
            with use(for_seller(seller_id)):
                caps = relay.capabilities if relay is not None else capabilities
                await run_reconnect_catchup(capabilities=caps, hosted=True)

    task = loop.create_task(_run())
    _hosted_tasks.add(task)
    task.add_done_callback(_hosted_tasks.discard)
    return task


async def cancel_hosted_tasks() -> None:
    """Cancel any in-flight hosted reconnect catch-up tasks on shutdown."""
    tasks = list(_hosted_tasks)
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
