#!/usr/bin/env python3
"""Unit tests for scripts/review_eval.py."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_eval  # noqa: E402


def _git(repo: Path, *args: str, date: datetime | None = None) -> str:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "Test User")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test User")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    if date is not None:
        iso = date.strftime("%Y-%m-%dT%H:%M:%SZ")
        env["GIT_AUTHOR_DATE"] = iso
        env["GIT_COMMITTER_DATE"] = iso
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


class ReviewEvalUnitTests(unittest.TestCase):
    def test_parse_deleted_line_ranges(self) -> None:
        diff = "\n".join(
            [
                "diff --git a/app/service.py b/app/service.py",
                "index 111..222 100644",
                "--- a/app/service.py",
                "+++ b/app/service.py",
                "@@ -10,6 +10,6 @@ def run():",
                " line10",
                "-bug_line_11",
                "-bug_line_12",
                "+fix_line_11",
                " line13",
                "-bug_line_14",
                "+fix_line_14",
            ]
        )
        ranges = review_eval.parse_deleted_line_ranges(diff)
        self.assertEqual(ranges, {"app/service.py": [(11, 12), (14, 14)]})

    def test_filter_diff_paths_drops_noise(self) -> None:
        diff = "\n".join(
            [
                "diff --git a/changelog.d/foo.md b/changelog.d/foo.md",
                "--- /dev/null",
                "+++ b/changelog.d/foo.md",
                "+- Note",
                "diff --git a/anteroom/server/app.py b/anteroom/server/app.py",
                "--- a/anteroom/server/app.py",
                "+++ b/anteroom/server/app.py",
                "@@ -1 +1 @@",
                "-a = 1",
                "+a = 2",
            ]
        )
        filtered, files = review_eval.filter_diff_paths(diff)
        self.assertEqual(files, ("anteroom/server/app.py",))
        self.assertNotIn("changelog.d/foo.md", filtered)
        self.assertIn("anteroom/server/app.py", filtered)

    def test_build_review_prompt_has_zero_ground_truth_leakage(self) -> None:
        case = {
            "id": "pr-123",
            "kind": "bug",
            "pr_number": 123,
            "subject": "Add pricing helper (#123)",
            "files": ["anteroom/server/pricing.py"],
            "diff": "diff --git a/anteroom/server/pricing.py b/anteroom/server/pricing.py\n+return price * 0\n",
            "ground_truth": {
                "kind": "blame_fix",
                "fix_sha": "deadbeef1234",
                "fix_pr": 140,
                "fix_subject": "Fix zeroed pricing bug (#140)",
                "fix_files": ["anteroom/server/pricing.py"],
                "fix_diff_excerpt": "-return price * 0\n+return price\n",
            },
        }
        prompt = review_eval.build_review_prompt(case, "## Review guidelines\n- Report Critical/Major only.")
        self.assertIn("pr-123", prompt)
        self.assertIn("return price * 0", prompt)
        self.assertNotIn("deadbeef1234", prompt)
        self.assertNotIn("Fix zeroed pricing bug", prompt)
        self.assertNotIn("ground_truth", prompt)
        self.assertNotIn("blame_fix", prompt)

    def test_score_results_recall_and_noise(self) -> None:
        dataset = {
            "cases": [
                {
                    "id": "pr-10",
                    "kind": "bug",
                    "pr_number": 10,
                    "subject": "Add foo (#10)",
                    "ground_truth": {"fix_files": ["app/foo.py"]},
                },
                {
                    "id": "pr-11",
                    "kind": "bug",
                    "pr_number": 11,
                    "subject": "Add bar (#11)",
                    "ground_truth": {"fix_files": ["app/bar.py"]},
                },
                {
                    "id": "clean-pr-20",
                    "kind": "clean",
                    "pr_number": 20,
                    "subject": "Add baz (#20)",
                    "ground_truth": None,
                },
                {
                    "id": "clean-pr-21",
                    "kind": "clean",
                    "pr_number": 21,
                    "subject": "Add qux (#21)",
                    "ground_truth": None,
                },
            ]
        }
        results = {
            "pr-10": {
                "caught": True,
                "findings": [{"severity": "Major", "file": "app/foo.py", "summary": "Bug"}],
            },
            "pr-11": {
                "findings": [{"severity": "Minor", "file": "app/bar.py", "summary": "Nit"}],
            },
            "clean-pr-20": {"findings": []},
            "clean-pr-21": {
                "findings": [{"severity": "Major", "file": "app/qux.py", "summary": "False alarm"}],
            },
        }
        summary = review_eval.score_results(dataset, results)
        self.assertEqual(summary.bug_cases, 2)
        self.assertEqual(summary.bugs_caught, 1)
        self.assertAlmostEqual(summary.bug_recall, 0.5)
        self.assertEqual(summary.clean_cases, 2)
        self.assertEqual(summary.clean_false_positives, 1)
        self.assertAlmostEqual(summary.noise_rate, 0.5)
        md = review_eval.format_scorecard_markdown(summary)
        self.assertIn("CAUGHT", md)
        self.assertIn("MISSED", md)
        self.assertIn("FALSE_POSITIVE", md)
        self.assertIn("CLEAN", md)

    def test_mine_dataset_traces_blame_fix_and_clean_control(self) -> None:
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _git(repo, "init", "-b", "main")

            # Initial commit 50 days ago
            (repo / "service.py").write_text("def calc(x):\n    return x\n", encoding="utf-8")
            (repo / "helper.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "Initial commit", date=now - timedelta(days=50))

            # Clean feature commit 30 days ago (never touched by a fix)
            (repo / "helper.py").write_text("def ok():\n    return 2\n", encoding="utf-8")
            _git(repo, "add", "helper.py")
            _git(repo, "commit", "-m", "Add helper feature (#101)", date=now - timedelta(days=30))

            # Bug-introducing commit 20 days ago
            (repo / "service.py").write_text("def calc(x):\n    return x / 0\n", encoding="utf-8")
            _git(repo, "add", "service.py")
            bug_sha = _git(repo, "commit", "-m", "Add calc division (#102)", date=now - timedelta(days=20))
            _ = bug_sha
            bug_head = _git(repo, "rev-parse", "HEAD")

            # Fix commit 5 days ago
            (repo / "service.py").write_text(
                "def calc(x):\n    return x / 2\n", encoding="utf-8"
            )
            _git(repo, "add", "service.py")
            _git(repo, "commit", "-m", "Fix division by zero crash (#110)", date=now - timedelta(days=5))

            cases = review_eval.mine_dataset(
                repo,
                days=45,
                max_bugs=5,
                max_clean=5,
                blame_window_days=60,
                clean_min_age_days=14,
            )
            bug_cases = [c for c in cases if c.kind == "bug"]
            clean_cases = [c for c in cases if c.kind == "clean"]
            self.assertEqual(len(bug_cases), 1)
            self.assertEqual(bug_cases[0].commit_sha, bug_head)
            self.assertEqual(bug_cases[0].pr_number, 102)
            self.assertIsNotNone(bug_cases[0].ground_truth)
            assert bug_cases[0].ground_truth is not None
            self.assertEqual(bug_cases[0].ground_truth.fix_pr, 110)

            self.assertEqual(len(clean_cases), 1)
            self.assertEqual(clean_cases[0].pr_number, 101)
            self.assertEqual(clean_cases[0].id, "pr-101")
            self.assertNotIn("clean", clean_cases[0].id)

            # Verify CLI prompt + score round-trip and zero label leakage on clean prompts
            dataset_path = repo / "dataset.json"
            dataset_path.write_text(
                json.dumps({"cases": [review_eval.asdict(c) for c in cases]}),
                encoding="utf-8",
            )
            guidelines_path = repo / "AGENTS.md"
            guidelines_path.write_text("## Review guidelines\n- Catch crashes.\n", encoding="utf-8")
            out_dir = repo / "prompts"
            rc = review_eval.main(
                [
                    "prompt",
                    "--dataset",
                    str(dataset_path),
                    "--guidelines",
                    str(guidelines_path),
                    "--all-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "pr-102.md").exists())
            self.assertTrue((out_dir / "pr-101.md").exists())
            clean_prompt = (out_dir / "pr-101.md").read_text(encoding="utf-8")
            self.assertNotIn("clean-", clean_prompt)

    def test_heuristic_scoring_preserves_dot_prefixed_paths(self) -> None:
        dataset = {
            "cases": [
                {
                    "id": "pr-2679",
                    "kind": "bug",
                    "pr_number": 2679,
                    "subject": "Queue helper (#2679)",
                    "ground_truth": {"fix_files": [".github/scripts/queue-ready-prs.py"]},
                }
            ]
        }
        results = {
            "pr-2679": {
                "findings": [
                    {
                        "severity": "Major",
                        "file": "./.github/scripts/queue-ready-prs.py",
                        "summary": "Broken query",
                    }
                ]
            }
        }
        summary = review_eval.score_results(dataset, results)
        self.assertEqual(summary.bugs_caught, 1)

    def test_clean_controls_exclude_files_fixed_after_max_bugs_reached(self) -> None:
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _git(repo, "init", "-b", "main")
            (repo / "old_buggy.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "new_buggy.py").write_text("y = 1\n", encoding="utf-8")
            (repo / "truly_clean.py").write_text("z = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "Init", date=now - timedelta(days=50))

            # Day 35: truly clean commit
            (repo / "truly_clean.py").write_text("z = 2\n", encoding="utf-8")
            _git(repo, "add", "truly_clean.py")
            _git(repo, "commit", "-m", "Add clean helper (#201)", date=now - timedelta(days=35))

            # Day 30: older bug-introducing commit
            (repo / "old_buggy.py").write_text("x = 1 / 0\n", encoding="utf-8")
            _git(repo, "add", "old_buggy.py")
            _git(repo, "commit", "-m", "Add old feature (#202)", date=now - timedelta(days=30))

            # Day 16: fix for old_buggy.py
            (repo / "old_buggy.py").write_text("x = 1 / 2\n", encoding="utf-8")
            _git(repo, "add", "old_buggy.py")
            _git(repo, "commit", "-m", "Fix old crash (#203)", date=now - timedelta(days=16))

            # Day 10: newer bug-introducing commit
            (repo / "new_buggy.py").write_text("y = 1 / 0\n", encoding="utf-8")
            _git(repo, "add", "new_buggy.py")
            _git(repo, "commit", "-m", "Add new feature (#204)", date=now - timedelta(days=10))

            # Day 2: fix for new_buggy.py (reaches max_bugs=1 before day-16 fix is scanned)
            (repo / "new_buggy.py").write_text("y = 1 / 2\n", encoding="utf-8")
            _git(repo, "add", "new_buggy.py")
            _git(repo, "commit", "-m", "Fix new crash (#205)", date=now - timedelta(days=2))

            cases = review_eval.mine_dataset(
                repo,
                days=45,
                max_bugs=1,
                max_clean=5,
                blame_window_days=60,
                clean_min_age_days=14,
            )
            clean_prs = {c.pr_number for c in cases if c.kind == "clean"}
            self.assertIn(201, clean_prs)
            self.assertNotIn(202, clean_prs)

    def test_score_accepts_single_case_prompt_json_and_tracks_missing(self) -> None:
        dataset = {
            "cases": [
                {
                    "id": "pr-1",
                    "kind": "bug",
                    "pr_number": 1,
                    "subject": "Buggy PR (#1)",
                    "ground_truth": {"fix_files": ["app/foo.py"]},
                },
                {
                    "id": "pr-2",
                    "kind": "clean",
                    "pr_number": 2,
                    "subject": "Clean PR (#2)",
                    "ground_truth": None,
                },
            ]
        }
        single_case_output = {
            "case_id": "pr-1",
            "findings": [{"severity": "Major", "file": "app/foo.py", "summary": "Bug"}],
        }
        summary = review_eval.score_results(dataset, single_case_output)
        self.assertEqual(summary.bug_cases, 1)
        self.assertEqual(summary.bugs_caught, 1)
        self.assertAlmostEqual(summary.bug_recall, 1.0)
        self.assertEqual(summary.clean_cases, 0)
        self.assertEqual(summary.missing_cases, 1)
        md = review_eval.format_scorecard_markdown(summary)
        self.assertIn("MISSING", md)
        self.assertIn("Unreviewed / missing cases | 1 / 2", md)


if __name__ == "__main__":
    unittest.main()
