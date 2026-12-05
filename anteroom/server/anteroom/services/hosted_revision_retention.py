"""Trim listing history on the hosted scheduler's worker, one listing at a time."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.seller_change import SellerChange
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


def _owner_version(engine: Engine, owner: str) -> datetime | None:
    with SellerDatabaseSession(bind=engine, user_id=owner) as db:
        db.execute(text("SELECT set_config('statement_timeout', '250ms', true)"))
        return db.scalar(select(func.max(SellerChange.changed_at)))


def _step_with_outcome(engine: Engine, owner: str, after: str) -> tuple[str | None, int, bool]:
    with SellerDatabaseSession(bind=engine, user_id=owner) as db:
        db.execute(text("SELECT set_config('statement_timeout', '250ms', true), set_config('lock_timeout', '75ms', true)"))
        child = aliased(ListingRevision)
        # Skip revisions already pinned by the listing or a linear parent chain within the same listing
        # so sweeps do not run no-op DELETE statements on deep edit histories.
        pinned_parent = select(child.id).where(
            child.user_id == owner,
            child.conversation_id == Listing.conversation_id,
            child.parent_revision_id == ListingRevision.id,
        ).exists()
        has_history = select(ListingRevision.id).where(
            ListingRevision.user_id == owner,
            ListingRevision.conversation_id == Listing.conversation_id,
            ListingRevision.id.is_distinct_from(Listing.current_revision_id),
            ListingRevision.id.is_distinct_from(Listing.scheduled_revision_id),
            ~pinned_parent,
        ).offset(KEEP_UNREFERENCED).limit(1).exists()
        identity = db.scalar(select(Listing.conversation_id).where(
            Listing.user_id == owner, Listing.conversation_id > after, has_history,
        ).order_by(Listing.conversation_id).limit(1))
        if identity is None:
            return None, 0, False
        deleted = 0
        failed = False
        try:
            # prune_listing also returns 0 when another transaction holds the
            # listing. Take the lock here first so a skipped listing counts as
            # unfinished and the seller is not cached as clean.
            locked = db.scalar(select(Conversation.id).where(
                Conversation.id == identity, Conversation.user_id == owner,
            ).with_for_update(skip_locked=True))
            if locked is None:
                return identity, 0, True
            deleted = prune_listing(db, owner, identity)
            if deleted:
                db.commit()
        except SQLAlchemyError:
            # Fail closed on contention, schema errors and unusually deep
            # histories. Continue from the next listing in this sweep.
            failed = True
            log.warning("Could not prune one listing's old revisions")
        return identity, deleted, failed


def _step(engine: Engine, owner: str, after: str) -> str | None:
    identity, _deleted, _failed = _step_with_outcome(engine, owner, after)
    return identity


async def sweep_once(
    engine: Engine,
    *,
    clean_versions: dict[str, datetime | None] | None = None,
    step_interval: float = STEP_INTERVAL,
) -> None:
    cursor = ""
    while owners := _owners(engine, cursor):
        for owner in owners:
            version: datetime | None = None
            if clean_versions is not None:
                try:
                    version = _owner_version(engine, owner)
                except SQLAlchemyError:
                    log.warning("Could not read one seller's revision retention state")
                    continue
                if owner in clean_versions and clean_versions[owner] == version:
                    continue
            last = ""
            deleted_any = False
            failed = False
            try:
                while True:
                    identity, deleted, step_failed = _step_with_outcome(engine, owner, last)
                    if identity is None:
                        break
                    if deleted:
                        deleted_any = True
                    if step_failed:
                        failed = True
                    last = identity
                    if step_interval:
                        await asyncio.sleep(step_interval)
            except SQLAlchemyError:
                failed = True
                log.warning("Could not scan one seller's listing history")
            else:
                if clean_versions is not None and not deleted_any and not failed:
                    clean_versions[owner] = version
            if step_interval:
                await asyncio.sleep(step_interval)
        cursor = owners[-1]


async def serve(engine: Engine) -> None:
    clean_versions: dict[str, datetime | None] = {}
    while True:
        # Give startup work time to settle. The task is cancelled with the
        # scheduler lease, and every completed listing is already committed.
        await asyncio.sleep(60)
        try:
            await sweep_once(engine, clean_versions=clean_versions)
        except SQLAlchemyError:
            log.warning("Revision retention database unavailable; restarting the sweep")
            continue
        await asyncio.sleep(SWEEP_INTERVAL)
