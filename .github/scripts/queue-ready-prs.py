#!/usr/bin/env python3
"""Queue pull requests that are ready to merge, so nobody has to remember to.

The required ``CI`` check only runs once a pull request is queued for
auto-merge (docs/ci.md). This reads every open pull request and queues the ones
that meet the bar AGENTS.md sets for queuing by hand:

* open, not a draft, from this repository, based on main, no merge conflict;
* a linked closing issue and passing ``Quick checks`` and ``Linked issue`` on
  the current head, with no failed ``CI`` run on it;
* no open review thread;
* no comment starting "Disarmed" since the head commit (someone took it out of
  the queue on purpose);
* not opened by a dependency bot: those wait for a person.

Pull requests that add an Alembic revision merge one at a time. Two of them
each pass alone, and main does not require a branch to be up to date, so
merging both leaves two migration heads and stops the hosted deploy. One is
queued only when no queued pull request adds a revision (or has more files than
one page, so might), its ``down_revision`` is main's head, and main has not
moved since this pass checked it out.

Queuing uses ``MERGE_LANE_TOKEN``, never the workflow's own token: GitHub
starts no workflow from an event the workflow token causes, so the full stage
would not start and the merge to main would start neither CI nor a release.
Without that token this only reports what it would queue. It never merges,
pushes, edits a pull request or resolves a thread.

The optional handoff command is a read-only check of one operator-selected
head and the preceding hosted release. Run it outside the queue workflow
with --handoff PR --expected-head SHA --release-run RUN_ID. It needs read
access to GitHub checks and the deployed Fly Machines. The coordinator still
verifies independent/local evidence, dependencies and hold reasons, and
rechecks the slot before using protected auto-merge.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

VERSIONS = "anteroom/server/anteroom/migrations/versions"
DEPLOY_SENSITIVE_PREFIXES = (
    "anteroom/server/anteroom/migrations/",
    "deploy/fly/",
    ".github/scripts/",
)
DEPLOY_SENSITIVE_FILES = {
    ".dockerignore",
    ".github/workflows/deploy-hosted.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/version.yml",
    ".github/workflows/queue-ready-prs.yml",
}
HOSTED_IMAGE_FILES = {
    "deploy/fly/Dockerfile",
    ".dockerignore",
    ".github/workflows/hosted-image-validation.yml",
    ".github/hosted-image-smoke.sh",
    "anteroom/pyproject.toml",
    "anteroom/uv.lock",
    "anteroom/package.json",
    "anteroom/package-lock.json",
}
HOSTED_IMAGE_CHECK = "Build and smoke hosted image (amd64)"
FIX_MAIN_LABEL = "fix-main"
QUICK, LINKED_ISSUE, FULL = "Quick checks", "Linked issue", "CI"
BOTS = {"dependabot", "dependabot[bot]", "renovate", "renovate[bot]"}
HOSTED_REPO = "btxbtwn/anteroom"
HOSTED_APP = "peaceful-meadowstone-6944"
HOSTED_URL = "https://myanteroom.com"
RELEASE_STEPS = (
    "Wait for CI on the code being shipped",
    "Deploy to Fly.io",
    "Confirm the live version",
    "Confirm every Machine runs the new image",
    "Verify seller inventory and draft save",
    "Record the deployed commit",
)

QUERY = """
query($owner: String!, $name: String!, $cursor: String, $handoff: Boolean! = false) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 30, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id number isDraft mergeable headRefOid baseRefName isCrossRepository
        reviewDecision @include(if: $handoff)
        author { login }
        autoMergeRequest { enabledAt }
        mergeQueueEntry { id position state }
        timelineItems(last: 1, itemTypes: [REMOVED_FROM_MERGE_QUEUE_EVENT]) {
          nodes { ... on RemovedFromMergeQueueEvent { createdAt reason beforeCommit { oid } } }
        }
        closingIssuesReferences(first: 1) { nodes { number } }
        labels(first: 20) { nodes { name } }
        files(first: 100) { pageInfo { hasNextPage } nodes { path changeType } }
        reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { isResolved } }
        comments(last: 40) { pageInfo { hasPreviousPage } nodes { createdAt body } }
        commits(last: 1) { nodes { commit {
          oid @include(if: $handoff)
          committedDate
          statusCheckRollup { contexts(first: 100) {
            pageInfo { hasNextPage }
            nodes { ... on CheckRun {
              name status conclusion startedAt
              checkSuite @include(if: $handoff) { app { slug } }
            } }
          } }
        } } }
      }
    }
  }
}
"""

ENQUEUE_MUTATION = """
mutation($prId: ID!, $head: GitObjectID!) {
  enqueuePullRequest(input: {pullRequestId: $prId, expectedHeadOid: $head}) {
    mergeQueueEntry { id position state }
  }
}
"""


def latest_checks(contexts: list[dict]) -> dict[str, str]:
    """The newest result for each check name: a conclusion, or "PENDING" while it runs.

    A head collects several runs of one check (a quick run cancelled by the
    full run, a re-run); only the newest says where it stands.
    """
    newest: dict[str, dict] = {}
    for run in contexts:
        name = run.get("name")
        if not name:
            continue  # a commit status, not a check run
        if name not in newest or (run.get("startedAt") or "") >= (newest[name].get("startedAt") or ""):
            newest[name] = run
    return {
        name: (run.get("conclusion") or "PENDING") if run.get("status") == "COMPLETED" else "PENDING"
        for name, run in newest.items()
    }


def is_deploy_sensitive(pr: dict) -> bool:
    """Touches migrations, Fly deploy config, or release workflows/scripts."""
    if pr["files"]["pageInfo"]["hasNextPage"]:
        return True
    return any(
        item["path"] in DEPLOY_SENSITIVE_FILES or item["path"].startswith(DEPLOY_SENSITIVE_PREFIXES)
        for item in pr["files"]["nodes"]
    )


def needs_hosted_image_check(pr: dict) -> bool:
    """Whether this PR touches hosted-image build files covered by hosted-image-validation.yml."""
    if pr["files"]["pageInfo"]["hasNextPage"]:
        return True
    return any(item["path"] in HOSTED_IMAGE_FILES for item in pr["files"]["nodes"])


def has_fix_main_label(pr: dict) -> bool:
    """Whether this PR carries the escape-hatch label allowing it to queue while main's CI is red."""
    nodes = (pr.get("labels") or {}).get("nodes") or []
    return any((node.get("name") or "").strip().lower() == FIX_MAIN_LABEL for node in nodes)


