"""Share expensive seller reads across tabs, validated against committed changes."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
from time import monotonic, perf_counter
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from pydantic import TypeAdapter
from sqlalchemy import event, select
from sqlalchemy.exc import SQLAlchemyError

from anteroom.models.seller_change import SellerChange
from anteroom.models.background_task import BackgroundTask
from anteroom.services.background_tasks import ACTIVE
from anteroom.services.error_alerts import note_cause
from anteroom.services.request_timing import note
from anteroom.services.service_context import current
from anteroom.version import app_version as _app_version


# The topics each snapshot reads; a change to any other topic keeps it.
# Snapshots not named here keep the complete feed. Every build also depends
# on worker-owned busy membership, which can change outside the ORM feed.
_SIDEBAR_TOPICS = {
    'inventory': ('automations', 'listings', 'photos', 'settings', 'sales'),
    # Sales, stock and listings, and the seller's delist setting: a photo or
    # a job's progress cannot change which sold items are still listed.
    'still_listed': ('listings', 'sales', 'settings'),
    # New marketplace sales alert feed: listings and sales only.
    'marketplace_sales': ('listings', 'sales'),
    # Today and Needs attention: failed sends, sessions, approvals, goals,
    # promotion counts, and the photos similar-item checks compare.
    'home': ('automations', 'promotions', 'jobs', 'listings', 'photos', 'sales', 'settings'),
    # Needs Attention alone, read by the iPhone badge; same inputs as Today.
    'attention': ('automations', 'promotions', 'jobs', 'listings', 'photos', 'sales', 'settings'),
    # Analytics, the sales overview and the sales ledger read items, sales and
    # the seller's preferences; photos and jobs never change them.
    'analytics': ('listings', 'sales', 'settings'),
    'overview': ('listings', 'sales', 'settings'),
    'ledger': ('listings', 'sales', 'settings'),
    'profit': ('listings', 'sales', 'settings'),
    'tax': ('listings', 'sales', 'settings'),
}

# The shortest time between two builds of one seller's snapshot. A burst of
# changes (a 50-photo upload commits one after another) moves the version
# with every commit, and each open screen asks again; without this every
# request would rebuild the whole shop. A request that finds its snapshot
# out of date inside the interval waits for the next build, holding no
# connection, so no answer is older than the request and the change after
# the last one is always built.
REBUILD_SECONDS = {'inventory': 5.0, 'marketplace_sales': 5.0, 'still_listed': 15.0, 'home': 15.0,
                   'attention': 15.0, 'analytics': 15.0, 'overview': 15.0, 'ledger': 15.0, 'tax': 15.0}

# Snapshots not read for this long are swept from the LRU head so idle sellers'
# payloads are freed from RAM instead of staying pinned until 128 newer keys arrive.
IDLE_TTL_SECONDS = 600.0


def family(name: str) -> str:
    """A snapshot's kind: ``home:UTC`` and ``home:America/Chicago`` are both ``home``."""
    return name.partition(':')[0]


def _version(context, name):
    from anteroom.database import engine

    if engine.dialect.name != 'postgresql':
        raise HTTPException(503, 'The cloud database is not configured')
    with context.session_factory() as db:
        return seller_changes(db, _SIDEBAR_TOPICS.get(family(name)))


def seller_changes(db, topics: tuple[str, ...] | None = None):
    """When each of ``topics`` (every topic for None) last changed, and which items have work running."""
    from sqlalchemy import cast, literal, union_all

    change_rows = select(
        literal("change").label("kind"),
        SellerChange.topic.label("key"),
        SellerChange.changed_at.label("at"),
        cast(literal(None), SellerChange.topic.type).label("item"),
    )
    if topics is not None:
        change_rows = change_rows.where(SellerChange.topic.in_(topics))
    # Trusted worker SQL can change durable task state without publishing
    # a feed row. Busy membership must still invalidate suggestions. Lease
    # timestamps and queued -> running do not change that membership.
    busy_rows = select(
        literal("busy").label("kind"),
        cast(literal(None), SellerChange.topic.type).label("key"),
        cast(literal(None), SellerChange.changed_at.type).label("at"),
        BackgroundTask.conversation_id.label("item"),
    ).where(
        BackgroundTask.status.in_(ACTIVE), BackgroundTask.conversation_id.isnot(None),
    ).distinct()
    combined = union_all(change_rows, busy_rows)
    changes: list[tuple[Any, Any]] = []
    busy: list[str] = []
    for kind, key, changed_at, item in db.execute(combined):
        if kind == "change":
            changes.append((key, changed_at))
        elif item is not None:
            busy.append(item)
    changes.sort(key=lambda row: row[0])
    busy.sort()
    return tuple(changes), tuple(busy)


