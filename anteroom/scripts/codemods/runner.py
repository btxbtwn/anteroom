#!/usr/bin/env python3
"""Span-based Python AST codemod runner.

Applies exact character-offset edits derived from Python's AST so comments,
blank lines, and untouched formatting stay intact (unlike ast.unparse or regex
find-and-replace).
"""
from __future__ import annotations

import ast
import difflib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TextEdit:
    """One half-open byte/character span replacement in a source string."""

    start: int
    end: int
    replacement: str
    reason: str = ""


def line_offsets(source: str) -> list[int]:
    """Return 1-indexed line start offsets into source (index 0 unused)."""
    offsets = [0, 0]
    pos = 0
    for line in source.splitlines(keepends=True):
        pos += len(line)
        offsets.append(pos)
    return offsets


def node_span(source: str, node: ast.AST, offsets: list[int] | None = None) -> tuple[int, int]:
    """Return exact (start, end) character offsets in source for an AST node."""
    lineno = getattr(node, "lineno", None)
    col_offset = getattr(node, "col_offset", None)
    end_lineno = getattr(node, "end_lineno", None)
    end_col_offset = getattr(node, "end_col_offset", None)
    if lineno is None or col_offset is None or end_lineno is None or end_col_offset is None:
        raise ValueError(f"AST node {type(node).__name__} lacks source span coordinates")
    table = offsets if offsets is not None else line_offsets(source)
    # AST col_offset values are UTF-8 byte offsets within each line.
    start_line_bytes = source[table[lineno] : table[lineno + 1] if lineno + 1 < len(table) else len(source)].encode("utf-8")
    end_line_bytes = source[table[end_lineno] : table[end_lineno + 1] if end_lineno + 1 < len(table) else len(source)].encode("utf-8")
    start_char = table[lineno] + len(start_line_bytes[:col_offset].decode("utf-8"))
    end_char = table[end_lineno] + len(end_line_bytes[:end_col_offset].decode("utf-8"))
    return start_char, end_char


def apply_edits(source: str, edits: list[TextEdit]) -> str:
    """Apply non-overlapping TextEdits to source and verify valid Python syntax."""
    if not edits:
        return source
    ordered = sorted(edits, key=lambda e: (e.start, e.end))
    for prev, curr in zip(ordered, ordered[1:], strict=False):
        if curr.start < prev.end:
            raise ValueError(f"Overlapping edits: {prev} and {curr}")
    out = source
    for edit in reversed(ordered):
        out = out[: edit.start] + edit.replacement + out[edit.end :]
    ast.parse(out)
    return out


def run_codemod(
    paths: list[Path],
    plan_edits: Callable[[Path, str], list[TextEdit]],
    *,
    write: bool = False,
) -> dict[str, dict[str, object]]:
    """Run a codemod planner across paths; returns per-file summary with diffs."""
    changed: dict[str, dict[str, object]] = {}
    for path in sorted(paths):
        original = path.read_text(encoding="utf-8")
        edits = plan_edits(path, original)
        if not edits:
            continue
        updated = apply_edits(original, edits)
        if updated == original:
            continue
        diff = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                updated.splitlines(keepends=True),
                fromfile=str(path),
                tofile=str(path),
            )
        )
        if write:
            path.write_text(updated, encoding="utf-8")
        changed[str(path)] = {
            "edit_count": len(edits),
            "reasons": [e.reason for e in edits if e.reason],
            "diff": diff,
        }
    return changed
