"""When a listing actually went live.

Most items were listed through Vendoo or imported, so they have no
``marketplace_listings`` row. The rows that do exist were backfilled together,
and that ``created_at`` is not a listed date when an earlier one is on record.

The date is the earliest real one: the first successful publish, the date the
Vendoo job carried, then the item's own listed timestamp.
``marketplace_listings.created_at`` is used only when nothing earlier exists.
"""
from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from datetime import datetime
from itertools import batched
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from anteroom.database import json_value
from anteroom.models.job import Job, JobEvent
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.item_summaries import ListingDates
from anteroom.services.automation_prompt import MARKETPLACES
from anteroom.services.automation_schedule import as_utc
from anteroom.services.vendoo_import import VENDOO_MARKETPLACE_ALIASES, parse_notes

PUBLISH_ACTIONS = frozenset({"publish", "list"})
LIVE_STATES = frozenset({"published", "pending_review"})
_NOT_A_LISTING = frozenset({"fields_applied", "filling_fields", "queued", "automation", "imported"})
_NATIVE_PUBLISH_STEPS = {f"native_{market}_{action}": market for market in MARKETPLACES for action in PUBLISH_ACTIONS}
# The only parts of a native result event a publish date needs. Its payload
# also carries the marketplace's whole answer, kilobytes per event.
_PUBLISH_EVENT_KEYS = ("ok", "action", "state", "marketplace")


ListedRow = MarketplaceListing | ListingDates


class ListedIndex:
    """Earliest publish and import dates, batched once per item in a seller's pass.

    A hosted worker keeps one per seller across passes (``seller_catalog_cache``),
    so passes on other threads may load into it while one reads: loads take turns,
    and an item's dates are replaced whole, never changed in place.
    """

    def __init__(self) -> None:
        self.publishes: dict[str, dict[str, datetime]] = {}
        self.vendoo_jobs: dict[str, datetime] = {}
        self._loaded: set[str] = set()
        self._loading = threading.Lock()

    def load(self, db: Session, conversation_ids: Iterable[str]) -> None:
        wanted = set(conversation_ids)
        with self._loading:
            # Keep IN parameters bounded for large inventories on both databases.
            for ids in batched(wanted - self._loaded, 900):
                self._load_batch(db, ids)
                self._loaded.update(ids)

    def _load_batch(self, db: Session, ids: tuple[str, ...]) -> None:
        completed = Job.status == "completed"
        selected = Job.conversation_id.in_(ids)
        # On Postgres only the keys a publish date reads leave the database. The
        # Mac's SQLite file is read in-process, and it reads JSON true back as 1.
        narrow = db.get_bind().dialect.name == "postgresql"
        payload = [json_value(JobEvent.payload, key) for key in _PUBLISH_EVENT_KEYS] if narrow else [JobEvent.payload]
        events = db.query(Job.conversation_id, JobEvent.created_at, *payload).select_from(JobEvent).join(
            Job, (Job.id == JobEvent.job_id) & (Job.user_id == JobEvent.user_id),
        ).filter(selected, completed, JobEvent.event_type == "native_result")
        for conv_id, created_at, *values in events:
            found = _publish_event(dict(zip(_PUBLISH_EVENT_KEYS, values, strict=True)) if narrow else values[0], created_at)
            if found is not None:
                self._record_publish(conv_id, *found)

        # A job's snapshot is a whole listing. Read only the age inputs from
        # jobs that may represent a successful native publish or Vendoo listing.
        jobs = db.execute(
            select(
                Job.conversation_id,
                Job.status,
                Job.current_step,
                Job.vendoo_item_id,
                Job.created_at,
                Job.updated_at,
            ).where(
                selected, Job.created_at.is_not(None),
                or_(Job.status == "imported", Job.current_step == "imported",
                    completed & or_(Job.current_step.in_(_NATIVE_PUBLISH_STEPS), Job.current_step.startswith("vendoo"),
                                    Job.vendoo_item_id != "")),
            )
        )
        for job in jobs:
            found = _publish_step(job)
            if found is not None:
                self._record_publish(job.conversation_id, *found)
            if _is_vendoo_job(job) and job.created_at is not None:
                when = as_utc(job.created_at)
                if when is not None:
                    prev = self.vendoo_jobs.get(job.conversation_id)
                    self.vendoo_jobs[job.conversation_id] = when if prev is None or when < prev else prev

    def _record_publish(self, conv_id: str, when: datetime, market: str) -> None:
        dates = self.publishes.get(conv_id, {})
        self.publishes[conv_id] = {**dates, market: min(dates.get(market, when), when)}


def listed_markets(notes: dict, rows: Sequence[ListedRow]) -> set[str]:
    """Marketplaces with a live direct row or a Vendoo listing that is not sold."""
    direct = {row.marketplace for row in rows if row.state in LIVE_STATES}
    return direct | set(_vendoo_live(notes))


