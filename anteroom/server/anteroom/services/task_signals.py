"""Wake the draft worker when a task is queued, and open streams when theirs has news.

A task's progress stays in the durable journal (``background_task_events``),
so a stream can resume after a reconnect or a deploy. What this module saves is
the reading: without it every open stream re-read Postgres twice a second,
about five round trips each time, whether or not anything had changed.

Postgres announces each change itself. Triggers on ``background_task_events``
(insert) and ``background_tasks`` (status change) call
``pg_notify('anteroom_task_events', <task id>)``, which Postgres delivers when
the writing transaction commits; that works through Supabase's transaction
pooler. The notice carries only the task id, never listing data, and only
wakes a stream: the stream still reads through its own seller session, so row
security decides what it sees.

The queue works the same way. A trigger on inserting a queued task calls
``pg_notify('anteroom_task_queued', '')``, so an idle draft worker claims it at
once instead of asking Postgres over and over whether there is work. The
process that commits the task also wakes its own worker (``queued``).

Receiving needs a session of its own, so each hosted process keeps one
connection that runs ``LISTEN`` (on Supabase, the session pooler on port 5432
of the same host as the transaction pooler) on a thread, and wakes the streams
and the worker waiting in this process. Either reads again after ``FALLBACK_S``
anyway, so a lost notice only delays an update or a start. While the listener
is down, both read every ``background_tasks.EVENT_INTERVAL``.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import contextmanager
from collections.abc import Iterator

import psycopg
from sqlalchemy.engine import URL, make_url

from anteroom.database import POSTGRES_NETWORK_DEADLINES
from anteroom.services.background_tasks import EVENT_INTERVAL

log = logging.getLogger(__name__)

CHANNEL = 'anteroom_task_events'
QUEUE_CHANNEL = 'anteroom_task_queued'
# A stream or an idle worker reads again this long after its last read even when
# it heard nothing: the bound on how late a lost notice can make an update or a
# start, and the pace of an idle stream's keepalives. Postgres does not drop
# notices to a connected listener, and a reconnect wakes every waiter, so this
# is rarely what wakes one.
FALLBACK_S = 10.0
# How often an idle worker checks whether it was told to stop, without a read.
STOP_CHECK_S = .25
# Backoff between attempts after the listening connection fails.
RETRY_S, RETRY_MAX_S = 1.0, 30.0
# How long one wait for notices lasts before the thread checks whether to stop.
RECEIVE_S = 1.0
# An idle connection is checked this often, so one the network dropped
# without a word is noticed and replaced.
CHECK_S = 30.0
# Supabase's transaction pooler cannot LISTEN; its session pooler, on the same
# host, can.
TRANSACTION_POOLER_PORT, SESSION_POOLER_PORT = 6543, 5432


def listen_url(database_url: str | URL) -> str:
    """The libpq URL the listener connects to: the app's database, in session mode."""
    url = make_url(database_url).set(drivername='postgresql')
    if url.port == TRANSACTION_POOLER_PORT:
        url = url.set(port=SESSION_POOLER_PORT)
    return url.render_as_string(hide_password=False)


class _Waiter:
    """One event-loop waiter that any thread may wake."""

    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.event = asyncio.Event()

    def clear(self) -> None:
        """Call just before reading: a notice that arrives during the read wakes the next wait."""
        self.event.clear()

    def wake(self) -> None:
        """From any thread."""
        try:
            self.loop.call_soon_threadsafe(self.event.set)
        except RuntimeError:
            pass  # The waiter's loop has closed; it no longer waits.

    async def _woken_within(self, seconds: float) -> bool:
        try:
            async with asyncio.timeout(seconds):
                await self.event.wait()
        except TimeoutError:
            return False
        return True


class Subscription(_Waiter):
    """One open stream's interest in one task. Register before reading, so no notice falls in between."""

    def __init__(self, signals: TaskSignals | None, task_id: str):
        super().__init__()
        self.signals, self.task_id = signals, task_id

    async def wait(self) -> None:
        """Wait for a notice (or a listener change), or the fallback."""
        connected = self.signals is not None and self.signals.connected
        await self._woken_within(FALLBACK_S if connected else EVENT_INTERVAL)


class QueueSubscription(_Waiter):
    """The draft worker's interest in newly queued tasks. Clear before claiming."""

    async def wait(self, stopping: threading.Event) -> None:
        """Wait for a queued task (or a listener change), the fallback, or ``stopping``."""
        # A listener that is down misses other processes' tasks. Without one
        # (SQLite), every task is queued by this process, which wakes the worker.
        unheard = _signals is not None and not _signals.connected
        deadline = time.monotonic() + (EVENT_INTERVAL if unheard else FALLBACK_S)
        while not stopping.is_set() and (left := deadline - time.monotonic()) > 0:
            if await self._woken_within(min(left, STOP_CHECK_S)):
                return


