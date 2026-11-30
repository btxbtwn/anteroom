"""Trim listing history on the hosted scheduler's worker, one listing at a time."""
import asyncio
import logging

from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from anteroom.models.listing import Listing, ListingRevision
from anteroom.repositories.revision_retention import KEEP_UNREFERENCED, prune_listing
from anteroom.services.hosted_database import SellerDatabaseSession

log = logging.getLogger(__name__)
SWEEP_INTERVAL = 24 * 60 * 60
STEP_INTERVAL = 1


def _owners(engine: Engine, after: str) -> list[str]:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '2s'"))
        return list(conn.scalars(text(
            "SELECT owner_id FROM anteroom_private.revision_retention_owners(:after) ORDER BY owner_id"
        ), {"after": after}))


def _step(engine: Engine, owner: str, after: str) -> str | None:
    with SellerDatabaseSession(bind=engine, user_id=owner) as db:
        db.execute(text("SELECT set_config('statement_timeout', '250ms', true), set_config('lock_timeout', '75ms', true)"))
        has_history = select(ListingRevision.id).where(
            ListingRevision.user_id == owner, ListingRevision.conversation_id == Listing.conversation_id,
        ).offset(KEEP_UNREFERENCED).limit(1).exists()
        identity = db.scalar(select(Listing.conversation_id).where(
            Listing.user_id == owner, Listing.conversation_id > after, has_history,
        ).order_by(Listing.conversation_id).limit(1))
        if identity is None:
            return None
        try:
            if prune_listing(db, owner, identity):
                db.commit()
        except SQLAlchemyError:
            # Fail closed on contention, schema errors and unusually deep
            # histories. Continue from the next listing in this sweep.
            log.warning("Could not prune one listing's old revisions")
        return identity


async def serve(engine: Engine) -> None:
    while True:
        # Give startup work time to settle. The task is cancelled with the
        # scheduler lease, and every completed listing is already committed.
        await asyncio.sleep(60)
        cursor = ""
        try:
            while owners := _owners(engine, cursor):
                for owner in owners:
                    last = ""
                    try:
                        while identity := _step(engine, owner, last):
                            last = identity
                            await asyncio.sleep(STEP_INTERVAL)
                    except SQLAlchemyError:
                        log.warning("Could not scan one seller's listing history")
                    await asyncio.sleep(STEP_INTERVAL)
                cursor = owners[-1]
        except SQLAlchemyError:
            log.warning("Revision retention database unavailable; restarting the sweep")
            continue
        await asyncio.sleep(SWEEP_INTERVAL)
