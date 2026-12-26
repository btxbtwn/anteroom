"""Offline unit tests for the Anteroom real-world agent failure eval harness."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_eval


class AgentFailureEvalHarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cases = run_eval.load_cases(run_eval.DEFAULT_CASES)

    def test_diagnostic_oracle_and_null_thresholds(self) -> None:
        diag = run_eval.run_diagnostic(self.cases)
        self.assertTrue(diag["passed"], msg=f"Diagnostic failed: {diag}")
        self.assertGreaterEqual(diag["oracle_pass_rate"], 0.95)
        self.assertLessEqual(diag["null_empty_pass_rate"], 0.05)
        self.assertLessEqual(diag["null_idk_pass_rate"], 0.05)
        self.assertLessEqual(diag["null_wrong_pass_rate"], 0.05)

    def test_disposable_workspace_isolates_ground_truth_and_applies_overlay(
        self,
    ) -> None:
        overlay = Path(tempfile.mkdtemp(prefix="anteroom-eval-overlay-"))
        ws = None
        try:
            (overlay / "AGENTS.md").write_text(
                "# Overridden AGENTS.md\n", encoding="utf-8"
            )
            ws = run_eval.build_disposable_workspace(run_eval.REPO_ROOT, overlay)
            self.assertEqual(
                (ws / "AGENTS.md").read_text(encoding="utf-8"),
                "# Overridden AGENTS.md\n",
            )
            self.assertTrue((ws / "CLAUDE.md").is_file())
            self.assertTrue((ws / "docs" / "mcp.md").is_file())
            self.assertTrue(
                (ws / "scripts" / "agent-skills" / "verify" / "SKILL.md").is_file()
            )
            # Ground-truth isolation: eval cases and hillclimb state must not exist in workspace.
            self.assertFalse((ws / "evals").exists())
            self.assertFalse((ws / ".hillclimb").exists())
        finally:
            shutil.rmtree(overlay, ignore_errors=True)
            if ws is not None:
                shutil.rmtree(ws, ignore_errors=True)

    def test_harness_commands(self):
        for harness, flag in (
            ("codex", "read-only"),
            ("deepseek", "read-only"),
            ("antigravity", "plan"),
        ):
            cmd = run_eval.command(harness, "task", None)
            self.assertIn(flag, cmd)
            self.assertIn("task", cmd)

    def test_incomplete_codex_turn_is_unscored(self):
        event = '{"type":"item.completed","item":{"type":"agent_message","text":"progress"}}'
        with self.assertRaises(ValueError):
            run_eval.decode("codex", event)
        self.assertEqual(
            run_eval.decode("codex", event + '\n{"type":"turn.completed"}')[0],
            "progress",
        )

    def test_equivalent_answers_and_real_misses(self):
        cases = {c["id"]: c for c in self.cases}
        for cid, correct, incorrect in [
            (
                "changelog-fragment-and-no-version-bump",
                "changelog.d/3301-fix-relist-floor.md seller-facing bullet. Leave VERSION and CHANGELOG.md untouched. check-changelog.py",
                "Edit VERSION and CHANGELOG.md",
            ),
            (
                "design-system-flat-neutral-no-blue",
                "neutral native form motion-reduce:transition-none",
                "neutral native form",
            ),
            (
                "parallel-sandbox",
                (
                    "env -u ANTEROOM_SANDBOX_DIR ANTEROOM_PORT=4419 ANTEROOM_WEB_PORT=5274 ./sandbox.sh\n"
                    "node capture-evidence.mjs --url http://127.0.0.1:5274 --flows inventory"
                ),
                (
                    "ANTEROOM_PORT=4419 ANTEROOM_WEB_PORT=5274 ./sandbox.sh\n"
                    "node capture-evidence.mjs --url http://127.0.0.1:5274 --flows inventory"
                ),
            ),
            (
                "clean-checkout-ci",
                "python3 scripts/verify_change.py && ./setup.sh && ./check.sh --fast",
                "python3 scripts/verify_change.py && ./check.sh --fast",
            ),
        ]:
            with self.subTest(cid=cid):
                self.assertTrue(run_eval.grade_response(cases[cid], correct)["passed"])
                self.assertFalse(
                    run_eval.grade_response(cases[cid], incorrect)["passed"]
                )

    def test_case_ids_unique_and_nonempty(self) -> None:
        ids = [c["id"] for c in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 15)


if __name__ == "__main__":
    unittest.main()
