"""Persist and read when each marketplace's sales were last checked successfully.

Chrome-backed sale checks run only while a seller's Chrome is connected, so a
disconnect silently stops checking. ``record_success`` is called by the shared
order-history read once orders are stored; Today compares the timestamp with
the seller's live listings to warn before a missed sale can double-sell an item.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.models.marketplace_sale_check import MarketplaceSaleCheck
from anteroom.models.ownership import LOCAL_USER_ID

# Marketplaces whose sales are read from order history on the timed sale-check
# loop (order_history.HISTORY_MARKETS). eBay and Etsy push sales through the
# relay and use their own catch-up, so they are not tracked here.
SALE_CHECK_MARKETS = ("depop", "poshmark", "mercari")
SALES_HISTORY_CAPABILITY = "marketplace.sales_history"
# Normal checks take turns with a four- to twelve-minute gap (chrome_sales).
# An hour without a success means several missed turns, not a slow pass.
SALE_CHECK_STALE_AFTER = timedelta(minutes=60)


def _naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo is not None else moment


def _aware_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def record_success(db: Session, marketplace: str, at: datetime | None = None) -> None:
    """Upsert the seller's last successful check time for ``marketplace``.

    The caller commits. A routine check stamp announces nothing to other screens;
    the update that clears a stale alert announces the sales topic so open
    Today views refresh at once.
    """
    market = str(marketplace or "").strip().lower()
    if market not in SALE_CHECK_MARKETS:
        return
    moment = _naive_utc(at if at is not None else datetime.now(UTC))
    owner = getattr(db, "user_id", None) or LOCAL_USER_ID
    row = db.scalar(select(MarketplaceSaleCheck).where(
        MarketplaceSaleCheck.user_id == owner,
        MarketplaceSaleCheck.marketplace == market,
    ))
    if row is None:
        try:
            with db.begin_nested():
                db.add(MarketplaceSaleCheck(
                    user_id=owner,
                    marketplace=market,
                    last_success_at=moment,
                    updated_at=moment,
                ))
                db.flush()
        except IntegrityError:
            # Another check for this shop saved first; update its row instead.
            row = db.scalar(select(MarketplaceSaleCheck).where(
                MarketplaceSaleCheck.user_id == owner,
                MarketplaceSaleCheck.marketplace == market,
            ))
            if row is None:
                raise
        else:
            return
    was_stale = _aware_utc(moment) - _aware_utc(row.last_success_at) > SALE_CHECK_STALE_AFTER
    row.last_success_at = moment
    row.updated_at = moment
    if was_stale:
        from anteroom.services.hosted_database import note_changes

        note_changes(db, MarketplaceSaleCheck.__tablename__)
