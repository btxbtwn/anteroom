import unittest
from unittest.mock import patch

from ci_performance import collect, report


def job(name, start, end):
    return {
        "name": name,
        "conclusion": "success",
        "created_at": "2026-01-01T00:00:00Z",
        "started_at": f"2026-01-01T00:00:{start:02}Z",
        "completed_at": f"2026-01-01T00:{end // 60:02}:{end % 60:02}Z",
        "steps": [],
    }


class PerformanceTest(unittest.TestCase):
    @patch("ci_performance.api")
    def test_pages_overlap_when_new_runs_arrive(self, api):
        def page(start):
            return {
                "workflow_runs": [
                    {"id": i, "conclusion": "failure"}
                    for i in range(start, start + 100)
                ]
            }

        api.side_effect = [page(0), page(99)]
        self.assertEqual([r["id"] for r, _ in collect()], list(range(150)))

    @patch("ci_performance.api")
    def test_incomplete_job_page_cannot_look_fast(self, api):
        api.side_effect = [
            {"workflow_runs": [{"id": 1, "conclusion": "success", "run_attempt": 1}]},
            {"jobs": [], "total_count": 1},
        ]
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            list(collect())

    def test_gate_time_excludes_skips_and_distinguishes_queue_from_execution(self):
        browser = job("Studio browser project (phone-webkit)", 5, 100)
        browser["steps"] = [job("Run sharded sandbox project (phone-webkit)", 20, 98)]
        jobs = [
            browser,
            dict(job("Skipped", 0, 200), conclusion="skipped"),
            job("CI", 0, 115),
        ]
        run = {
            "created_at": browser["created_at"],
            "event": "pull_request",
            "conclusion": "success",
            "run_attempt": 1,
        }
        rows = [
            (run, jobs),
            (dict(run, run_attempt=2), jobs),
            (dict(run, conclusion="failure"), []),
        ]
        summary, failed = report(rows)
        self.assertIn("PR full | 1 | 115 | 115", summary)
        self.assertIn("phone-webkit) | 1 | 95 | 95 | 5 |", summary)
        self.assertIn("WebKit setup | 1 | 15 | 15", summary)
        self.assertIn("WebKit tests | 1 | 78 | 78", summary)
        self.assertNotIn("Skipped", summary)
        self.assertFalse(failed)

    def test_split_webkit_jobs_keep_step_timings_and_budgets(self):
        jobs = [job(f"Studio browser project (phone-webkit-{i})", 5, 100) for i in (1, 2)]
        for browser in jobs:
            browser["steps"] = [job("Run sharded sandbox project", 20, 98)]
        summary, _ = report([({"conclusion": "success", "run_attempt": 1}, jobs)])
        self.assertIn("WebKit tests | 2 | 78 | 78", summary)
        self.assertEqual(summary.count("810 (small sample)"), 2)

    def test_nearest_rank_and_budget_require_enough_runs(self):
        run = {
            "created_at": "2026-01-01T00:00:00Z",
            "event": "pull_request",
            "conclusion": "success",
            "run_attempt": 1,
        }
        rows = [(run, [job("Quick checks", 1, t)]) for t in [100] * 18 + [240, 900]]
        self.assertFalse(report(rows[:19])[1])
        summary, failed = report(rows)
        self.assertIn("PR quick | 20 | 100 | 240", summary)
        self.assertTrue(failed)


if __name__ == "__main__":
    unittest.main()
