"""Read and write an item's direct marketplace listing records."""
from __future__ import annotations

from datetime import UTC, datetime
from collections.abc import Collection, Mapping
from typing import Any, cast

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from anteroom.domain.marketplaces import ListingState, MarketplaceListingRecord
from anteroom.models.marketplace_connection import MarketplaceConnection
from anteroom.models.marketplace_listing import (
    FIELDS,
    LIVE_STATES,
    NON_FAILURE_WARNING_CODES,
    UNSETTLED_STATES,
    MarketplaceListing,
)

_WRITE_ONLY_FIELDS = frozenset({"last_shared_at", "last_activity_at"})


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


def as_dict(row: MarketplaceListing | None) -> dict[str, Any]:
    """The record as services and the API see it: set fields only, times in ISO form."""
    if row is None:
        return {}
    out: dict[str, Any] = {}
    for name in FIELDS:
        value = getattr(row, name)
        if value is None:
            continue
        if isinstance(value, datetime):
            value = (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
        out[name] = value
    state = _read_state(row.marketplace, row.state, row.listing_url)
    if state != row.state:
        out.update(state=cast(ListingState, state), error_code="uncertain",
                   error="Anteroom has no product link for this action. Check result before trying again.")
    return out


_ACTIVE_STATES = frozenset((*LIVE_STATES, *UNSETTLED_STATES))


class ActiveListingConflictError(ValueError):
    """Writing an active listing state for one connection while another connection holds an active row."""


def _active_rank():
    return case(
        (MarketplaceListing.state.in_(LIVE_STATES), 2),
        (MarketplaceListing.state.in_(UNSETTLED_STATES), 1),
        else_=0,
    )


class MarketplaceListingRepo:
    def __init__(self, db: Session):
        self.db = db

    def row(
        self,
        conv_id: str,
        marketplace: str,
        *,
        connection_id: str | None = None,
        job_id: str | None = None,
    ) -> MarketplaceListing | None:
        query = self.db.query(MarketplaceListing).filter(
            MarketplaceListing.conversation_id == conv_id,
            MarketplaceListing.marketplace == marketplace,
        )
        if job_id is not None:
            query = query.filter(MarketplaceListing.job_id == job_id)
        if connection_id is not None:
            query = query.filter(MarketplaceListing.connection_id == connection_id)
        if job_id is None and connection_id is None:
            query = query.order_by(_active_rank().desc(), MarketplaceListing.updated_at.desc())
        else:
            query = query.order_by(MarketplaceListing.updated_at.desc())
        return query.populate_existing().first()

    def get(
        self,
        conv_id: str,
        marketplace: str,
        *,
        connection_id: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        return as_dict(self.row(conv_id, marketplace, connection_id=connection_id, job_id=job_id))

    def for_conversation(self, conv_id: str) -> dict[str, dict[str, Any]]:
        rows = (self.db.query(MarketplaceListing).filter(MarketplaceListing.conversation_id == conv_id)
                .order_by(_active_rank().asc(), MarketplaceListing.updated_at.asc())
                .populate_existing().all())
        return {row.marketplace: as_dict(row) for row in rows}

    def listing_urls_for(self, conv_ids) -> dict[str, dict[str, dict]]:
        """``for_conversations`` with only each record's ``listing_url``, all that reading an item's live links needs.

        The whole records carry marketplace answers, photo lists and stock
        reads; timed passes over every live item read only the link.
        """
        ids = set(conv_ids)
        if not ids:
            return {}
        rows = self.db.execute(
            select(MarketplaceListing.conversation_id, MarketplaceListing.marketplace, MarketplaceListing.listing_url)
            .where(MarketplaceListing.conversation_id.in_(ids))
            .order_by(_active_rank().asc(), MarketplaceListing.updated_at.asc()))
        grouped: dict[str, dict[str, dict]] = {}
        for conv_id, marketplace, listing_url in rows:
            grouped.setdefault(conv_id, {})[marketplace] = {} if listing_url is None else {"listing_url": listing_url}
        return grouped

    def stock_records_for(self, conv_ids) -> dict[str, dict[str, dict]]:
        """``for_conversations`` with only the fields sale stock and delist checks read.

        Skips heavy marketplace payloads (``ebay_images``, photo IDs, variant offers,
        error fields) that stock checks and post-sale follow-up never read.
        """
        ids = set(conv_ids)
        if not ids:
            return {}
        rows = self.db.execute(
            select(
                MarketplaceListing.conversation_id,
                MarketplaceListing.marketplace,
                MarketplaceListing.listing_id,
                MarketplaceListing.listing_url,
                MarketplaceListing.listed_at,
                MarketplaceListing.revision_id,
                MarketplaceListing.inventory_observation,
            )
            .where(MarketplaceListing.conversation_id.in_(ids))
            .order_by(_active_rank().asc(), MarketplaceListing.updated_at.asc())
        )
        grouped: dict[str, dict[str, dict]] = {}
        for conv_id, marketplace, listing_id, listing_url, listed_at, revision_id, observation in rows:
            record: dict = {}
            if listing_id is not None:
                record["listing_id"] = listing_id
            if listing_url is not None:
                record["listing_url"] = listing_url
            if listed_at is not None:
                record["listed_at"] = (listed_at if listed_at.tzinfo else listed_at.replace(tzinfo=UTC)).isoformat()
            if revision_id is not None:
                record["revision_id"] = revision_id
            if observation is not None:
                record["inventory_observation"] = observation
            grouped.setdefault(conv_id, {})[marketplace] = record
        return grouped

    def for_conversations(self, conv_ids) -> dict[str, dict[str, dict[str, Any]]]:
        ids = set(conv_ids)
        if not ids:
            return {}
        rows = (self.db.query(MarketplaceListing)
                .filter(MarketplaceListing.conversation_id.in_(ids))
                .order_by(_active_rank().asc(), MarketplaceListing.updated_at.asc())
                .populate_existing().all())
        grouped: dict[str, dict[str, dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row.conversation_id, {})[row.marketplace] = as_dict(row)
        return grouped

    def save(
        self,
        conv_id: str,
        marketplace: str,
        values: MarketplaceListingRecord | Mapping[str, Any],
        *,
        replace: bool = False,
        connection_id: str | None = None,
        job_id: str | None = None,
        resolve_active_connection: bool = True,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Write ``values`` onto the record, creating it. ``replace`` clears every field not named."""
        unknown = set(values) - set(FIELDS) - _WRITE_ONLY_FIELDS
        if unknown:
            raise KeyError(f"Unknown marketplace listing fields: {sorted(unknown)}")
        row = self.row(conv_id, marketplace, job_id=job_id) if job_id is not None else None
        target_conn = connection_id if connection_id is not None else values.get("connection_id")
        if row is not None:
            if target_conn is None:
                target_conn = row.connection_id
        else:
            if target_conn is None and resolve_active_connection and marketplace in {"ebay", "etsy"}:
                active = self.db.scalars(
                    select(MarketplaceConnection.id)
                    .where(
                        MarketplaceConnection.marketplace == marketplace,
                        MarketplaceConnection.status == "active",
                    )
                    .order_by(MarketplaceConnection.connected_at.desc())
                ).first()
                target_conn = active
            if target_conn is not None:
                row = self.row(conv_id, marketplace, connection_id=target_conn)
            if row is None:
                candidate = self.row(conv_id, marketplace)
                if candidate is not None and (target_conn is None or candidate.connection_id in (None, target_conn)):
                    row = candidate
        next_state = (
            (values.get("state") or "not_saved")
            if (replace or "state" in values or row is None)
            else row.state
        )
        if next_state in _ACTIVE_STATES:
            conflict_query = self.db.query(MarketplaceListing).filter(
                MarketplaceListing.conversation_id == conv_id,
                MarketplaceListing.marketplace == marketplace,
                MarketplaceListing.state.in_(_ACTIVE_STATES),
            )
            if row is not None and row.id is not None:
                conflict_query = conflict_query.filter(MarketplaceListing.id != row.id)
            if conflict_query.first() is not None:
                raise ActiveListingConflictError(
                    f"This item is still active on {marketplace} under your previously connected account. "
                    "End or resolve that listing before listing it on a different account."
                )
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
        if commit:
            self.db.commit()
        else:
            self.db.flush()
        return as_dict(row)

    def summaries(self, conv_ids: str | Collection[str] | None = None) -> dict[str, dict[str, dict]]:
        """Each item's direct listing per marketplace, as the inventory table shows it.

        One small query over every record (or only the items named): its state,
        live link, whether the last action failed, how many fields the
        marketplace sent back, the live listing's price and quantity when they
        are known, and when Anteroom listed it.
        """
        grouped, _live_revs = self.summaries_and_live_revisions(conv_ids)
        return grouped

    def summaries_and_live_revisions(
        self, conv_ids: str | Collection[str] | None = None,
    ) -> tuple[dict[str, dict[str, dict]], dict[str, set[str]]]:
        """``summaries`` plus ``live_revisions`` in one query over ``marketplace_listings``."""
        query = select(MarketplaceListing.conversation_id, MarketplaceListing.marketplace,
                       MarketplaceListing.state, MarketplaceListing.listing_url,
                       MarketplaceListing.error, MarketplaceListing.error_code,
                       MarketplaceListing.error_fields, MarketplaceListing.listed_price,
                       MarketplaceListing.listed_quantity, MarketplaceListing.listed_at,
                       MarketplaceListing.listing_id,
                       MarketplaceListing.inventory_observation,
                       MarketplaceListing.revision_id).order_by(
                           _active_rank().asc(), MarketplaceListing.updated_at.asc(),
                       )
        if isinstance(conv_ids, str):
            query = query.where(MarketplaceListing.conversation_id == conv_ids)
        elif conv_ids is not None:
            query = query.where(MarketplaceListing.conversation_id.in_(list(conv_ids)))
        grouped: dict[str, dict[str, dict]] = {}
        live_revs: dict[str, set[str]] = {}
        for (conversation_id, marketplace, state, url, error, error_code, fields, price, quantity, listed_at,
             listing_id, observation, revision_id) in self.db.execute(query):
            effective_state = _read_state(marketplace, state, url)
            warning_only = state in LIVE_STATES and error_code in NON_FAILURE_WARNING_CODES
            record = grouped.setdefault(conversation_id, {})[marketplace] = {
                "state": effective_state,
                "listing_url": url,
                "failed": (bool(error) and not warning_only) or effective_state != state,
                "fields": len(fields) if isinstance(fields, list) else 0,
                "price": price,
                "quantity": quantity,
                "listed_at": (listed_at if listed_at.tzinfo else listed_at.replace(tzinfo=UTC)).isoformat()
                if listed_at else None,
            }
            if state in LIVE_STATES and observed_inactive(observation, listing_id):
                # Only set when true: the contract's default is False.
                record["inactive"] = True
            if state in LIVE_STATES and (marketplace != "depop" or state != "published" or (url is not None and url != "")):
                revisions = live_revs.setdefault(conversation_id, set())
                if revision_id:
                    revisions.add(revision_id)
        return grouped, live_revs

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

    def live_records(self, conv_id: str | None = None, *, conv_ids: set[str] | list[str] | None = None) -> list[MarketplaceListing]:
        """The live direct listings ``live_revisions`` reads, one row per item and marketplace."""
        query = select(MarketplaceListing).where(*_LIVE)
        if conv_id:
            query = query.where(MarketplaceListing.conversation_id == conv_id)
        elif conv_ids is not None:
            if not conv_ids:
                return []
            query = query.where(MarketplaceListing.conversation_id.in_(conv_ids))
        return list(self.db.scalars(query).all())

    def listing_urls(self, conv_id: str | None = None) -> dict[str, dict[str, str]]:
        """Each item's direct listing links by marketplace, for every item or one."""
        query = self.db.query(MarketplaceListing.conversation_id, MarketplaceListing.marketplace,
                              MarketplaceListing.listing_url).filter(MarketplaceListing.listing_url.isnot(None))
        if conv_id:
            query = query.filter(MarketplaceListing.conversation_id == conv_id)
        query = query.order_by(_active_rank().asc(), MarketplaceListing.updated_at.asc())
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
