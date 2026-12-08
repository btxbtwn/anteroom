"""Unified UTC and monotonic clock with deterministic simulation override.

Production code reads ``utc_now()``, ``naive_utc_now()``, or ``monotonic()``
through this module so deterministic simulation tests and stateful property
tests can advance time cleanly without sleeping or monkeypatching internals.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
import threading
import time


def _to_aware_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


class SimClock:
    """Thread-safe deterministic clock for simulation and stateful tests."""

    def __init__(self, start: datetime | None = None, *, monotonic_start: float = 1000.0) -> None:
        initial = _to_aware_utc(start) if start is not None else datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
        self._lock = threading.Lock()
        self._utc = initial
        self._monotonic = float(monotonic_start)

    def utc_now(self) -> datetime:
        with self._lock:
            return self._utc

    def naive_utc_now(self) -> datetime:
        return self.utc_now().replace(tzinfo=None)

    def monotonic(self) -> float:
        with self._lock:
            return self._monotonic

    def advance(self, delta: timedelta | float | int, *, allow_backwards: bool = False) -> datetime:
        step = delta if isinstance(delta, timedelta) else timedelta(seconds=float(delta))
        seconds = step.total_seconds()
        if seconds < 0 and not allow_backwards:
            raise ValueError("SimClock.advance() requires a non-negative delta unless allow_backwards=True.")
        with self._lock:
            self._utc = self._utc + step
            self._monotonic = self._monotonic + max(0.0, seconds)
            return self._utc

    def set(self, moment: datetime) -> datetime:
        target = _to_aware_utc(moment)
        with self._lock:
            diff = (target - self._utc).total_seconds()
            self._utc = target
            if diff > 0:
                self._monotonic += diff
            return self._utc


_active_clock: ContextVar[SimClock | None] = ContextVar("anteroom_clock", default=None)
_global_clock: SimClock | None = None
_global_lock = threading.Lock()


def current() -> SimClock | None:
    """Return the active SimClock for the current context (or process-wide override), else None."""
    ctx = _active_clock.get()
    if ctx is not None:
        return ctx
    return _global_clock


def utc_now() -> datetime:
    """Current timezone-aware UTC datetime."""
    override = current()
    if override is not None:
        return override.utc_now()
    return datetime.now(UTC)


def naive_utc_now() -> datetime:
    """Current naive UTC datetime (matching DB timestamp columns)."""
    return utc_now().replace(tzinfo=None)


def monotonic() -> float:
    """Monotonic seconds counter (matching time.monotonic())."""
    override = current()
    if override is not None:
        return override.monotonic()
    return time.monotonic()


@contextmanager
def use(sim_clock: SimClock, *, process_wide: bool = False) -> Iterator[SimClock]:
    """Activate ``sim_clock`` for the current context (and optionally all threads)."""
    global _global_clock
    token = _active_clock.set(sim_clock)
    previous_global: SimClock | None = None
    if process_wide:
        with _global_lock:
            previous_global = _global_clock
            _global_clock = sim_clock
    try:
        yield sim_clock
    finally:
        _active_clock.reset(token)
        if process_wide:
            with _global_lock:
                _global_clock = previous_global