_workers: set[QueueSubscription] = set()
_workers_lock = threading.Lock()


def queued() -> None:
    """A task was committed to the queue: wake this process's draft worker. From any thread."""
    with _workers_lock:
        waiting = list(_workers)
    for worker in waiting:
        worker.wake()


@contextmanager
def subscribe_queue() -> Iterator[QueueSubscription]:
    """Follow newly queued tasks for the life of a draft worker."""
    subscription = QueueSubscription()
    with _workers_lock:
        _workers.add(subscription)
    try:
        yield subscription
    finally:
        with _workers_lock:
            _workers.discard(subscription)


class TaskSignals:
    """The process's one listening connection, and what it wakes."""

    def __init__(self, database_url: str | URL):
        self.url = listen_url(database_url)
        self.connected = False
        self.reconnects = 0
        self.backend_pid: int | None = None
        self._subscriptions: dict[str, set[Subscription]] = {}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name='anteroom-task-signals', daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._thread.join(timeout=RECEIVE_S + 5)

    def add(self, subscription: Subscription) -> None:
        with self._lock:
            self._subscriptions.setdefault(subscription.task_id, set()).add(subscription)

    def remove(self, subscription: Subscription) -> None:
        with self._lock:
            waiting = self._subscriptions.get(subscription.task_id)
            if waiting is not None:
                waiting.discard(subscription)
                if not waiting:
                    del self._subscriptions[subscription.task_id]

    def notify(self, task_id: str) -> None:
        with self._lock:
            waiting = list(self._subscriptions.get(task_id, ()))
        for subscription in waiting:
            subscription.wake()

    def _wake_all(self) -> None:
        # Notices sent while the listener was down are lost; everyone reads once to catch up.
        with self._lock:
            waiting = [subscription for group in self._subscriptions.values() for subscription in group]
        for subscription in waiting:
            subscription.wake()
        queued()

    def _run(self) -> None:
        delay = RETRY_S
        while not self._stopping.is_set():
            try:
                self._listen()
                delay = RETRY_S
            except (psycopg.Error, OSError) as exc:
                # Never the URL or the server's message: either may carry the login.
                log.warning('Draft task listener lost its database connection (%s); open streams and the '
                            'draft worker read every %.1f s until it reconnects', type(exc).__name__, EVENT_INTERVAL)
            finally:
                if self.connected:
                    self.connected = False
                    self._wake_all()
                self.backend_pid = None
            if self._stopping.wait(delay):
                return
            delay = min(delay * 2, RETRY_MAX_S)
            self.reconnects += 1

    def _listen(self) -> None:
        with psycopg.connect(
            self.url,
            autocommit=True,
            connect_timeout=POSTGRES_NETWORK_DEADLINES['connect_timeout'],
            keepalives=POSTGRES_NETWORK_DEADLINES['keepalives'],
            keepalives_idle=POSTGRES_NETWORK_DEADLINES['keepalives_idle'],
            keepalives_interval=POSTGRES_NETWORK_DEADLINES['keepalives_interval'],
            keepalives_count=POSTGRES_NETWORK_DEADLINES['keepalives_count'],
            tcp_user_timeout=POSTGRES_NETWORK_DEADLINES['tcp_user_timeout'],
        ) as connection:
            connection.execute(f'LISTEN {CHANNEL}')
            connection.execute(f'LISTEN {QUEUE_CHANNEL}')
            self.backend_pid = connection.info.backend_pid
            self.connected = True
            log.info('Draft task listener connected (reconnects so far: %d)', self.reconnects)
            self._wake_all()
            checked = time.monotonic()
            while not self._stopping.is_set():
                for notice in connection.notifies(timeout=RECEIVE_S):
                    if notice.channel == QUEUE_CHANNEL:
                        queued()
                    else:
                        self.notify(notice.payload)
                if time.monotonic() - checked >= CHECK_S:
                    connection.execute('SELECT 1')
                    checked = time.monotonic()


_signals: TaskSignals | None = None


def start(database_url: str | URL) -> TaskSignals:
    global _signals
    stop()
    _signals = TaskSignals(database_url)
    _signals.start()
    return _signals


def stop() -> None:
    global _signals
    signals, _signals = _signals, None
    if signals is not None:
        signals.stop()


def health() -> dict:
    """Listener state for the health check, never a payload or the URL."""
    if _signals is None:
        return {'listening': False, 'reconnects': 0}
    return {'listening': _signals.connected, 'reconnects': _signals.reconnects}


@contextmanager
def subscribe(task_id: str) -> Iterator[Subscription]:
    """Follow one task's notices for the life of a stream."""
    signals = _signals
    subscription = Subscription(signals, task_id)
    if signals is not None:
        signals.add(subscription)
    try:
        yield subscription
    finally:
        if signals is not None:
            signals.remove(subscription)