def resolve_listed_at(
    index: ListedIndex,
    conv: Any,
    rows: Sequence[ListedRow],
    wanted: set[str],
    *,
    notes: dict | None = None,
) -> tuple[datetime | None, str | None]:
    """``(when, source)`` for this item. ``source`` is what the preview shows."""
    if notes is None:
        notes = parse_notes(conv.notes)
    candidates: list[tuple[datetime, str]] = []
    for market, when in index.publishes.get(conv.id, {}).items():
        if not wanted or market in wanted:
            candidates.append((when, "publish_job"))
    note_times = _note_times(notes, wanted)
    vendoo_job = index.vendoo_jobs.get(conv.id)
    # An import job's own timestamp is the day it was copied in. Use it only
    # when Vendoo recorded no listed date at all. A date for some other
    # marketplace is not a listed date for the ones this rule names.
    if note_times and vendoo_job is not None:
        candidates.extend((when, "vendoo_job") for when in note_times)
    elif note_times:
        candidates.extend((when, "item_listed") for when in note_times)
    elif vendoo_job is not None and not _note_times(notes, set()):
        candidates.append((vendoo_job, "vendoo_job"))
    row_when = _row_created(rows, wanted)
    if row_when is not None and not any(when < row_when for when, _source in candidates):
        candidates.append((row_when, "marketplace_listing"))
    if not candidates:
        return None, None
    when, source = min(candidates, key=lambda item: item[0])
    return when, source


def _publish_event(payload: object, created_at: datetime | None) -> tuple[datetime, str] | None:
    if not isinstance(payload, dict) or created_at is None:
        return None
    action = str(payload.get("action") or "")
    state = str(payload.get("state") or "")
    market = _market(str(payload.get("marketplace") or ""))
    if payload.get("ok") is not True or action not in PUBLISH_ACTIONS or state not in LIVE_STATES or not market:
        return None
    return as_utc(created_at), market


def _publish_step(job: Any) -> tuple[datetime, str] | None:
    if job.status != "completed" or job.created_at is None:
        return None
    market = _NATIVE_PUBLISH_STEPS.get(job.current_step or "")
    if market is None:
        return None
    when = as_utc(job.updated_at or job.created_at)
    if when is None:
        return None
    return when, market


def _is_vendoo_job(job: Any) -> bool:
    """An import or a finished Vendoo send. Filling fields only saves a draft."""
    step = str(job.current_step or "")
    if step == "automation":
        return False
    if job.status == "imported" or step == "imported":
        return True
    if job.status != "completed":
        return False
    if step.startswith("vendoo"):
        return True
    return bool(job.vendoo_item_id) and step not in _NOT_A_LISTING


def _vendoo_live(notes: dict) -> list[str]:
    dates = notes.get("vendooDates")
    if not isinstance(dates, dict):
        dates = {}
    sold = dates.get("soldByMarketplace")
    if not isinstance(sold, dict):
        sold = {}
    sold_names = {_market(str(name)) for name in sold if sold.get(name)}
    raw = notes.get("vendooMarketplaces")
    if not isinstance(raw, list):
        raw = []
    live = []
    for name in raw:
        market = _market(str(name))
        if market and market not in sold_names and market not in live:
            live.append(market)
    return live


def _note_times(notes: dict, wanted: set[str]) -> list[datetime]:
    dates = notes.get("vendooDates")
    if not isinstance(dates, dict):
        dates = {}
    listed_by = dates.get("listedByMarketplace")
    if not isinstance(listed_by, dict):
        listed_by = {}
    sold = dates.get("soldByMarketplace")
    if not isinstance(sold, dict):
        sold = {}
    sold_names = {_market(str(name)) for name in sold if sold.get(name)}
    live = set(_vendoo_live(notes))
    stamps = []
    for name, raw in listed_by.items():
        market = _market(str(name))
        if not market or market in sold_names:
            continue
        if live and market not in live:
            continue
        if wanted and market not in wanted:
            continue
        parsed = _parse(raw)
        if parsed is not None:
            stamps.append(parsed)
    if stamps:
        return stamps
    if wanted and live and not (wanted & live):
        return []
    parsed = _parse(dates.get("listed"))
    return [parsed] if parsed is not None else []


def _row_created(rows: Sequence[ListedRow], wanted: set[str]) -> datetime | None:
    stamps = [
        as_utc(row.created_at)
        for row in rows
        if row.state in LIVE_STATES and row.created_at is not None and (not wanted or row.marketplace in wanted)
    ]
    return min(stamps) if stamps else None


def _market(name: str) -> str:
    cleaned = name.strip()
    return str(VENDOO_MARKETPLACE_ALIASES.get(cleaned, cleaned)).lower()


def _parse(value) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return as_utc(parsed)
