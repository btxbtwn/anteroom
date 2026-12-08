"""Periodic read-only production database invariant auditor.

Runs cheap aggregate queries to surface impossible or corrupted database states
(orphaned running jobs past their lease, marketplace listings stuck in busy
states without a live job, scheduled drafts whose revision drifted or lack
confirmation, published records missing a listing ID, or auto-relist rules
above the hard daily cap). Never mutates data and never logs seller titles or
secrets: only aggregate counts are emitted at ERROR level so ``error_alerts``
notifies the operator immediately.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from anteroom.models.automation import MarketplaceRelistRule
from anteroom.models.job import ACTIVE_JOB_STATUSES, RUNNING_JOB_STATUSES, Job
from anteroom.models.listing import Listing
from anteroom.models.marketplace_listing import BUSY_STATES, MarketplaceListing

log = logging.getLogger(__name__)

AUDIT_INTERVAL_S = 900.0
ORPHANED_LEASE_GRACE = timedelta(minutes=15)
MAX_RELIST_DAILY_CAP = 100


def audit_session(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """Check core database invariants in one read-only session.

    Returns a dict of violation counts keyed by invariant name. Zero across all
    keys means no invariant breaches were observed.
    """
    current = now or datetime.now(UTC)
    stale_cutoff = current - ORPHANED_LEASE_GRACE
    # Naive comparison fallback for SQLite columns that store naive UTC timestamps.
    dialect = getattr(getattr(db, "bind", None), "dialect", None)
    cutoff_param = stale_cutoff.replace(tzinfo=None) if getattr(dialect, "name", "") == "sqlite" else stale_cutoff

    orphaned_dispatched_jobs = int(
        db.scalar(
            select(func.count(Job.id)).where(
                Job.status.in_(RUNNING_JOB_STATUSES),
                Job.leased_until.is_not(None),
                Job.leased_until < cutoff_param,
            )
        )
        or 0
    )

    active_job_ids = select(Job.id).where(Job.status.in_(ACTIVE_JOB_STATUSES))
    stuck_busy_listings = int(
        db.scalar(
            select(func.count(MarketplaceListing.id)).where(
                MarketplaceListing.state.in_(BUSY_STATES),
                or_(
                    MarketplaceListing.job_id.is_(None),
                    MarketplaceListing.job_id.not_in(active_job_ids),
                ),
            )
        )
        or 0
    )

    stale_scheduled_drafts = int(
        db.scalar(
            select(func.count(Listing.conversation_id)).where(
                Listing.scheduled_status == "scheduled",
                or_(
                    Listing.scheduled_confirmed_at.is_(None),
                    and_(
                        Listing.scheduled_revision_id.is_not(None),
                        Listing.current_revision_id.is_not(None),
                        Listing.scheduled_revision_id != Listing.current_revision_id,
                    ),
                ),
            )
        )
        or 0
    )

    published_without_listing_id = int(
        db.scalar(
            select(func.count(MarketplaceListing.id)).where(
                MarketplaceListing.state == "published",
                or_(
                    MarketplaceListing.listing_id.is_(None),
                    MarketplaceListing.listing_id == "",
                ),
                or_(
                    MarketplaceListing.listing_url.is_(None),
                    MarketplaceListing.listing_url == "",
                ),
            )
        )
        or 0
    )

    relist_cap_over_limit = int(
        db.scalar(
            select(func.count(MarketplaceRelistRule.id)).where(
                MarketplaceRelistRule.enabled.is_(True),
                MarketplaceRelistRule.daily_cap > MAX_RELIST_DAILY_CAP,
            )
        )
        or 0
    )

    return {
        "orphaned_dispatched_jobs": orphaned_dispatched_jobs,
        "stuck_busy_listings": stuck_busy_listings,
        "stale_scheduled_drafts": stale_scheduled_drafts,
        "published_without_listing_id": published_without_listing_id,
        "relist_cap_over_limit": relist_cap_over_limit,
    }


def audit_once(engine: Engine, *, now: datetime | None = None) -> dict[str, int]:
    """Run one audit pass against ``engine`` and log ERROR on any breach.

    On PostgreSQL, calls the aggregate-only ``anteroom_private.audit_runtime_invariants``
    SECURITY DEFINER function so the restricted ``anteroom_api`` login can audit
    without direct SELECT grants or bypassing per-seller RLS.
    """
    current = now or datetime.now(UTC)
    if engine.dialect.name == "postgresql":
        stale_cutoff = current - ORPHANED_LEASE_GRACE
        with engine.begin() as connection:
            row = connection.execute(
                text("SELECT * FROM anteroom_private.audit_runtime_invariants(:cutoff)"),
                {"cutoff": stale_cutoff},
            ).mappings().one()
        counts = {
            "orphaned_dispatched_jobs": int(row["orphaned_dispatched_jobs"] or 0),
            "stuck_busy_listings": int(row["stuck_busy_listings"] or 0),
            "stale_scheduled_drafts": int(row["stale_scheduled_drafts"] or 0),
            "published_without_listing_id": int(row["published_without_listing_id"] or 0),
            "relist_cap_over_limit": int(row["relist_cap_over_limit"] or 0),
        }
    else:
        with Session(engine) as db:
            counts = audit_session(db, now=current)
    breaches = {key: value for key, value in counts.items() if value > 0}
    if breaches:
        summary = " ".join(f"{key}={value}" for key, value in sorted(breaches.items()))
        log.error("Runtime state invariant breach detected: %s", summary)
    return counts


async def serve(engine: Engine, *, interval_s: float = AUDIT_INTERVAL_S) -> None:
    """Periodically audit hosted database invariants off the event loop."""
    while True:
        try:
            await asyncio.to_thread(audit_once, engine)
        except Exception:  # noqa: BLE001 - periodic auditor must survive transient DB blips
            log.warning("Runtime invariant auditor pass failed", exc_info=True)
        await asyncio.sleep(interval_s)