def main_ci_failure_reason(runs: list[dict]) -> str | None:
    """Return a reason string when main's newest completed push CI run failed, else None."""
    for run in runs:
        if run.get("status") != "completed":
            continue
        conclusion = (run.get("conclusion") or "").lower()
        if conclusion in ("cancelled", "skipped"):
            continue
        if conclusion in ("success", "neutral"):
            return None
        run_id = run.get("id")
        return f"main's latest push CI run #{run_id} ended with {conclusion or 'unknown'}"
    return None


def main_ci_red(repo: str) -> str | None:
    """Read main's recent push CI runs and report if the newest completed run is red."""
    payload = api(repo, "actions/workflows/ci.yml/runs?branch=main&event=push&per_page=10")
    return main_ci_failure_reason(payload.get("workflow_runs") or [])


def may_add_revision(pr: dict) -> bool:
    """Adds an Alembic revision, or has more files than were read and so might."""
    return bool(added_revisions(pr)) or pr["files"]["pageInfo"]["hasNextPage"]


def added_revisions(pr: dict) -> list[str]:
    return [
        item["path"]
        for item in pr["files"]["nodes"]
        if item["path"].startswith(VERSIONS + "/") and item["path"].endswith(".py") and item["changeType"] == "ADDED"
    ]


def blocker(pr: dict, *, merge_queue: bool = False) -> str | None:
    """Why this pull request is not queued, or None when it is ready (migrations aside)."""
    if pr.get("mergeQueueEntry"):
        return "already in merge queue"
    if pr["autoMergeRequest"]:
        return "already queued"
    if pr["isDraft"]:
        return "draft"
    if pr["isCrossRepository"]:
        return "from a fork"
    if pr["baseRefName"] != "main":
        return f"based on {pr['baseRefName']}"
    if ((pr.get("author") or {}).get("login") or "") in BOTS:
        return "opened by a dependency bot"
    if pr["mergeable"] != "MERGEABLE":
        return f"mergeable is {pr['mergeable']}"
    if not (pr.get("closingIssuesReferences") or {}).get("nodes"):
        return "no closing issue linked"
    commit = pr["commits"]["nodes"][0]["commit"]
    rollup = commit.get("statusCheckRollup") or {"contexts": {"nodes": [], "pageInfo": {"hasNextPage": False}}}
    # A truncated list could hide a failed check or an open thread: not ready.
    for name, page in (("checks", rollup["contexts"]), ("review threads", pr["reviewThreads"]), ("files", pr["files"])):
        if page["pageInfo"]["hasNextPage"]:
            return f"too many {name} to read in one page"
    checks = latest_checks(rollup["contexts"]["nodes"])
    required_ci = FULL if merge_queue else QUICK
    for name in (required_ci, LINKED_ISSUE):
        if checks.get(name) != "SUCCESS":
            return f"{name} is {checks.get(name, 'missing')}"
    if checks.get(FULL) not in (None, "SUCCESS"):
        return f"{FULL} is {checks[FULL]} on this head"
    if needs_hosted_image_check(pr) and checks.get(HOSTED_IMAGE_CHECK) != "SUCCESS":
        return f"{HOSTED_IMAGE_CHECK} is {checks.get(HOSTED_IMAGE_CHECK, 'missing')}"
    open_threads = sum(1 for thread in pr["reviewThreads"]["nodes"] if not thread["isResolved"])
    if open_threads:
        return f"{open_threads} open review thread(s)"
    removals = (pr.get("timelineItems") or {}).get("nodes") or []
    for removal in removals:
        if not removal:
            continue
        evicted_oid = (removal.get("beforeCommit") or {}).get("oid")
        if evicted_oid == pr["headRefOid"] or (
            not evicted_oid and (removal.get("createdAt") or "") > commit["committedDate"]
        ):
            reason = removal.get("reason") or "evicted"
            return f"removed from merge queue ({reason}) on this head"
    comments = pr["comments"]["nodes"]
    for comment in comments:
        if comment["body"].lstrip().startswith("Disarmed") and comment["createdAt"] > commit["committedDate"]:
            return "disarmed by a comment since its last commit"
    # Older comments were not read. If even the oldest one read is newer than
    # the head commit, a "Disarmed" among the unread ones could still apply.
    if pr["comments"]["pageInfo"]["hasPreviousPage"] and min(c["createdAt"] for c in comments) > commit["committedDate"]:
        return "too many comments since its last commit to read"
    return None


