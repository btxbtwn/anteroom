#!/usr/bin/env python3
"""Unit tests for .github/scripts/queue-ready-prs.py red-main pause and hosted image gating."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


def _load_queue_script():
    path = Path(__file__).resolve().with_name("queue-ready-prs.py")
    spec = importlib.util.spec_from_file_location("queue_ready_prs", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _check(name: str, conclusion: str | None = "SUCCESS", started_at: str = "2026-12-07T10:00:00Z") -> dict:
    return {
        "name": name,
        "status": "COMPLETED" if conclusion else "IN_PROGRESS",
        "conclusion": conclusion,
        "startedAt": started_at,
    }


def _pull(number: int, *, files=None, checks=None, labels=None) -> dict:
    return {
        "id": f"PR_{number}",
        "number": number,
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "headRefOid": f"{number:040x}",
        "baseRefName": "main",
        "isCrossRepository": False,
        "author": {"login": "seller"},
        "autoMergeRequest": None,
        "mergeQueueEntry": None,
        "timelineItems": {"nodes": []},
        "closingIssuesReferences": {"nodes": [{"number": 2814}]},
        "labels": {"nodes": [{"name": lbl} for lbl in (labels or [])]},
        "files": {
            "pageInfo": {"hasNextPage": False},
            "nodes": files if files is not None else [{"path": "docs/ci.md", "changeType": "MODIFIED"}],
        },
        "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
        "comments": {"pageInfo": {"hasPreviousPage": False}, "nodes": []},
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "committedDate": "2026-12-07T09:00:00Z",
                        "statusCheckRollup": {
                            "contexts": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": checks if checks is not None else [_check("Quick checks"), _check("Linked issue")],
                            }
                        },
                    }
                }
            ]
        },
    }


class QueueReadyPrsSafetyTest(unittest.TestCase):
    def setUp(self):
        self.lane = _load_queue_script()

    def test_red_main_pauses_ordinary_prs_and_allows_fix_main_label(self):
        runs = [
            {"id": 100, "status": "queued", "conclusion": None},
            {"id": 99, "status": "completed", "conclusion": "cancelled"},
            {"id": 98, "status": "completed", "conclusion": "failure"},
        ]
        reason = self.lane.main_ci_failure_reason(runs)
        self.assertEqual(reason, "main's latest push CI run #98 ended with failure")

        ordinary = _pull(1)
        hotfix = _pull(2, labels=["fix-main"])
        queue, skipped = self.lane.plan(
            [ordinary, hotfix],
            "head",
            lambda _pr, _p: ["head"],
            main_ci_failure=reason,
        )
        self.assertEqual([pr["number"] for pr in queue], [2])
        self.assertEqual(
            dict(skipped),
            {1: f"paused while main is red ({reason}); add 'fix-main' label to override"},
        )

    def test_green_main_queues_normally(self):
        runs = [
            {"id": 101, "status": "completed", "conclusion": "success"},
            {"id": 100, "status": "completed", "conclusion": "failure"},
        ]
        self.assertIsNone(self.lane.main_ci_failure_reason(runs))
        queue, skipped = self.lane.plan([_pull(1)], "head", lambda _pr, _p: ["head"], main_ci_failure=None)
        self.assertEqual([pr["number"] for pr in queue], [1])
        self.assertEqual(skipped, [])

    def test_hosted_image_files_require_amd64_smoke_check(self):
        for path in (
            "deploy/fly/Dockerfile",
            ".dockerignore",
            "anteroom/pyproject.toml",
            "anteroom/uv.lock",
            "anteroom/package.json",
            "anteroom/package-lock.json",
        ):
            pr = _pull(5, files=[{"path": path, "changeType": "MODIFIED"}])
            self.assertEqual(self.lane.blocker(pr), "Build and smoke hosted image (amd64) is missing", path)

            pr_ok = _pull(
                6,
                files=[{"path": path, "changeType": "MODIFIED"}],
                checks=[
                    _check("Quick checks"),
                    _check("Linked issue"),
                    _check("Build and smoke hosted image (amd64)"),
                ],
            )
            self.assertIsNone(self.lane.blocker(pr_ok), path)

        # Non-hosted Dockerfiles outside hosted-image-validation.yml triggers must not be blocked.
        watchdog_pr = _pull(7, files=[{"path": "deploy/gcp-watchdog/Dockerfile", "changeType": "MODIFIED"}])
        self.assertFalse(self.lane.needs_hosted_image_check(watchdog_pr))
        self.assertIsNone(self.lane.blocker(watchdog_pr))

        # Unrelated files (e.g. webhook-relay/package.json) do not require hosted image smoke.
        relay_pr = _pull(7, files=[{"path": "webhook-relay/package.json", "changeType": "MODIFIED"}])
        self.assertIsNone(self.lane.blocker(relay_pr))


if __name__ == "__main__":
    unittest.main()
