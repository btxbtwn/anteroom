#!/usr/bin/env python3
"""Diff-aware verification planner for Anteroom changes.

Inspects changed files (from ``git diff`` against ``origin/main`` plus untracked
files, or explicit ``--files``) and emits the exact verification stack an agent
must run before opening or marking a PR ready:

- isolated sandbox mode (``./sandbox.sh`` or ``./sandbox.sh --hosted``) and
  ``anteroom/scripts/capture-evidence.mjs`` flows for touched Web UI screens;
- ``code-proof`` Breeze formal check when high-stakes decision/math logic changed;
- shared API contract, Alembic migration, Chrome extension form-sweep, iOS
  sandbox, and ``changelog.d/`` checks when applicable;
- ``./check.sh`` and a fresh clean-context pre-PR review pass.

Strictly read-only: never modifies files, runs builds, or contacts networks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_UI_FLOWS: tuple[str, ...] = ("today", "inventory", "editor")

UI_FLOW_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("today", ("today", "commandcenter", "command_center", "needsattention", "needs_attention", "goals")),
    ("inventory", ("inventory", "bulk", "table", "filter", "label")),
    ("editor", ("editor", "listing", "marketplaceform", "marketplace_form", "photo", "draft", "specifics")),
    ("analytics", ("analytics", "sales", "profit", "pnl", "offer", "aging", "tax")),
    ("automations", ("automation", "relist", "schedule", "cadence", "autodelist")),
    ("settings", ("settings", "connection", "provider", "bridge", "account", "billing", "subscription", "mcp")),
    ("assistant", ("assistant", "chat", "thread")),
)

HIGH_STAKES_PATH_HINTS: tuple[str, ...] = (
    "sale_delist",
    "delist",
    "publish",
    "native_marketplace",
    "mcp_marketplace",
    "auto_relist",
    "relist",
    "pricing",
    "offer",
    "schedule",
    "cadence",
    "profit",
    "pnl",
    "tax",
    "expense",
    "order_sync",
)

HOSTED_HINTS: tuple[str, ...] = (
    "deploy/fly/",
    "anteroom/hosted-e2e/",
    "hosted_",
    "hosted-",
    "supabase",
    "auth",
    "subscription",
    "billing",
)

EXTENSION_FORM_HINTS: tuple[str, ...] = (
    "form-sweep",
    "form_sweep",
    "form-builder",
    "form_builder",
    "value-matrix",
    "value_matrix",
    "filler",
    "marketplaces/",
)

MARKETPLACES: tuple[str, ...] = ("ebay", "poshmark", "mercari", "depop", "etsy")

IGNORED_TEST_SEGMENTS: tuple[str, ...] = (
    "/tests/",
    "/test/",
    "/__tests__/",
    "/e2e/",
    "/hosted-e2e/",
)


@dataclass(frozen=True)
class VerificationStep:
    id: str
    title: str
    command: str
    reason: str
    required: bool = True


@dataclass(frozen=True)
class VerificationPlan:
    files: tuple[str, ...]
    sandbox_mode: str | None
    ui_flows: tuple[str, ...]
    needs_reduced_motion: bool
    needs_code_proof: bool
    needs_changelog: bool
    steps: tuple[VerificationStep, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "files": list(self.files),
            "sandbox_mode": self.sandbox_mode,
            "ui_flows": list(self.ui_flows),
            "needs_reduced_motion": self.needs_reduced_motion,
            "needs_code_proof": self.needs_code_proof,
            "needs_changelog": self.needs_changelog,
            "steps": [
                {
                    "id": s.id,
                    "title": s.title,
                    "command": s.command,
                    "reason": s.reason,
                    "required": s.required,
                }
                for s in self.steps
            ],
        }


def _normalize_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _is_test_path(path: str) -> bool:
    padded = f"/{path.lower()}"
    if any(seg in padded for seg in IGNORED_TEST_SEGMENTS):
        return True
    name = Path(path).name.lower()
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    )


def _is_web_ui_path(path: str) -> bool:
    return (
        path.startswith("anteroom/src/")
        or path.startswith("anteroom/public/")
        or path == "anteroom/index.html"
    ) and not _is_test_path(path)


def _is_high_stakes_logic_path(path: str) -> bool:
    if _is_test_path(path):
        return False
    if not (path.startswith("anteroom/server/anteroom/") and path.endswith(".py")):
        return False
    if path.startswith("anteroom/server/anteroom/migrations/"):
        return False
    stem = Path(path).stem.lower()
    return any(hint in stem for hint in HIGH_STAKES_PATH_HINTS)


def _infer_ui_flows(web_ui_files: list[str]) -> tuple[str, ...]:
    matched: list[str] = []
    for path in web_ui_files:
        # Match against the path below anteroom/src/ or anteroom/public/ so
        # ancestor directory names never cause false positives.
        rel = path
        for prefix in ("anteroom/src/", "anteroom/public/"):
            if rel.startswith(prefix):
                rel = rel[len(prefix) :]
                break
        lowered = rel.lower()
        for flow, hints in UI_FLOW_HINTS:
            if flow not in matched and any(hint in lowered for hint in hints):
                matched.append(flow)
    if not matched:
        return DEFAULT_UI_FLOWS
    return tuple(matched)


def _infer_extension_marketplaces(extension_files: list[str]) -> tuple[str, ...]:
    matched: list[str] = []
    for path in extension_files:
        lowered = path.lower()
        for mp in MARKETPLACES:
            if mp not in matched and (f"/{mp}/" in lowered or f"/{mp}." in lowered or f"{mp}-" in lowered or f"{mp}_" in lowered):
                matched.append(mp)
    return tuple(matched)


def plan_verification(raw_files: list[str] | tuple[str, ...]) -> VerificationPlan:
    files = tuple(sorted({_normalize_path(f) for f in raw_files if _normalize_path(f)}))
    steps: list[VerificationStep] = []

    web_ui_files = [f for f in files if _is_web_ui_path(f)]
    touches_hosted = any(any(hint in f.lower() for hint in HOSTED_HINTS) for f in files)
    touches_anteroom = any(f.startswith("anteroom/") for f in files)
    touches_contract = any(
        f == "anteroom/server/anteroom/routes/api_contract.py" or f.startswith("contracts/")
        for f in files
    )
    touches_migrations = any(
        f.startswith("anteroom/server/anteroom/migrations/")
        or f.startswith("anteroom/server/anteroom/models/")
        for f in files
    )
    extension_form_files = [
        f
        for f in files
        if f.startswith("anteroom-extension/")
        and not _is_test_path(f)
        and any(hint in f.lower() for hint in EXTENSION_FORM_HINTS)
    ]
    touches_extension_forms = bool(extension_form_files)
    touches_ios = any(f.startswith("anteroom-ios/") or f.startswith("contracts/") for f in files)
    high_stakes_files = [f for f in files if _is_high_stakes_logic_path(f)]

    sandbox_mode: str | None = None
    ui_flows: tuple[str, ...] = ()
    needs_reduced_motion = False

    if web_ui_files:
        sandbox_mode = "hosted" if touches_hosted else "local"
        ui_flows = _infer_ui_flows(web_ui_files)
        needs_reduced_motion = True
        sandbox_cmd = "./sandbox.sh --hosted" if sandbox_mode == "hosted" else "./sandbox.sh"
        sandbox_url = (
            "http://127.0.0.1:5175/cloud.html"
            if sandbox_mode == "hosted"
            else "http://127.0.0.1:5174"
        )
        flows_csv = ",".join(ui_flows)
        steps.append(
            VerificationStep(
                id="sandbox-evidence",
                title="Capture desktop + phone sandbox evidence",
                command=(
                    f"{sandbox_cmd}  # in background, then:\n"
                    f"node anteroom/scripts/capture-evidence.mjs "
                    f"--url {sandbox_url} --flows {flows_csv} --out /tmp/anteroom-evidence"
                ),
                reason=(
                    f"Web UI changed ({len(web_ui_files)} file(s)); verify rendered desktop + phone "
                    "screens, normal + reduced motion, and zero console/page/HTTP>=400 errors."
                ),
            )
        )

    if high_stakes_files:
        steps.append(
            VerificationStep(
                id="code-proof",
                title="Run code-proof Breeze formal edge-case check",
                command="code-proof (Breeze wp lane) on: " + ", ".join(high_stakes_files),
                reason=(
                    "High-stakes decision/math logic changed (publishing/delisting, pricing/relist, "
                    "scheduling, or P&L); verify boundary conditions before PR."
                ),
            )
        )

    if touches_contract:
        steps.append(
            VerificationStep(
                id="api-contract",
                title="Verify shared API contract sync",
                command="python anteroom/scripts/api-contract.py --check",
                reason="Shared web/iPhone API contract files changed; confirm generated clients match.",
            )
        )

    if touches_migrations:
        steps.append(
            VerificationStep(
                id="migrations",
                title="Verify dual-dialect Alembic migrations",
                command="cd anteroom && .venv/bin/python -m pytest -q server/tests/test_schema_migrations.py",
                reason="Models or Alembic migrations changed; verify single head and SQLite/Postgres parity.",
            )
        )

    if touches_extension_forms:
        marketplaces = _infer_extension_marketplaces(extension_form_files) or ("<marketplace>",)
        sweep_cmds = "\n".join(
            f"node anteroom-extension/tools/form-sweep/{mp}/sweep.js "
            f"&& node anteroom-extension/tools/form-sweep/{mp}/compare.js"
            for mp in marketplaces
        )
        steps.append(
            VerificationStep(
                id="extension-forms",
                title="Verify marketplace form matrix & sweep",
                command=(
                    f"{sweep_cmds}\n"
                    "cd anteroom && .venv/bin/python -m pytest -q server/tests/test_marketplace_value_matrix.py "
                    "&& node --test ../anteroom-extension/tests/marketplace-value-matrix.test.js"
                ),
                reason="Extension marketplace form-builder files changed; run native sweep/compare and verify form matrix parity.",
            )
        )

    if touches_ios:
        steps.append(
            VerificationStep(
                id="ios-sandbox",
                title="Run iPhone model & sandbox checks (macOS)",
                command="./anteroom-ios/tools/test-models.sh && ./anteroom-ios/test-sandbox.sh",
                reason="iPhone app or shared contracts changed.",
            )
        )

    if touches_anteroom:
        steps.append(
            VerificationStep(
                id="changelog",
                title="Verify seller-facing changelog note",
                command="python anteroom/scripts/check-changelog.py --base origin/main",
                reason="PR touches anteroom/; add changelog.d/<branch-slug>.md (never edit VERSION or CHANGELOG.md).",
            )
        )

    steps.append(
        VerificationStep(
            id="check-sh",
            title="Run local CI mirror",
            command="./check.sh",
            reason="Run the exact CI suite for changed components (use ./check.sh --fast while iterating).",
        )
    )

    steps.append(
        VerificationStep(
            id="checker-review",
            title="Run one fresh clean-context pre-PR review",
            command="Follow AGENTS.md Review guidelines (fresh read-only pass on origin/main...HEAD)",
            reason="Independent read-only check of AGENTS.md invariants and boundary inputs before opening PR.",
        )
    )

    steps.append(
        VerificationStep(
            id="final-tree",
            title="Confirm the verified working tree after cleanup",
            command="python3 scripts/verify_change.py --verified-tree <id-from-check.sh>",
            reason="If files changed, rerun verification. Rerun affected checks after dependency cleanup even for ignored files.",
        )
    )

    return VerificationPlan(
        files=files,
        sandbox_mode=sandbox_mode,
        ui_flows=ui_flows,
        needs_reduced_motion=needs_reduced_motion,
        needs_code_proof=bool(high_stakes_files),
        needs_changelog=touches_anteroom,
        steps=tuple(steps),
    )


def detect_changed_files(base: str = "origin/main", repo_root: Path = REPO_ROOT) -> list[str]:
    git_base = ["git", "-C", str(repo_root)]
    merge_base = subprocess.run(
        [*git_base, "merge-base", "HEAD", base],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    diff_ref = merge_base.stdout.strip() if merge_base.returncode == 0 and merge_base.stdout.strip() else "HEAD"
    diff = subprocess.run(
        [*git_base, "diff", "--name-only", diff_ref],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    untracked = subprocess.run(
        [*git_base, "ls-files", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    combined = diff.stdout.splitlines() + untracked.stdout.splitlines()
    return sorted({_normalize_path(p) for p in combined if _normalize_path(p)})


def render_text(plan: VerificationPlan) -> str:
    lines = [
        f"Changed files: {len(plan.files)}",
        f"Sandbox mode: {plan.sandbox_mode or 'none'}",
    ]
    if plan.ui_flows:
        lines.append(f"UI flows: {', '.join(plan.ui_flows)}")
    lines.append(f"code-proof Breeze: {'required' if plan.needs_code_proof else 'not required'}")
    lines.append(f"changelog.d note: {'required' if plan.needs_changelog else 'not required'}")
    lines.append("")
    lines.append("Verification plan:")
    for idx, step in enumerate(plan.steps, 1):
        lines.append(f"{idx}. [{step.id}] {step.title}")
        lines.append(f"   Reason: {step.reason}")
        for cmd_line in step.command.splitlines():
            lines.append(f"   $ {cmd_line}")
    return "\n".join(lines)


def render_markdown(plan: VerificationPlan) -> str:
    lines = ["## Verification Evidence", ""]
    for step in plan.steps:
        one_line_cmd = " ; ".join(part.strip() for part in step.command.splitlines() if part.strip())
        lines.append(f"- [ ] **{step.title}** (`{step.id}`): `{one_line_cmd}`")
    if plan.ui_flows:
        lines.append(
            f"- [ ] **Visual evidence**: attached desktop + phone screenshots for "
            f"`{', '.join(plan.ui_flows)}` (normal + reduced motion, `evidence.json` totalErrors = 0)"
        )
    return "\n".join(lines)


def tree_id(repo_root: Path = REPO_ROOT) -> str:
    """Hash actual tracked and nonignored untracked files, independent of staging."""
    paths = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo_root, capture_output=True, check=True, timeout=30,
    ).stdout.split(b"\0")
    tree = hashlib.sha256()
    checked_dirs = {repo_root}
    for raw in sorted(set(paths) - {b""}):
        path = repo_root / os.fsdecode(raw)
        parent = repo_root
        for part in path.relative_to(repo_root).parts[:-1]:
            parent = parent / part
            if parent not in checked_dirs:
                if parent.is_symlink():
                    raise ValueError("Tracked directory replaced by a symlink")
                checked_dirs.add(parent)
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue  # Tracked deletion.
        tree.update(raw + b"\0")
        if stat.S_ISLNK(mode):
            tree.update(b"link:" + os.fsencode(os.readlink(path)) + b"\0")
        elif stat.S_ISREG(mode):
            tree.update(b"exec:" if mode & 0o111 else b"file:")
            content = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    content.update(block)
            tree.update(content.digest())
        else:
            raise ValueError("Unsupported worktree entry")
    return tree.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base",
        default="origin/main",
        help="Git ref to diff against when --files is not provided (default: origin/main).",
    )
    parser.add_argument(
        "--files",
        nargs="*",
        help="Explicit list of changed file paths (skips git diff).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="Output machine-readable JSON.")
    mode.add_argument(
        "--markdown",
        action="store_true",
        help="Output a PR Verification Evidence markdown checklist.",
    )
    mode.add_argument("--tree-id", action="store_true", help="Print a content ID for this worktree.")
    mode.add_argument("--verified-tree", metavar="ID", help="Fail if the worktree differs from the verified ID.")
    args = parser.parse_args(argv)

    if args.tree_id or args.verified_tree is not None:
        if args.files is not None:
            parser.error("Working-tree checks cannot use --files")
        try:
            current = tree_id()
        except (OSError, ValueError, subprocess.SubprocessError):
            print("Could not verify working-tree contents.", file=sys.stderr)
            return 2
        if args.tree_id:
            print(current)
        elif current != args.verified_tree:
            print("Working tree changed since verification. Recheck the final files.", file=sys.stderr)
            return 1
        else:
            print("Working tree matches the verified files.")
        return 0

    files = list(args.files) if args.files is not None else detect_changed_files(args.base)
    plan = plan_verification(files)

    if args.json:
        print(json.dumps(plan.to_dict(), indent=2))
    elif args.markdown:
        print(render_markdown(plan))
    else:
        print(render_text(plan))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
