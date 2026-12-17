from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ANTEROOM_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ANTEROOM_ROOT / "scripts" / "benchmark-hotpaths.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("benchmark_hotpaths", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["benchmark_hotpaths"] = module
    spec.loader.exec_module(module)
    return module


def test_comparison_rows_report_tail_latency_alongside_the_median() -> None:
    module = _load_module()
    before = {"p50_ms": 100.0, "p95_ms": 400.0, "sql_queries": 20, "digest": "same"}
    after = {"p50_ms": 50.0, "p95_ms": 200.0, "sql_queries": 5, "digest": "same"}
    row = module._comparison_row("GET /api/example", before, after)
    assert row["p50_speedup"] == 2.0
    assert row["p95_speedup"] == 2.0
    assert row["before_p95_ms"] == 400.0
    assert row["after_p95_ms"] == 200.0
    assert row["parity_ok"] is True

    regression = module._comparison_row("GET /api/tail", before,
                                         {"p50_ms": 50.0, "p95_ms": 800.0, "sql_queries": 5, "digest": "same"})
    assert regression["p50_speedup"] == 2.0
    assert regression["p95_speedup"] == 0.5
