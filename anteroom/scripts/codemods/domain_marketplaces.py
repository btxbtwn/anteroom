#!/usr/bin/env python3
"""AST codemod: replace hardcoded direct-marketplace tuple/set literals with canonical domain constants.

Usage:
    python scripts/codemods/domain_marketplaces.py --check server/anteroom
    python scripts/codemods/domain_marketplaces.py --write server/anteroom/services/example.py
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

from anteroom.domain.marketplaces import DIRECT_MARKETPLACES

try:
    from scripts.codemods.runner import TextEdit, line_offsets, node_span, run_codemod
except ImportError:  # pragma: no cover - direct CLI execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from scripts.codemods.runner import TextEdit, line_offsets, node_span, run_codemod

_CANONICAL_SET = frozenset(DIRECT_MARKETPLACES)


def _is_literal_of_markets(node: ast.AST) -> bool:
    if not isinstance(node, ast.Subscript):
        return False
    value = node.value
    is_literal = (isinstance(value, ast.Name) and value.id == "Literal") or (
        isinstance(value, ast.Attribute) and value.attr == "Literal"
    )
    if not is_literal:
        return False
    elts = _string_literal_elements(node.slice)
    return elts is not None and len(elts) == len(_CANONICAL_SET) and frozenset(elts) == _CANONICAL_SET


def _string_literal_elements(node: ast.AST) -> list[str] | None:
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return None
    values: list[str] = []
    for elt in node.elts:
        if not isinstance(elt, ast.Constant) or not isinstance(elt.value, str):
            return None
        values.append(elt.value)
    return values


def _is_frozenset_of_markets(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if not (isinstance(node.func, ast.Name) and node.func.id == "frozenset"):
        return False
    if len(node.args) != 1 or node.keywords:
        return False
    elts = _string_literal_elements(node.args[0])
    return elts is not None and len(elts) == len(_CANONICAL_SET) and frozenset(elts) == _CANONICAL_SET


def _line_end_offset(stmt: ast.AST, source: str, offsets: list[int]) -> int:
    end_lineno = getattr(stmt, "end_lineno", None)
    if end_lineno is None:
        return len(source)
    next_line_idx = end_lineno + 1
    if next_line_idx < len(offsets):
        return offsets[next_line_idx]
    return len(source)


def _find_import_insert_offset(tree: ast.Module, source: str, offsets: list[int]) -> tuple[int, bool]:
    """Return (offset, needs_leading_newline) after the last top-level import/docstring line."""
    last_import_end = 0
    for idx, stmt in enumerate(tree.body):
        if idx == 0 and isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            last_import_end = _line_end_offset(stmt, source, offsets)
            continue
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            last_import_end = _line_end_offset(stmt, source, offsets)
            continue
        break
    needs_newline = last_import_end > 0 and source[last_import_end - 1] != "\n"
    return last_import_end, needs_newline


def _imported_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "anteroom.domain.marketplaces":
            for alias in stmt.names:
                names.add(alias.asname or alias.name)
    return names


def plan_domain_marketplace_edits(path: Path, source: str) -> list[TextEdit]:
    """Plan span-preserving AST edits replacing duplicated direct-marketplace literals."""
    if path.name == "marketplaces.py" and path.parent.name == "domain":
        return []
    tree = ast.parse(source, filename=str(path))
    offsets = line_offsets(source)
    imported = _imported_names(tree)
    edits: list[TextEdit] = []
    need_tuple = False
    need_set = False
    need_literal = False

    # Walk top-down and avoid replacing nested literals already inside a replaced Literal[...] or frozenset(...).
    def visit(node: ast.AST) -> None:
        nonlocal need_tuple, need_set, need_literal
        if _is_literal_of_markets(node):
            start, end = node_span(source, node, offsets)
            edits.append(TextEdit(start, end, "DirectMarketplace", "use canonical DirectMarketplace type"))
            need_literal = True
            return
        if _is_frozenset_of_markets(node):
            start, end = node_span(source, node, offsets)
            edits.append(TextEdit(start, end, "DIRECT_MARKETPLACE_SET", "use canonical DIRECT_MARKETPLACE_SET"))
            need_set = True
            return
        if isinstance(node, ast.Tuple):
            elts = _string_literal_elements(node)
            if elts == list(DIRECT_MARKETPLACES):
                start, end = node_span(source, node, offsets)
                edits.append(TextEdit(start, end, "DIRECT_MARKETPLACES", "use canonical DIRECT_MARKETPLACES"))
                need_tuple = True
                return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    if not edits:
        return []

    insert_at, needs_newline = _find_import_insert_offset(tree, source, offsets)
    missing_imports: list[str] = []
    if need_tuple and "DIRECT_MARKETPLACES" not in imported:
        missing_imports.append("DIRECT_MARKETPLACES")
    if need_set and "DIRECT_MARKETPLACE_SET" not in imported:
        missing_imports.append("DIRECT_MARKETPLACE_SET")
    if need_literal and "DirectMarketplace" not in imported:
        missing_imports.append("DirectMarketplace")
    if missing_imports:
        prefix = "\n" if needs_newline else ""
        import_stmt = f"{prefix}from anteroom.domain.marketplaces import {', '.join(sorted(missing_imports))}\n"
        edits.append(TextEdit(insert_at, insert_at, import_stmt, "import canonical marketplace symbol"))
    return edits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Report matching files and exit non-zero if any need rewriting")
    mode.add_argument("--write", action="store_true", help="Apply AST edits in place")
    parser.add_argument("paths", nargs="+", type=Path, help="Python files or directories to scan")
    args = parser.parse_args(argv)

    py_files: list[Path] = []
    for target in args.paths:
        if target.is_dir():
            py_files.extend(p for p in sorted(target.rglob("*.py")) if "migrations" not in p.parts)
        elif target.is_file():
            py_files.append(target)

    results = run_codemod(py_files, plan_domain_marketplace_edits, write=args.write)
    for file_path, info in results.items():
        print(f"{file_path}: {info['edit_count']} edit(s)")
        print(info["diff"])
    if args.check and results:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
