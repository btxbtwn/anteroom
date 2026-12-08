"""Bounded checkout evidence for hosted pool timeouts, without another DB read.

The checkout stack identifies who acquired a connection, not which query is
currently running. Keep only code locations and monotonic ages: never SQL,
parameters, frame locals, request data, task names or connection URLs.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.pool import QueuePool
from sqlalchemy.util.queue import Queue

from anteroom import app_module_path, request_phases

log = logging.getLogger(__name__)

_MAX_HOLDERS = 20
_MAX_FRAMES = 6
SLOW_HOLD_WARNING_SEC = 5.0
_SLOW_HOLD_COOLDOWN_SEC = 60.0


def _checkout_site() -> list[str]:
    sites = []
    frame = sys._getframe(1)
    try:
        # Walking code objects avoids loading source files or retaining locals.
        while frame is not None and len(sites) < _MAX_FRAMES:
            relative = app_module_path(frame.f_code.co_filename)
            if relative is not None and relative != 'database_pool.py':
                sites.append(f'{relative}:{frame.f_lineno} in {frame.f_code.co_name}')
            frame = frame.f_back
    finally:
        del frame
    return sites


class _TimedQueue(Queue):
    def get(self, block=True, timeout=None):
        with request_phases.measure('db_pool_wait_ms'):
            return super().get(block, timeout)


class DiagnosticQueuePool(QueuePool):
    """QueuePool with the same capacity/waits and an in-memory timeout snapshot."""

    _queue_class = _TimedQueue

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._holders: dict[int, dict[str, Any]] = {}
        self._holders_lock = threading.Lock()
        self._slow_warned: dict[tuple[str, ...], float] = {}

    def _remember_checkout(self, record) -> None:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        holder = {'started': time.monotonic(), 'execution': 'async_task' if task else 'thread',
                  'checkout_stack': _checkout_site()}
        with self._holders_lock:
            # QueuePool may recurse into _do_get during an overflow race.
            if id(record) not in self._holders:
                holder['request_timer'] = request_phases.start('db_held_ms')
                self._holders[id(record)] = holder

    def _do_return_conn(self, record) -> None:
        now = time.monotonic()
        with self._holders_lock:
            holder = self._holders.pop(id(record), None)
        if holder is not None:
            request_phases.finish(holder.get('request_timer'))
            held_s = now - holder['started']
            if held_s >= SLOW_HOLD_WARNING_SEC:
                stack_key = tuple(holder.get('checkout_stack') or ())
                with self._holders_lock:
                    last = self._slow_warned.get(stack_key, -_SLOW_HOLD_COOLDOWN_SEC)
                    should_warn = now - last >= _SLOW_HOLD_COOLDOWN_SEC
                    if should_warn:
                        self._slow_warned[stack_key] = now
                if should_warn:
                    log.warning(
                        'Database connection held for %.2fs (%s) at %s',
                        held_s,
                        holder['execution'],
                        ' < '.join(stack_key) or 'unknown',
                    )
        super()._do_return_conn(record)

    def _timeout_snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._holders_lock:
            holders = sorted(self._holders.values(), key=lambda holder: holder['started'])
        return {
            'captured_at': datetime.now(UTC).isoformat(timespec='milliseconds'),
            'pool_size': self.size(), 'checked_out': self.checkedout(), 'overflow': self.overflow(),
            'tracked_holders': len(holders), 'omitted_holders': max(0, len(holders) - _MAX_HOLDERS),
            'holders': [{'held_seconds': round(max(0, now - holder['started']), 3),
                         'execution': holder['execution'], 'checkout_stack': holder['checkout_stack']}
                        for holder in holders[:_MAX_HOLDERS]],
        }

    def connect(self):
        with request_phases.measure('db_acquire_ms'):
            return super().connect()

    def _do_get(self):
        try:
            record = super()._do_get()
        except PoolTimeout as exc:
            # Capture before unwinding releases the connections that explain it.
            # A reporting failure must never replace the actual timeout.
            try:
                exc.__dict__['database_pool'] = self._timeout_snapshot()
            except Exception:
                pass
            raise

        try:
            self._remember_checkout(record)
        except Exception:
            pass  # Instrumentation must not strand a successfully acquired slot.
        return record
