"""Read and write an item's direct marketplace listing records."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from anteroom.models.marketplace_connection import MarketplaceConnection
from anteroom.models.marketplace_listing import (
    FIELDS,
    LIVE_STATES,
    UNSETTLED_STATES,
    MarketplaceListing,
)


def _read_state(marketplace: str, state: str, listing_url: str | None) -> str:
    # Older Depop publish replies could lack the product reference needed to check or delist.
    return "unknown" if marketplace == "depop" and state == "published" and not listing_url else state


# A verified read's states for a listing still on the marketplace but not for sale:
# Etsy's deactivated (inactive), expired and being-edited listings, and Poshmark's Not For Sale.
# Live, less Depop listings published without the product reference needed to reach them.
_LIVE = (
    MarketplaceListing.state.in_(LIVE_STATES),
    (MarketplaceListing.marketplace != "depop") | (MarketplaceListing.state != "published") | (
        MarketplaceListing.listing_url.isnot(None) & (MarketplaceListing.listing_url != "")),
)

INACTIVE_STATES = frozenset({"inactive", "expired", "edit", "not_for_sale"})


def observed_inactive(observation, listing_id: str | None) -> bool:
    """True when the latest verified read of this same listing found it up but not for sale."""
    return (isinstance(observation, dict) and observation.get("state") in INACTIVE_STATES
            and bool(listing_id) and str(observation.get("listing_id") or "") == str(listing_id))


def as_dict(row: MarketplaceListing | None) -> dict:
    """The record as services and the API see it: set fields only, times in ISO form."""
    if row is None:
        return {}
    out = {}
    for name in FIELDS:
        value = getattr(row, name)
        if value is None:
            continue
        if isinstance(value, datetime):
            value = (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
        out[name] = value
    state = _read_state(row.marketplace, row.state, row.listing_url)
    if state != row.state:
        out.update(state=state, error_code="uncertain",
                   error="Anteroom has no product link for this action. Check result before trying again.")
    return out


class MarketplaceListingRepo:
    def __init__(self, db: Session):
        self.db = db

    def row(self, conv_id: str, marketplace: str, *, connection_id: str | None = None) -> MarketplaceListing | None:
        query = self.db.query(MarketplaceListing).filter(
            MarketplaceListing.conversation_id == conv_id,
            MarketplaceListing.marketplace == marketplace,
        )
        if connection_id is not None:
            query = query.filter(MarketplaceListing.connection_id == connection_id)
        else:
            active_rank = case(
                (MarketplaceListing.state.in_(LIVE_STATES), 2),
                (MarketplaceListing.state.in_(UNSETTLED_STATES), 1),
                else_=0,
            )
            query = query.order_by(active_rank.desc(), MarketplaceListing.updated_at.desc())
        return query.populate_existing().first()

    def get(self, conv_id: str, marketplace: str, *, connection_id: str | None = None) -> dict:
        return as_dict(self.row(conv_id, marketplace, connection_id=connection_id))

    def for_conversation(self, conv_id: str) -> dict[str, dict]:
        active_rank = case(
            (MarketplaceListing.state.in_(LIVE_STATES), 2),
            (MarketplaceListing.state.in_(UNSETTLED_STATES), 1),
            else_=0,
        )
        rows = (self.db.query(MarketplaceListing).filter(MarketplaceListing.conversation_id == conv_id)
                .order_by(active_rank.asc(), MarketplaceListing.updated_at.asc())
                .populate_existing().all())
        return {row.marketplace: as_dict(row) for row in rows}

    def save(self, conv_id: str, marketplace: str, values: dict, *, replace: bool = False,
             connection_id: str | None = None) -> dict:
        """Write ``values`` onto the record, creating it. ``replace`` clears every field not named."""
        unknown = set(values) - set(FIELDS)
        if unknown:
            raise KeyError(f"Unknown marketplace listing fields: {sorted(unknown)}")
        target_conn = connection_id if connection_id is not None else values.get("connection_id")
        if target_conn is None and marketplace in {"ebay", "etsy"}:
            active = self.db.scalars(
                select(MarketplaceConnection.id)
                .where(
                    MarketplaceConnection.marketplace == marketplace,
                    MarketplaceConnection.status == "active",
                )
                .order_by(MarketplaceConnection.connected_at.desc())
            ).first()
            target_conn = active
        row = self.row(conv_id, marketplace, connection_id=target_conn) if target_conn is not None else None
        if row is None:
            candidate = self.row(conv_id, marketplace)
            if candidate is not None and (target_conn is None or candidate.connection_id in (None, target_conn)):
                row = candidate
        if row is None:
            row = MarketplaceListing(conversation_id=conv_id, marketplace=marketplace, connection_id=target_conn)
            self.db.add(row)
        elif target_conn is not None and row.connection_id is None:
            row.connection_id = target_conn
        for name in FIELDS if replace else values:
            if name == "connection_id" and replace and target_conn is not None and "connection_id" not in values:
                row.connection_id = target_conn
                continue
            value = values.get(name)
            setattr(row, name, value if value is not None or name != "state" else "not_saved")
        if "listed_price" in values or replace:
            row.price_recorded_at = datetime.now(UTC).replace(tzinfo=None) if row.listed_price is not None else None
        self.db.commit()
        return as_dict(row)

    def summaries(self, conv_id: str | None = None) -> dict[str, dict[str, dict]]:
        """Each item's direct listing per marketplace, as the inventory table shows it.

        One small query over every record: its state, live link, whether the
        last action failed, how many fields the marketplace sent back, the
        live listing's price when it is known, and when Anteroom listed it.
        """
        query = select(MarketplaceListing.conversation_id, MarketplaceListing.marketplace,
                       MarketplaceListing.state, MarketplaceListing.listing_url,
                       MarketplaceListing.error, MarketplaceListing.error_fields, MarketplaceListing.listed_price,
                       MarketplaceListing.listed_at, MarketplaceListing.listing_id,
                       MarketplaceListing.inventory_observation)
        if conv_id:
            query = query.where(MarketplaceListing.conversation_id == conv_id)
        grouped: dict[str, dict[str, dict]] = {}
        for (conversation_id, marketplace, state, url, error, fields, price, listed_at, listing_id,
             observation) in self.db.execute(query):
            record = grouped.setdefault(conversation_id, {})[marketplace] = {
                "state": _read_state(marketplace, state, url),
                "listing_url": url,
                "failed": bool(error) or _read_state(marketplace, state, url) != state,
                "fields": len(fields) if isinstance(fields, list) else 0,
                "price": price,
                "listed_at": (listed_at if listed_at.tzinfo else listed_at.replace(tzinfo=UTC)).isoformat()
                if listed_at else None,
            }
            if state in LIVE_STATES and observed_inactive(observation, listing_id):
                # Only set when true: the contract's default is False.
                record["inactive"] = True
        return grouped

    def live_revisions(self, conv_id: str | None = None) -> dict[str, set[str]]:
        """The revisions each item's live direct listings were last written from.

        An item live on a marketplace has a key even when no revision is known.
        """
        query = self.db.query(MarketplaceListing.conversation_id, MarketplaceListing.revision_id).filter(*_LIVE)
        if conv_id:
            query = query.filter(MarketplaceListing.conversation_id == conv_id)
        grouped: dict[str, set[str]] = {}
        for conversation_id, revision_id in query.all():
            revisions = grouped.setdefault(conversation_id, set())
            if revision_id:
                revisions.add(revision_id)
        return grouped

    def live_records(self, conv_id: str | None = None) -> list[MarketplaceListing]:
        """The live direct listings ``live_revisions`` reads, one row per item and marketplace."""
        query = select(MarketplaceListing).where(*_LIVE)
        if conv_id:
            query = query.where(MarketplaceListing.conversation_id == conv_id)
        return list(self.db.scalars(query).all())

    def listing_urls(self, conv_id: str | None = None) -> dict[str, dict[str, str]]:
        """Each item's direct listing links by marketplace, for every item or one."""
        query = self.db.query(MarketplaceListing.conversation_id, MarketplaceListing.marketplace,
                              MarketplaceListing.listing_url).filter(MarketplaceListing.listing_url.isnot(None))
        if conv_id:
            query = query.filter(MarketplaceListing.conversation_id == conv_id)
        grouped: dict[str, dict[str, str]] = {}
        for conversation_id, marketplace, url in query.all():
            grouped.setdefault(conversation_id, {})[marketplace] = cast(str, url)
        return grouped

    def unsettled(self) -> list[MarketplaceListing]:
        """Records whose last action is still running or unconfirmed, on every item."""
        # _read_state presents these historical rows as unknown. A saved job lets Chrome recover the link.
        missing_depop_link = ((MarketplaceListing.marketplace == "depop") & (MarketplaceListing.state == "published")
                              & MarketplaceListing.job_id.isnot(None)
                              & (MarketplaceListing.listing_url.is_(None) | (MarketplaceListing.listing_url == "")))
        return (self.db.query(MarketplaceListing).filter(MarketplaceListing.state.in_(UNSETTLED_STATES) | missing_depop_link)
                .order_by(MarketplaceListing.updated_at.asc()).all())

    def job_ids(self, conv_id: str) -> set[str]:
        rows = self.db.query(MarketplaceListing.job_id).filter(
            MarketplaceListing.conversation_id == conv_id, MarketplaceListing.job_id.isnot(None))
        return {cast(str, job_id) for (job_id,) in rows}

    def delete_for_conversation(self, conv_id: str) -> None:
        self.db.query(MarketplaceListing).filter(MarketplaceListing.conversation_id == conv_id).delete(synchronize_session=False)
