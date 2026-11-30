#!/usr/bin/env python3
"""Say what saved Fly Machine data and hosted log lines show is wrong (#2430, #2373).

Read-only: it reads files, prints one JSON report and exits. It calls nothing,
sends nothing and writes nothing; whoever runs it decides what to do with the
report. Nothing runs it on a schedule yet.

Inputs, any mix:

- ``--machines FILE`` (repeatable): ``flyctl machines list --json`` output, or
  ``{"captured_at": "<ISO time>", "machines": [...]}``. A failing health check
  or a Machine that is not started counts as lasting only across snapshots
  that carry ``captured_at``; one snapshot proves no duration.
- ``--logs FILE``: hosted log lines, either text that starts with an ISO time
  (``fly logs``) or one JSON object per line with ``timestamp``, ``message``
  and ``instance``. Only the lines ``hosted_server.py`` and
  ``services/worker_pressure.py`` write are read.
- ``--known FILE``: the ``state`` object of an earlier report, so a repeat
  updates a signal instead of opening it again.

A signal is one kind for one process role (``oom_kill:worker``). The report
holds kinds, roles, counts, times and the release only: no Machine, seller or
listing identifiers and no log text.

Exit 0: nothing new needs acting on now. Exit 1: it does. Exit 2: bad input.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, UTC
from pathlib import Path

ACT_NOW = "act_now"
WATCH = "watch"
HEALTH_FAILING_S = 120  # #2373: health check failing for 2 minutes
STALL_S = 300  # #2373 starting point: oldest wait over 5 minutes with no completion
STALL_FRESH_S = 600  # an older pressure reading says nothing about now
EVENT_WINDOW_S = 24 * 3600
MAX_NEW_WATCH = 3

SUMMARIES = {
    "oom_kill": "Machine was killed for running out of memory",
    "unexpected_exit": "Machine process exited without being asked to stop",
    "restart_without_stop": "Process started again with no stop line before it (killed)",
    "worker_failed": "Process stopped itself because its background work loop died",
    "health_check_failing": "Health check is failing",
    "not_running": "Machine is not started",
    "work_stalled": "Work has waited with nothing finishing",
}
_ROLE = re.compile(r"[a-z][a-z0-9_.]{0,47}")
_TIME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?")
_INSTANCE = re.compile(r"\[([0-9a-f]{8,})\]")
_STARTED = re.compile(r"hosted process started role=(\S+)")
_STOPPED = re.compile(r"hosted process stopped role=(\S+) reason=(\S+)")
_PRESSURE = re.compile(r"worker pressure role=(\S+) .*\boldest_wait_s=(\d+)")
_DONE = "cloud runner done "


def parse_time(value: object) -> float | None:
    """Seconds since the epoch from an ISO time or Fly's millisecond stamps."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    match = _TIME.match(str(value or ""))
    if not match:
        return None
    base, fraction, zone = match.groups()
    zone = "+00:00" if zone in (None, "Z") else zone if ":" in zone else f"{zone[:3]}:{zone[3:]}"
    try:
        moment = datetime.fromisoformat(f"{base}.{(fraction or '.')[1:7]:0<6}{zone}")
    except ValueError:
        return None
    return moment.astimezone(UTC).timestamp()