def head_revision(directory: Path) -> str | None:
    """The single Alembic head among the revision files in directory, else None."""
    revisions: set[str] = set()
    parents: set[str] = set()
    for path in directory.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        revision = re.search(r"^revision(?::[^=]*)?\s*=\s*[\"']([^\"']+)", text, re.M)
        if not revision:
            continue
        revisions.add(revision.group(1))
        parents.update(parents_of(text))
    heads = revisions - parents
    return heads.pop() if len(heads) == 1 else None


def parents_of(text: str) -> list[str]:
    line = re.search(r"^down_revision(?::[^=]*)?\s*=\s*(.+)$", text, re.M)
    return re.findall(r"[\"']([0-9A-Za-z_]+)[\"']", line.group(1)) if line else []


def plan(
    prs: list[dict],
    main_head: str | None,
    revision_parents,
    *,
    merge_queue: bool = False,
    main_ci_failure: str | None = None,
) -> tuple[list[dict], list[tuple[int, str]]]:
    """(pull requests to queue, [(number, why not)]) in ascending number order.

    revision_parents(pr, path) returns the down_revision values of a revision
    file at the pull request's head.
    """
    queue: list[dict] = []
    skipped: list[tuple[int, str]] = []
    any_in_queue = any(pr["autoMergeRequest"] or pr.get("mergeQueueEntry") for pr in prs)
    solo_in_queue = merge_queue and any(
        (pr["autoMergeRequest"] or pr.get("mergeQueueEntry")) and is_deploy_sensitive(pr) for pr in prs
    )
    migration_queued = any((pr["autoMergeRequest"] or pr.get("mergeQueueEntry")) and may_add_revision(pr) for pr in prs)
    for pr in sorted(prs, key=lambda item: item["number"]):
        why = blocker(pr, merge_queue=merge_queue)
        if why is None and main_ci_failure and not has_fix_main_label(pr):
            why = f"paused while main is red ({main_ci_failure}); add '{FIX_MAIN_LABEL}' label to override"
        revisions = added_revisions(pr)
        deploy_sensitive = merge_queue and is_deploy_sensitive(pr)
        if why is None and solo_in_queue:
            why = "a deploy-sensitive pull request is in the merge queue"
        if why is None and deploy_sensitive and (any_in_queue or queue):
            why = "waiting for the merge queue to drain before a deploy-sensitive pull request"
        if why is None and revisions:
            if migration_queued:
                why = "another queued pull request adds an Alembic revision"
            elif main_head is None:
                why = "main's single Alembic head could not be confirmed on this pass"
            elif len(revisions) != 1:
                why = "adds more than one Alembic revision"
            elif revision_parents(pr, revisions[0]) != [main_head]:
                why = f"its Alembic revision is not on main's head {main_head}"
            else:
                migration_queued = True
        if why is None:
            queue.append(pr)
            if deploy_sensitive:
                solo_in_queue = True
        else:
            skipped.append((pr["number"], why))
    return queue, skipped


