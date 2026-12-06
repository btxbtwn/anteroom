"""Exercise the actual handoff CLI through fixture-only GitHub and Fly commands."""

import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().with_name("queue-ready-prs.py")
MAIN = "a" * 40
HEAD = "b" * 40
VERSION = "0.1.23"
STEPS = (
    "Wait for CI on the code being shipped",
    "Deploy to Fly.io",
    "Confirm the live version",
    "Confirm every Machine runs the new image",
    "Verify seller inventory and draft save",
    "Record the deployed commit",
)

CLIENT = """#!{python}
import json
import os
import sys
from pathlib import Path

name = Path(sys.argv[0]).name
args = sys.argv[1:]
key = (args[3].removeprefix("repos/btxbtwn/anteroom/") if args[:3] == ["api", "--method", "GET"]
       else "pulls" if args[:2] == ["api", "graphql"] and "handoff=true" in args
       else args[-1] if name == "curl"
       else "machines" if name == "flyctl" and args[:2] == ["machines", "list"]
       else "unexpected")
state = json.loads(Path(os.environ["MERGE_HANDOFF_FIXTURES"]).read_text())
if key not in state:
    sys.exit("unexpected fixture request")
with open(os.environ["MERGE_HANDOFF_READS"], "a") as handle:
    handle.write(key + "\\n")
item = state[key]
if isinstance(item, dict) and "sequence" in item:
    reads = Path(os.environ["MERGE_HANDOFF_READS"]).read_text().splitlines().count(key)
    item = item["sequence"][min(reads, len(item["sequence"])) - 1]
if item == "FAIL":
    sys.exit(1)
if "Accept: application/vnd.github.raw" in args or key.endswith("/api/ready"):
    print(item, end="")
else:
    print(json.dumps(item))
"""


def page(*nodes):
    return {"nodes": list(nodes), "pageInfo": {"hasNextPage": False}}


def check(name, conclusion="SUCCESS"):
    return {"name": name, "status": "COMPLETED", "conclusion": conclusion,
            "startedAt": "2026-12-03T02:00:00Z", "checkSuite": {"app": {"slug": "github-actions"}}}


def pull(number, head):
    return {
        "number": number, "headRefOid": head, "autoMergeRequest": None,
        "isDraft": False, "isCrossRepository": False, "baseRefName": "main",
        "reviewDecision": None, "mergeable": "MERGEABLE", "author": {"login": "fixture"},
        "labels": page(), "closingIssuesReferences": page({"number": 123}),
        "files": page({"path": "docs/ci.md", "changeType": "MODIFIED"}),
        "reviewThreads": page(), "comments": {"nodes": [], "pageInfo": {"hasPreviousPage": False}},
        "commits": {"nodes": [{"commit": {
            "oid": head, "committedDate": "2026-12-03T01:00:00Z",
            "statusCheckRollup": {"contexts": page(check("Linked issue"), check("Quick checks"), check("Claude review"))},
        }}]},
    }


RELEASES = "actions/workflows/deploy-hosted.yml/runs?branch=main&per_page=100"
JOBS = "actions/runs/17/attempts/1/jobs?per_page=100"
NOTES = "check-runs/18/annotations?per_page=100"


class HandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        for name in ("gh", "curl", "flyctl"):
            tool = directory / name
            tool.write_text(CLIENT.format(python=sys.executable))
            tool.chmod(0o755)
        self.fixture_file = directory / "fixture.json"
        self.reads = directory / "reads"
        self.env = {
            **os.environ, "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}",
            "MERGE_HANDOFF_FIXTURES": str(self.fixture_file), "MERGE_HANDOFF_READS": str(self.reads),
            "MERGE_LANE_TOKEN": "fixture-canary",
        }
        self.candidate = pull(10, HEAD)
        self.contender = pull(20, "c" * 40)
        self.contexts = self.candidate["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["nodes"]
        self.state = {
            "commits/main": {"sha": MAIN},
            "pulls": {"data": {"repository": {"pullRequests": page(self.candidate, self.contender)}}},
            "issues?state=open&labels=production-hold&per_page=100": [],
            RELEASES: {"workflow_runs": [
                {"id": 17, "head_branch": "main", "event": "workflow_run", "status": "completed",
                 "conclusion": "success", "run_attempt": 1},
            ]},
            JOBS: {"total_count": 1, "jobs": [
                {"name": "Migrate and deploy", "id": 18, "conclusion": "success",
                 "steps": [{"name": step, "conclusion": "success"} for step in STEPS]},
            ]},
            NOTES: [{"title": "Deployed commit", "message": MAIN}],
            f"contents/anteroom/VERSION?ref={MAIN}": VERSION,
            "https://myanteroom.com/api/health": {"status": "ok", "version": VERSION},
            "https://myanteroom.com/api/ready": "200",
            "machines": [
                {"state": "started", "image_ref": {"tag": f"v{VERSION}-{MAIN[:8]}"},
                 "config": {"metadata": {"fly_process_group": group}}}
                for group in ("app", "worker")
            ],
        }

    def run_handoff(self, expected=HEAD, *, timeout=8):
        self.fixture_file.write_text(json.dumps(self.state))
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", "btxbtwn/anteroom", "--handoff", "10",
             "--expected-head", expected, "--release-run", "17"],
            cwd=SCRIPT.parents[2], env=self.env, capture_output=True, text=True, timeout=timeout,
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("fixture-canary", result.stdout + result.stderr)
        return result

    def blocked(self, reason, expected=HEAD, *, timeout=8):
        result = self.run_handoff(expected, timeout=timeout)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertNotIn("meets the checked conditions", result.stdout)

    def test_concurrent_contenders_and_repeated_events(self):
        first = self.run_handoff()
        duplicate = self.run_handoff()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, duplicate.stdout)
        self.assertIn(f"#10 at {HEAD}", first.stdout)
        self.assertNotIn("#20", first.stdout)
        self.assertEqual(self.reads.read_text().splitlines().count("pulls"), 4)
        self.candidate["autoMergeRequest"] = {"enabledAt": "2026-12-03T03:00:00Z"}
        self.blocked("slot occupied by #10")

    def test_another_armed_pr_blocks_regardless_of_order(self):
        self.contender["autoMergeRequest"] = {"enabledAt": "2026-12-03T03:00:00Z"}
        self.blocked("slot occupied by #20")

    def test_rechecks_slot_after_reading_release(self):
        before = copy.deepcopy(self.state["pulls"])
        self.contender["autoMergeRequest"] = {"enabledAt": "2026-12-03T03:00:00Z"}
        self.state["pulls"] = {"sequence": [before, self.state["pulls"]]}
        self.blocked("slot occupied by #20")

    def test_rechecks_main_and_the_rollout_attempt(self):
        self.state["commits/main"] = {"sequence": [{"sha": MAIN}, {"sha": "d" * 40}]}
        self.blocked("main moved during the check")
        self.reads.unlink()
        self.state["commits/main"] = {"sha": MAIN}
        first = self.state[RELEASES]
        second = copy.deepcopy(first)
        second["workflow_runs"][0]["run_attempt"] = 2
        self.state[RELEASES] = {"sequence": [first, second]}
        self.blocked("the hosted attempt changed during the check")

    def test_expected_head_and_check_commit_must_match(self):
        self.blocked("head moved", expected="d" * 40)
        self.candidate["commits"]["nodes"][0]["commit"]["oid"] = "d" * 40
        self.blocked("check rollup does not match")

    def test_failed_pending_missing_and_untrusted_checks(self):
        self.contexts.append(check("CI", "FAILURE"))
        self.blocked("CI is FAILURE")
        self.contexts[-1]["status"] = "IN_PROGRESS"
        self.blocked("CI is PENDING")
        self.contexts.pop()
        self.contexts.pop()
        self.blocked("Claude review is missing")
        other_check = check("Claude review")
        other_check["checkSuite"]["app"]["slug"] = "other"
        self.contexts.append(other_check)
        self.blocked("must come from GitHub Actions")

    def test_waits_for_pending_check_without_start_time(self):
        self.contexts.append({**check("Quick checks"), "status": "QUEUED", "startedAt": None})
        self.blocked("Quick checks still has a pending check")

    def test_conflict_threads_changes_requested_and_hold(self):
        self.candidate["mergeable"] = "CONFLICTING"
        self.blocked("mergeable is CONFLICTING")
        self.candidate["mergeable"] = "MERGEABLE"
        self.candidate["reviewDecision"] = "CHANGES_REQUESTED"
        self.blocked("review decision is CHANGES_REQUESTED")
        self.candidate["reviewDecision"] = None
        self.candidate["reviewThreads"] = page({"isResolved": False})
        self.blocked("1 open review thread")
        self.candidate["reviewThreads"] = page()
        self.candidate["labels"] = page({"name": "hold-merge"})
        self.blocked("labelled hold-merge")

    def test_missing_link_or_ambiguous_pr_metadata(self):
        self.candidate["closingIssuesReferences"] = page()
        self.blocked("passing Linked issue check")
        self.candidate["closingIssuesReferences"] = page({"number": 123})
        self.candidate["labels"]["pageInfo"]["hasNextPage"] = True
        self.blocked("labels could not be read in full")

    def test_deploy_failure_skipped_smoke_and_replayed_release(self):
        run = self.state[RELEASES]["workflow_runs"][0]
        run["conclusion"] = "failure"
        self.blocked("normal hosted rollout has not succeeded")
        run["conclusion"] = "success"
        steps = self.state[JOBS]["jobs"][0]["steps"]
        steps[-2]["conclusion"] = "skipped"
        self.blocked("seller draft check did not run successfully")
        steps[-2]["conclusion"] = "success"
        run["id"] = 19
        self.blocked("a newer hosted run exists")
        run["id"] = 17
        run["event"] = "workflow_dispatch"
        self.blocked("normal hosted rollout has not succeeded")
        run["event"] = "schedule"
        self.assertEqual(self.run_handoff().returncode, 0)

    def test_skipped_scheduled_sweep_does_not_supersede_verified_release(self):
        skipped_sweep = {
            "id": 19, "head_branch": "main", "event": "schedule", "status": "completed",
            "conclusion": "success", "run_attempt": 1,
        }
        skipped_jobs = "actions/runs/19/attempts/1/jobs?per_page=100"
        self.state[RELEASES]["workflow_runs"].insert(0, skipped_sweep)
        self.state[skipped_jobs] = {"total_count": 1, "jobs": [
            {"name": "Migrate and deploy", "id": 20, "conclusion": "success",
             "steps": [{"name": step, "conclusion": "skipped"} for step in STEPS]},
        ]}
        self.assertEqual(self.run_handoff().returncode, 0)

        # A newer sweep that is still in progress, failed, or actually ran a rollout step still blocks.
        self.state[RELEASES]["workflow_runs"][0]["status"] = "in_progress"
        self.blocked("a newer hosted run exists")
        self.state[RELEASES]["workflow_runs"][0]["status"] = "completed"
        self.state[RELEASES]["workflow_runs"][0]["conclusion"] = "failure"
        self.blocked("a newer hosted run exists")
        self.state[RELEASES]["workflow_runs"][0]["conclusion"] = "success"
        self.state[skipped_jobs]["jobs"][0]["steps"][1]["conclusion"] = "success"
        self.blocked("a newer hosted run exists")

    def test_long_quiet_window_of_skipped_sweeps_paginates_and_still_fails_closed(self):
        # 105 skipped scheduled sweeps (~52.5 quiet hours at 17,47 * * * *) span two 100-run pages.
        skipped_steps = [{"name": step, "conclusion": "skipped"} for step in STEPS]
        sweeps = []
        for idx in range(105):
            run_id = 1000 - idx
            sweeps.append({
                "id": run_id, "head_branch": "main", "event": "schedule", "status": "completed",
                "conclusion": "success", "run_attempt": 1,
            })
            self.state[f"actions/runs/{run_id}/attempts/1/jobs?per_page=100"] = {"total_count": 1, "jobs": [
                {"name": "Migrate and deploy", "id": 2000 + idx, "conclusion": "success", "steps": skipped_steps},
            ]}
        verified = self.state[RELEASES]["workflow_runs"][0]
        self.state[RELEASES] = {"workflow_runs": sweeps[:100]}
        self.state[RELEASES + "&page=2"] = {"workflow_runs": [*sweeps[100:], verified]}
        self.assertEqual(self.run_handoff(timeout=30).returncode, 0)

        # A single failed sweep even on page 2 still blocks handoff.
        self.state[RELEASES + "&page=2"]["workflow_runs"][2]["conclusion"] = "failure"
        self.blocked("a newer hosted run exists", timeout=30)
        self.state[RELEASES + "&page=2"]["workflow_runs"][2]["conclusion"] = "success"

        # If the verified release falls past the bounded 6-page window (600 runs), fail closed.
        self.state[RELEASES + "&page=2"] = {"workflow_runs": sweeps[:100]}
        for page_num in range(3, 7):
            self.state[f"{RELEASES}&page={page_num}"] = {"workflow_runs": sweeps[:100]}
        self.blocked("a newer hosted run exists", timeout=30)

    def test_rollback_missing_readiness_and_production_hold(self):
        original = copy.deepcopy(self.state)
        self.state[NOTES][0]["message"] = "e" * 40
        self.blocked("recorded deployment does not match current main")
        self.state = copy.deepcopy(original)
        self.state["https://myanteroom.com/api/health"]["version"] = "0.1.22"
        self.blocked("live app version or readiness differs")
        self.state = copy.deepcopy(original)
        self.state["machines"][1]["image_ref"]["tag"] = "v0.1.22-eeeeeeee"
        self.blocked("app and worker Machines are not started on the deployed image")
        self.state = original
        self.state["https://myanteroom.com/api/ready"] = "503"
        self.blocked("live app version or readiness differs")
        self.state["issues?state=open&labels=production-hold&per_page=100"] = [{"number": 99}]
        self.blocked("production is held")

    def test_unavailable_fly_read_access_fails_closed(self):
        self.state["machines"] = "FAIL"
        self.blocked("flyctl read failed")

    def test_merge_queue_mode_requires_ci_and_blocks_occupied_queue(self):
        self.env["MERGE_QUEUE_ENABLED"] = "true"
        self.blocked("CI is missing")
        self.contexts[1] = check("CI")
        ok = self.run_handoff()
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.contender["mergeQueueEntry"] = {"id": "MQE_1", "position": 1, "state": "QUEUED"}
        self.blocked("slot occupied by #20")

    def test_fixtures_match_the_normal_deploy_steps(self):
        workflow = SCRIPT.parents[1] / "workflows" / "deploy-hosted.yml"
        steps = re.findall(r"^\s*- name: (.*)$", workflow.read_text(), re.MULTILINE)
        self.assertLessEqual(set(STEPS), set(steps))


if __name__ == "__main__":
    unittest.main()
