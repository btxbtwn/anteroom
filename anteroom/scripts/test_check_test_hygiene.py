#!/usr/bin/env python3
"""Unit tests for anteroom/scripts/check-test-hygiene.py."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent / "check-test-hygiene.py"
SPEC = importlib.util.spec_from_file_location("check_test_hygiene", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
MOD = importlib.util.module_from_spec(SPEC)
sys.modules["check_test_hygiene"] = MOD
SPEC.loader.exec_module(MOD)


class CheckTestHygieneTests(unittest.TestCase):
    def test_python_detects_real_sleep_wall_clock_and_tautology(self) -> None:
        source = """
import asyncio
import time
from datetime import date, datetime

async def test_bad():
    time.sleep(0.1)
    await asyncio.sleep(0.05)
    await asyncio.sleep(0)  # allowed yield
    _ = datetime.now()
    _ = date.today()
    _ = time.time()
    assert True

def test_empty():
    \"\"\"Only a docstring.\"\"\"
    pass
"""
        findings = MOD.scan_python_text("server/tests/test_sample.py", source)
        rules = [f.rule for f in findings]
        self.assertEqual(
            rules,
            [
                "py-real-sleep",
                "py-async-sleep",
                "py-wall-clock",
                "py-wall-clock",
                "py-wall-clock",
                "py-tautology-test",
                "py-tautology-test",
            ],
        )

    def test_python_ignores_comments_and_clean_tests(self) -> None:
        source = """
import asyncio
from datetime import UTC, datetime

async def test_clean():
    # time.sleep(1) in comment is ignored
    await asyncio.sleep(0)
    fixed = datetime(2026, 12, 25, tzinfo=UTC)
    assert fixed.year == 2026
"""
        findings = MOD.scan_python_text("server/tests/test_clean.py", source)
        self.assertEqual(findings, [])

    def test_ts_flags_real_timers_wall_clock_waitfor_and_testid(self) -> None:
        source = """
import { waitFor } from "@testing-library/react";

test("bad", async () => {
  // setTimeout(() => {}, 10) ignored in comment
  setTimeout(() => {}, 50);
  const now = Date.now();
  const d = new Date();
  await waitFor(() => expect(screen.getByTestId("foo")).toBeTruthy());
  expect(now + d.getTime()).toBeGreaterThan(0);
});
"""
        findings = MOD.scan_ts_text("src/components/Bad.test.tsx", source)
        rules = [f.rule for f in findings]
        self.assertEqual(rules, ["ts-real-timer", "ts-wall-clock", "ts-wall-clock", "ts-test-id", "ts-wait-for"])

    def test_ts_allows_timers_and_clock_when_fake_timers_enabled(self) -> None:
        source = """
import { afterEach, beforeEach, vi } from "vitest";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-25T00:00:00Z"));
});

afterEach(() => {
  vi.useRealTimers();
});

test("fake timers", () => {
  setTimeout(() => {}, 50);
  expect(Date.now()).toBeGreaterThan(0);
});
"""
        findings = MOD.scan_ts_text("src/components/Good.test.tsx", source)
        self.assertEqual(findings, [])

    def test_ts_scopes_fake_timers_to_active_test_and_stops_after_use_real_timers(self) -> None:
        source = """
import { vi } from "vitest";

test("uses fake timers then restores", () => {
  vi.useFakeTimers();
  setTimeout(() => {}, 50);
  vi.useRealTimers();
  setTimeout(() => {}, 10);
});

test("separate real-timer test is still flagged", async () => {
  await new Promise((r) => setTimeout(r, 1000));
  expect(Date.now()).toBeGreaterThan(0);
});
"""
        findings = MOD.scan_ts_text("src/api/mixed.test.ts", source)
        self.assertEqual(
            [(f.line, f.rule) for f in findings],
            [(8, "ts-real-timer"), (12, "ts-real-timer"), (13, "ts-wall-clock")],
        )

    def test_measure_scans_only_test_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "server" / "tests").mkdir(parents=True)
            (root / "src" / "components").mkdir(parents=True)
            (root / "server" / "tests" / "test_a.py").write_text("import time\ndef test_x():\n    time.sleep(1)\n    assert 1 == 1\n")
            (root / "src" / "components" / "App.tsx").write_text("setTimeout(() => {}, 10);\n")
            (root / "src" / "components" / "App.test.tsx").write_text("setTimeout(() => {}, 10);\n")
            measured = MOD.measure(root)
            self.assertEqual(
                measured,
                {
                    "server/tests/test_a.py": {"py-real-sleep": 1},
                    "src/components/App.test.tsx": {"ts-real-timer": 1},
                },
            )


if __name__ == "__main__":
    unittest.main()
