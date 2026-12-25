#!/usr/bin/env python3
"""Tests for memory-aware worker and wave selection in check.sh."""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK_SH = REPO_ROOT / "check.sh"


def _plan(env_overrides: dict[str, str]) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "ANTEROOM_HOST_MEM_GB",
            "ANTEROOM_CHECK_WORKERS",
            "ANTEROOM_VITEST_WORKERS",
            "ANTEROOM_CHECK_SERIAL",
            "NODE_OPTIONS",
        )
    }
    env["CI"] = "true"
    env["ANTEROOM_CHECK_PRINT_PLAN"] = "1"
    env.update(env_overrides)
    result = subprocess.run(
        ["bash", str(CHECK_SH)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            parsed[key] = value
    return parsed


class CheckShProfileTests(unittest.TestCase):
    def test_low_ram_host_caps_workers_and_enables_low_mem_mode(self) -> None:
        plan = _plan({"ANTEROOM_HOST_MEM_GB": "8"})
        self.assertEqual(plan["PYTEST_WORKERS"], "2")
        self.assertEqual(plan["VITEST_WORKERS"], "2")
        self.assertEqual(plan["LOW_MEM_MODE"], "1")
        self.assertEqual(plan["NODE_HEAP_MB"], "2048")

    def test_mid_ram_host_caps_workers_without_serial_mode(self) -> None:
        plan = _plan({"ANTEROOM_HOST_MEM_GB": "16"})
        self.assertEqual(plan["PYTEST_WORKERS"], "4")
        self.assertEqual(plan["VITEST_WORKERS"], "4")
        self.assertEqual(plan["LOW_MEM_MODE"], "0")
        self.assertEqual(plan["NODE_HEAP_MB"], "")

    def test_high_ram_host_uses_auto_workers(self) -> None:
        plan = _plan({"ANTEROOM_HOST_MEM_GB": "32"})
        self.assertEqual(plan["PYTEST_WORKERS"], "auto")
        self.assertEqual(plan["VITEST_WORKERS"], "")
        self.assertEqual(plan["LOW_MEM_MODE"], "0")
        self.assertEqual(plan["NODE_HEAP_MB"], "")

    def test_explicit_overrides_take_precedence(self) -> None:
        plan = _plan(
            {
                "ANTEROOM_HOST_MEM_GB": "8",
                "ANTEROOM_CHECK_WORKERS": "3",
                "ANTEROOM_VITEST_WORKERS": "1",
                "ANTEROOM_CHECK_SERIAL": "0",
            }
        )
        self.assertEqual(plan["PYTEST_WORKERS"], "3")
        self.assertEqual(plan["VITEST_WORKERS"], "1")
        self.assertEqual(plan["LOW_MEM_MODE"], "0")
        self.assertEqual(plan["NODE_HEAP_MB"], "")

    def test_existing_node_heap_option_is_preserved(self) -> None:
        plan = _plan(
            {
                "ANTEROOM_HOST_MEM_GB": "8",
                "NODE_OPTIONS": "--max-old-space-size=4096",
            }
        )
        self.assertEqual(plan["LOW_MEM_MODE"], "1")
        self.assertEqual(plan["NODE_HEAP_MB"], "")


if __name__ == "__main__":
    unittest.main()
