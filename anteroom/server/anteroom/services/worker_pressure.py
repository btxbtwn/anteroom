"""Low-cost pressure readings for a hosted process (#2376, #2358).

Counts cloud runner operations waiting for and holding a Node slot, reads the
process's own and its children's memory from ``/proc``, and logs one line per
finished runner and one summary line a minute. Lines carry only fixed names
and numbers: never a seller, listing, cookie, photo or error text.

Hosted logging leaves INFO unconfigured, so ``install`` gives this logger its
own handler, the way ``hosted.AccessLogMiddleware`` does for the access log.
Nothing here touches the database or the network.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("anteroom.worker_pressure")

PROC = Path("/proc")
SAMPLE_INTERVAL_S = 60.0
# Startup RSS climbs over roughly the first minute, and a deploy starts every
# scheduler at once, so sample closely while the process starts.
STARTUP_INTERVAL_S = 5.0
STARTUP_WINDOW_S = 120.0
_KIND = re.compile(r"[a-z][a-z0-9_.]{0,47}")

_lock = threading.Lock()
_tickets: dict[int, Ticket] = {}
_gauges: Counter[str] = Counter()
_next_id = 0


@dataclass
class Ticket:
    id: int
    kind: str
    payload_bytes: int
    queued_at: float = field(default_factory=time.monotonic)
    started_at: float | None = None


def safe_kind(value: object) -> str:
    text = str(value or "")
    return text if _KIND.fullmatch(text) else "other"


def reset() -> None:
    with _lock:
        _tickets.clear()
        _gauges.clear()


def queued(kind: object, *, payload_bytes: int) -> Ticket:
    """Count an operation that is waiting for a runner slot."""
    global _next_id
    with _lock:
        _next_id += 1
        ticket = Ticket(_next_id, safe_kind(kind), max(0, int(payload_bytes)))
        _tickets[ticket.id] = ticket
    return ticket


def running(ticket: Ticket) -> None:
    with _lock:
        ticket.started_at = time.monotonic()


def finished(ticket: Ticket, *, outcome: object, marketplace: object = "", peak_rss_kb: int | None = None) -> None:
    """Stop counting the operation and log one line for it."""
    now = time.monotonic()
    with _lock:
        _tickets.pop(ticket.id, None)
    started = ticket.started_at
    wait_ms = round(((started or now) - ticket.queued_at) * 1000)
    run_ms = round((now - started) * 1000) if started is not None else 0
    peak = "-" if peak_rss_kb is None else str(peak_rss_kb // 1024)
    log.info(
        "cloud runner done kind=%s marketplace=%s outcome=%s wait_ms=%d run_ms=%d payload_kb=%d peak_rss_mb=%s",
        ticket.kind, safe_kind(marketplace), safe_kind(outcome), wait_ms, run_ms,
        ticket.payload_bytes // 1024, peak,
    )


def outcome_of(result: object) -> str:
    if not isinstance(result, dict):
        return "invalid"
    if result.get("ok") is True:
        return "ok"
    return safe_kind(result.get("error_code")) if result.get("error_code") else "failed"


def set_gauge(name: str, value: int) -> None:
    with _lock:
        _gauges[name] = max(0, int(value))


def add_gauge(name: str, delta: int) -> None:
    with _lock:
        _gauges[name] = max(0, _gauges[name] + delta)


def runner_state() -> dict:
    now = time.monotonic()
    with _lock:
        tickets = list(_tickets.values())
    waiting = [t for t in tickets if t.started_at is None]
    return {
        "running": dict(Counter(t.kind for t in tickets if t.started_at is not None)),
        "waiting": dict(Counter(t.kind for t in waiting)),
        "waiting_payload_mb": sum(t.payload_bytes for t in waiting) // (1024 * 1024),
        "oldest_wait_s": round(max((now - t.queued_at for t in waiting), default=0)),
    }


def _status_kb(path: Path, field_name: str) -> int | None:
    try:
        for line in path.read_text().splitlines():
            if line.startswith(f"{field_name}:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def peak_rss_kb(pid: int, proc: Path = PROC) -> int | None:
    """A live child's peak RSS (``VmHWM``), or None where /proc is absent."""
    return _status_kb(proc / str(pid) / "status", "VmHWM")