def checkout_commit() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def gh(*args: str, token: str | None = None, stdin: str | None = None) -> str:
    env = {**os.environ, "GH_TOKEN": token} if token else None
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, env=env, input=stdin).stdout


def open_pull_requests(repo: str, *, handoff: bool = False) -> list[dict]:
    owner, name = repo.split("/", 1)
    found: list[dict] = []
    cursor = None
    while True:
        args = ["api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
                "-F", f"handoff={'true' if handoff else 'false'}"]
        if cursor:
            args += ["-f", f"cursor={cursor}"]
        page = json.loads(gh(*args))["data"]["repository"]["pullRequests"]
        found += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return found
        cursor = page["pageInfo"]["endCursor"]


def api(repo: str, path: str):
    return json.loads(gh("api", "--method", "GET", f"repos/{repo}/{path}"))


def verify_handoff_candidate(
    prs: list[dict], number: int, head: str, main_head, revision_parents, *, merge_queue: bool = False,
) -> None:
    armed = sorted(pr["number"] for pr in prs if pr["autoMergeRequest"] or pr.get("mergeQueueEntry"))
    if armed:
        raise ValueError("protected slot occupied by " + ", ".join(f"#{number}" for number in armed))
    pr = next((pr for pr in prs if pr["number"] == number), None)
    if pr is None or pr["headRefOid"] != head:
        raise ValueError(f"#{number} is closed or its head moved")
    commit = pr["commits"]["nodes"][0]["commit"]
    if commit["oid"] != head:
        raise ValueError("check rollup does not match the requested head")
    if pr["reviewDecision"] in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}:
        raise ValueError(f"review decision is {pr['reviewDecision']}")
    queue, skipped = plan([pr], main_head, revision_parents, merge_queue=merge_queue)
    if not queue:
        raise ValueError(skipped[0][1])
    contexts = commit["statusCheckRollup"]["contexts"]["nodes"]
    actions_runs = [
        item for item in contexts
        if ((item.get("checkSuite") or {}).get("app") or {}).get("slug") == "github-actions"
    ]
    for item in actions_runs:
        if item.get("name") in {QUICK, LINKED_ISSUE, FULL} and item.get("status") != "COMPLETED":
            raise ValueError(f"{item['name']} still has a pending check")
    actions_checks = latest_checks(actions_runs)
    required_ci = FULL if merge_queue else QUICK
    if any(actions_checks.get(name) != "SUCCESS" for name in (required_ci, LINKED_ISSUE)):
        raise ValueError(f"{required_ci} and {LINKED_ISSUE} must come from GitHub Actions")
    if actions_checks.get(FULL) not in (None, "SUCCESS"):
        raise ValueError(f"{FULL} is {actions_checks[FULL]} in GitHub Actions")


