#!/usr/bin/env python3
"""Offline unit tests for .github/scripts/outcome_tracker.py."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import outcome_tracker as ot


NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
START = NOW - timedelta(days=7)


def make_commit(
    sha: str,
    subject: str,
    *,
    body: str = "",
    days_ago: float = 1.0,
    files: tuple[str, ...] = ("anteroom/src/App.tsx",),
) -> ot.CommitRecord:
    return ot.CommitRecord(
        sha=sha,
        committed_at=NOW - timedelta(days=days_ago),
        subject=subject,
        body=body,
        files=files,
    )


class ClassificationTests(unittest.TestCase):
    def test_release_commit_detection(self) -> None:
        self.assertTrue(ot.is_release_commit("Release Anteroom 0.1.1484"))
        self.assertFalse(ot.is_release_commit("Fix release script timeout (#2800)"))

    def test_revert_detection_avoids_feature_false_positives(self) -> None:
        self.assertTrue(ot.is_revert_commit('Revert "Stack the Fields forms list"'))
        self.assertTrue(ot.is_revert_commit("Merge pull request #999 from btxbtwn/revert-998-foo"))
        self.assertTrue(ot.is_revert_commit("revert(ci): roll back shard change"))
        self.assertTrue(
            ot.is_revert_commit("Undo broken merge", "This reverts commit 1234567890abcdef.")
        )
        # Feature commits mentioning "revert" in domain language must NOT count as git reverts.
        self.assertFalse(
            ot.is_revert_commit("Preserve seller corrections when assistant edits are reverted")
        )
        self.assertFalse(
            ot.is_revert_commit("Ask every vision provider for the department, and stop secrets reverting")
        )

    def test_fix_forward_detection(self) -> None:
        self.assertTrue(
            ot.is_fix_forward_commit(
                "Merge pull request #2614 from btxbtwn/2614-jeans-fix",
                pr_number=2614,
                fix_main_prs={2614},
            )
        )
        self.assertTrue(ot.is_fix_forward_commit("Fix regression in Depop size sync (#2801)"))
        self.assertTrue(ot.is_fix_forward_commit("Hotfix broken main CI after #2560"))
        self.assertFalse(ot.is_fix_forward_commit("Add listing history panel (#2875)"))
        # A revert should not also be double-counted as a fix-forward.
        self.assertFalse(ot.is_fix_forward_commit('Revert "Hotfix broken main CI"'))

    def test_extract_pr_number(self) -> None:
        self.assertEqual(ot.extract_pr_number("Merge pull request #2875 from btxbtwn/foo"), 2875)
        self.assertEqual(ot.extract_pr_number("Show history on forms (#2874)"), 2874)
        self.assertIsNone(ot.extract_pr_number("Release Anteroom 0.1.1484"))

    def test_classify_area(self) -> None:
        self.assertEqual(
            ot.classify_area("anteroom/server/anteroom/migrations/versions/abc.py"),
            "Database migrations",
        )
        self.assertEqual(ot.classify_area("anteroom/server/anteroom/services/mcp.py"), "Backend services")
        self.assertEqual(ot.classify_area("anteroom/src/components/Editor.tsx"), "Web UI")
        self.assertEqual(ot.classify_area("deploy/fly/fly.toml"), "Hosted deploy (Fly.io)")
        self.assertEqual(ot.classify_area(".github/workflows/ci.yml"), "CI & workflows")
        self.assertEqual(ot.classify_area("README.md"), "Other")


class ParsingTests(unittest.TestCase):
    def test_parse_git_log(self) -> None:
        raw = (
            "\x1eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            "\x1f2026-12-09T10:00:00+00:00"
            "\x1fMerge pull request #2875 from btxbtwn/foo"
            "\x1fBody line 1\nBody line 2"
            "\x1d"
            "anteroom/src/App.tsx\nchangelog.d/2875-foo.md\n"
            "\x1ebbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
            "\x1f2026-12-08T10:00:00+00:00"
            "\x1fRelease Anteroom 0.1.1484"
            "\x1f"
            "\x1d"
            "anteroom/VERSION\nCHANGELOG.md\n"
        )
        parsed = ot.parse_git_log(raw)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].pr_number, 2875)
        self.assertEqual(parsed[0].files, ("anteroom/src/App.tsx", "changelog.d/2875-foo.md"))
        self.assertTrue(ot.is_release_commit(parsed[1].subject))


class ReportAndVerdictTests(unittest.TestCase):
    def test_healthy_window(self) -> None:
        commits = [
            make_commit("1" * 40, "Release Anteroom 0.1.1484"),
            make_commit("2" * 40, "Merge pull request #2875 from btxbtwn/feat-a"),
            make_commit("3" * 40, "Merge pull request #2876 from btxbtwn/feat-b"),
            # Outside lookback window: must be ignored
            make_commit("4" * 40, 'Revert "Old commit"', days_ago=12.0),
        ]
        runs = [
            ot.WorkflowRunRecord(
                run_id=101,
                workflow="ci.yml",
                conclusion="success",
                created_at=NOW - timedelta(days=1),
                head_sha="2" * 40,
                title="Merge pull request #2875",
                html_url="https://github.com/btxbtwn/anteroom/actions/runs/101",
            )
        ]
        report = ot.build_report(
            repo="btxbtwn/anteroom",
            window_start=START,
            window_end=NOW,
            commits=commits,
            fix_main_prs=set(),
            main_ci_runs=runs,
            deploy_runs=[],
            production_holds=[],
            incident_manifests=["incident-2617.json", "incident-2742.json"],
        )
        self.assertEqual(report.verdict, "healthy")
        self.assertEqual(report.merged_changes, 2)
        self.assertEqual(report.release_commits, 1)
        self.assertEqual(len(report.reverts), 0)
        self.assertEqual(len(report.main_ci_failures), 0)
        md = ot.render_markdown(report)
        self.assertIn("**Healthy**", md)
        self.assertIn("None in this window.", md)
        self.assertIn("incident-2742.json", md)

    def test_action_needed_and_hotspots(self) -> None:
        bad_sha = "a" * 40
        commits = [
            make_commit(
                bad_sha,
                "Merge pull request #2862 from btxbtwn/2856-depop",
                files=("anteroom/server/anteroom/services/depop.py", "changelog.d/2856.md"),
            ),
            make_commit(
                "b" * 40,
                'Revert "Merge pull request #2862 from btxbtwn/2856-depop"',
                files=("anteroom/server/anteroom/services/depop.py",),
            ),
            make_commit(
                "c" * 40,
                "Merge pull request #2863 from btxbtwn/fix-main-depop",
                files=("anteroom/server/anteroom/services/depop.py", "anteroom/e2e/depop.e2e.ts"),
            ),
        ]
        ci_runs = [
            ot.WorkflowRunRecord(
                run_id=201,
                workflow="ci.yml",
                conclusion="failure",
                created_at=NOW - timedelta(hours=6),
                head_sha=bad_sha,
                title="Merge pull request #2862",
                html_url="https://github.com/btxbtwn/anteroom/actions/runs/201",
            ),
            ot.WorkflowRunRecord(
                run_id=202,
                workflow="ci.yml",
                conclusion="cancelled",
                created_at=NOW - timedelta(hours=5),
                head_sha="b" * 40,
                title="Cancelled run",
                html_url="https://github.com/btxbtwn/anteroom/actions/runs/202",
            ),
        ]
        holds = [
            ot.IssueRecord(
                number=2900,
                title="Production hold: wait for worker fix",
                state="open",
                created_at=NOW - timedelta(hours=2),
                html_url="https://github.com/btxbtwn/anteroom/issues/2900",
                labels=("production-hold",),
            )
        ]
        report = ot.build_report(
            repo="btxbtwn/anteroom",
            window_start=START,
            window_end=NOW,
            commits=commits,
            fix_main_prs={2863},
            main_ci_runs=ci_runs,
            deploy_runs=[],
            production_holds=holds,
        )
        self.assertEqual(report.verdict, "action_needed")
        self.assertIn("production hold", report.verdict_reason)
        self.assertEqual(len(report.reverts), 1)
        self.assertEqual(len(report.fix_forwards), 1)
        # Cancelled CI run must not be counted in main_ci_total.
        self.assertEqual(report.main_ci_total, 1)
        self.assertEqual(len(report.main_ci_failures), 1)
        # Backend services appeared on all 3 regression commits (bad_sha, revert, fix-forward).
        self.assertEqual(report.hotspots[0], ("Backend services", 3))
        self.assertIn(("Browser E2E tests", 1), report.hotspots)

        payload = ot.report_to_dict(report)
        encoded = json.dumps(payload)
        self.assertIn('"status": "action_needed"', encoded)
        md = ot.render_markdown(report)
        self.assertIn("**Action needed**", md)
        self.assertIn("Backend services", md)
        self.assertIn("Production hold", md)

    def test_watch_verdict_on_single_ci_failure(self) -> None:
        commits = [make_commit(f"{i:040x}", f"Merge pull request #{2800 + i}") for i in range(15)]
        runs = [
            ot.WorkflowRunRecord(
                run_id=300 + i,
                workflow="ci.yml",
                conclusion="failure" if i == 0 else "success",
                created_at=NOW - timedelta(hours=i + 1),
                head_sha=f"{i:040x}",
                title=f"Merge pull request #{2800 + i}",
                html_url=f"https://github.com/btxbtwn/anteroom/actions/runs/{300 + i}",
            )
            for i in range(15)
        ]
        report = ot.build_report(
            repo="btxbtwn/anteroom",
            window_start=START,
            window_end=NOW,
            commits=commits,
            fix_main_prs=set(),
            main_ci_runs=runs,
            deploy_runs=[],
            production_holds=[],
        )
        self.assertEqual(report.verdict, "watch")
        self.assertIn("1 failed main push CI run(s)", report.verdict_reason)

    def test_release_ci_runs_excluded_and_deploy_failures_grouped(self) -> None:
        commits = [make_commit("1" * 40, "Merge pull request #2875 from btxbtwn/feat-a")]
        ci_runs = [
            ot.WorkflowRunRecord(
                run_id=401,
                workflow="ci.yml",
                conclusion="success",
                created_at=NOW - timedelta(hours=2),
                head_sha="1" * 40,
                title="Merge pull request #2875 from btxbtwn/feat-a",
                html_url="https://github.com/btxbtwn/anteroom/actions/runs/401",
            ),
            ot.WorkflowRunRecord(
                run_id=402,
                workflow="ci.yml",
                conclusion="success",
                created_at=NOW - timedelta(hours=1),
                head_sha="2" * 40,
                title="Release Anteroom 0.1.1484",
                html_url="https://github.com/btxbtwn/anteroom/actions/runs/402",
            ),
        ]
        deploy_runs = [
            ot.WorkflowRunRecord(
                run_id=501,
                workflow="deploy-hosted.yml",
                conclusion="failure",
                created_at=NOW - timedelta(hours=3),
                head_sha="f" * 40,
                title="Deploy hosted",
                html_url="https://github.com/btxbtwn/anteroom/actions/runs/501",
            ),
            ot.WorkflowRunRecord(
                run_id=502,
                workflow="deploy-hosted.yml",
                conclusion="failure",
                created_at=NOW - timedelta(hours=2),
                head_sha="f" * 40,
                title="Deploy hosted",
                html_url="https://github.com/btxbtwn/anteroom/actions/runs/502",
            ),
        ]
        report = ot.build_report(
            repo="btxbtwn/anteroom",
            window_start=START,
            window_end=NOW,
            commits=commits,
            fix_main_prs=set(),
            main_ci_runs=ci_runs,
            deploy_runs=deploy_runs,
            production_holds=[],
        )
        self.assertEqual(report.main_ci_total, 1)
        grouped = ot.group_deploy_failures(report.deploy_failures)
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0][0].run_id, 502)
        self.assertEqual(grouped[0][1], 2)
        md = ot.render_markdown(report)
        self.assertIn("1 commit(s) (2 / 2 runs)", md)
        self.assertIn("2 runs", md)

    def test_incomplete_verdict_on_api_warnings_and_page_cap_scaling(self) -> None:
        commits = [make_commit("1" * 40, "Merge pull request #2875 from btxbtwn/feat-a")]
        report = ot.build_report(
            repo="btxbtwn/anteroom",
            window_start=START,
            window_end=NOW,
            commits=commits,
            fix_main_prs=set(),
            main_ci_runs=[],
            deploy_runs=[],
            production_holds=[],
            warnings=["Could not read Deploy hosted runs: HTTP 503"],
        )
        self.assertEqual(report.verdict, "incomplete")
        self.assertIn("1 GitHub API warning", report.verdict_reason)
        self.assertIn("**Incomplete**", ot.render_markdown(report))

        skipped_report = ot.build_report(
            repo="btxbtwn/anteroom",
            window_start=START,
            window_end=NOW,
            commits=commits,
            fix_main_prs=set(),
            main_ci_runs=[],
            deploy_runs=[],
            production_holds=[],
            github_skipped=True,
        )
        self.assertEqual(skipped_report.verdict, "healthy")
        self.assertIn("GitHub CI, deploy, and hold checks skipped", skipped_report.verdict_reason)

        self.assertGreaterEqual(ot.workflow_run_page_cap(7), 6)
        self.assertGreaterEqual(ot.workflow_run_page_cap(14), 12)
        self.assertEqual(ot.workflow_run_page_cap(90), 25)

    def test_promotion_actions_emitted_for_recurring_hotspots_and_reverts(self) -> None:
        commits = [
            ot.CommitRecord(
                sha="a" * 40,
                committed_at=NOW - timedelta(hours=3),
                subject="Revert \"Break web layout (#901)\" (#902)",
                body="",
                files=("anteroom/src/App.tsx",),
            ),
            ot.CommitRecord(
                sha="b" * 40,
                committed_at=NOW - timedelta(hours=2),
                subject="Fix-forward web drawer overflow (#903)",
                body="",
                files=("anteroom/src/components/MobileNav.tsx",),
            ),
        ]
        report = ot.build_report(
            repo="btxbtwn/anteroom",
            window_start=START,
            window_end=NOW,
            commits=commits,
            fix_main_prs=set(),
            main_ci_runs=[],
            deploy_runs=[],
            production_holds=[],
        )
        actions = ot.build_promotion_actions(report)
        self.assertEqual([a["kind"] for a in actions], ["hotspot", "revert_pattern"])
        self.assertEqual(actions[0]["area"], "Web UI")
        self.assertEqual(actions[0]["target"], "anteroom/scripts/capture-evidence.mjs")

        payload = ot.report_to_dict(report)
        self.assertEqual(len(payload["promotion_actions"]), 2)

        md = ot.render_markdown(report)
        self.assertIn("## Suggested mechanical checks to promote", md)
        self.assertIn("anteroom/scripts/capture-evidence.mjs", md)
        self.assertIn("Codebase memory", md)


if __name__ == "__main__":
    unittest.main()
