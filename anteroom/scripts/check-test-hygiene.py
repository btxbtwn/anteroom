#!/usr/bin/env python3
"""Fail when Python or frontend tests add slow, flaky, or brittle patterns.

    python scripts/check-test-hygiene.py                  # check against baseline
    python scripts/check-test-hygiene.py --write-baseline # rewrite the baseline
    python scripts/check-test-hygiene.py --file <path>    # inspect one file with line numbers
    python scripts/check-test-hygiene.py --top 15         # list highest-debt test files

Counts each rule's matches per test file under server/tests/ and src/**/*.test.{ts,tsx}.
test_hygiene_baseline.json records the counts that already existed when the check was
added. A file may not go above its recorded count, and every new test file starts at
zero. The record only shrinks: when you fix or rewrite a test file, run --write-baseline
and commit the smaller record.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_TESTS_DIR = ROOT / "server" / "tests"
TS_SRC_DIR = ROOT / "src"
BASELINE = ROOT / "test_hygiene_baseline.json"

RULE_HELP: dict[str, str] = {
    "py-real-sleep": (
        "real time.sleep() call; synchronize with threading.Event.wait(), "
        "inject a fake clock, or patch sleep instead of waiting on wall-clock time"
    ),
    "py-async-sleep": (
        "non-zero asyncio.sleep() call; synchronize with asyncio.Event / asyncio.Queue "
        "or use await asyncio.sleep(0) to yield the event loop"
    ),
    "py-wall-clock": (
        "unpinned wall-clock call (datetime.now / date.today / time.time); "
        "pass a fixed UTC datetime or inject a fake clock so tests do not flake across dates/DST"
    ),
    "py-tautology-test": (
        "empty test body or `assert True` tautology; assert observable behavior or delete the test"
    ),
    "ts-real-timer": (
        "real setTimeout/setInterval without vi.useFakeTimers(); "
        "enable vi.useFakeTimers() and drive time with vi.advanceTimersByTime()"
    ),
    "ts-wall-clock": (
        "unpinned Date.now() or new Date() without vi.useFakeTimers()/vi.setSystemTime(); "
        "pin system time or pass an explicit timestamp"
    ),
    "ts-wait-for": (
        "waitFor() polling loop; prefer deterministic microtask flushes, fake timers, "
        "or direct accessible queries instead of polling"
    ),
    "ts-test-id": (
        "data-testid / *ByTestId selector; query by accessible role, label, or text "
        "and add an accessible name to the component if missing"
    ),
}

_TS_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
_TS_USE_FAKE_TIMERS_RE = re.compile(r"\bvi\.useFakeTimers\s*\(")
_TS_SET_SYSTEM_TIME_RE = re.compile(r"\bvi\.setSystemTime\s*\(")
_TS_USE_REAL_TIMERS_RE = re.compile(r"\bvi\.useRealTimers\s*\(")
_TS_SETUP_HOOK_RE = re.compile(r"\b(?:beforeEach|beforeAll)\s*\(")
_TS_TEARDOWN_HOOK_RE = re.compile(r"\b(?:afterEach|afterAll)\s*\(")
_TS_RULES: dict[str, tuple[re.Pattern[str], str | None]] = {
    # (pattern, exemption_kind: None | "timer" | "clock")
    "ts-real-timer": (re.compile(r"\b(?:setTimeout|setInterval)\s*\("), "timer"),
    "ts-wall-clock": (re.compile(r"\bDate\.now\s*\(|\bnew\s+Date\s*\(\s*\)"), "clock"),
    "ts-wait-for": (re.compile(r"\bwaitFor\s*\("), None),
    "ts-test-id": (re.compile(r"data-testid|\b(?:get|query|find)(?:All)?ByTestId\s*\("), None),
}


@dataclass(frozen=True)
class Finding:
    file: str
    line: int
    rule: str
    snippet: str
    guidance: str


def _is_zero_literal(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool) and node.value == 0


def _call_dotted_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        parent = _call_dotted_name(func.value)
        return f"{parent}.{func.attr}" if parent else func.attr
    return None


def _is_docstring_expr(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _is_noop_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
        return True
    return False


def scan_python_text(rel: str, text: str) -> list[Finding]:
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return []

    lines = text.splitlines()
    findings: list[Finding] = []

    def add(lineno: int, rule: str) -> None:
        snippet = lines[lineno - 1].strip()[:110] if 1 <= lineno <= len(lines) else ""
        findings.append(Finding(file=rel, line=lineno, rule=rule, snippet=snippet, guidance=RULE_HELP[rule]))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_dotted_name(node.func)
            if name == "time.sleep":
                add(node.lineno, "py-real-sleep")
            elif name == "asyncio.sleep":
                if not (len(node.args) == 1 and not node.keywords and _is_zero_literal(node.args[0])):
                    add(node.lineno, "py-async-sleep")
            elif name in {"datetime.now", "datetime.datetime.now", "date.today", "datetime.date.today", "time.time"}:
                add(node.lineno, "py-wall-clock")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            effective = [s for s in node.body if not _is_docstring_expr(s)]
            if not effective or all(_is_noop_stmt(s) for s in effective):
                add(node.lineno, "py-tautology-test")
                continue
            for stmt in ast.walk(node):
                if (
                    isinstance(stmt, ast.Assert)
                    and isinstance(stmt.test, ast.Constant)
                    and stmt.test.value is True
                ):
                    add(stmt.lineno, "py-tautology-test")

    findings.sort(key=lambda f: (f.line, f.rule))
    return findings


def _strip_ts_comments_preserving_lines(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    return _TS_COMMENT_RE.sub(_replace, text)


@dataclass
class _ScopeFrame:
    fake_timers: bool = False
    pinned_clock: bool = False
    kind: str = "block"  # "block" | "setup" | "teardown"


def scan_ts_text(rel: str, text: str) -> list[Finding]:
    cleaned = _strip_ts_comments_preserving_lines(text)
    raw_lines = text.splitlines()
    clean_lines = cleaned.splitlines()
    findings: list[Finding] = []

    # Track brace-delimited scopes so vi.useFakeTimers()/vi.setSystemTime() only exempt
    # lines in the active test/block (or sibling tests when enabled in beforeEach/beforeAll),
    # and stop exempting after vi.useRealTimers() or once the test block exits.
    scopes: list[_ScopeFrame] = [_ScopeFrame()]
    pending_hook: str | None = None

    for lineno, line in enumerate(clean_lines, 1):
        is_setup_line = bool(_TS_SETUP_HOOK_RE.search(line))
        is_teardown_line = bool(_TS_TEARDOWN_HOOK_RE.search(line))
        if is_setup_line:
            pending_hook = "setup"
        elif is_teardown_line:
            pending_hook = "teardown"

        # Update scope timers/clock before scanning the line's expressions.
        if _TS_USE_FAKE_TIMERS_RE.search(line):
            scopes[-1].fake_timers = True
            scopes[-1].pinned_clock = True
            if (scopes[-1].kind == "setup" or is_setup_line) and len(scopes) >= 2:
                scopes[-2].fake_timers = True
                scopes[-2].pinned_clock = True
        if _TS_SET_SYSTEM_TIME_RE.search(line):
            scopes[-1].pinned_clock = True
            if (scopes[-1].kind == "setup" or is_setup_line) and len(scopes) >= 2:
                scopes[-2].pinned_clock = True
        if _TS_USE_REAL_TIMERS_RE.search(line) and scopes[-1].kind != "teardown" and not is_teardown_line:
            scopes[-1].fake_timers = False
            scopes[-1].pinned_clock = False

        fake_timers_active = any(frame.fake_timers for frame in scopes)
        pinned_clock_active = any(frame.pinned_clock for frame in scopes)

        for rule, (pattern, exemption) in _TS_RULES.items():
            if exemption == "timer" and fake_timers_active:
                continue
            if exemption == "clock" and pinned_clock_active:
                continue
            for _ in pattern.finditer(line):
                snippet = raw_lines[lineno - 1].strip()[:110] if lineno <= len(raw_lines) else line.strip()[:110]
                findings.append(
                    Finding(file=rel, line=lineno, rule=rule, snippet=snippet, guidance=RULE_HELP[rule])
                )

        # Advance brace depth for subsequent lines.
        for ch in line:
            if ch == "{":
                kind = pending_hook or "block"
                pending_hook = None
                scopes.append(_ScopeFrame(kind=kind))
            elif ch == "}" and len(scopes) > 1:
                scopes.pop()
        if (is_setup_line or is_teardown_line) and "{" not in line:
            pending_hook = None

    findings.sort(key=lambda f: (f.line, f.rule))
    return findings


def scan_file(path: Path, root: Path = ROOT) -> list[Finding]:
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = path.as_posix()
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        return scan_python_text(rel, text)
    if path.suffix in {".ts", ".tsx"}:
        return scan_ts_text(rel, text)
    return []


def iter_test_files(root: Path = ROOT) -> list[Path]:
    files: list[Path] = []
    py_dir = root / "server" / "tests"
    if py_dir.is_dir():
        for path in sorted(py_dir.rglob("*.py")):
            if path.is_file() and "__pycache__" not in path.parts:
                files.append(path)
    ts_dir = root / "src"
    if ts_dir.is_dir():
        for path in sorted(ts_dir.rglob("*")):
            if not path.is_file() or path.suffix not in {".ts", ".tsx"}:
                continue
            if ".test." in path.name or ".spec." in path.name:
                files.append(path)
    return files


def measure(root: Path = ROOT) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for path in iter_test_files(root):
        findings = scan_file(path, root=root)
        if not findings:
            continue
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        per_rule: dict[str, int] = {}
        for item in findings:
            per_rule[item.rule] = per_rule.get(item.rule, 0) + 1
        counts[rel] = dict(sorted(per_rule.items()))
    return counts


def _format_file_findings(rel: str, rule: str, root: Path = ROOT, limit: int = 3) -> list[str]:
    findings = [f for f in scan_file(root / rel, root=root) if f.rule == rule]
    return [f"    {f.file}:{f.line}: {f.snippet}" for f in findings[:limit]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write-baseline", action="store_true", help="record the current counts")
    parser.add_argument("--file", type=Path, help="inspect a single test file and print all findings")
    parser.add_argument("--json", action="store_true", help="emit JSON output (with --file or --top)")
    parser.add_argument("--top", type=int, default=0, help="show top N test files by violation count")
    args = parser.parse_args(argv)

    if args.file is not None:
        target = args.file if args.file.is_absolute() else (Path.cwd() / args.file)
        if not target.exists():
            alt = ROOT / args.file
            if alt.exists():
                target = alt
            else:
                print(f"File not found: {args.file}", file=sys.stderr)
                return 2
        findings = scan_file(target)
        if args.json:
            print(json.dumps([asdict(f) for f in findings], indent=2))
            return 0
        if not findings:
            print(f"{target}: 0 test-hygiene findings.")
            return 0
        print(f"{target}: {len(findings)} test-hygiene finding(s):")
        for f in findings:
            print(f"  {f.file}:{f.line} [{f.rule}] {f.snippet}")
            print(f"    -> {f.guidance}")
        return 0

    current = measure()

    if args.top > 0:
        ranked = sorted(
            ((sum(rules.values()), rel, rules) for rel, rules in current.items()),
            key=lambda item: (-item[0], item[1]),
        )[: args.top]
        if args.json:
            print(json.dumps([{"file": rel, "total": total, "rules": rules} for total, rel, rules in ranked], indent=2))
            return 0
        for total, rel, rules in ranked:
            breakdown = ", ".join(f"{k}={v}" for k, v in rules.items())
            print(f"  {total:3d}  {rel}  ({breakdown})")
        return 0

    if args.write_baseline:
        BASELINE.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        total = sum(sum(rules.values()) for rules in current.values())
        print(f"Wrote {BASELINE.name}: {total} recorded cases in {len(current)} files.")
        return 0

    if not BASELINE.exists():
        print(f"Missing {BASELINE.name}. Run `python scripts/check-test-hygiene.py --write-baseline`.", file=sys.stderr)
        return 1

    baseline: dict[str, dict[str, int]] = json.loads(BASELINE.read_text(encoding="utf-8"))
    added: list[str] = []
    fixed: list[str] = []
    for rel in sorted(set(current) | set(baseline)):
        for rule in RULE_HELP:
            now = current.get(rel, {}).get(rule, 0)
            before = baseline.get(rel, {}).get(rule, 0)
            if now > before:
                added.append(f"  {rel}: +{now - before} {rule} ({RULE_HELP[rule]})")
                added.extend(_format_file_findings(rel, rule))
            elif now < before:
                fixed.append(f"  {rel}: {rule} {before} -> {now}")

    if added:
        print("New test-hygiene violations (use deterministic, fast test patterns):")
        print("\n".join(added))
    if fixed:
        print("Recorded test-hygiene cases were fixed. Shrink the baseline with `python scripts/check-test-hygiene.py --write-baseline`:")
        print("\n".join(fixed))
    if added or fixed:
        return 1
    print("No new test-hygiene violations.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
