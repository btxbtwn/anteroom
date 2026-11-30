#!/usr/bin/env python3
"""Queue pull requests that are ready to merge, so nobody has to remember to.

The required ``CI`` check only runs once a pull request is queued for
auto-merge (docs/ci.md). This reads every open pull request and queues the ones
that meet the bar AGENTS.md sets for queuing by hand:

* open, not a draft, from this repository, based on main, no merge conflict;
* ``Quick checks`` and ``Claude review`` passed on the current head, and no
  ``CI`` run has failed on it;
* no open review thread;
* no ``hold-merge`` label, and no comment starting "Disarmed" since the head
  commit (someone took it out of the queue on purpose);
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
HOLD_LABEL = "hold-merge"
QUICK, REVIEW, FULL = "Quick checks", "Claude review", "CI"
BOTS = {"dependabot", "dependabot[bot]", "renovate", "renovate[bot]"}

QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 30, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number isDraft mergeable headRefOid baseRefName isCrossRepository
        author { login }
        autoMergeRequest { enabledAt }
        labels(first: 30) { nodes { name } }
        files(first: 100) { pageInfo { hasNextPage } nodes { path changeType } }
        reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { isResolved } }
        comments(last: 40) { pageInfo { hasPreviousPage } nodes { createdAt body } }
        commits(last: 1) { nodes { commit {
          committedDate
          statusCheckRollup { contexts(first: 100) {
            pageInfo { hasNextPage }
            nodes { ... on CheckRun { name status conclusion startedAt } }
          } }
        } } }
      }
    }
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


def may_add_revision(pr: dict) -> bool:
    """Adds an Alembic revision, or has more files than were read and so might."""
    return bool(added_revisions(pr)) or pr["files"]["pageInfo"]["hasNextPage"]


def added_revisions(pr: dict) -> list[str]:
    return [
        item["path"]
        for item in pr["files"]["nodes"]
        if item["path"].startswith(VERSIONS + "/") and item["path"].endswith(".py") and item["changeType"] == "ADDED"
    ]


def blocker(pr: dict) -> str | None:
    """Why this pull request is not queued, or None when it is ready (migrations aside)."""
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
    if HOLD_LABEL in {label["name"] for label in pr["labels"]["nodes"]}:
        return f"labelled {HOLD_LABEL}"
    if pr["mergeable"] != "MERGEABLE":
        return f"mergeable is {pr['mergeable']}"
    commit = pr["commits"]["nodes"][0]["commit"]
    rollup = commit.get("statusCheckRollup") or {"contexts": {"nodes": [], "pageInfo": {"hasNextPage": False}}}
    # A truncated list could hide a failed check or an open thread: not ready.
    for name, page in (("checks", rollup["contexts"]), ("review threads", pr["reviewThreads"]), ("files", pr["files"])):
        if page["pageInfo"]["hasNextPage"]:
            return f"too many {name} to read in one page"
    checks = latest_checks(rollup["contexts"]["nodes"])
    for name in (QUICK, REVIEW):
        if checks.get(name) != "SUCCESS":
            return f"{name} is {checks.get(name, 'missing')}"
    if checks.get(FULL) not in (None, "SUCCESS"):
        return f"{FULL} is {checks[FULL]} on this head"
    open_threads = sum(1 for thread in pr["reviewThreads"]["nodes"] if not thread["isResolved"])
    if open_threads:
        return f"{open_threads} open review thread(s)"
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


def plan(prs: list[dict], main_head: str | None, revision_parents) -> tuple[list[dict], list[tuple[int, str]]]:
    """(pull requests to queue, [(number, why not)]) in ascending number order.

    revision_parents(pr, path) returns the down_revision values of a revision
    file at the pull request's head.
    """
    queue: list[dict] = []
    skipped: list[tuple[int, str]] = []
    migration_queued = any(pr["autoMergeRequest"] and may_add_revision(pr) for pr in prs)
    for pr in sorted(prs, key=lambda item: item["number"]):
        why = blocker(pr)
        revisions = added_revisions(pr)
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
        else:
            skipped.append((pr["number"], why))
    return queue, skipped


def checkout_commit() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def gh(*args: str, token: str | None = None, stdin: str | None = None) -> str:
    env = {**os.environ, "GH_TOKEN": token} if token else None
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, env=env, input=stdin).stdout


def open_pull_requests(repo: str) -> list[dict]:
    owner, name = repo.split("/", 1)
    found: list[dict] = []
    cursor = None
    while True:
        args = ["api", "graphql", "-f", f"query={QUERY}", "-f", f"owner={owner}", "-f", f"name={name}"]
        if cursor:
            args += ["-f", f"cursor={cursor}"]
        page = json.loads(gh(*args))["data"]["repository"]["pullRequests"]
        found += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return found
        cursor = page["pageInfo"]["endCursor"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--versions", default=VERSIONS, help="main's revision directory in this checkout")
    args = parser.parse_args()
    token = os.environ.get("MERGE_LANE_TOKEN", "").strip()

    def revision_parents(pr: dict, path: str) -> list[str]:
        raw = gh("api", f"repos/{args.repo}/contents/{path}?ref={pr['headRefOid']}", "-H", "Accept: application/vnd.github.raw")
        return parents_of(raw)

    prs = open_pull_requests(args.repo)
    # Read after the list: a queued revision that merged in between is no longer
    # open, and this checkout would still show the head from before it landed.
    main_now = gh("api", f"repos/{args.repo}/commits/main", "--jq", ".sha").strip()
    main_head = head_revision(Path(args.versions)) if main_now == checkout_commit() else None
    queue, skipped = plan(prs, main_head, revision_parents)
    lines = [f"#{number}: not queued ({why})." for number, why in skipped]
    failed = False
    for pr in queue:
        number = pr["number"]
        if not token:
            lines.append(f"#{number}: ready, but MERGE_LANE_TOKEN is not set, so nothing was queued.")
            continue
        try:
            # The head is pinned: a push after the read above must be checked again first.
            gh("pr", "merge", str(number), "--repo", args.repo, "--auto", "--merge",
               "--match-head-commit", pr["headRefOid"], token=token)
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
