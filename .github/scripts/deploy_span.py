"""Shared deploy-span logic for the hosted gate and read-only diagnostics.

Both wait-for-tested-code.py (the hosted deploy gate) and
deploy-blocker-report.py (diagnostics) use these functions so the
production..HEAD first-parent span, release-commit filtering, production
baseline lookup, and latest push CI run selection stay identical. Nothing
here deploys, reruns, merges, exempts, or changes the gate.
"""

from __future__ import annotations

import subprocess

RELEASE_PREFIX = "Release Anteroom "
DEPLOYED_TITLE = "Deployed commit"


class ProductionCommitUnknown(RuntimeError):
    """Deploys have run, but the last one that shipped is older than the runs read."""


def is_release(git_fn, sha: str) -> bool:
    return git_fn("log", "-1", "--format=%s", sha).startswith(RELEASE_PREFIX)


def code_commit(git_fn, is_release_fn, head: str) -> str:
    """The nearest first-parent commit at or before head that is not a release commit."""
    sha = git_fn("rev-parse", head)
    while is_release_fn(sha):
        sha = git_fn("rev-parse", f"{sha}^")
    return sha


def version_at(show_git_fn, sha: str) -> str:
    """Read VERSION at a commit, falling back to the pre-rename path for historical commits."""
    for path in ("anteroom/VERSION", "vendoo-studio/VERSION"):
        try:
            version = show_git_fn("show", f"{sha}:{path}").strip()
        except (KeyError, RuntimeError, subprocess.SubprocessError, OSError):
            continue
        if version:
            return version
    return ""


def oldest_commit_at_version(
    git_fn, show_git_fn, head: str, version: str, limit: int = 5000
) -> str | None:
    """The oldest first-parent commit at or below head whose VERSION is version, or None.

    Production was built from a commit carrying the version it reports, so it
    runs this commit or a later one: every merge production does not have yet
    comes after it. Using it as the baseline can only check more merges than
    the recorded commit would, never fewer.
    """
    revs = git_fn("rev-list", "--first-parent", f"--max-count={limit}", head).splitlines()
    found: str | None = None
    for sha in revs:
        at = version_at(show_git_fn, sha)
        if at == version:
            found = sha
        elif found:
            return found
    if found and len(revs) < limit:
        return found
    return None


def production_commit(repo: str, *, api_fn, limit: int = 50, pages: int = 6) -> str | None:
    """The commit the newest successful deploy recorded, or None when none recorded one.

    A run's head_sha is main's tip when it was queued, not what it shipped, and
    runs that skip at the gate or defer on pending CI succeed too, so the
    deploy records its commit. Those runs can outnumber deploys while a slow
    merge or a hold keeps production where it is, so this reads back several
    pages. When even those hold no record and older runs remain unread, the
    commit is unknown, which is not the same as "never deployed": it raises
    rather than let the caller check less than the whole span.
    """
    for page in range(1, pages + 1):
        suffix = f"&page={page}" if page > 1 else ""
        runs = api_fn(
            f"repos/{repo}/actions/workflows/deploy-hosted.yml/runs?status=success&per_page={limit}{suffix}"
        )["workflow_runs"]
        for run in runs:
            for job in api_fn(f"repos/{repo}/actions/runs/{run['id']}/jobs")["jobs"]:
                for note in api_fn(f"repos/{repo}/check-runs/{job['id']}/annotations"):
                    if note.get("title") == DEPLOYED_TITLE:
                        return note["message"].strip()
        if len(runs) < limit:
            return None
    raise ProductionCommitUnknown(
        f"No deploy among the newest {limit * pages} successful Deploy hosted runs recorded the commit it shipped."
    )


def production_baseline(
    repo: str,
    head: str,
    health_url: str,
    *,
    production_fn,
    live_version_fn,
    git_fn,
    show_git_fn,
) -> tuple[str | None, str]:
    """(the commit to count merges from, a note for the log); raises when it cannot be known.

    Normally the last deploy's recorded commit. When that record is older than
    the runs read, the baseline comes from what production itself reports.
    """
    try:
        return production_fn(repo), ""
    except ProductionCommitUnknown as unknown:
        version = live_version_fn(health_url)
        base = oldest_commit_at_version(git_fn, show_git_fn, head, version)
        if base is None:
            raise ValueError(
                f"{unknown} Production reports version {version}, which no commit below {head[:8]} on main carries."
            ) from unknown
        return base, (
            f"{unknown} Production reports version {version}; counting merges from {base[:8]}, "
            "the oldest commit on main at that version."
        )


def _default_is_ancestor(older: str, newer: str) -> bool:
    if older == newer:
        return True
    return subprocess.run(["git", "merge-base", "--is-ancestor", older, newer], capture_output=True).returncode == 0


def commits_to_check(
    head: str,
    production: str | None,
    *,
    git_fn,
    is_release_fn,
    is_ancestor_fn=None,
) -> tuple[list[str], str]:
    """(code commits after production up to head, oldest first; why)."""
    head = git_fn("rev-parse", head)
    ancestor = is_ancestor_fn or _default_is_ancestor
    if production is None:
        why = "No deploy recorded which commit production runs"
    elif production == head:
        why = f"Production already runs {head[:8]}"
    elif not ancestor(production, head):
        why = f"Production's commit {production[:8]} is not below {head[:8]} on main"
    else:
        span = git_fn("rev-list", "--first-parent", "--reverse", f"{production}..{head}").splitlines()
        shas = [sha for sha in span if not is_release_fn(sha)]
        listed = ", ".join(sha[:8] for sha in shas) or "none"
        return shas, f"Production runs {production[:8]}; checking CI on every merge since: {listed}."
    nearest = code_commit(git_fn, is_release_fn, head)
    return [nearest], f"{why}; checking only the nearest merge, {nearest[:8]}."


def latest_push_ci_run(repo: str, sha: str, *, api_fn):
    """The latest CI workflow run for a push of sha, or None.

    A re-run updates the same run, so this is its latest attempt's result.
    """
    runs = api_fn(
        f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=1"
    )["workflow_runs"]
    if not runs:
        return None
    return runs[0]


def ci_state(repo: str, sha: str, *, api_fn) -> tuple[str, str]:
    """(status, conclusion) of the latest CI run for a push of sha, or ("missing", "")."""
    run = latest_push_ci_run(repo, sha, api_fn=api_fn)
    if run is None:
        return "missing", ""
    return run["status"], run["conclusion"] or ""
