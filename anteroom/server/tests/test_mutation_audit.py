"""Tests for the scoped AST mutation audit harness (scripts/mutation_audit.py)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ANTEROOM_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ANTEROOM_ROOT / "scripts" / "mutation_audit.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("mutation_audit", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["mutation_audit"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_discover_and_apply_mutants_skips_annotations_and_type_checking() -> None:
    mod = _load_module()
    source = (
        '"""Module docstring."""\n'
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    FLAG = True\n\n"
        "def allow_publish(confirm: bool = False, count: int = 0) -> bool:\n"
        "    if confirm and count >= 1:\n"
        "        return True\n"
        "    return False\n"
    )
    mutants = mod.discover_mutants(source, "sample.py")
    # TYPE_CHECKING block is skipped; confirm=False, and/or, >=, if-guard, return True/False are discovered.
    assert len(mutants) >= 5
    assert all(m.lineno >= 6 for m in mutants)
    for spec in mutants:
        mutated = mod.apply_mutant(source, spec)
        assert mutated != source
        compile(mutated, spec.file, "exec")


def test_run_audit_kills_and_reports_surviving_mutants_without_touching_source(tmp_path: Path) -> None:
    mod = _load_module()
    pkg = tmp_path / "server" / "demo_pkg"
    tests_dir = tmp_path / "server" / "tests"
    pkg.mkdir(parents=True)
    tests_dir.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    module_path = pkg / "guard.py"
    original_code = (
        "def may_publish(confirm: bool, remaining: int) -> bool:\n"
        "    if not confirm:\n"
        "        return False\n"
        "    return remaining == 0\n"
    )
    module_path.write_text(original_code, encoding="utf-8")
    # Include a pyproject.toml with pythonpath=["server"] to prove the MetaPathFinder
    # overlay shadows pytest's pythonpath configuration too.
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\npythonpath = ["server"]\n',
        encoding="utf-8",
    )

    # Strong test kills all mutants except an untested helper branch we add in a second test.
    test_path = tests_dir / "test_guard.py"
    test_path.write_text(
        "from demo_pkg.guard import may_publish\n\n"
        "def test_confirm_and_zero_remaining():\n"
        "    assert may_publish(False, 0) is False\n"
        "    assert may_publish(True, 0) is True\n"
        "    assert may_publish(True, 1) is False\n",
        encoding="utf-8",
    )

    report = mod.run_audit(
        [(module_path, [str(test_path)])],
        max_mutants_per_file=20,
        timeout_s=20.0,
        cwd=tmp_path,
        server_root=tmp_path / "server",
    )
    assert report["discovered"] >= 2
    assert report["evaluated"] == report["discovered"]
    assert report["killed"] == report["evaluated"]
    assert report["survived"] == 0
    assert report["kill_rate"] == 1.0
    # Source file on disk is never modified.
    assert module_path.read_text(encoding="utf-8") == original_code


def test_run_audit_detects_surviving_mutant_when_test_is_weak(tmp_path: Path) -> None:
    mod = _load_module()
    pkg = tmp_path / "server" / "demo_weak"
    tests_dir = tmp_path / "server" / "tests"
    pkg.mkdir(parents=True)
    tests_dir.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    module_path = pkg / "policy.py"
    module_path.write_text(
        "def is_safe(enabled: bool) -> bool:\n"
        "    return enabled == True\n",
        encoding="utf-8",
    )
    # Weak test never checks is_safe's return value.
    test_path = tests_dir / "test_policy.py"
    test_path.write_text(
        "from demo_weak.policy import is_safe\n\n"
        "def test_only_calls_function():\n"
        "    is_safe(True)\n",
        encoding="utf-8",
    )

    report = mod.run_audit(
        [(module_path, [str(test_path)])],
        max_mutants_per_file=10,
        timeout_s=20.0,
        cwd=tmp_path,
        server_root=tmp_path / "server",
    )
    assert report["survived"] >= 1
    assert report["kill_rate"] < 1.0


def test_run_audit_reports_baseline_collection_failure_as_error_not_kill(tmp_path: Path) -> None:
    mod = _load_module()
    pkg = tmp_path / "server" / "demo_broken"
    tests_dir = tmp_path / "server" / "tests"
    pkg.mkdir(parents=True)
    tests_dir.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    module_path = pkg / "guard.py"
    module_path.write_text(
        "def allow(confirm: bool) -> bool:\n"
        "    return confirm is True\n",
        encoding="utf-8",
    )
    # Test file fails collection due to a missing dependency; must NOT be counted as kills.
    test_path = tests_dir / "test_broken.py"
    test_path.write_text(
        "import definitely_nonexistent_dependency_xyz\n\n"
        "def test_never_runs():\n"
        "    assert True\n",
        encoding="utf-8",
    )

    report = mod.run_audit(
        [(module_path, [str(test_path)])],
        max_mutants_per_file=10,
        timeout_s=20.0,
        cwd=tmp_path,
        server_root=tmp_path / "server",
    )
    assert report["killed"] == 0
    assert report["evaluated"] == 0
    assert report["errors"] == 1
    assert len(report["baseline_failures"]) == 1
    assert report["kill_rate"] == 0.0
