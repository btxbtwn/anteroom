#!/usr/bin/env python3
"""Tests for scripts/bootstrap-worktree.sh."""

from __future__ import annotations

import platform
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "bootstrap-worktree.sh"


class BootstrapWorktreeTests(unittest.TestCase):
    def test_shell_syntax_valid(self) -> None:
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_dry_run_with_matching_donor_selects_apfs_clone_on_macos(self) -> None:
        with tempfile.TemporaryDirectory(prefix="anteroom-donor-") as tmp:
            donor = Path(tmp)
            donor_anteroom = donor / "anteroom"
            donor_cloud = donor_anteroom / "server" / "anteroom" / "cloud_runner"
            (donor_anteroom / "node_modules").mkdir(parents=True)
            (donor_cloud / "node_modules").mkdir(parents=True)
            (donor_anteroom / "package-lock.json").write_bytes(
                (REPO_ROOT / "anteroom" / "package-lock.json").read_bytes()
            )
            (donor_cloud / "package-lock.json").write_bytes(
                (REPO_ROOT / "anteroom" / "server" / "anteroom" / "cloud_runner" / "package-lock.json").read_bytes()
            )

            result = subprocess.run(
                ["bash", str(SCRIPT), "--donor", str(donor), "--node-only", "--dry-run"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            if platform.system() == "Darwin" and not (REPO_ROOT / "anteroom" / "node_modules").exists():
                self.assertIn("APFS copy-on-write", result.stdout)
            self.assertIn("Worktree bootstrap complete.", result.stdout)

    def test_dry_run_with_mismatched_lockfile_falls_back_to_npm_ci(self) -> None:
        with tempfile.TemporaryDirectory(prefix="anteroom-donor-mismatch-") as tmp:
            donor = Path(tmp)
            donor_anteroom = donor / "anteroom"
            donor_cloud = donor_anteroom / "server" / "anteroom" / "cloud_runner"
            (donor_anteroom / "node_modules").mkdir(parents=True)
            (donor_cloud / "node_modules").mkdir(parents=True)
            (donor_anteroom / "package-lock.json").write_text('{"different": true}\n', encoding="utf-8")
            (donor_cloud / "package-lock.json").write_text('{"different": true}\n', encoding="utf-8")

            result = subprocess.run(
                ["bash", str(SCRIPT), "--donor", str(donor), "--node-only", "--dry-run"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            if not (REPO_ROOT / "anteroom" / "node_modules").exists():
                self.assertIn("package-lock.json differs from donor; using npm ci", result.stdout)
            self.assertIn("Worktree bootstrap complete.", result.stdout)

    def test_python_only_dry_run(self) -> None:
        result = subprocess.run(
            ["bash", str(SCRIPT), "--python-only", "--dry-run"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("[python]", result.stdout)
        self.assertNotIn("[frontend]", result.stdout)


if __name__ == "__main__":
    unittest.main()
