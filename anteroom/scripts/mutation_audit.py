#!/usr/bin/env python3
"""Scoped AST mutation testing harness for Anteroom's safety-critical invariants.

Mutates a targeted Python module in an isolated temporary overlay (never modifying
working-tree files in place) and executes the paired pytest suite against each
mutant to measure kill rate and pinpoint surviving mutants.

Usage:
    python scripts/mutation_audit.py --list-only --preset safety-invariants
    python scripts/mutation_audit.py --target server/anteroom/services/marketplace_delist.py \
        --tests server/tests/test_marketplace_delist.py --max-mutants 25
    python scripts/mutation_audit.py --preset safety-invariants --max-mutants 40 --json-out /tmp/mut.json
"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ANTEROOM_ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = ANTEROOM_ROOT / "server"

SAFETY_PRESETS: dict[str, list[tuple[str, list[str]]]] = {
    "safety-invariants": [
        (
            "server/anteroom/services/marketplace_delist.py",
            ["server/tests/test_marketplace_delist.py", "server/tests/test_sale_delist_state_machine.py"],
        ),
        (
            "server/anteroom/services/sale_delist_followup.py",
            ["server/tests/test_sale_delist_followup.py"],
        ),
        (
            "server/anteroom/services/draft_scheduling.py",
            ["server/tests/test_draft_scheduling_state_machine.py"],
        ),
        (
            "server/anteroom/services/mcp_marketplace_tools.py",
            ["server/tests/test_mcp_marketplace_tools.py"],
        ),
        (
            "server/anteroom/services/feature_flags.py",
            ["server/tests/test_correlation_and_feature_flags.py"],
        ),
    ],
}

_COMPARE_SWAPS: dict[type[ast.cmpop], tuple[str, type[ast.cmpop]]] = {
    ast.Eq: ("compare_eq", ast.NotEq),
    ast.NotEq: ("compare_eq", ast.Eq),
    ast.Is: ("compare_is", ast.IsNot),
    ast.IsNot: ("compare_is", ast.Is),
    ast.In: ("compare_in", ast.NotIn),
    ast.NotIn: ("compare_in", ast.In),
    ast.Lt: ("compare_order", ast.LtE),
    ast.LtE: ("compare_order", ast.Lt),
    ast.Gt: ("compare_order", ast.GtE),
    ast.GtE: ("compare_order", ast.Gt),
}

_BOOLOP_SWAPS: dict[type[ast.boolop], type[ast.boolop]] = {
    ast.And: ast.Or,
    ast.Or: ast.And,
}


@dataclass(frozen=True)
class MutantSpec:
    mutant_id: str
    file: str
    lineno: int
    kind: str
    description: str
    node_path: tuple[int, ...]


@dataclass(frozen=True)
class MutantResult:
    mutant_id: str
    file: str
    lineno: int
    kind: str
    description: str
    status: str  # "killed" | "survived" | "timeout" | "error"
    duration_ms: int


def _is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _is_main_guard(node: ast.If) -> bool:
    if not isinstance(node.test, ast.Compare) or len(node.test.ops) != 1 or len(node.test.comparators) != 1:
        return False
    left, right = node.test.left, node.test.comparators[0]
    return (
        isinstance(node.test.ops[0], ast.Eq)
        and isinstance(left, ast.Name)
        and left.id == "__name__"
        and isinstance(right, ast.Constant)
        and right.value == "__main__"
    )


def _is_log_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in {"debug", "info", "warning", "error", "exception", "critical"}:
        if isinstance(func.value, ast.Name) and func.value.id in {"log", "logger", "_log", "logging"}:
            return True
    return False


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _walk_executable(node: ast.AST, path: tuple[int, ...] = ()):
    """Yield (node, indexed_child_path) skipping annotations, TYPE_CHECKING, __main__, and log calls."""
    if isinstance(node, ast.If) and (_is_type_checking_guard(node) or _is_main_guard(node)):
        return
    if isinstance(node, ast.Call) and _is_log_call(node):
        return
    yield node, path

    skip_fields = {"annotation", "returns", "type_comment", "type_params"}
    child_idx = 0
    for field_name, value in ast.iter_fields(node):
        if field_name in skip_fields:
            continue
        if isinstance(value, list):
            for i, item in enumerate(value):
                if isinstance(item, ast.AST):
                    if field_name == "body" and i == 0 and _is_docstring_stmt(item):
                        child_idx += 1
                        continue
                    yield from _walk_executable(item, (*path, child_idx))
                    child_idx += 1
        elif isinstance(value, ast.AST):
            yield from _walk_executable(value, (*path, child_idx))
            child_idx += 1


def _resolve_node(tree: ast.AST, path: tuple[int, ...]) -> ast.AST:
    skip_fields = {"annotation", "returns", "type_comment", "type_params"}
    current: ast.AST = tree
    for step in path:
        children: list[ast.AST] = []
        for field_name, value in ast.iter_fields(current):
            if field_name in skip_fields:
                continue
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        children.append(item)
            elif isinstance(value, ast.AST):
                children.append(value)
        current = children[step]
    return current


def discover_mutants(source: str, rel_file: str) -> list[MutantSpec]:
    """Discover deterministic, high-signal AST mutation points in Python source."""
    tree = ast.parse(source, filename=rel_file)
    specs: list[MutantSpec] = []
    seq = 0

    for node, path in _walk_executable(tree):
        lineno = getattr(node, "lineno", 0)
        if isinstance(node, ast.Constant) and isinstance(node.value, bool):
            seq += 1
            flipped = not node.value
            specs.append(
                MutantSpec(
                    mutant_id=f"{Path(rel_file).stem}:L{lineno}:#{seq}",
                    file=rel_file,
                    lineno=lineno,
                    kind="bool_literal",
                    description=f"flip {node.value!r} -> {flipped!r}",
                    node_path=path,
                )
            )
        elif isinstance(node, ast.Compare) and len(node.ops) == 1:
            op_type = type(node.ops[0])
            if op_type in _COMPARE_SWAPS:
                kind, replacement = _COMPARE_SWAPS[op_type]
                seq += 1
                specs.append(
                    MutantSpec(
                        mutant_id=f"{Path(rel_file).stem}:L{lineno}:#{seq}",
                        file=rel_file,
                        lineno=lineno,
                        kind=kind,
                        description=f"replace {op_type.__name__} -> {replacement.__name__}",
                        node_path=path,
                    )
                )
        elif isinstance(node, ast.BoolOp):
            op_type = type(node.op)
            if op_type in _BOOLOP_SWAPS:
                replacement = _BOOLOP_SWAPS[op_type]
                seq += 1
                specs.append(
                    MutantSpec(
                        mutant_id=f"{Path(rel_file).stem}:L{lineno}:#{seq}",
                        file=rel_file,
                        lineno=lineno,
                        kind="bool_op",
                        description=f"replace {op_type.__name__} -> {replacement.__name__}",
                        node_path=path,
                    )
                )
        elif isinstance(node, ast.If) and not (
            isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not)
        ):
            seq += 1
            specs.append(
                MutantSpec(
                    mutant_id=f"{Path(rel_file).stem}:L{lineno}:#{seq}",
                    file=rel_file,
                    lineno=lineno,
                    kind="negate_guard",
                    description="negate if-condition",
                    node_path=path,
                )
            )
    return specs


def apply_mutant(source: str, spec: MutantSpec) -> str:
    """Return mutated Python source for a single MutantSpec without touching disk."""
    tree = ast.parse(source, filename=spec.file)
    mutated = copy.deepcopy(tree)
    target = _resolve_node(mutated, spec.node_path)

    if spec.kind == "bool_literal" and isinstance(target, ast.Constant) and isinstance(target.value, bool):
        target.value = not target.value
    elif spec.kind.startswith("compare_") and isinstance(target, ast.Compare) and len(target.ops) == 1:
        _, replacement = _COMPARE_SWAPS[type(target.ops[0])]
        target.ops[0] = replacement()
    elif spec.kind == "bool_op" and isinstance(target, ast.BoolOp):
        target.op = _BOOLOP_SWAPS[type(target.op)]()
    elif spec.kind == "negate_guard" and isinstance(target, ast.If):
        target.test = ast.UnaryOp(op=ast.Not(), operand=target.test)
    else:
        raise ValueError(f"Unsupported mutant spec {spec.kind!r} on {type(target).__name__}")

    ast.fix_missing_locations(mutated)
    return ast.unparse(mutated) + "\n"


def _select_evenly(specs: list[MutantSpec], max_mutants: int | None) -> list[MutantSpec]:
    if max_mutants is None or max_mutants <= 0 or len(specs) <= max_mutants:
        return specs
    if max_mutants == 1:
        return [specs[0]]
    step = (len(specs) - 1) / (max_mutants - 1)
    indices = sorted({round(i * step) for i in range(max_mutants)})
    return [specs[i] for i in indices]


def _module_name_for(target_path: Path, server_root: Path) -> str:
    rel = target_path.resolve().relative_to(server_root.resolve())
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _build_overlay(overlay_root: Path, target_path: Path, mutated_source: str, server_root: Path) -> Path:
    """Create a temp directory with mutated source and a sitecustomize import hook.

    Installing a MetaPathFinder at sys.meta_path[0] during Python startup guarantees
    the mutated module shadows both pytest's ``pythonpath`` and installed wheels in
    site-packages, without ever modifying files in the working tree.
    """
    overlay_root.mkdir(parents=True, exist_ok=True)
    module_name = _module_name_for(target_path, server_root)
    mutated_file = overlay_root / "_mutated_target.py"
    mutated_file.write_text(mutated_source, encoding="utf-8")

    hook = (
        "import importlib.abc, importlib.util, sys\n"
        f"_TARGET = {module_name!r}\n"
        f"_PATH = {str(mutated_file)!r}\n"
        "class _MutantFinder(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        if fullname == _TARGET:\n"
        "            return importlib.util.spec_from_file_location(fullname, _PATH)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _MutantFinder())\n"
    )
    (overlay_root / "sitecustomize.py").write_text(hook, encoding="utf-8")
    return overlay_root


def _run_pytest(
    test_paths: list[str],
    *,
    overlay: Path | None,
    data_dir: Path,
    python_exe: str,
    cwd: Path,
    server_root: Path,
    timeout_s: float,
) -> tuple[int | None, str]:
    """Run pytest in an isolated temp data dir with optional mutant overlay; returns (returncode|None_on_timeout, tail)."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("ANTEROOM_PORT", "ANTEROOM_WEB_PORT", "ANTEROOM_TEST_DATABASE_URL")
    }
    existing_py = env.get("PYTHONPATH", "")
    py_entries: list[str] = []
    if overlay is not None:
        py_entries.append(str(overlay))
    py_entries.extend([str(server_root), str(server_root / "tests")])
    if existing_py:
        py_entries.append(existing_py)
    env["PYTHONPATH"] = os.pathsep.join(py_entries)
    env["ANTEROOM_DATA_DIR"] = str(data_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    cmd = [python_exe, "-m", "pytest", "-x", "-q", "--no-header", "--tb=short", *test_paths]
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout_s}s"
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode, combined[-400:]