# The seller, topics and version a snapshot build started from. Reads inside
# the build that keep their own cache use it instead of asking again.
_build_version: ContextVar[tuple[str, tuple[str, ...] | None, Any] | None] = ContextVar(
    'snapshot_build_version', default=None)


def build_changes(seller_id: str, topics: tuple[str, ...]):
    """``seller_changes(db, topics)`` as this snapshot build saw it; None outside a build that covers ``topics``."""
    known = _build_version.get()
    if known is None or known[0] != seller_id or (known[1] is not None and not set(topics) <= set(known[1])):
        return None
    changes, busy = known[2]
    return tuple(change for change in changes if change[0] in topics), busy


# Diagnostics only: where a slow read spent its time. Every value is a count,
# a millisecond total or a bucket bound, never a seller, listing or query.
_build_phases: ContextVar[dict[str, Any] | None] = ContextVar('snapshot_build_phases', default=None)
_ROW_BUCKETS = (0, 10, 100, 1_000, 10_000)


def _ms(seconds: float) -> int:
    return round(max(0.0, seconds) * 1000)


def _rows_at_most(result) -> int:
    """A coarse size for list results: the smallest bucket bound that holds it."""
    if not isinstance(result, list):
        return 0
    return next((bound for bound in _ROW_BUCKETS if len(result) <= bound), _ROW_BUCKETS[-1] + 1)


def _pool_use() -> str:
    """Checked-out connections over the base pool size, read without a query.

    More checked out than the size means overflow connections are in use.
    """
    from anteroom.database import engine

    pool = engine.pool
    checked_out, size = getattr(pool, 'checkedout', None), getattr(pool, 'size', None)
    return f'{checked_out()}/{size()}' if callable(checked_out) and callable(size) else '0/0'


async def _in_thread(function, *args):
    """Run ``function`` on the loop's thread pool; also report queued and run seconds."""
    submitted = perf_counter()
    started: list[float] = []

    def run():
        started.append(perf_counter())
        return function(*args)

    result = await asyncio.to_thread(run)
    return result, started[0] - submitted, perf_counter() - started[0]


# Fixed names only: never SQL text, parameters, seller IDs or row contents.
INVENTORY_STEPS = ('analytics', 'reconcile', 'conversations', 'covers', 'listings',
                   'direct', 'unsent', 'prices', 'assemble')


@contextmanager
def snapshot_step(db, name: str):
    """Elapsed wall time and ORM call count, not server SQL execution time.

    The observer belongs to this session and step only. It observes ORM
    execution attempts (including failed ones), not driver round trips or
    autoflush statements. No additional queries or connections are acquired.
    """
    phases = _build_phases.get()
    if phases is None or name not in INVENTORY_STEPS:
        yield
        return
    calls = 0

    def executed(_state):
        nonlocal calls
        calls = min(calls + 1, 10000)

    event.listen(db, 'do_orm_execute', executed)
    started = perf_counter()
    try:
        yield
    finally:
        event.remove(db, 'do_orm_execute', executed)
        phases[f'step_{name}_ms'] = min(_ms(perf_counter() - started), 600000)
        phases[f'step_{name}_orm_calls'] = calls


def _watch(db, phases: dict[str, Any]) -> None:
    """Count the build's commits and stamp when its last transaction ended."""
    phases['commits'] = 0

    @event.listens_for(db, 'after_commit')
    def committed(_session):
        phases['commits'] += 1

    @event.listens_for(db, 'after_transaction_end')
    def ended(_session, transaction):
        if transaction.parent is None:
            phases['db_end'] = perf_counter()


