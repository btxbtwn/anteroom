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
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

NOTES_DIR = "changelog.d"
HOLD_LABEL = "production-hold"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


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
    args = parser.parse_args()

    trigger = git("rev-parse", args.trigger)
    # A failed lookup stops the run: never deploy without knowing there is no hold.
    holds = open_holds(args.repo, args.hold_label)
    target: str | None = None
    if not holds:
        target, passed = choose(candidates(trigger), has_pending_notes, lambda sha: ci_state(args.repo, sha))
        for line in passed:
            print(line)
    lines = [f"skip={'false' if target else 'true'}"]
    if holds:
        shown = ", ".join(f"#{number}" for number in holds)
        print(f"::warning title=Production hold::Not deploying: {shown} is open with the {args.hold_label} label. "
              "Close it, then run Deploy hosted or wait for the next merge.")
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
