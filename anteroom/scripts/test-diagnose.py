#!/usr/bin/env python3
"""Diagnostic test runner ("eyes" for agents and developers).

Runs one or more Python (pytest) or frontend (Vitest) test files and reports:
  1. Pass/fail status, wall time, and per-test duration (flagging slow tests).
  2. Test-hygiene violations from check-test-hygiene.py with line numbers and fixes.
  3. Optional timezone/determinism probe (--check-determinism).
  4. Optional mutation score via mutation_audit.py (--target <python-module>).

Usage:
    python scripts/test-diagnose.py server/tests/test_runtime_leases_and_guards.py
    python scripts/test-diagnose.py src/components/PhotoTray.delete.test.tsx --slow-ms 200
    python scripts/test-diagnose.py server/tests/test_feature.py --check-determinism \
        --target server/anteroom/services/feature.py --max-mutants 20
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HYGIENE_SCRIPT = Path(__file__).resolve().parent / "check-test-hygiene.py"
MUTATION_SCRIPT = Path(__file__).resolve().parent / "mutation_audit.py"
DETERMINISM_TIMEZONES = ("UTC", "Pacific/Kiritimati", "America/New_York")


def _load_hygiene_module() -> Any:
    spec = importlib.util.spec_from_file_location("check_test_hygiene", HYGIENE_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["check_test_hygiene"] = mod
    spec.loader.exec_module(mod)
    return mod


@dataclass(frozen=True)
class TestCaseTiming:
    name: str
    duration_ms: float
    status: str


def _resolve_test_path(raw: str) -> Path:
    candidate = Path(raw)
    if candidate.is_absolute() and candidate.exists():
        return candidate.resolve()
    cwd_path = (Path.cwd() / candidate).resolve()
    if cwd_path.exists():
        return cwd_path
    root_path = (ROOT / candidate).resolve()
    if root_path.exists():
        return root_path
    raise FileNotFoundError(f"Test file not found: {raw}")


def _python_bin() -> str:
    venv_py = ROOT / ".venv" / "bin" / "python"
    return str(venv_py) if venv_py.exists() else sys.executable


def parse_junit_xml(xml_path: Path) -> list[TestCaseTiming]:
    if not xml_path.exists():
        return []
    tree = ET.parse(xml_path)
    root = tree.getroot()
    timings: list[TestCaseTiming] = []
    for case in root.iter("testcase"):
        classname = case.attrib.get("classname", "")
        name = case.attrib.get("name", "")
        full_name = f"{classname}::{name}" if classname else name
        duration_ms = round(float(case.attrib.get("time", "0") or 0.0) * 1000.0, 2)
        if case.find("failure") is not None or case.find("error") is not None:
            status = "failed"
        elif case.find("skipped") is not None:
            status = "skipped"
        else:
            status = "passed"
        timings.append(TestCaseTiming(name=full_name, duration_ms=duration_ms, status=status))
    timings.sort(key=lambda item: (-item.duration_ms, item.name))
    return timings


def parse_vitest_json(json_path: Path) -> list[TestCaseTiming]:
    if not json_path.exists():
        return []
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    timings: list[TestCaseTiming] = []
    for suite in payload.get("testResults", []):
        for assertion in suite.get("assertionResults", []):
            name = assertion.get("fullName") or assertion.get("title") or "unknown"
            duration_ms = round(float(assertion.get("duration") or 0.0), 2)
            status = str(assertion.get("status") or "unknown")
            timings.append(TestCaseTiming(name=name, duration_ms=duration_ms, status=status))
    timings.sort(key=lambda item: (-item.duration_ms, item.name))
    return timings


def _run_pytest(test_path: Path, *, extra_env: dict[str, str] | None = None) -> tuple[int, float, list[TestCaseTiming], str]:
    with tempfile.TemporaryDirectory(prefix="anteroom-diag-py-") as tmp:
        tmp_dir = Path(tmp)
        junit_path = tmp_dir / "junit.xml"
        data_dir = tmp_dir / "data"
        data_dir.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in {"ANTEROOM_PORT", "ANTEROOM_WEB_PORT"}}
        env["ANTEROOM_DATA_DIR"] = str(data_dir)
        if extra_env:
            env.update(extra_env)
        cmd = [
            _python_bin(),
            "-m",
            "pytest",
            "-q",
            f"--junitxml={junit_path}",
            str(test_path),
        ]
        started = time.monotonic()
        proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
        wall_ms = round((time.monotonic() - started) * 1000.0, 2)
        timings = parse_junit_xml(junit_path)
        output = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode, wall_ms, timings, output


def _run_vitest(test_path: Path, *, extra_env: dict[str, str] | None = None) -> tuple[int, float, list[TestCaseTiming], str]:
    with tempfile.TemporaryDirectory(prefix="anteroom-diag-ts-") as tmp:
        report_path = Path(tmp) / "vitest.json"
        env = dict(os.environ)
        if extra_env:
            env.update(extra_env)
        rel = test_path.relative_to(ROOT).as_posix()
        vitest_bin = ROOT / "node_modules" / ".bin" / "vitest"
        cmd = [
            str(vitest_bin) if vitest_bin.exists() else "npx",
            *([] if vitest_bin.exists() else ["vitest"]),
            "run",
            "--reporter=json",
            f"--outputFile={report_path}",
            rel,
        ]
        started = time.monotonic()
        proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
        wall_ms = round((time.monotonic() - started) * 1000.0, 2)
        timings = parse_vitest_json(report_path)
        output = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode, wall_ms, timings, output


def _run_mutation_audit(target: str, test_files: list[Path], max_mutants: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="anteroom-diag-mut-") as tmp:
        json_out = Path(tmp) / "mut.json"
        rel_tests = [p.relative_to(ROOT).as_posix() for p in test_files]
        cmd = [
            _python_bin(),
            str(MUTATION_SCRIPT),
            "--target",
            target,
            "--tests",
            *rel_tests,
            "--max-mutants",
            str(max_mutants),
            "--json-out",
            str(json_out),
        ]
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
        if json_out.exists():
            return json.loads(json_out.read_text(encoding="utf-8"))
        return {
            "error": (proc.stdout + "\n" + proc.stderr).strip(),
            "returncode": proc.returncode,
        }


def diagnose_file(
    test_path: Path,
    *,
    slow_ms: float,
    check_determinism: bool,
    hygiene_mod: Any,
) -> dict[str, Any]:
    rel = test_path.relative_to(ROOT).as_posix()
    is_python = test_path.suffix == ".py"
    runner = _run_pytest if is_python else _run_vitest

    rc, wall_ms, timings, output = runner(test_path)
    findings = [asdict(f) for f in hygiene_mod.scan_file(test_path, root=ROOT)]
    slow_tests = [asdict(t) for t in timings if t.duration_ms >= slow_ms]

    determinism: list[dict[str, Any]] = []
    if check_determinism:
        for tz in DETERMINISM_TIMEZONES:
            tz_rc, tz_wall_ms, _, tz_out = runner(test_path, extra_env={"TZ": tz})
            entry: dict[str, Any] = {"tz": tz, "passed": tz_rc == 0, "wall_ms": tz_wall_ms}
            if tz_rc != 0:
                entry["tail"] = "\n".join(tz_out.splitlines()[-15:])
            determinism.append(entry)

    result: dict[str, Any] = {
        "file": rel,
        "runner": "pytest" if is_python else "vitest",
        "passed": rc == 0,
        "wall_ms": wall_ms,
        "test_count": len(timings),
        "slow_threshold_ms": slow_ms,
        "slow_tests": slow_tests,
        "top_tests": [asdict(t) for t in timings[:5]],
        "hygiene_count": len(findings),
        "hygiene_findings": findings,
    }
    if check_determinism:
        result["determinism"] = determinism
    if rc != 0:
        # Strip ANSI escape codes for clean agent readability.
        clean_out = re.sub(r"\x1b\[[0-9;]*m", "", output)
        result["failure_tail"] = "\n".join(clean_out.splitlines()[-25:])
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", help="Test files to diagnose (relative to repo or anteroom/)")
    parser.add_argument("--slow-ms", type=float, default=250.0, help="Warn when a single test exceeds this duration in ms")
    parser.add_argument("--check-determinism", action="store_true", help="Re-run under shifted timezones (UTC, Pacific/Kiritimati, America/New_York)")
    parser.add_argument("--target", type=str, default=None, help="Optional Python module path to run mutation_audit.py against")
    parser.add_argument("--max-mutants", type=int, default=15, help="Max mutants when --target is set (default 15)")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    hygiene_mod = _load_hygiene_module()
    resolved_files: list[Path] = []
    for raw in args.files:
        try:
            resolved_files.append(_resolve_test_path(raw))
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    reports = [
        diagnose_file(
            path,
            slow_ms=args.slow_ms,
            check_determinism=args.check_determinism,
            hygiene_mod=hygiene_mod,
        )
        for path in resolved_files
    ]

    mutation_report: dict[str, Any] | None = None
    if args.target:
        py_files = [p for p in resolved_files if p.suffix == ".py"]
        if not py_files:
            print("--target requires at least one Python test file.", file=sys.stderr)
            return 2
        mutation_report = _run_mutation_audit(args.target, py_files, args.max_mutants)

    payload: dict[str, Any] = {"files": reports}
    if mutation_report is not None:
        payload["mutation"] = mutation_report

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for rep in reports:
            status = "PASS" if rep["passed"] else "FAIL"
            print(
                f"[{status}] {rep['file']} ({rep['runner']}: {rep['test_count']} tests, "
                f"wall={rep['wall_ms']:.0f}ms, slow={len(rep['slow_tests'])}, hygiene={rep['hygiene_count']})"
            )
            if rep["slow_tests"]:
                print(f"  Slow tests (>= {rep['slow_threshold_ms']:.0f}ms):")
                for item in rep["slow_tests"][:10]:
                    print(f"    {item['duration_ms']:7.1f}ms  {item['name']}")
            if rep["hygiene_findings"]:
                print("  Hygiene findings:")
                for item in rep["hygiene_findings"][:10]:
                    print(f"    {item['file']}:{item['line']} [{item['rule']}] {item['snippet']}")
                    print(f"      -> {item['guidance']}")
            if "determinism" in rep:
                tz_summary = ", ".join(
                    f"{d['tz']}={'PASS' if d['passed'] else 'FAIL'}({d['wall_ms']:.0f}ms)"
                    for d in rep["determinism"]
                )
                print(f"  Determinism (TZ): {tz_summary}")
            if "failure_tail" in rep:
                print("  Failure output (tail):")
                for line in rep["failure_tail"].splitlines():
                    print(f"    {line}")
        if mutation_report is not None:
            print(f"Mutation audit ({args.target}): {json.dumps(mutation_report.get('summary', mutation_report))}")

    any_failed = any(not r["passed"] for r in reports)
    det_failed = any(
        not d["passed"] for r in reports for d in r.get("determinism", [])
    )
    return 1 if (any_failed or det_failed) else 0


if __name__ == "__main__":
    sys.exit(main())
