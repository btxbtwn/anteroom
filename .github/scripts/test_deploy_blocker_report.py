#!/usr/bin/env python3
"""Offline tests for .github/scripts/deploy-blocker-report.py (#2344)."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _load_report():
    spec = importlib.util.spec_from_file_location(
        "deploy_blocker_report", SCRIPTS_DIR / "deploy-blocker-report.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


report_mod = _load_report()

PROD = "1" * 40
FAILED = "a" * 40
CORRECTED = "b" * 40
RELEASE = "c" * 40
CANDIDATE = "d" * 40
REPO = "example/project"


def run_record(run_id: int, *, status: str = "completed", conclusion: str = "success", attempt: int = 1):
    return {
        "id": run_id,
        "run_attempt": attempt,
        "status": status,
        "conclusion": conclusion,
    }


class FakeGit:
    def __init__(self, commits: list[tuple[str, str, str]]):
        # (sha, subject, version) oldest first on main's first-parent line
        self.shas = [sha for sha, _, _ in commits]
        self.by_sha = {
            sha: {"subject": subject, "version": version, "parent": self.shas[index - 1] if index else None}
            for index, (sha, subject, version) in enumerate(commits)
        }

    def __call__(self, *args: str) -> str:
        if args[0] == "rev-parse":
            ref = args[1]
            if ref == "HEAD":
                return self.shas[-1]
            if ref.endswith("^"):
                parent = self.by_sha[ref[:-1]]["parent"]
                if parent is None:
                    raise RuntimeError("no parent")
                return parent
            return ref
        if args[0] == "rev-list":
            assert "--first-parent" in args
            reverse = "--reverse" in args
            target = args[-1]
            if ".." in target:
                base, head = target.split("..", 1)
                sequence = self.shas[self.shas.index(base) + 1 : self.shas.index(head) + 1]
                return "\n".join(sequence if reverse else list(reversed(sequence)))
            max_count = None
            for arg in args:
                if arg.startswith("--max-count="):
                    max_count = int(arg.split("=", 1)[1])
            sequence = list(reversed(self.shas[: self.shas.index(target) + 1]))
            if max_count is not None:
                sequence = sequence[:max_count]
            return "\n".join(reversed(sequence) if reverse else sequence)
        if args[0] == "log":
            return self.by_sha[args[-1]]["subject"]
        if args[0] == "show":
            sha, path = args[1].split(":", 1)
            if path in ("anteroom/VERSION", "vendoo-studio/VERSION"):
                return self.by_sha[sha]["version"]
            raise KeyError(path)
        raise AssertionError(f"unexpected git args: {args}")

    def is_ancestor(self, older: str, newer: str) -> bool:
        return older == newer or self.shas.index(older) < self.shas.index(newer)


def make_report(
    git: FakeGit,
    runs: dict[str, dict],
    *,
    production: str = PROD,
    failed_checks=(),
    deploy_stop=None,
):
    return report_mod.analyze(
        REPO,
        head="HEAD",
        health_url="https://myanteroom.com/api/health",
        owner="release-owner",
        git_fn=git,
        show_git_fn=git,
        production_fn=lambda _repo: production,
        live_version_fn=lambda _url: "0.1.1555",
        ci_run_fn=lambda _repo, sha: runs.get(sha),
        supersede_fn=lambda _sha, _span, _production, _candidate: ("failed", "not superseded"),
        failed_checks_fn=lambda _repo, _run: tuple(failed_checks),
        deploy_stop_fn=deploy_stop,
        is_ancestor_fn=git.is_ancestor,
    )


class BlockerReportTests(unittest.TestCase):
    def test_reverse_applies_after_limiting_first_parent_history(self):
        git = FakeGit([(sha, "", "") for sha in (PROD, FAILED, CORRECTED)])
        args = ("rev-list", "--first-parent", "--max-count=2")
        self.assertEqual(git(*args, CORRECTED).splitlines(), [CORRECTED, FAILED])
        self.assertEqual(git(*args, "--reverse", CORRECTED).splitlines(), [FAILED, CORRECTED])

    def test_green_descendant_with_failed_ancestor_uses_gate_span_and_names_exact_blocker(self):
        git = FakeGit(
            [
                (PROD, "Merge pull request #2200 from btxbtwn/deployed", "0.1.1555"),
                (FAILED, "Merge pull request #2257 from btxbtwn/2257-change", "0.1.1555"),
                (CORRECTED, "Merge pull request #2260 from btxbtwn/2260-corrected", "0.1.1556"),
                (RELEASE, "Release Anteroom 0.1.1556", "0.1.1556"),
            ]
        )
        runs = {
            FAILED: run_record(46036588227, conclusion="failure"),
            CORRECTED: run_record(46070340831),
            RELEASE: run_record(46070340900),
        }
        checks = (
            report_mod.FailedCheck(
                "Studio backend Postgres (2/2)",
                ("server/tests/test_mcp_catalog_tools.py::test_settings — KeyError: 'cloud_session'",),
            ),
        )
        report = make_report(git, runs, failed_checks=checks)

        self.assertEqual(report.state, "failed_ancestor")
        self.assertEqual(report.production_sha, PROD)
        self.assertEqual(report.production_version, "0.1.1555")
        self.assertEqual(report.candidate_sha, RELEASE)
        self.assertEqual(report.first_blocking_sha, FAILED)
        self.assertEqual(report.first_blocking_pr, 2257)
        self.assertEqual([commit.sha for commit in report.span], [FAILED, CORRECTED])
        self.assertEqual(report.failed_run_id, 46036588227)
        self.assertEqual(
            report.failed_run_url,
            "https://github.com/example/project/actions/runs/46036588227",
        )
        self.assertIn("Before build and migrations", report.gate_stop)

        markdown = report_mod.render_markdown(report)
        self.assertIn("Last verified deployed SHA/version", markdown)
        self.assertIn(PROD, markdown)
        self.assertIn("0.1.1555", markdown)
        self.assertIn(RELEASE, markdown)
        self.assertIn(FAILED, markdown)
        self.assertIn("PR #2257", markdown)
        self.assertIn("Studio backend Postgres (2/2)", markdown)
        self.assertIn("test_settings — KeyError: 'cloud_session'", markdown)
        self.assertIn(report.failed_run_url, markdown)
        self.assertIn("Failed ancestor", markdown)
        self.assertIn("Inspect first", markdown)
        self.assertIn("Retry only a demonstrated transient failure", markdown)
        self.assertIn("docs/ci.md#corrected-descendant-verification-evidence-only", markdown)
        self.assertIn(".github/workflows/verify-corrected-descendant.yml", markdown)
        self.assertIn("Diagnostics only", markdown)
        self.assertNotIn("Pending CI —", markdown)

    def test_pending_ancestor_is_not_reported_as_failure(self):
        git = FakeGit(
            [
                (PROD, "Merge pull request #2200 from btxbtwn/deployed", "0.1.1555"),
                (FAILED, "Merge pull request #2257 from btxbtwn/2257-change", "0.1.1555"),
                (CORRECTED, "Merge pull request #2260 from btxbtwn/2260-corrected", "0.1.1556"),
            ]
        )
        runs = {
            FAILED: run_record(46036588227, status="in_progress", conclusion=""),
            CORRECTED: run_record(46070340831),
        }
        report = make_report(git, runs)

        self.assertEqual(report.state, "pending_ci")
        self.assertIsNone(report.first_blocking_sha)
        self.assertIsNone(report.failed_run_id)
        self.assertEqual(report.pending_sha, FAILED)
        self.assertEqual(report.pending_pr, 2257)
        self.assertEqual(report.pending_status, "in_progress")
        self.assertIn("Before build and migrations", report.gate_stop)
        markdown = report_mod.render_markdown(report)
        self.assertIn("Pending CI", markdown)
        self.assertIn("not a failure", markdown)
        self.assertIn("Do not retry it as a failure", markdown)
        self.assertIn(FAILED, markdown)
        self.assertIn("PR #2257", markdown)
        self.assertNotIn("First blocking SHA/PR", markdown)
        self.assertNotIn("Retry only a demonstrated transient failure", markdown)

    def test_failed_current_candidate_is_distinguished_from_failed_ancestor(self):
        git = FakeGit(
            [
                (PROD, "Merge pull request #2200 from btxbtwn/deployed", "0.1.1555"),
                (CANDIDATE, "Merge pull request #2300 from btxbtwn/2300-current", "0.1.1556"),
            ]
        )
        runs = {CANDIDATE: run_record(47000000001, conclusion="failure")}
        report = make_report(git, runs)
        self.assertEqual(report.state, "failed_current_candidate")
        self.assertEqual(report.first_blocking_sha, CANDIDATE)
        self.assertEqual(report.first_blocking_pr, 2300)
        self.assertEqual(report.candidate_sha, CANDIDATE)
        markdown = report_mod.render_markdown(report)
        self.assertIn("Failed current candidate", markdown)
        self.assertNotIn("Failed ancestor", markdown)

    def test_repeated_runs_with_same_blocker_publish_one_deduplicated_issue(self):
        git = FakeGit(
            [
                (PROD, "Merge pull request #2200 from btxbtwn/deployed", "0.1.1555"),
                (FAILED, "Merge pull request #2257 from btxbtwn/2257-change", "0.1.1555"),
                (CORRECTED, "Merge pull request #2260 from btxbtwn/2260-corrected", "0.1.1556"),
            ]
        )
        runs = {
            FAILED: run_record(46036588227, conclusion="failure"),
            CORRECTED: run_record(46070340831),
        }
        checks = (report_mod.FailedCheck("Studio code health", ("ruff error",)),)
        report = make_report(git, runs, failed_checks=checks)
        markdown = report_mod.render_markdown(report)
        issues: list[dict] = []
        created: list[tuple[str, str]] = []

        def list_issues(_repo: str):
            return list(issues)

        def create_issue(_repo: str, title: str, body: str):
            created.append((title, body))
            issues.append({"number": len(issues) + 1, "title": title, "body": body})
            return issues[-1]["number"]

        first = report_mod.publish_report(
            REPO, report, markdown, list_issues_fn=list_issues, create_issue_fn=create_issue
        )
        second = report_mod.publish_report(
            REPO, report, markdown, list_issues_fn=list_issues, create_issue_fn=create_issue
        )
        self.assertEqual(first.action, "created")
        self.assertEqual(first.issue_number, 1)
        self.assertEqual(second.action, "deduplicated")
        self.assertEqual(second.issue_number, 1)
        self.assertEqual(len(created), 1)
        self.assertEqual(len(issues), 1)
        self.assertIn(report_mod.blocker_marker(report), issues[0]["body"])
        self.assertIn("@release-owner", issues[0]["body"])
        self.assertTrue(issues[0]["title"].startswith("Hosted deploy blocked"))

        # A changed blocker (different failed check/run) gets its own summary.
        changed_runs = dict(runs)
        changed_runs[FAILED] = run_record(46099999999, conclusion="failure")
        changed = make_report(git, changed_runs, failed_checks=checks)
        third = report_mod.publish_report(
            REPO, changed, report_mod.render_markdown(changed),
            list_issues_fn=list_issues, create_issue_fn=create_issue,
        )
        self.assertEqual(third.action, "created")
        self.assertEqual(third.issue_number, 2)
        self.assertEqual(len(issues), 2)

    def test_failed_tests_are_parsed_from_pytest_and_playwright_logs(self):
        log = (
            "2026-12-01T04:48:52.8144895Z =========================== short test summary info ============================\n"
            "2026-12-01T04:48:52.8145596Z FAILED server/tests/test_mcp_catalog_tools.py::test_settings - KeyError: 'cloud_session'\n"
            "2026-12-01T04:48:52.9000000Z   1) [desktop] › e2e/taggedNumericSize.e2e.ts:3:1 › tagged numeric size ────\n"
        )
        tests = report_mod.parse_failed_tests(log)
        self.assertEqual(len(tests), 2)
        self.assertIn("server/tests/test_mcp_catalog_tools.py::test_settings", tests[0])
        self.assertIn("e2e/taggedNumericSize.e2e.ts", tests[1])

    def test_stop_point_distinguishes_before_build_and_before_migrations(self):
        steps_before = [
            {"name": "Wait for CI on the code being shipped", "conclusion": "failure"},
            {"name": "Build the image", "conclusion": "skipped"},
            {"name": "Apply pending migrations", "conclusion": "skipped"},
        ]
        self.assertIn("Before build and migrations", report_mod.describe_stop_point(steps_before))
        steps_after_build = [
            {"name": "Wait for CI on the code being shipped", "conclusion": "success"},
            {"name": "Build the image", "conclusion": "success"},
            {"name": "Apply pending migrations", "conclusion": "failure"},
        ]
        self.assertIn("At or after migrations", report_mod.describe_stop_point(steps_after_build))
        steps_between = [
            {"name": "Wait for CI on the code being shipped", "conclusion": "success"},
            {"name": "Build the image", "conclusion": "failure"},
            {"name": "Apply pending migrations", "conclusion": "skipped"},
        ]
        self.assertIn("After build, before migrations", report_mod.describe_stop_point(steps_between))

    def test_workflow_and_script_are_diagnostics_only(self):
        workflow = (SCRIPTS_DIR.parent / "workflows" / "deploy-blocker-report.yml").read_text(encoding="utf-8")
        self.assertIn("workflows: [CI]", workflow)
        self.assertIn("github.event.workflow_run.conclusion != 'success'", workflow)
        self.assertNotIn("github.event.workflow_run.conclusion == 'failure'", workflow)
        self.assertIn("github.event.workflow_run.event == 'push'", workflow)
        self.assertIn("fetch-depth: 0", workflow)
        self.assertIn(".github/scripts/deploy-blocker-report.py", workflow)
        self.assertIn("--publish-issue", workflow)
        script = (SCRIPTS_DIR / "deploy-blocker-report.py").read_text(encoding="utf-8")
        for forbidden in (
            "gh run rerun",
            "gh run cancel",
            "gh pr merge",
            "gh workflow run",
            "flyctl deploy",
            "alembic upgrade",
            "git push",
        ):
            self.assertNotIn(forbidden, workflow)
            self.assertNotIn(forbidden, script)


if __name__ == "__main__":
    unittest.main()