def cpu_times(proc: Path = PROC) -> tuple[int, int] | None:
    """(total, steal) jiffies from the first ``cpu`` line of ``/proc/stat``."""
    try:
        first = (proc / "stat").read_text().splitlines()[0].split()
        values = [int(v) for v in first[1:9]]
    except (OSError, ValueError, IndexError):
        return None
    return sum(values), values[7] if len(values) > 7 else 0


def _children(proc: Path, pid: int) -> dict[str, tuple[int, int]]:
    found: dict[str, list[int]] = {}
    try:
        entries = list(proc.iterdir())
    except OSError:
        return {}
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        close = stat.rfind(")")
        fields = stat[close + 2:].split()
        if close < 0 or len(fields) < 2 or fields[1] != str(pid):
            continue
        comm = safe_kind(stat[stat.find("(") + 1:close].lower())
        rss = _status_kb(entry / "status", "VmRSS") or 0
        found.setdefault(comm, []).append(rss)
    return {comm: (len(sizes), sum(sizes) // 1024) for comm, sizes in sorted(found.items())}


def sample(proc: Path = PROC, *, pid: int | None = None, previous_cpu: tuple[int, int] | None) -> dict:
    pid = os.getpid() if pid is None else pid
    rss = _status_kb(proc / str(pid) / "status", "VmRSS")
    available = _status_kb(proc / "meminfo", "MemAvailable")
    cpu = cpu_times(proc)
    steal = None
    if cpu is not None and previous_cpu is not None and cpu[0] > previous_cpu[0]:
        steal = round(100 * (cpu[1] - previous_cpu[1]) / (cpu[0] - previous_cpu[0]))
    return {
        "rss_mb": None if rss is None else rss // 1024,
        "avail_mb": None if available is None else available // 1024,
        "steal_pct": steal,
        "children": _children(proc, pid),
        "cpu": cpu,
    }


def _counts(values: dict) -> str:
    return ",".join(f"{k}:{v}" for k, v in sorted(values.items())) or "-"


def pressure_line(reading: dict, *, role: str) -> str:
    def number(value):
        return "-" if value is None else str(value)

    state = runner_state()
    with _lock:
        gauges = dict(_gauges)
    children = ",".join(f"{comm}:{count}/{mb}mb" for comm, (count, mb) in reading["children"].items()) or "-"
    return (
        f"worker pressure role={safe_kind(role)} rss_mb={number(reading['rss_mb'])} "
        f"avail_mb={number(reading['avail_mb'])} steal_pct={number(reading['steal_pct'])} "
        f"children={children} runner_running={_counts(state['running'])} "
        f"runner_waiting={_counts(state['waiting'])} waiting_payload_mb={state['waiting_payload_mb']} "
        f"oldest_wait_s={state['oldest_wait_s']} drafts={gauges.get('drafts', 0)} "
        f"catalog_builds={gauges.get('catalog_builds', 0)}"
    )


def install() -> None:
    """Make this logger's INFO lines reach the process output."""
    if log.level == logging.NOTSET:
        log.setLevel(logging.INFO)
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(handler)
        log.propagate = False


def next_wait(elapsed: float, interval: float = SAMPLE_INTERVAL_S) -> float:
    """Seconds until the next reading: every 5 s for the first two minutes."""
    return STARTUP_INTERVAL_S if elapsed < STARTUP_WINDOW_S else interval


def start_sampler(role: str, *, interval: float = SAMPLE_INTERVAL_S, proc: Path = PROC):
    """Log pressure lines (closely at startup, then every ``interval`` s); returns a stop function."""
    stop = threading.Event()
    started = time.monotonic()

    def run() -> None:
        previous = cpu_times(proc)
        while not stop.wait(next_wait(time.monotonic() - started, interval)):
            try:
                reading = sample(proc, previous_cpu=previous)
                previous = reading["cpu"]
                log.info(pressure_line(reading, role=role))
            except Exception:  # noqa: BLE001 - a reading must never stop the process
                log.warning("worker pressure reading failed")

    thread = threading.Thread(target=run, name="anteroom-pressure", daemon=True)
    thread.start()

    def stop_sampler() -> None:
        stop.set()
        thread.join(timeout=2)
    return stop_sampler