def _validate_baseline(
    rel: str,
    test_paths: list[str],
    *,
    python_exe: str,
    cwd: Path,
    server_root: Path,
    timeout_s: float,
) -> dict[str, Any] | None:
    """Verify the unmodified test suite passes before trusting mutant kills; returns failure info or None."""
    with tempfile.TemporaryDirectory(prefix="anteroom-mut-base-") as tmp_dir:
        data_dir = Path(tmp_dir) / "data"
        data_dir.mkdir(exist_ok=True)
        returncode, tail = _run_pytest(
            test_paths,
            overlay=None,
            data_dir=data_dir,
            python_exe=python_exe,
            cwd=cwd,
            server_root=server_root,
            timeout_s=timeout_s,
        )
    if returncode == 0:
        return None
    reason = "baseline timed out" if returncode is None else f"baseline pytest exited {returncode}"
    return {
        "file": rel,
        "tests": list(test_paths),
        "returncode": returncode,
        "reason": reason,
        "output_tail": tail,
    }


def evaluate_mutant(
    spec: MutantSpec,
    source: str,
    target_path: Path,
    test_paths: list[str],
    *,
    python_exe: str = sys.executable,
    cwd: Path = ANTEROOM_ROOT,
    server_root: Path = SERVER_ROOT,
    timeout_s: float = 45.0,
) -> MutantResult:
    """Run pytest against a single isolated mutant and classify as killed/survived/timeout/error."""
    mutated_source = apply_mutant(source, spec)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="anteroom-mut-") as tmp_dir:
        tmp = Path(tmp_dir)
        overlay = _build_overlay(tmp / "overlay", target_path, mutated_source, server_root)
        data_dir = tmp / "data"
        data_dir.mkdir(exist_ok=True)
        returncode, _tail = _run_pytest(
            test_paths,
            overlay=overlay,
            data_dir=data_dir,
            python_exe=python_exe,
            cwd=cwd,
            server_root=server_root,
            timeout_s=timeout_s,
        )

    elapsed_ms = round((time.monotonic() - started) * 1000)
    if returncode is None:
        status = "timeout"
    elif returncode == 0:
        status = "survived"
    elif returncode == 1:
        status = "killed"
    else:
        # Collection, internal, usage, or empty-collection failures are audit errors, not mutant kills.
        status = "error"
    return MutantResult(
        mutant_id=spec.mutant_id,
        file=spec.file,
        lineno=spec.lineno,
        kind=spec.kind,
        description=spec.description,
        status=status,
        duration_ms=elapsed_ms,
    )