def _load(context, read):
    phases = _build_phases.get()
    if phases is None:
        phases = {}
    started = perf_counter()
    context.settings.read()
    with context.session_factory() as db:
        _watch(db, phases)
        # Begin now so connection waits are not counted as query time.
        db.connection()
        connected = perf_counter()
        result = read(db)
    finished = perf_counter()
    # A read that releases its connection early, then assembles the response
    # in Python, splits here: database work before, CPU work after.
    db_end = min(phases.pop('db_end', finished), finished)
    phases.update(connect=connected - started, db=db_end - connected, assemble=finished - db_end)
    return result


_TYPE_ADAPTERS: dict[Any, TypeAdapter[Any]] = {}


def _snapshot_etag(seller_id: str, name: str, version: Any, payload: bytes) -> str:
    payload_hash = hashlib.sha256(payload).hexdigest()[:24]
    raw = f'{_app_version()}:{seller_id}:{name}:{version!r}:{payload_hash}'.encode()
    return f'"{hashlib.sha256(raw).hexdigest()[:24]}"'


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag.strip()
    if target.startswith('W/'):
        target = target[2:].strip()
    for candidate in if_none_match.split(','):
        tag = candidate.strip()
        if tag == '*':
            return True
        if tag.startswith('W/'):
            tag = tag[2:].strip()
        if tag == target:
            return True
    return False