def verify_handoff_release(
    repo: str, main_sha: str, run_id: int, *, verified_skipped: set[tuple[int, int]] | None = None
) -> tuple[str, int]:
    holds = api(repo, "issues?state=open&labels=production-hold&per_page=100")
    if len(holds) >= 100 or any("pull_request" not in item for item in holds):
        raise ValueError("production is held or its hold state could not be confirmed")
    run = latest_hosted_run(repo, run_id, verified_skipped=verified_skipped)
    if run["event"] not in {"workflow_run", "schedule"} or (
        run["head_branch"], run["status"], run["conclusion"],
    ) != ("main", "completed", "success"):
        raise ValueError("normal hosted rollout has not succeeded")
    jobs = api(repo, f"actions/runs/{run_id}/attempts/{run['run_attempt']}/jobs?per_page=100")
    deploys = [job for job in jobs["jobs"] if job["name"] == "Migrate and deploy"]
    if jobs["total_count"] != len(jobs["jobs"]) or len(deploys) != 1 or deploys[0]["conclusion"] != "success":
        raise ValueError("successful deploy job evidence is missing or incomplete")
    deploy = deploys[0]
    succeeded = {step["name"] for step in deploy["steps"] if step["conclusion"] == "success"}
    if not set(RELEASE_STEPS) <= succeeded:
        raise ValueError("hosted rollout, machine readiness or seller draft check did not run successfully")
    notes = api(repo, f"check-runs/{deploy['id']}/annotations?per_page=100")
    shipped = [note["message"].strip() for note in notes if note["title"] == "Deployed commit"]
    if len(notes) >= 100 or shipped != [main_sha]:
        raise ValueError("recorded deployment does not match current main")
    version = gh("api", "--method", "GET", f"repos/{repo}/contents/anteroom/VERSION?ref={main_sha}",
                 "-H", "Accept: application/vnd.github.raw").strip()
    health = subprocess.run(["curl", "-fsS", "--max-time", "10", f"{HOSTED_URL}/api/health"],
                            check=True, capture_output=True, text=True)
    live = json.loads(health.stdout)
    ready = subprocess.run(["curl", "-fsS", "--max-time", "10", "-o", os.devnull, "-w", "%{http_code}",
                            f"{HOSTED_URL}/api/ready"], check=True, capture_output=True, text=True)
    if not version or live.get("version") != version or live.get("status") != "ok" or ready.stdout != "200":
        raise ValueError("live app version or readiness differs from the rollout")
    machines = subprocess.run(["flyctl", "machines", "list", "--app", HOSTED_APP, "--json"],
                              check=True, capture_output=True, text=True, timeout=20)
    check = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("check-fly-machines.py")), "--label", f"v{version}-{main_sha[:8]}",
         "--require-group", "app", "--require-group", "worker", "/dev/stdin"],
        input=machines.stdout, capture_output=True, text=True, timeout=10,
    )
    if check.returncode:
        raise ValueError("current app and worker Machines are not started on the deployed image")
    return version, run["run_attempt"]


def _is_skipped_gate_run(repo: str, run: dict) -> bool:
    """Whether a newer completed automatic run skipped at the gate without touching production."""
    if run.get("event") not in {"workflow_run", "schedule"} or (
        run.get("head_branch"), run.get("status"), run.get("conclusion"),
    ) != ("main", "completed", "success"):
        return False
    jobs = api(repo, f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    deploys = [job for job in jobs["jobs"] if job["name"] == "Migrate and deploy"]
    if jobs["total_count"] != len(jobs["jobs"]) or len(deploys) != 1 or deploys[0]["conclusion"] != "success":
        return False
    conclusions = {step["name"]: step["conclusion"] for step in deploys[0].get("steps") or []}
    return all(conclusions.get(step) == "skipped" for step in RELEASE_STEPS)


HOSTED_RUNS_PAGE = 100
HOSTED_RUNS_PAGES = 6


def latest_hosted_run(
    repo: str,
    run_id: int,
    *,
    page_size: int = HOSTED_RUNS_PAGE,
    pages: int = HOSTED_RUNS_PAGES,
    verified_skipped: set[tuple[int, int]] | None = None,
) -> dict:
    newer: list[dict] = []
    target: dict | None = None
    for page in range(1, pages + 1):
        suffix = f"&page={page}" if page > 1 else ""
        runs = api(
            repo, f"actions/workflows/deploy-hosted.yml/runs?branch=main&per_page={page_size}{suffix}"
        )["workflow_runs"]
        for run in runs:
            if run["id"] == run_id:
                target = run
                break
            newer.append(run)
        if target is not None or len(runs) < page_size:
            break
    if target is None:
        raise ValueError("selected release is missing or a newer hosted run exists")
    for run in newer:
        key = (int(run["id"]), int(run["run_attempt"]))
        if (
            verified_skipped is not None
            and key in verified_skipped
            and run.get("event") in {"workflow_run", "schedule"}
            and (run.get("head_branch"), run.get("status"), run.get("conclusion"))
            == ("main", "completed", "success")
        ):
            continue
        if not _is_skipped_gate_run(repo, run):
            raise ValueError("selected release is missing or a newer hosted run exists")
        if verified_skipped is not None:
            verified_skipped.add(key)
    return target


def dry_run_handoff(args, revision_parents) -> int:
    merge_queue = os.environ.get("MERGE_QUEUE_ENABLED", "").strip().lower() == "true"
    try:
        main_sha = api(args.repo, "commits/main")["sha"]
        main_head = head_revision(Path(args.versions)) if main_sha == checkout_commit() else None
        verify_handoff_candidate(open_pull_requests(args.repo, handoff=True), args.handoff, args.expected_head,
                                 main_head, revision_parents, merge_queue=merge_queue)
        verified_skipped: set[tuple[int, int]] = set()
        version, attempt = verify_handoff_release(
            args.repo, main_sha, args.release_run, verified_skipped=verified_skipped
        )
        verify_handoff_candidate(open_pull_requests(args.repo, handoff=True), args.handoff, args.expected_head,
                                 main_head, revision_parents, merge_queue=merge_queue)
        if api(args.repo, "commits/main")["sha"] != main_sha:
            raise ValueError("main moved during the check")
        live_run = latest_hosted_run(args.repo, args.release_run, verified_skipped=verified_skipped)
        if (live_run["run_attempt"], live_run["status"], live_run["conclusion"]) != (attempt, "completed", "success"):
            raise ValueError("the hosted attempt changed during the check")
    except subprocess.CalledProcessError as error:
        command = error.cmd[0] if isinstance(error.cmd, list) else "command"
        print(f"Handoff blocked: {command} read failed. Check read access and retry.", file=sys.stderr)
        return 1
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, AttributeError, IndexError) as error:
        print(f"Handoff blocked: incomplete or unavailable evidence ({type(error).__name__}).", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"Handoff blocked: {error}.", file=sys.stderr)
        return 1
    print(f"Dry run: #{args.handoff} at {args.expected_head} meets the checked conditions. "
          f"Hosted {version}, main {main_sha}, release run {args.release_run}.")
    return 0