def iso(seconds: float) -> str:
    """ISO text that reads back as the same moment, so a saved time stays a true watermark."""
    moment = datetime.fromtimestamp(round(seconds, 6), UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ" if moment.microsecond else "%Y-%m-%dT%H:%M:%SZ")


def safe_role(value: object) -> str:
    text = str(value or "")
    return text if _ROLE.fullmatch(text) else "other"


def _watched(machine: dict) -> tuple[str, str] | None:
    """(role, release) of a long-lived Machine; None for one-off Machines."""
    config = machine.get("config") or {}
    metadata = config.get("metadata") or {}
    role = metadata.get("fly_process_group") or "app"
    if config.get("auto_destroy") or str(role).startswith("fly_"):
        return None
    release = (machine.get("image_ref") or {}).get("tag") or metadata.get("fly_release_version") or ""
    return safe_role(role), str(release)


def _exit_event(event: dict) -> dict | None:
    request = event.get("request") or {}
    found = request.get("exit_event") or (request.get("MonitorEvent") or {}).get("exit_event")
    return found if isinstance(found, dict) else None


def _conditions(machine: dict) -> set[tuple[str, str]]:
    """What is wrong with a Machine right now: (kind, which check)."""
    found = set()
    if machine.get("state") != "started":
        found.add(("not_running", ""))
    for check in machine.get("checks") or []:
        if isinstance(check, dict) and check.get("status") == "critical":
            found.add(("health_check_failing", str(check.get("name") or "")))
    return found


def machine_signals(snapshots: list[tuple[float, list[dict]]], now: float) -> list[dict]:
    """Exits and OOM kills from Machine events; failing checks and stopped Machines."""
    signals: list[dict] = []
    seen_events: set[tuple] = set()
    snapshots = sorted(snapshots, key=lambda item: item[0])
    for _, machines in snapshots:
        for machine in machines:
            watched = _watched(machine)
            if watched is None:
                continue
            for event in machine.get("events") or []:
                at = parse_time(event.get("timestamp"))
                exit_event = _exit_event(event)
                key = (machine.get("id"), event.get("id") or at)
                if event.get("type") != "exit" or exit_event is None or at is None or key in seen_events:
                    continue
                seen_events.add(key)
                # A deploy or an operator stop is asked for; anything else is not.
                if exit_event.get("requested_stop") or not now - EVENT_WINDOW_S <= at <= now:
                    continue
                kind = "oom_kill" if exit_event.get("oom_killed") else "unexpected_exit"
                signals.append({"kind": kind, "role": watched[0], "release": watched[1], "level": ACT_NOW, "at": at})
    if not snapshots:
        return signals
    latest_at, latest = snapshots[-1]
    for machine in latest:
        watched = _watched(machine)
        if watched is None:
            continue
        for condition in _conditions(machine):
            # Walk back through earlier snapshots while the same thing is wrong.
            since = latest_at
            for at, machines in reversed(snapshots[:-1]):
                earlier = next((m for m in machines if m.get("id") == machine.get("id")), None)
                if earlier is None or condition not in _conditions(earlier):
                    break
                since = at
            lasting = latest_at - since >= HEALTH_FAILING_S
            signals.append({
                "kind": condition[0], "role": watched[0], "release": watched[1],
                "level": ACT_NOW if lasting else WATCH, "at": latest_at,
            })
    return signals


def _log_entries(lines: list[str]) -> tuple[list[tuple[float, str, str]], int]:
    """(time, instance, message) for each line with a time; and how many had none."""
    entries, untimed = [], 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        at, instance, message = None, "", line
        if line.startswith("{"):
            try:
                item = json.loads(line)
            except ValueError:
                item = None
            if isinstance(item, dict):
                at = parse_time(item.get("timestamp"))
                instance = str(item.get("instance") or "")
                message = str(item.get("message") or "")
        else:
            at = parse_time(line)
            found = _INSTANCE.search(line)
            instance = found.group(1) if found else ""
        if at is None:
            untimed += 1
        else:
            entries.append((at, instance, message))
    return sorted(entries, key=lambda entry: entry[0]), untimed


def log_signals(lines: list[str], now: float, *, release: str = "") -> tuple[list[dict], int]:
    """Kills, failed work loops and stalled work from the hosted process's own lines."""
    entries, untimed = _log_entries(lines)
    signals: list[dict] = []
    running: set[str] = set()
    pressure: dict[str, tuple[float, str, int]] = {}
    last_done: dict[str, float] = {}

    def add(kind: str, role: str, level: str, at: float) -> None:
        if now - EVENT_WINDOW_S <= at <= now:
            signals.append({"kind": kind, "role": safe_role(role), "release": release, "level": level, "at": at})

    for at, instance, message in entries:
        if found := _STOPPED.search(message):
            running.discard(instance)
            if found.group(2) == "worker_failed":
                add("worker_failed", found.group(1), ACT_NOW, at)
        elif found := _STARTED.search(message):
            # hosted_server.py: a start with no stop line before it means a kill.
            if instance in running:
                add("restart_without_stop", found.group(1), ACT_NOW, at)
            running.add(instance)
        elif found := _PRESSURE.search(message):
            pressure[instance] = (at, found.group(1), int(found.group(2)))
        elif _DONE in message:
            last_done[instance] = at
    for instance, (at, role, oldest_wait) in pressure.items():
        finished = last_done.get(instance)
        idle = finished is None or at - finished >= STALL_S
        if oldest_wait >= STALL_S and idle and now - at <= STALL_FRESH_S:
            add("work_stalled", role, WATCH, at)
    return signals, untimed


def plan(signals: list[dict], known: dict, *, max_new: int = MAX_NEW_WATCH) -> tuple[list[dict], dict]:
    """One row per kind and role with what to do about it, and the next known state."""
    groups: dict[str, list[dict]] = {}
    for signal in signals:
        groups.setdefault(f"{signal['kind']}:{signal['role']}", []).append(signal)
    rows: list[dict] = []
    state = {key: dict(value) for key, value in known.items() if isinstance(value, dict)}
    opened = 0
    ordered = sorted(groups.items(), key=lambda item: (all(s["level"] != ACT_NOW for s in item[1]), item[0]))
    for fingerprint, found in ordered:
        found.sort(key=lambda signal: signal["at"])
        prior = state.get(fingerprint)
        seen_until = parse_time(prior.get("last_at")) if prior else None
        fresh = [s for s in found if seen_until is None or s["at"] > seen_until]
        level = ACT_NOW if any(s["level"] == ACT_NOW for s in fresh or found) else WATCH
        release = found[-1]["release"]
        if not fresh:
            action = "none"
        elif prior is None:
            action = "open"
            if level == WATCH:
                # A bad night must not flood the backlog; urgent signals are never held back.
                opened += 1
                if opened > max_new:
                    action = "deferred"
        elif prior.get("open", True):
            action = "update"
        else:
            # A closed signal comes back only when it happens on another release.
            action = "reopen" if release and release != prior.get("release") else "update"
        total = (prior or {}).get("count", 0) + (len(fresh) if action != "deferred" else 0)
        rows.append({
            "fingerprint": fingerprint, "kind": found[0]["kind"], "role": found[0]["role"],
            "level": level, "action": action, "summary": SUMMARIES[found[0]["kind"]],
            "new": len(fresh), "count": total, "release": release,
            "first_at": iso(found[0]["at"]), "last_at": iso(found[-1]["at"]),
        })
        if action in ("open", "update", "reopen"):
            state[fingerprint] = {
                "open": True if action != "update" else bool(prior and prior.get("open", True)),
                "level": level, "release": release, "count": total,
                "first_at": (prior or {}).get("first_at") or iso(fresh[0]["at"]),
                "last_at": iso(fresh[-1]["at"]),
            }
    return rows, state


def report(snapshots: list[tuple[float, list[dict]]], lines: list[str], known: dict, now: float, *,
           release: str = "", max_new: int = MAX_NEW_WATCH) -> dict:
    from_logs, untimed = log_signals(lines, now, release=release)
    rows, state = plan(machine_signals(snapshots, now) + from_logs, known, max_new=max_new)
    acting = [row for row in rows if row["action"] in ("open", "update", "reopen")]
    status = ACT_NOW if any(row["level"] == ACT_NOW for row in acting) else WATCH if acting else "ok"
    return {
        "checked_at": iso(now), "status": status, "signals": rows, "state": state,
        "read": {"machine_snapshots": len(snapshots), "log_lines_without_time": untimed},
    }


def load_snapshot(path: Path, now: float) -> tuple[float, list[dict]]:
    data = json.loads(path.read_text() or "[]")
    captured = now
    if isinstance(data, dict):
        captured = parse_time(data.get("captured_at"))
        if captured is None:
            raise ValueError(f"{path}: captured_at is missing or not a time")
        data = data.get("machines")
    if not isinstance(data, list) or not all(isinstance(machine, dict) for machine in data):
        raise ValueError(f"{path}: expected a list of Machines")
    return captured, data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    parser.add_argument("--machines", action="append", default=[], type=Path)
    parser.add_argument("--logs", type=Path)
    parser.add_argument("--known", type=Path)
    parser.add_argument("--now", help="ISO time to judge against (default: the current time)")
    parser.add_argument("--release", default="", help="Release the log lines came from")
    parser.add_argument("--max-new", type=int, default=MAX_NEW_WATCH,
                        help="New low-urgency signals to open per run")
    args = parser.parse_args(argv)
    try:
        now = parse_time(args.now) if args.now else datetime.now(UTC).timestamp()
        if now is None:
            raise ValueError("--now is not a time")
        snapshots = [load_snapshot(path, now) for path in args.machines]
        lines = args.logs.read_text().splitlines() if args.logs else []
        known = json.loads(args.known.read_text() or "{}") if args.known else {}
        if not isinstance(known, dict):
            raise ValueError(f"{args.known}: expected an object")
    except (OSError, ValueError) as exc:
        print(f"hosted-health-signal: {exc}", file=sys.stderr)
        return 2
    result = report(snapshots, lines, known, now, release=args.release, max_new=args.max_new)
    print(json.dumps(result, indent=2))
    return 1 if result["status"] == ACT_NOW else 0


if __name__ == "__main__":
    sys.exit(main())
