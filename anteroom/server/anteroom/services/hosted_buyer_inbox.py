"""Hosted polling for the seller-scoped buyer inbox."""
from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from anteroom.models.buyer_inbox import MARKETPLACES
from anteroom.services import buyer_inbox

log = logging.getLogger("anteroom.hosted_buyer_inbox")
POLL_SECONDS = 60
RETRY_BASE_SECONDS = 300
RETRY_MAX_SECONDS = 3600

_now = time.monotonic
_retry_state: dict[tuple[str, str], tuple[int, float]] = {}


def _retry_delay(failures: int) -> float:
    return min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * (2 ** max(0, failures - 1)))


def _retry_due(owner: str, marketplace: str) -> bool:
    entry = _retry_state.get((owner, marketplace))
    return entry is None or _now() >= entry[1]


def _record_sync(owner: str, marketplace: str, result: object) -> None:
    key = (owner, marketplace)
    if isinstance(result, dict) and result.get("ok") is True:
        _retry_state.pop(key, None)
        return
    failures = _retry_state.get(key, (0, 0.0))[0] + 1
    _retry_state[key] = (failures, _now() + _retry_delay(failures))


async def _sync_due(owner: str, marketplace: str) -> dict | None:
    if not _retry_due(owner, marketplace):
        return None
    try:
        result = await buyer_inbox.sync_marketplace(marketplace)
    except Exception:
        _record_sync(owner, marketplace, None)
        raise
    _record_sync(owner, marketplace, result)
    return result


async def _clear_recovered_sources(owner: str) -> None:
    """Clear this process's backoff when a manual or other-process sync succeeded."""
    if not any(key[0] == owner for key in _retry_state):
        return
    try:
        states = await asyncio.to_thread(buyer_inbox.source_states)
    except (SQLAlchemyError, OSError, RuntimeError, ValueError, TypeError) as exc:
        log.warning("buyer inbox source states could not be read (%s)", type(exc).__name__)
        return
    for key in [key for key in _retry_state if key[0] == owner and states.get(key[1], "connected") == "connected"]:
        _retry_state.pop(key, None)


async def check_cloud_sellers(engine: Engine) -> None:
    from anteroom.services import cloud_sessions
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    by_seller: dict[str, set[str]] = {}
    for marketplace in MARKETPLACES:
        try:
            owners = await asyncio.to_thread(cloud_sessions.active_owners, engine, marketplace)
        except (SQLAlchemyError, OSError, RuntimeError, ValueError, TypeError) as exc:
            log.warning("buyer inbox cloud owners could not be read (%s)", type(exc).__name__)
            continue
        for owner in owners:
            by_seller.setdefault(owner, set()).add(marketplace)
    for owner, markets in by_seller.items():
        with use(for_seller(owner)):
            await _clear_recovered_sources(owner)
            await asyncio.gather(
                *(_sync_due(owner, marketplace) for marketplace in sorted(markets)),
                return_exceptions=True,
            )


async def check_ready_sellers() -> None:
    from anteroom.services.hosted_browser_relay import ready_sellers
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    for owner in ready_sellers(buyer_inbox.INBOX_CAPABILITY):
        with use(for_seller(owner)):
            await _clear_recovered_sources(owner)
            await asyncio.gather(
                *(_sync_due(owner, marketplace) for marketplace in MARKETPLACES),
                return_exceptions=True,
            )


async def serve_cloud(engine: Engine) -> None:
    while True:
        try:
            await check_cloud_sellers(engine)
        except asyncio.CancelledError:
            raise
        except (SQLAlchemyError, OSError, RuntimeError, ValueError, TypeError) as exc:
            log.warning("Buyer inbox cloud pass failed (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)


async def serve() -> None:
    while True:
        try:
            await check_ready_sellers()
        except asyncio.CancelledError:
            raise
        except (SQLAlchemyError, OSError, RuntimeError, ValueError, TypeError) as exc:
            log.warning("Buyer inbox Chrome pass failed (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)
