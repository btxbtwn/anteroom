#!/usr/bin/env python3
"""Unit tests for anteroom/scripts/test-diagnose.py."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent / "test-diagnose.py"
SPEC = importlib.util.spec_from_file_location("test_diagnose", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
MOD = importlib.util.module_from_spec(SPEC)
sys.modules["test_diagnose"] = MOD
SPEC.loader.exec_module(MOD)


class TestDiagnoseParsers(unittest.TestCase):
    def test_parse_junit_xml_sorts_slowest_first(self) -> None:
        xml = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="3">
    <testcase classname="tests.test_a" name="test_fast" time="0.012" />
    <testcase classname="tests.test_a" name="test_slow" time="0.450"><failure message="boom"/></testcase>
    <testcase classname="tests.test_a" name="test_skip" time="0.001"><skipped/></testcase>
  </testsuite>
</testsuites>
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "junit.xml"
            p.write_text(xml, encoding="utf-8")
            parsed = MOD.parse_junit_xml(p)
            self.assertEqual([t.name for t in parsed], [
                "tests.test_a::test_slow",
                "tests.test_a::test_fast",
                "tests.test_a::test_skip",
            ])
            self.assertEqual([t.status for t in parsed], ["failed", "passed", "skipped"])
            self.assertEqual(parsed[0].duration_ms, 450.0)

    def test_parse_vitest_json_sorts_slowest_first(self) -> None:
        payload = {
            "testResults": [
                {
                    "assertionResults": [
                        {"fullName": "suite fast", "duration": 4.2, "status": "passed"},
                        {"fullName": "suite slow", "duration": 310.5, "status": "failed"},
                    ]
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "vitest.json"
            p.write_text(json.dumps(payload), encoding="utf-8")
            parsed = MOD.parse_vitest_json(p)
            self.assertEqual([t.name for t in parsed], ["suite slow", "suite fast"])
            self.assertEqual(parsed[0].duration_ms, 310.5)
            self.assertEqual(parsed[0].status, "failed")


if __name__ == "__main__":
    unittest.main()
