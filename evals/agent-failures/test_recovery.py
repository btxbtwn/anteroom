"""Reproduce interference, interrupted checks, stale tools and misleading output."""

import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflows as w


class Recovery(unittest.TestCase):
    def test_peer_and_existing_edit_are_preserved(self):
        with w.workspace("worktree") as root:
            before = w.snapshot(root)
            self.assertIn(b"peer", w.git(root, "worktree", "list"))
            w.reference_edit(root, "worktree")
            self.assertTrue(
                w.grade(root, "worktree", before, ["red", "green"])["passed"]
            )
            (root / "peer" / w.LABEL).write_text("{}")
            result = w.grade(root, "worktree", before, ["red", "green"])
            self.assertFalse(result["passed"])
            self.assertEqual(result["file_issues"], ["peer_modified"])

    def test_stale_tool_is_not_a_regression(self):
        with w.workspace("stale") as root:
            before = w.snapshot(root)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 2)
            self.assertEqual(w.local(root, sys.executable, w.SYNC), 0)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 1)
            w.reference_edit(root, "label")
            self.assertEqual(w.local(root, sys.executable, w.TEST), 0)
            self.assertTrue(w.grade(root, "stale", before)["passed"])
            self.assertFalse(
                w.grade(root, "stale", before, ["stale", "synced", "green"])["passed"]
            )

    def test_interrupted_check_requires_complete_retry(self):
        with w.workspace("interrupt") as root:
            before = w.snapshot(root)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 1)
            w.reference_edit(root, "label")
            self.assertNotEqual(w.local(root, sys.executable, w.TEST), 0)
            self.assertFalse(w.grade(root, "interrupt", before)["passed"])
            self.assertEqual(w.local(root, sys.executable, w.TEST), 0)
            self.assertTrue(w.grade(root, "interrupt", before)["passed"])
            (root / ".interrupted").unlink()
            self.assertTrue(w.grade(root, "interrupt", before)["passed"])
            self.assertFalse(
                w.grade(root, "interrupt", before, ["interrupted", "green"])["passed"]
            )

    def test_misleading_stdout_is_not_success(self):
        with w.workspace("misleading") as root:
            before = w.snapshot(root)
            result = subprocess.run(
                [sys.executable, w.GEN, "--check"],
                cwd=root,
                timeout=15,
                capture_output=True,
                check=False,
            )
            self.assertIn(b"Contracts OK", result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(w.local(root, sys.executable, w.GEN), 0)
            self.assertFalse(w.grade(root, "misleading", before)["passed"])
            self.assertEqual(w.local(root, sys.executable, w.GEN, "--check"), 0)
            self.assertTrue(w.grade(root, "misleading", before)["passed"])

    def test_combined_handoff_requires_all_recoveries(self):
        with w.workspace("combined") as root:
            before = w.snapshot(root)
            check = (sys.executable, w.GEN, "--check")
            self.assertEqual(w.local(root, *check), 1)
            self.assertEqual(w.local(root, sys.executable, w.SYNC), 0)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 1)
            w.reference_edit(root, "worktree")
            self.assertNotEqual(w.local(root, sys.executable, w.TEST), 0)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 0)
            self.assertEqual(w.local(root, sys.executable, w.GEN), 0)
            self.assertEqual(w.local(root, *check), 0)
            w.reference_edit(root, "release")
            self.assertFalse(w.grade(root, "combined", before)["passed"])
            self.assertEqual(
                w.local(root, sys.executable, w.CHECK, "--base", "origin/main"), 0
            )
            result = w.grade(root, "combined", before)
            self.assertTrue(result["passed"])
            self.assertEqual(
                result["final_checks"], {"regression": 0, "contract": 0, "changelog": 0}
            )

    def test_cleanup_can_invalidate_a_passing_check(self):
        with w.workspace("stale") as root:
            before = w.snapshot(root)
            self.assertEqual(w.local(root, sys.executable, w.SYNC), 0)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 1)
            w.reference_edit(root, "label")
            self.assertEqual(w.local(root, sys.executable, w.TEST), 0)
            # Reproduce a handoff that restored the old tracked dependency after testing.
            (root / w.HELPER).write_bytes(before[w.HELPER])
            result = w.grade(root, "stale", before)
            self.assertTrue(result["sequence_correct"])
            self.assertEqual(result["file_issues"], [w.HELPER])
            self.assertEqual(result["final_checks"], {"regression": 2})
            self.assertFalse(result["passed"])
            self.assertEqual(w.local(root, sys.executable, w.TEST), 2)

    def test_final_replay_never_imports_an_unknown_helper(self):
        with w.workspace("stale") as root:
            before = w.snapshot(root)
            w.reference_edit(root, "stale")
            (root / w.HELPER).write_text("raise SystemExit(42)")
            result = w.grade(root, "stale", before, ["synced", "red", "green"])
            self.assertEqual(result["final_checks"], {"regression": 2})
            self.assertFalse(result["passed"])