def run_audit(
    targets: list[tuple[Path, list[str]]],
    *,
    max_mutants_per_file: int | None = None,
    timeout_s: float = 45.0,
    list_only: bool = False,
    python_exe: str = sys.executable,
    cwd: Path = ANTEROOM_ROOT,
    server_root: Path = SERVER_ROOT,
) -> dict[str, Any]:
    """Execute mutation audit across one or more (target_file, test_paths) pairs."""
    all_specs: list[MutantSpec] = []
    results: list[MutantResult] = []
    baseline_failures: list[dict[str, Any]] = []

    for target_path, test_paths in targets:
        rel = (
            target_path.resolve().relative_to(cwd.resolve()).as_posix()
            if target_path.resolve().is_relative_to(cwd.resolve())
            else target_path.name
        )
        source = target_path.read_text(encoding="utf-8")
        discovered = _select_evenly(discover_mutants(source, rel), max_mutants_per_file)
        all_specs.extend(discovered)
        if list_only:
            continue
        baseline_error = _validate_baseline(
            rel,
            test_paths,
            python_exe=python_exe,
            cwd=cwd,
            server_root=server_root,
            timeout_s=timeout_s,
        )
        if baseline_error is not None:
            baseline_failures.append(baseline_error)
            continue
        for spec in discovered:
            results.append(
                evaluate_mutant(
                    spec,
                    source,
                    target_path,
                    test_paths,
                    python_exe=python_exe,
                    cwd=cwd,
                    server_root=server_root,
                    timeout_s=timeout_s,
                )
            )

    killed = sum(1 for r in results if r.status == "killed")
    survived = [r for r in results if r.status == "survived"]
    timeouts = sum(1 for r in results if r.status == "timeout")
    mutant_errors = sum(1 for r in results if r.status == "error")
    errors = len(baseline_failures) + mutant_errors
    evaluated = len(results)
    if list_only:
        kill_rate = 1.0
    elif baseline_failures or evaluated == 0:
        kill_rate = 0.0
    else:
        kill_rate = round(killed / evaluated, 4)

    return {
        "discovered": len(all_specs),
        "evaluated": evaluated,
        "killed": killed,
        "survived": len(survived),
        "timeouts": timeouts,
        "errors": errors,
        "baseline_failures": baseline_failures,
        "kill_rate": kill_rate,
        "surviving_mutants": [asdict(r) for r in survived],
        "results": [asdict(r) for r in results],
        "specs": [asdict(s) for s in all_specs] if list_only else [],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=sorted(SAFETY_PRESETS), help="Built-in safety-invariant target preset")
    parser.add_argument("--target", type=Path, help="Single Python module path relative to anteroom/")
    parser.add_argument("--tests", nargs="+", help="Pytest paths paired with --target")
    parser.add_argument("--max-mutants", type=int, default=20, help="Max evenly-sampled mutants per target file")
    parser.add_argument("--timeout", type=float, default=45.0, help="Per-mutant pytest timeout in seconds")
    parser.add_argument("--min-kill-rate", type=float, default=0.0, help="Fail if kill rate is below threshold (0..1)")
    parser.add_argument("--list-only", action="store_true", help="List discovered mutants without running pytest")
    parser.add_argument("--json-out", type=Path, help="Optional path to write full JSON report")
    args = parser.parse_args(argv)

    targets: list[tuple[Path, list[str]]] = []
    if args.preset:
        for rel_target, rel_tests in SAFETY_PRESETS[args.preset]:
            target_path = ANTEROOM_ROOT / rel_target
            existing_tests = [t for t in rel_tests if (ANTEROOM_ROOT / t).exists()]
            if target_path.is_file() and existing_tests:
                targets.append((target_path, existing_tests))
    if args.target:
        if not args.tests and not args.list_only:
            parser.error("--target requires --tests unless --list-only is set")
        resolved = args.target if args.target.is_absolute() else ANTEROOM_ROOT / args.target
        targets.append((resolved, args.tests or []))

    if not targets:
        parser.error("Provide --preset or --target")

    report = run_audit(
        targets,
        max_mutants_per_file=args.max_mutants,
        timeout_s=args.timeout,
        list_only=args.list_only,
    )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    summary = {k: v for k, v in report.items() if k not in ("results", "specs")}
    print(json.dumps(summary, indent=2))
    if not args.list_only and (report["errors"] > 0 or report["kill_rate"] < args.min_kill_rate):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
