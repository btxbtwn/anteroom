"""Catch missed eBay and Etsy sale notifications while the seller uses their workspace.

Each catch-up also records the sale amounts of those orders, and of a few
older recorded sales that have none yet (see ``order_amounts``).

Reuses read-only order recovery: never notifies, delists or changes stock.
The seven-day overlap also refreshes cancellations without trusting webhooks.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta

from anteroom.services import order_amounts, order_recovery
from anteroom.services.service_context import current
from anteroom.services.user_settings import sale_detection_enabled

MARKETPLACES = ("ebay", "etsy")
NAMES = {"ebay": "eBay", "etsy": "Etsy"}
INTERVAL_S = 300
_due: dict[tuple[str, str, str], float] = {}
_running: set[tuple[str, str, str]] = set()
log = logging.getLogger(__name__)


async def refresh() -> None:
    """Check each connected marketplace; one failing marketplace never stops another."""
    for marketplace in MARKETPLACES:
        await _refresh(marketplace)


async def _refresh(marketplace: str) -> None:
    from anteroom.database import SessionLocal
    from anteroom.services.keychain import get_marketplace_accounts

    name = NAMES[marketplace]
    try:
        context = current()
        account = (await asyncio.to_thread(get_marketplace_accounts)).get(marketplace) or {}
    except Exception:
        log.warning("Recent %s orders could not read the connection; the next catch-up will retry", name)
        return
    connected = account.get("connectedAt")
    if not account.get("accountId") or connected is None:
        return
    key = (context.seller_id if context else "", marketplace, str(connected))
    now = time.monotonic()
    if key in _running or now < _due.get(key, 0):
        return
    try:
        if not await asyncio.to_thread(sale_detection_enabled, marketplace):
            return
    except Exception:
        log.warning("Recent %s orders could not read the connection; the next catch-up will retry", name)
        return
    now = time.monotonic()
    if key in _running or now < _due.get(key, 0):
        return
    _running.add(key)
    try:
        _due[key] = now + INTERVAL_S
        factory = context.session_factory if context else SessionLocal
        today = datetime.now(UTC).date()
        page, connection, through = 1, None, None
        try:
            while True:
                result = await order_recovery.recover(marketplace, today - timedelta(days=6), today, page, str(connected),
                                                      connection, through, session_factory=factory)
                if result.get("truncated"):
                    log.warning("Recent %s orders exceed the recovery limit; use a narrower manual recovery range", name)
                if result.get("nextPage") is None:
                    break
                page = result["nextPage"]
                connection = result["connection"]
                through = datetime.fromisoformat(result["through"])
        except Exception:  # One failed catch-up must not break the workspace or expose provider payloads.
            log.warning("Recent %s orders could not be checked; the next catch-up will retry", name)
        try:
            await order_amounts.backfill(marketplace, factory)
        except Exception:  # Older sales' amounts wait for the next catch-up.
            log.warning("Earlier %s sale amounts could not be read; the next catch-up will retry", name)
    finally:
        _running.discard(key)
