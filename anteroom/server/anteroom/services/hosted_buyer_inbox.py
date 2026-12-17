"""Hosted polling for the seller-scoped buyer inbox."""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from anteroom.models.buyer_inbox import MARKETPLACES
from anteroom.services import buyer_inbox

log = logging.getLogger("anteroom.hosted_buyer_inbox")
POLL_SECONDS = 60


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
            await asyncio.gather(
                *(buyer_inbox.sync_marketplace(marketplace) for marketplace in sorted(markets)),
                return_exceptions=True,
            )


async def check_ready_sellers() -> None:
    from anteroom.services.hosted_browser_relay import ready_sellers
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    for owner in ready_sellers(buyer_inbox.INBOX_CAPABILITY):
        with use(for_seller(owner)):
            await asyncio.gather(
                *(buyer_inbox.sync_marketplace(marketplace) for marketplace in MARKETPLACES),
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
