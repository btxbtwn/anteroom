#!/usr/bin/env python3
"""Choose the commit Deploy hosted ships, and check it out.

CI runs on main finish out of order, and a queued deploy can replace another,
so shipping the commit whose CI started this run could put older code over
newer code (and on a database already migrated past it). Waiting for main's
tip instead starves deploys while merges keep landing faster than CI.

So the deploy ships the newest commit on main's first-parent line, from the
triggering commit up to the tip, that

* has no pending changelog.d/ notes (the Version workflow's "Release Anteroom"
  commit after it ships that code with its version), and
* passed CI. The trigger is checked too: a manual run starts from main's tip,
  whose CI nothing has confirmed.

Nothing ships while an open issue carries the hold label (``production-hold``):
the owner pauses production by opening one and resumes it by closing it. The
run that finds a hold skips; after the hold is closed, the next merge's CI or a
manual run deploys.

Every later run considers at least the commits this one did, so production
never moves backwards. A newer commit whose CI is still running gets its own
run when that CI finishes. Writes ``skip`` and ``version`` to $GITHUB_OUTPUT.
Checking CI on every merge since the commit production runs is
wait-for-tested-code.py's job.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

NOTES_DIR = "changelog.d"
HOLD_LABEL = "production-hold"
DEPLOYED_TITLE = "Deployed commit"
RECORD_STEP_NAME = "Record the deployed commit"
DEPLOY_RUNS_PAGE = 50
DEPLOY_RUNS_PAGES = 6


class DeployedCommitUnknown(RuntimeError):
    """Raised when the bounded run history is full and contains no Recorded deployed commit."""


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def gh_api(path: str):
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def is_ancestor(older: str, newer: str) -> bool:
    if older == newer:
        return True
    return subprocess.run(["git", "merge-base", "--is-ancestor", older, newer], capture_output=True).returncode == 0


def _parse_utc(timestamp: str | None) -> datetime | None:
    if not timestamp:
        return None
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def last_deployed(
    repo: str,
    *,
    limit: int = DEPLOY_RUNS_PAGE,
    pages: int = DEPLOY_RUNS_PAGES,
    max_age: timedelta | None = None,
    now: datetime | None = None,
) -> tuple[str | None, datetime | None]:
    """(sha, completed_at_utc) of the newest successful Deploy hosted run that recorded a Deployed commit."""
    current = now or datetime.now(UTC)
    for page in range(1, pages + 1):
        suffix = f"&page={page}" if page > 1 else ""
        runs = gh_api(
            f"repos/{repo}/actions/workflows/deploy-hosted.yml/runs?status=success&per_page={limit}{suffix}"
        )["workflow_runs"]
        for run in runs:
            if max_age is not None:
                run_ts = _parse_utc(run.get("updated_at") or run.get("created_at"))
                if run_ts is not None and (current - run_ts) >= max_age:
                    return None, None
            for job in gh_api(f"repos/{repo}/actions/runs/{run['id']}/jobs")["jobs"]:
                steps = job.get("steps")
                if isinstance(steps, list) and steps:
                    if not any(
                        isinstance(step, dict)
                        and step.get("name") == RECORD_STEP_NAME
                        and step.get("conclusion") == "success"
                        for step in steps
                    ):
                        continue
                for note in gh_api(f"repos/{repo}/check-runs/{job['id']}/annotations"):
                    if note.get("title") == DEPLOYED_TITLE:
                        sha = (note.get("message") or "").strip()
                        if sha:
                            ts = _parse_utc(
                                job.get("completed_at") or run.get("updated_at") or run.get("created_at")
                            )
                            return sha, ts
        if len(runs) < limit:
            return None, None
    raise DeployedCommitUnknown(
        f"No '{DEPLOYED_TITLE}' annotation found across the newest {limit * pages} successful Deploy hosted runs."
    )


def has_pending_notes(sha: str) -> bool:
    names = git("ls-tree", "--name-only", sha, f"{NOTES_DIR}/").splitlines()
    return any(Path(name).name != "README.md" for name in names)


def ci_state(repo: str, sha: str) -> tuple[str, str]:
    """(status, conclusion) of the latest CI run for a push of sha, or ("missing", "").

    A re-run updates the same run, so this is its latest attempt's result.
    """
    out = subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=1"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    runs = json.loads(out)["workflow_runs"]
    if not runs:
        return "missing", ""
    return runs[0]["status"], runs[0]["conclusion"] or ""


HOLD_PAGE = 100


def open_holds(repo: str, label: str) -> list[int]:
    """Numbers of the open issues carrying the hold label."""
    holds: list[int] = []
    page = 1
    while True:
        out = subprocess.run(
            ["gh", "api", f"repos/{repo}/issues?state=open&labels={label}&per_page={HOLD_PAGE}&page={page}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        items = json.loads(out)
        # The issues API lists pull requests too; a label on one is not a hold.
        holds += [item["number"] for item in items if "pull_request" not in item]
        # Read every page: labelled pull requests must not push a hold out of sight.
        if len(items) < HOLD_PAGE:
            return holds
        page += 1


def candidates(trigger: str, limit: int = 200) -> list[str]:
    """main's first-parent commits from the tip back to the trigger, newest first."""
    found: list[str] = []
    for sha in git("rev-list", "--first-parent", f"--max-count={limit}", "HEAD").splitlines():
        found.append(sha)
        if sha == trigger:
            return found
    # The trigger is not on main's first-parent line (a re-run of an old
    # commit, or a manual run): consider only the tip.
    return found[:1]


