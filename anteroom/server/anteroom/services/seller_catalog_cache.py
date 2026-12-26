"""A worker's copy of what timed passes read about a seller's live catalog.

Promotion rounds, like checks and Auto-Relist read every live item, its
marketplace links and when it went live on each pass, every minute to every
half hour. That only changes when the seller's ``listings``, ``jobs`` or
``sales`` change feed advances, so on the hosted service each process keeps the
last read per seller and reads again only after one of those topics moves, or
after ``MAX_AGE_S`` in case a write announced nothing (#2780).

The Mac's own database has no change feed: every pass there reads fresh.
Values handed out are shared between passes and must not be changed.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime
from typing import Any, TypeVar, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.seller_change import TOPIC_BY_TABLE, SellerChange
from anteroom.repositories.item_summaries import ItemSummary, item_summaries
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.services.automation_age import ListedIndex

T = TypeVar("T")

# Writes to these topics can change a live item, its links, its sales or when it went live.
TOPICS = ("jobs", "listings", "sales")
# A write that announced nothing is read at most this late.
MAX_AGE_S = 3600.0
# A seller no pass asked about for this long is evicted from the LRU head.
IDLE_TTL_S = 1800.0
# Sellers whose catalog one process keeps at most; the least recently used goes first.
MAX_SELLERS = 32

Version = tuple[tuple[str, datetime], ...]
_UNSOLD = "unsold_items"


class SellerCatalog:
    """One seller's catalog reads, as of one ``seller_changes`` version."""

    def __init__(self, version: Version, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.version = version
        self.built_at = now
        self.last_accessed = now
        self.listed_index = ListedIndex()
        self._values: dict[str, Any] = {}
        self._lock = threading.Lock()

    def unsold_items(self, db: Session) -> tuple[list[ItemSummary], dict[str, dict]]:
        """Every item not sold, with what is known of its listings."""
        return self.remember(_UNSOLD, lambda: read_unsold_items(db, Conversation.status != "sold"))

    def known_listings(self) -> dict[str, dict] | None:
        """What is known of every unsold item's listings, if a pass already read it for this version."""
        with self._lock:
            found = self._values.get(_UNSOLD)
        return found[1] if found is not None else None

    def remember(self, name: str, build: Callable[[], T]) -> T:
        """``build()``'s result, read once for this version."""
        with self._lock:
            if name in self._values:
                return cast(T, self._values[name])
        value = build()
        with self._lock:
            return cast(T, self._values.setdefault(name, value))


def read_unsold_items(db: Session, criterion) -> tuple[list[ItemSummary], dict[str, dict]]:
    """Items matching ``criterion`` that are not sold, with ``marketplace_delist.listings_for`` of each."""
    from anteroom.services.marketplace_delist import listings_for

    convs = [conv for conv in item_summaries(db, criterion) if conv.status != "sold"]
    return convs, listings_for(db, convs, native=MarketplaceListingRepo(db).listing_urls_for(conv.id for conv in convs))


_catalogs: OrderedDict[tuple[str, str], SellerCatalog] = OrderedDict()
_lock = threading.Lock()


def _key(db: Session) -> tuple[str, str] | None:
    from anteroom.services.hosted_database import SellerDatabaseSession

    bind = db.get_bind()
    if bind.dialect.name != "postgresql" or not isinstance(db, SellerDatabaseSession):
        return None
    return (bind.engine.url.database or "", str(db.user_id))


def _writing_catalog(db: Session) -> bool:
    """Whether this session holds a catalog write the change feed has not announced yet."""
    if set(db.info.get("changed_topics") or ()) & set(TOPICS):
        return True
    return any(TOPIC_BY_TABLE.get(getattr(getattr(obj, "__table__", None), "name", "")) in TOPICS
               for obj in (*db.new, *db.dirty, *db.deleted))


def _version(db: Session) -> Version:
    rows = db.execute(
        select(SellerChange.topic, SellerChange.changed_at)
        .where(SellerChange.topic.in_(TOPICS))
        .order_by(SellerChange.topic)
    )
    return tuple((str(topic), changed_at) for topic, changed_at in rows)


def current(db: Session) -> SellerCatalog | None:
    """This seller's cached catalog reads, or None when this database is read fresh every pass."""
    key = _key(db)
    if key is None or _writing_catalog(db):
        return None
    version = _version(db)
    now = time.monotonic()
    with _lock:
        # Least recently used first: drop sellers idle past IDLE_TTL_S or past MAX_AGE_S at the head.
        while _catalogs:
            oldest = next(iter(_catalogs.values()))
            if now - oldest.last_accessed >= IDLE_TTL_S or now - oldest.built_at >= MAX_AGE_S:
                _catalogs.popitem(last=False)
            else:
                break
        catalog = _catalogs.get(key)
        if catalog is None or catalog.version != version or now - catalog.built_at >= MAX_AGE_S:
            catalog = _catalogs[key] = SellerCatalog(version, now=now)
        else:
            catalog.last_accessed = now
        _catalogs.move_to_end(key)
        while len(_catalogs) > MAX_SELLERS:
            _catalogs.popitem(last=False)
        return catalog


def listed_index(db: Session) -> ListedIndex:
    """The seller's shared listed-date index on the hosted service, or a fresh one."""
    catalog = current(db)
    return catalog.listed_index if catalog is not None else ListedIndex()


def reset() -> None:
    """Forget every seller's catalog (tests)."""
    with _lock:
        _catalogs.clear()
