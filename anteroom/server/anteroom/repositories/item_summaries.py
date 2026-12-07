"""The few fields a timed pass reads for every live item, instead of whole rows.

The hosted worker's promotion and auto-relist passes look at every live item
every few minutes. Whole items carry the seller's notes, and whole listing
records carry marketplace answers and photo lists, none of which deciding
whether an item is live, how long it has been listed or what it costs needs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.note_fields import SUMMARY_NOTE_KEYS, note_fields


@dataclass(frozen=True)
class ItemSummary:
    """An item without its whole notes: only the keys listing links and listed dates read."""

    id: str
    title: str | None
    status: str | None
    notes: str | None


def summary_columns(db: Session, keys: tuple[str, ...] = SUMMARY_NOTE_KEYS) -> tuple:
    """The columns of an ``ItemSummary``, in order."""
    return (Conversation.id, Conversation.title, Conversation.status,
            note_fields(Conversation.notes, db.get_bind(), keys))


def item_summaries(db: Session, *criteria, keys: tuple[str, ...] = SUMMARY_NOTE_KEYS) -> list[ItemSummary]:
    return [ItemSummary(*row) for row in db.execute(select(*summary_columns(db, keys)).where(*criteria))]


class ListingDates(NamedTuple):
    """What a listed date reads from a ``marketplace_listings`` record."""

    conversation_id: str
    marketplace: str
    state: str
    created_at: datetime | None


def listing_dates(db: Session, marketplace: str, conv_ids=None) -> dict[str, list[ListingDates]]:
    """Each item's records on ``marketplace``, by item: the items in ``conv_ids``, or every item."""
    query = select(
        MarketplaceListing.conversation_id, MarketplaceListing.marketplace, MarketplaceListing.state,
        MarketplaceListing.created_at,
    ).where(MarketplaceListing.marketplace == marketplace)
    if conv_ids is not None:
        query = query.where(MarketplaceListing.conversation_id.in_(conv_ids))
    grouped: dict[str, list[ListingDates]] = {}
    for row in db.execute(query):
        grouped.setdefault(row.conversation_id, []).append(ListingDates(*row))
    return grouped
