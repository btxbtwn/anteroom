"""Unit tests for scripts/verify_change.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_change  # noqa: E402


class VerifyChangePlanTests(unittest.TestCase):
    def test_web_ui_specific_flow_selects_local_sandbox_and_matching_flows(self) -> None:
        plan = verify_change.plan_verification([
            "anteroom/src/components/AnalyticsView.tsx",
            "anteroom/src/components/AutomationsPanel.tsx",
        ])
        self.assertEqual(plan.sandbox_mode, "local")
        self.assertEqual(plan.ui_flows, ("analytics", "automations"))
        self.assertTrue(plan.needs_reduced_motion)
        self.assertTrue(plan.needs_changelog)
        self.assertFalse(plan.needs_code_proof)
        step_ids = [s.id for s in plan.steps]
        self.assertIn("sandbox-evidence", step_ids)
        self.assertIn("changelog", step_ids)
        self.assertIn("check-sh", step_ids)
        self.assertIn("checker-review", step_ids)

    def test_web_ui_shared_shell_falls_back_to_default_flows(self) -> None:
        plan = verify_change.plan_verification(["anteroom/src/App.tsx"])
        self.assertEqual(plan.sandbox_mode, "local")
        self.assertEqual(plan.ui_flows, verify_change.DEFAULT_UI_FLOWS)

    def test_hosted_ui_change_selects_hosted_sandbox(self) -> None:
        plan = verify_change.plan_verification([
            "anteroom/src/components/HostedAuthGate.tsx",
            "anteroom/server/anteroom/hosted_auth.py",
        ])
        self.assertEqual(plan.sandbox_mode, "hosted")
        sandbox_step = next(s for s in plan.steps if s.id == "sandbox-evidence")
        self.assertIn("./sandbox.sh --hosted", sandbox_step.command)
        self.assertIn("http://127.0.0.1:5175/cloud.html", sandbox_step.command)

    def test_high_stakes_service_triggers_code_proof_but_tests_and_migrations_do_not(self) -> None:
        high_stakes = verify_change.plan_verification([
            "anteroom/server/anteroom/services/auto_relist.py",
        ])
        self.assertTrue(high_stakes.needs_code_proof)
        self.assertIn("code-proof", [s.id for s in high_stakes.steps])

        non_high_stakes = verify_change.plan_verification([
            "anteroom/server/tests/test_auto_relist.py",
            "anteroom/server/anteroom/migrations/versions/20261201_add_relist_col.py",
            "docs/ci.md",
        ])
        self.assertFalse(non_high_stakes.needs_code_proof)
        self.assertNotIn("code-proof", [s.id for s in non_high_stakes.steps])
        self.assertIn("migrations", [s.id for s in non_high_stakes.steps])

    def test_contract_extension_and_ios_triggers(self) -> None:
        plan = verify_change.plan_verification([
            "anteroom/server/anteroom/routes/api_contract.py",
            "anteroom-extension/marketplaces/ebay/filler.js",
            "anteroom-ios/Anteroom/App.swift",
        ])
        step_ids = [s.id for s in plan.steps]
        self.assertIn("api-contract", step_ids)
        self.assertIn("extension-forms", step_ids)
        self.assertIn("ios-sandbox", step_ids)
        self.assertIsNone(plan.sandbox_mode)
        ext_step = next(s for s in plan.steps if s.id == "extension-forms")
        self.assertIn("anteroom-extension/tools/form-sweep/ebay/sweep.js", ext_step.command)
        self.assertIn("anteroom-extension/tools/form-sweep/ebay/compare.js", ext_step.command)

    def test_scripts_only_change_does_not_require_changelog_or_sandbox(self) -> None:
        plan = verify_change.plan_verification([
            "scripts/verify_change.py",
            "scripts/agent-skills/verify/SKILL.md",
        ])
        self.assertIsNone(plan.sandbox_mode)
        self.assertEqual(plan.ui_flows, ())
        self.assertFalse(plan.needs_changelog)
        self.assertFalse(plan.needs_code_proof)
        self.assertEqual([s.id for s in plan.steps], ["check-sh", "checker-review", "final-tree"])

    def test_models_package_and_anteroom_scripts_trigger_expected_checks(self) -> None:
        model_plan = verify_change.plan_verification([
            "anteroom/server/anteroom/models/listing.py",
        ])
        self.assertIn("migrations", [s.id for s in model_plan.steps])
        self.assertTrue(model_plan.needs_changelog)

        script_plan = verify_change.plan_verification([
            "anteroom/scripts/capture-evidence.mjs",
        ])
        self.assertTrue(script_plan.needs_changelog)
        self.assertIn("changelog", [s.id for s in script_plan.steps])

    def test_detect_changed_files_returns_repo_relative_paths_from_subdirectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            subdir = repo / "anteroom" / "src"
            subdir.mkdir(parents=True)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, env=env, check=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-qm",
                    "init",
                ],
                cwd=repo,
                env=env,
                check=True,
            )
            (subdir / "NewView.tsx").write_text("export const NewView = () => null;\n", encoding="utf-8")
            prev_cwd = os.getcwd()
            try:
                os.chdir(repo / "anteroom")
                detected = verify_change.detect_changed_files(base="HEAD", repo_root=repo)
            finally:
                os.chdir(prev_cwd)
            self.assertEqual(detected, ["anteroom/src/NewView.tsx"])

    def test_final_tree_rejects_cleanup_and_includes_untracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
            helper = repo / "helper.py"
            helper.write_text("old")
            subprocess.run(["git", "add", "helper.py"], cwd=repo, env=env, check=True)
            helper.write_text("new")
            (repo / ".gitignore").write_text("cache/\n")
            note = repo / "new note.md"
            note.write_text("one")
            verified = verify_change.tree_id(repo)
            (repo / "cache").mkdir()
            (repo / "cache/log").write_text("ignored")
            self.assertEqual(verify_change.tree_id(repo), verified)
            helper.write_text("old")
            self.assertNotEqual(verify_change.tree_id(repo), verified)
            helper.write_text("new")
            note.write_text("two")
            self.assertNotEqual(verify_change.tree_id(repo), verified)
            note.unlink()
            self.assertNotEqual(verify_change.tree_id(repo), verified)
            note.write_text("one")
            helper.chmod(0o755)
            self.assertNotEqual(verify_change.tree_id(repo), verified)
            helper.chmod(0o644)
            self.assertEqual(verify_change.tree_id(repo), verified)
            link = repo / "link"
            link.symlink_to("cache/log")
            linked = verify_change.tree_id(repo)
            (repo / "cache/log").write_text("still ignored")
            self.assertEqual(verify_change.tree_id(repo), linked)
            link.unlink()
            link.symlink_to("cache/other")
            self.assertNotEqual(verify_change.tree_id(repo), linked)

    def test_cli_json_and_markdown_outputs(self) -> None:
        script = Path(__file__).resolve().with_name("verify_change.py")
        json_proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--files",
                "anteroom/src/components/InventoryTable.tsx",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        payload = json.loads(json_proc.stdout)
        self.assertEqual(payload["sandbox_mode"], "local")
        self.assertEqual(payload["ui_flows"], ["inventory"])

        md_proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--files",
                "anteroom/src/components/InventoryTable.tsx",
                "--markdown",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        self.assertIn("## Verification Evidence", md_proc.stdout)
        self.assertIn("sandbox-evidence", md_proc.stdout)
        self.assertIn("desktop + phone screenshots", md_proc.stdout)


if __name__ == "__main__":
    unittest.main()
