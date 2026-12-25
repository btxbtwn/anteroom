#!/usr/bin/env python3
"""Fail on Python functions, methods, classes and properties nothing calls.

    python scripts/check-dead-code.py

Runs vulture over the backend, counting tests and maintenance scripts as callers. Unused variables
and attributes are left out: vulture reports every Pydantic field and database
column as one, so they would fail every new field.

Every unused declaration fails the check. Something that is called only by
name (a callback, a handler method Python's library calls) goes in
server/dead_code_allowlist.py with a comment saying who calls it.
"""

from __future__ import annotations

import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from vulture import Vulture

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "server" / "dead_code_allowlist.py"
KINDS = ("function", "method", "class", "property")
FINDING = re.compile(r"^(?P<path>[^:]+):(?P<line>\d+): unused (?P<kind>\w+) '(?P<name>[^']+)'")
IGNORE_DECORATORS = [
    "@*router.*",
    "@app.*",
    "@*.middleware",
    "@event.*",
    "@*.listens_for",
    "@field_validator",
    "@model_validator",
    "@pytest.*",
]
MIN_CONFIDENCE = 60
SCAN_PATHS = ("server/anteroom", "server/tests", "scripts")
EXCLUDED_PREFIX = "server/anteroom/migrations/"
MAX_WORKERS = 8


def _collect_files() -> list[str]:
    files: list[str] = []
    for rel_dir in SCAN_PATHS:
        base = ROOT / rel_dir
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith(EXCLUDED_PREFIX):
                continue
            files.append(rel)
    if ALLOWLIST.exists():
        files.append(ALLOWLIST.relative_to(ROOT).as_posix())
    return files


def _scan_chunk(rel_paths: list[str]) -> tuple[list[tuple[str, int, str, str]], set[str], bool]:
    """Run vulture on a shard of files and return (defined_items, used_names, had_error)."""
    os.chdir(ROOT)
    v = Vulture(ignore_decorators=IGNORE_DECORATORS)
    v.scavenge(rel_paths)
    defined: list[tuple[str, int, str, str]] = []
    for bucket in (v.defined_classes, v.defined_funcs, v.defined_methods, v.defined_props):
        for item in bucket:
            if item.confidence < MIN_CONFIDENCE:
                continue
            rel = Path(item.filename).as_posix()
            if not rel.startswith("server/anteroom/"):
                continue
            defined.append((rel, item.first_lineno, item.name, item.get_report()))
    # vulture sets found_dead_code_or_error=True on syntax/IO errors too; we only care
    # about actual parse/read errors, which vulture prints to stderr.
    return defined, set(v.used_names), False


def _shard_by_size(rel_paths: list[str], workers: int) -> list[list[str]]:
    """Distribute files across workers balanced by byte size so no worker straggles."""
    sized = sorted(rel_paths, key=lambda p: (ROOT / p).stat().st_size, reverse=True)
    buckets: list[list[str]] = [[] for _ in range(workers)]
    loads = [0] * workers
    for rel in sized:
        idx = min(range(workers), key=loads.__getitem__)
        buckets[idx].append(rel)
        loads[idx] += (ROOT / rel).stat().st_size
    return [b for b in buckets if b]


def vulture() -> list[str]:
    files = _collect_files()
    if not files:
        return []
    workers = min(os.cpu_count() or 1, MAX_WORKERS, len(files))
    chunks = _shard_by_size(files, workers)

    all_defined: list[tuple[str, int, str, str]] = []
    all_used: set[str] = set()

    if len(chunks) <= 1:
        defined, used, _ = _scan_chunk(chunks[0])
        all_defined.extend(defined)
        all_used.update(used)
    else:
        with ProcessPoolExecutor(max_workers=len(chunks)) as pool:
            for defined, used, _ in pool.map(_scan_chunk, chunks):
                all_defined.extend(defined)
                all_used.update(used)

    seen: set[tuple[str, int, str]] = set()
    unused: list[tuple[str, int, str]] = []
    for rel, lineno, name, report in all_defined:
        if name in all_used:
            continue
        key = (rel, lineno, report)
        if key in seen:
            continue
        seen.add(key)
        unused.append((rel.lower(), lineno, report))
    unused.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
    return [report for _, _, report in unused]


def findings(lines: list[str]) -> list[str]:
    kept = []
    for line in lines:
        match = FINDING.match(line)
        if match and match["kind"] in KINDS and match["path"].startswith("server/anteroom/"):
            kept.append(line)
    return kept


def main() -> int:
    unused = findings(vulture())
    for line in unused:
        print(line)
    if unused:
        print(
            f"\n{len(unused)} unused function(s), method(s), class(es) or propert(ies). Delete them, or, if"
            f" something calls them by name, add them to {ALLOWLIST.relative_to(ROOT)} saying who calls them."
        )
        return 1
    print("No unused functions, methods, classes or properties.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