def queue_pull_request(repo: str, pr: dict, *, token: str, merge_queue: bool) -> None:
    """Queue one ready pull request at its pinned head SHA."""
    if merge_queue:
        gh(
            "api", "graphql",
            "-f", f"query={ENQUEUE_MUTATION}",
            "-f", f"prId={pr['id']}",
            "-f", f"head={pr['headRefOid']}",
            token=token,
        )
        return
    gh("pr", "merge", str(pr["number"]), "--repo", repo, "--auto", "--merge",
       "--match-head-commit", pr["headRefOid"], token=token)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--versions", default=VERSIONS, help="main's revision directory in this checkout")
    parser.add_argument("--handoff", type=int, metavar="PR", help="check one hosted handoff without writing")
    parser.add_argument("--expected-head", help="full head SHA reviewed by the coordinator")
    parser.add_argument("--release-run", type=int, help="latest normal Deploy hosted run ID")
    args = parser.parse_args()

    def revision_parents(pr: dict, path: str) -> list[str]:
        raw = gh("api", f"repos/{args.repo}/contents/{path}?ref={pr['headRefOid']}", "-H", "Accept: application/vnd.github.raw")
        return parents_of(raw)

    if args.handoff is not None or args.expected_head is not None or args.release_run is not None:
        if (args.repo != HOSTED_REPO or not args.handoff or args.handoff < 1
                or not re.fullmatch(r"[a-f0-9]{40}", args.expected_head or "")
                or not args.release_run or args.release_run < 1):
            parser.error("handoff needs btxbtwn/anteroom, a positive PR and run ID, and a full head SHA")
        return dry_run_handoff(args, revision_parents)

    merge_queue = os.environ.get("MERGE_QUEUE_ENABLED", "").strip().lower() == "true"
    token = os.environ.get("MERGE_LANE_TOKEN", "").strip()
    prs = open_pull_requests(args.repo)
    # Read after the list: a queued revision that merged in between is no longer
    # open, and this checkout would still show the head from before it landed.
    main_now = gh("api", f"repos/{args.repo}/commits/main", "--jq", ".sha").strip()
    main_head = head_revision(Path(args.versions)) if main_now == checkout_commit() else None
    main_ci_failure = main_ci_red(args.repo)
    queue, skipped = plan(
        prs,
        main_head,
        revision_parents,
        merge_queue=merge_queue,
        main_ci_failure=main_ci_failure,
    )
    lines = [f"#{number}: not queued ({why})." for number, why in skipped]
    failed = False
    for pr in queue:
        number = pr["number"]
        if not token:
            lines.append(f"#{number}: ready, but MERGE_LANE_TOKEN is not set, so nothing was queued.")
            continue
        try:
            # The head is pinned: a push after the read above must be checked again first.
            queue_pull_request(args.repo, pr, token=token, merge_queue=merge_queue)
            lines.append(f"#{number}: queued at {pr['headRefOid'][:9]}.")
        except subprocess.CalledProcessError as error:
            failed = True
            lines.append(f"#{number}: could not be queued: {(error.stderr or '').strip()[:300]}")
    report = "\n".join(lines) or "No open pull requests."
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(report.replace("\n", "\n\n") + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