def choose(
    commits: Iterable[str],
    notes: Callable[[str], bool],
    state: Callable[[str], tuple[str, str]],
) -> tuple[str | None, list[str]]:
    """(the commit to ship or None, why each newer commit was passed over)."""
    passed: list[str] = []
    for sha in commits:
        if notes(sha):
            passed.append(f"{sha[:8]} has pending changelog notes; its release commit ships it.")
            continue
        status, conclusion = state(sha)
        if status == "completed" and conclusion == "success":
            return sha, passed
        shown = conclusion if status == "completed" else status
        passed.append(f"{sha[:8]}: CI {shown}; its own CI run deploys it once it passes.")
    return None, passed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--trigger", required=True, help="The commit whose CI (or dispatch) started this run.")
    parser.add_argument("--hold-label", default=HOLD_LABEL, help="Open issues with this label pause every deploy.")
    parser.add_argument(
        "--cooldown-minutes",
        type=int,
        default=0,
        help="Defer automatic deploys when production deployed within this many minutes (0 disables).",
    )
    parser.add_argument(
        "--skip-if-deployed",
        action="store_true",
        help="Skip when production already runs the chosen commit (or a descendant of it).",
    )
    args = parser.parse_args()
    if args.cooldown_minutes < 0:
        parser.error("--cooldown-minutes must be >= 0")

    trigger = git("rev-parse", args.trigger)
    # A failed lookup stops the run: never deploy without knowing there is no hold.
    holds = open_holds(args.repo, args.hold_label)
    target: str | None = None
    skip_notice: tuple[str, str] | None = None
    if not holds:
        target, passed = choose(candidates(trigger), has_pending_notes, lambda sha: ci_state(args.repo, sha))
        for line in passed:
            print(line)
    if target and (args.skip_if_deployed or args.cooldown_minutes > 0):
        now = datetime.now(UTC)
        max_age = None if args.skip_if_deployed else timedelta(minutes=args.cooldown_minutes)
        try:
            deployed_sha, deployed_at = last_deployed(args.repo, max_age=max_age, now=now)
        except DeployedCommitUnknown as exc:
            if args.skip_if_deployed:
                skip_notice = (
                    "Deployed commit unknown",
                    f"{exc} Skipping automatic run to avoid redeploying the live commit; "
                    "trigger Deploy hosted manually if a rollout is needed.",
                )
                target = None
            else:
                deployed_sha, deployed_at = None, None
        else:
            if args.skip_if_deployed and deployed_sha and is_ancestor(target, deployed_sha):
                skip_notice = (
                    "Already deployed",
                    f"Production already runs {deployed_sha[:8]} (includes {target[:8]}); nothing new to deploy.",
                )
                target = None
            elif args.cooldown_minutes > 0 and deployed_sha and deployed_at is not None:
                cooldown = timedelta(minutes=args.cooldown_minutes)
                elapsed = now - deployed_at
                if elapsed < cooldown:
                    elapsed_min = max(0, int(elapsed.total_seconds() // 60))
                    remaining_min = max(1, (int((cooldown - elapsed).total_seconds()) + 59) // 60)
                    skip_notice = (
                        "Deploy batched",
                        f"Production deployed {elapsed_min}m ago ({deployed_sha[:8]}); deferring {target[:8]} "
                        f"for ~{remaining_min}m ({args.cooldown_minutes}m cooldown). The next scheduled sweep "
                        "or a manual workflow_dispatch ships the accumulated batch.",
                    )
                    target = None
    lines = [f"skip={'false' if target else 'true'}"]
    if holds:
        shown = ", ".join(f"#{number}" for number in holds)
        print(f"::warning title=Production hold::Not deploying: {shown} is open with the {args.hold_label} label. "
              "Close it, then run Deploy hosted or wait for the next merge.")
    elif skip_notice is not None:
        title, message = skip_notice
        print(f"::notice title={title}::{message}")
    elif target:
        if target != git("rev-parse", "HEAD"):
            git("checkout", "--quiet", "--detach", target)
        root = Path(git("rev-parse", "--show-toplevel"))
        version_file = root / "anteroom" / "VERSION"
        if not version_file.is_file():
            version_file = root / "vendoo-studio" / "VERSION"
        lines.append(f"version={version_file.read_text().strip()}")
        print(f"Deploying {target[:8]}, the newest tested commit on main from {trigger[:8]} on.")
        print(f"::notice title=Deploy target::{target}")
    else:
        print(f"::notice::Nothing to deploy from {trigger[:8]} on; a newer commit's own run ships it.")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    else:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