def _serialize_snapshot(result: Any, response_model: Any = None) -> bytes:
    if response_model is not None:
        adapter = _TYPE_ADAPTERS.get(response_model)
        if adapter is None:
            adapter = TypeAdapter(response_model)
            _TYPE_ADAPTERS[response_model] = adapter
        return adapter.dump_json(adapter.validate_python(result))
    return json.dumps(jsonable_encoder(result), separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def _note_fast_hit(
    name: str,
    *,
    check_seconds: float,
    queue_seconds: float,
    pool_start: str,
    **extra: Any,
) -> None:
    kind = family(name)
    note(
        snapshot=kind,
        checks=1,
        waits=0,
        stale_peers=0,
        builds=0,
        uncached=0,
        held=0,
        check_ms=_ms(check_seconds),
        queue_ms=_ms(queue_seconds),
        wait_ms=0,
        held_ms=0,
        **{f'build_{phase}_ms': 0 for phase in ('total', 'queue', 'connect', 'db', 'assemble', 'recheck')},
        build_commits=0,
        rows_le=0,
        pool_start=pool_start,
        pool_end=_pool_use(),
        **({f'inv_{step}_{metric}': 0
            for step in INVENTORY_STEPS for metric in ('ms', 'orm_calls')} if name == 'inventory' else {}),
        **extra,
    )


class SellerReadSnapshots:
    def __init__(self):
        # (snapshot_version, result, built_at, last_accessed); built_at governs
        # refresh_seconds while last_accessed governs idle LRU head eviction.
        self.completed: OrderedDict[tuple[str, str], tuple[Any, Any, float, float]] = OrderedDict()
        self.serialized: OrderedDict[tuple[str, str], tuple[Any, str, bytes, float]] = OrderedDict()
        self.pending: dict[tuple[str, str], asyncio.Task] = {}
        # When each seller's snapshot last started a build, cached or not.
        self.built: OrderedDict[tuple[str, str], float] = OrderedDict()

    def _evict_idle(self, now: float) -> None:
        while self.completed:
            evicted_key, entry = next(iter(self.completed.items()))
            if now - entry[3] < IDLE_TTL_SECONDS:
                break
            self.completed.popitem(last=False)
            self.serialized.pop(evicted_key, None)

    async def read_response(
        self,
        request: Request,
        name: str,
        load: Callable,
        *,
        refresh_seconds: float | None = None,
        response_model: Any = None,
    ) -> Response:
        """Serve a cached snapshot with ETag/304 revalidation and cached JSON bytes."""
        context = current()
        if context is None:
            raise HTTPException(401, 'A verified seller session is required')
        key = context.seller_id, name
        if_none_match = request.headers.get('if-none-match')

        # Fast path: only probe version before read() when we already have a
        # live, serialized snapshot tied to the current `completed` entry.
        # Cold reads (or after `completed.clear()`) go straight to `self.read()`
        # so they never issue an extra `_version` query or bypass a rebuild.
        now = monotonic()
        self._evict_idle(now)
        completed = self.completed.get(key)
        encoded = self.serialized.get(key)
        if (
            completed is not None
            and encoded is not None
            and encoded[0] == completed[0]
            and encoded[3] == completed[2]
            and (refresh_seconds is None or now - encoded[3] < refresh_seconds)
        ):
            pool_start = _pool_use()
            try:
                version, queued, ran = await _in_thread(_version, context, name)
            except SQLAlchemyError as exc:
                note_cause(exc)
                raise HTTPException(503, 'Cloud data is temporarily unavailable', headers={
                    'Retry-After': '5', 'X-Anteroom-Reason': 'database_unavailable'}) from None
            if version == encoded[0]:
                etag = encoded[1]
                headers = {'ETag': etag, 'Cache-Control': 'no-store', 'Vary': 'Accept-Encoding, Authorization'}
                hit_now = monotonic()
                current_completed = self.completed.get(key)
                if current_completed is not None:
                    self.completed[key] = (
                        current_completed[0],
                        current_completed[1],
                        current_completed[2],
                        hit_now,
                    )
                    self.completed.move_to_end(key)
                if key in self.serialized:
                    self.serialized.move_to_end(key)
                if if_none_match and _etag_matches(if_none_match, etag):
                    _note_fast_hit(name, check_seconds=ran, queue_seconds=queued, pool_start=pool_start, etag_304=1)
                    return Response(status_code=304, headers=headers)
                _note_fast_hit(name, check_seconds=ran, queue_seconds=queued, pool_start=pool_start, json_cache_hit=1)
                return Response(content=encoded[2], media_type='application/json', headers=headers)

        result = await self.read(name, load, refresh_seconds=refresh_seconds)
        payload = _serialize_snapshot(result, response_model=response_model)
        completed = self.completed.get(key)
        if completed is not None:
            cached_version, _cached_result, cached_ts, _last_accessed = completed
            etag = _snapshot_etag(context.seller_id, name, cached_version, payload)
            self.serialized[key] = (cached_version, etag, payload, cached_ts)
            self.serialized.move_to_end(key)
            while len(self.serialized) > 128:
                self.serialized.popitem(last=False)
        else:
            etag = _snapshot_etag(context.seller_id, name, None, payload)
        headers = {'ETag': etag, 'Cache-Control': 'no-store', 'Vary': 'Accept-Encoding, Authorization'}
        if if_none_match and _etag_matches(if_none_match, etag):
            note(snapshot=family(name), etag_304=1)
            return Response(status_code=304, headers=headers)
        return Response(content=payload, media_type='application/json', headers=headers)

    async def read(self, name: str, load: Callable, *, refresh_seconds: float | None = None):
        requested_at = perf_counter()
        context = current()
        if context is None:
            raise HTTPException(401, 'A verified seller session is required')
        key = context.seller_id, name
        # Per request: how often it checked the version, waited on another
        # request's build or built itself, and the last build it depended on.
        timing = dict.fromkeys(('checks', 'waits', 'stale_peers', 'builds', 'uncached', 'held'), 0)
        seconds = dict.fromkeys(('check', 'queue', 'wait', 'held'), 0.0)
        kind = family(name)
        interval = REBUILD_SECONDS.get(kind, 0.0)
        last_build: dict[str, Any] = {}
        pool_start = _pool_use()

        def report():
            # The kind only: a name can carry the seller's own search text.
            note(snapshot=kind, **timing, check_ms=_ms(seconds['check']), queue_ms=_ms(seconds['queue']),
                 wait_ms=_ms(seconds['wait']), held_ms=_ms(seconds['held']),
                 **{f'build_{phase}_ms': _ms(last_build.get(phase, 0.0))
                    for phase in ('total', 'queue', 'connect', 'db', 'assemble', 'recheck')},
                 build_commits=last_build.get('commits', 0), rows_le=last_build.get('rows_le', 0),
                 pool_start=pool_start, pool_end=_pool_use(),
                 **({f'inv_{step}_{metric}': last_build.get(f'step_{step}_{metric}', 0)
                    for step in INVENTORY_STEPS for metric in ('ms', 'orm_calls')} if name == 'inventory' else {}))

        async def check():
            version, queued, ran = await _in_thread(_version, context, name)
            timing['checks'] += 1
            seconds['check'] += ran
            seconds['queue'] += queued
            return version

        try:
            while True:
                # Only a short change-vector query runs for each request. No
                # connection or worker thread is held while waiting on a peer.
                version = await check()
                now = monotonic()
                self._evict_idle(now)
                cached = self.completed.get(key)
                if (cached is not None and cached[0] == version
                        and (refresh_seconds is None or now - cached[2] < refresh_seconds)):
                    self.completed[key] = (cached[0], cached[1], cached[2], now)
                    self.completed.move_to_end(key)
                    return cached[1]
                running = self.pending.get(key)
                if running is not None:
                    waited = perf_counter()
                    try:
                        result, phases = await asyncio.shield(running)
                    finally:
                        timing['waits'] += 1
                        seconds['wait'] += perf_counter() - waited
                    last_build = phases
                    if not phases['cached']:
                        timing['stale_peers'] += 1
                    # A peer that started after our request or saw the same
                    # version can answer it even if writes made its result
                    # unsuitable for caching. Only an older build that missed
                    # a version we observed requires another read.
                    if phases['started'] >= requested_at or phases['version'] == version:
                        return result
                    continue
                # Inside the interval, wait for the next build slot and ask
                # again: a peer may build it first, or nothing changed since.
                held = self.built.get(key, float('-inf')) + interval - monotonic()
                if held > 0:
                    timing['held'] += 1
                    seconds['held'] += held
                    await asyncio.sleep(held)
                    continue
                self.built[key] = monotonic()
                self.built.move_to_end(key)
                while len(self.built) > 256:
                    self.built.popitem(last=False)

                async def build(snapshot_version=version):
                    phases: dict[str, Any] = {}
                    _build_phases.set(phases)
                    _build_version.set((context.seller_id, _SIDEBAR_TOPICS.get(kind), snapshot_version))
                    started = perf_counter()
                    try:
                        result, queued, _ran = await _in_thread(_load, context, load)
                        rechecked = perf_counter()
                        # Never label a snapshot with changes committed during
                        # its build. The next read must rebuild in that case.
                        cached = await asyncio.to_thread(_version, context, name) == snapshot_version
                        if cached:
                            now = monotonic()
                            self.completed[key] = snapshot_version, result, now, now
                            self.completed.move_to_end(key)
                            self._evict_idle(now)
                            while len(self.completed) > 128:
                                evicted_key, _ = self.completed.popitem(last=False)
                                self.serialized.pop(evicted_key, None)
                        phases.update(cached=cached, version=snapshot_version, started=started,
                                      queue=queued, recheck=perf_counter() - rechecked,
                                      total=perf_counter() - started, rows_le=_rows_at_most(result))
                        return result, phases
                    except BaseException:
                        # A failed build holds nobody: the next request asks again at once.
                        self.built.pop(key, None)
                        raise
                    finally:
                        self.pending.pop(key, None)

                task = asyncio.create_task(build())
                self.pending[key] = task
                task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
                # The build owns its session. Disconnecting one tab cannot
                # close it underneath other tabs waiting for the same result.
                result, last_build = await asyncio.shield(task)
                timing['builds'] += 1
                if not last_build['cached']:
                    timing['uncached'] += 1
                return result
        except SQLAlchemyError as exc:
            note_cause(exc)
            raise HTTPException(503, 'Cloud data is temporarily unavailable', headers={
                'Retry-After': '5', 'X-Anteroom-Reason': 'database_unavailable'}) from None
        finally:
            report()
