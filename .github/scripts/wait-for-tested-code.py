#!/usr/bin/env python3
"""Wait until CI has passed on every merge a deploy is about to ship.

CI on main picks its jobs from the change against the previous commit, so a
docs-only merge can pass while an earlier merge's code failed. Shipping the
newer one ships both. So every first-parent commit on main after the one
production runs, up to the one being shipped, must have passed CI. When GitHub
pushes multiple commits to main in one push (for example a rebase merge), GitHub
Actions triggers push CI only on the push tip with ``github.event.before`` set
to the commit before the push; an intermediate commit without its own push run
may count as tested only when a later push run at the tip is live-verified to
have the exact trusted push provenance, the exact same ``base..tip`` Git diff
and commit sequence, and every required CI job for that diff passing. "Release
Anteroom" commits from the Version workflow only change version numbers and
their CI skips the component checks, so they are left out; the merge before
one can still be running when the release commit's CI passes, so this waits.

The commit production runs is the one the last successful Deploy hosted run
recorded with a "Deployed commit" notice. Without one, only the nearest merge
is checked. It exits 1 if a check fails, is cancelled, never appears or does
not finish in time.

With ``--defer-pending`` (a deploy that CI started) it does not wait for a CI
run that is queued or running. It writes ``deferred=true`` and exits 0, and the
workflow builds, migrates and rolls out nothing: every CI run on main that
passes starts its own deploy run, so the run that finishes last starts the
deploy that ships. A failed or cancelled check still exits 1, and a merge with
no CI run still gets ten minutes to register one before it does.

When recorded and live production are still on 3804f48e (0.1.1371), the
sixteen push CI failures of incident #2617 (0818154e through abc76913, listed
with their runs, jobs and causes in .github/recovery/incident-2617.json and
corrected by #2571 and #2614 / 82e9e90f) may be superseded only after every
other commit in the span passes push CI and a pinned schema-3 Descendant
verification receipt for a later commit on main is live-verified against
GitHub and local Git: run 46705397635, attempt 1, on 3cd0f188 (receipt
artifact 15519472549). Once Deploy hosted succeeds and records a newer Deployed commit,
the checkpoint never matches again and ordinary gating applies unchanged.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import os
from pathlib import Path
from typing import NamedTuple
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import recovery_evidence
import verification_evidence

RELEASE_PREFIX = "Release Anteroom "
DEPLOYED_TITLE = "Deployed commit"
MAX_HEALTH_BYTES = 64 * 1024
MAX_COMPARE_BYTES = 16 * 1024 * 1024
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"
CI_ALWAYS_REQUIRED_JOBS = frozenset({"Changed components", "Changelog", "Repo checks", "CI"})
CI_COMPONENT_JOBS: dict[str, tuple[str, ...]] = {
    "frontend": ("Studio frontend",),
    "backend": (
        "Studio backend (1/4)",
        "Studio backend (2/4)",
        "Studio backend (3/4)",
        "Studio backend (4/4)",
        "Studio backend Postgres (1/4)",
        "Studio backend Postgres (2/4)",
        "Studio backend Postgres (3/4)",
        "Studio backend Postgres (4/4)",
    ),
    "browser": ("Studio browser tests (sandbox)", "Studio browser tests (hosted)"),
    "health": ("Studio code health",),
    "audit": ("Dependency audit / Audit locked Python dependencies",),
    "extension": ("Extension",),
    "relay": ("Webhook relay",),
}
PRE_RENAME_PREFIXES = (
    ("vendoo-studio/", "anteroom/"),
    ("vendoo-extension/", "anteroom-extension/"),
    ("vendoo-ios/", "anteroom-ios/"),
)

# Incident #2617: sixteen merges failed push CI between production 3804f48e
# and the corrected 82e9e90f (#2614). Causes, jobs and the edited tests are in
# .github/recovery/incident-2617.json; test_wait_for_tested_code.py holds this
# list to the manifest.
HISTORICAL_RECOVERY_FAILURES = frozenset({
    "0818154ea8329f0ab3569de1db5cb4f9b40f0e41",  # #2538, CI 46570877184, cause A
    "c784e969437789ccb5adb130e862071a876613e2",  # #2536, CI 46572113300, cause A+D
    "5b91648fa1b74f338f58239a93995179de6b09f2",  # #2537, CI 46572758138, cause A
    "4020bc5ef9f3b6a50ee4455e41bab7b775469c15",  # #2533, CI 46576985229, cause A
    "8168b254565704235c7173f970b93a0d705e2039",  # #2548, CI 46578400886, cause A
    "fb41b15e8910a9a68f8761b53d893a114e1a90b6",  # #2560, CI 46599472749, cause B
    "589c9a241e6408a71229efc657d8dcbe2af5a46b",  # #2544, CI 46600058229, cause B
    "e756f61f619bd5630113388448c5a9a48edac457",  # #2572, CI 46600894268, cause B
    "6f85b93eb98e7912023a05d632791151d81a888d",  # #2567, CI 46601525482, cause B
    "aee444ecaef832a2b2b51c67343dbba500e82769",  # #2527, CI 46601823986, cause B
    "ed0eba340e9f203f50815682b6c9b6eb8d3aee28",  # #2588, CI 46602652127, cause B
    "39b096ecf0009919c844444dfe7a3b64d2cbff06",  # #2565, CI 46603095108, cause B
    "e04aa1c06f0f1f53940c6f94716298a9f6d92e1c",  # #2559, CI 46604434891, cause B+C
    "d15fc6a57c60dced381041172ea8469a948864f9",  # #2556, CI 46649661062, cause B+C
    "de996d13904050bb0c3e3d83081b91bbdde25616",  # #2579, CI 46653207149, cause B+C
    "abc769134219b922aaec9d87814cd9c74194584e",  # #2581, CI 46654027836, cause B+C
})
HISTORICAL_RECOVERY_CORRECTION = "82e9e90fe094a9686b028e2a98d1e44fa62dd22d"

# Schema-3 receipt of Descendant verification run 46705397635 (attempt 1) on
# 3cd0f188, the merge of the evidence change (#2621): 21 of 21 jobs passed, the
# corrected backend tests passed on SQLite and Postgres, and all six named
# browser cases passed on their first attempt on Chromium and WebKit. It was
# inspected with recovery_evidence.py before pinning (see docs/ci.md). It is
# inert once Deploy hosted records a commit after 3804f48e, and its artifacts
# expire on 2026-12-31; remove this pin in a cleanup PR once production is
# verified past 3804f48e.
HISTORICAL_RECOVERY_CHECKPOINT: recovery_evidence.EvidencePin | None = recovery_evidence.EvidencePin(
    repository="btxbtwn/anteroom",
    repository_id=1183824317,
    workflow_id=422931456,
    target="3cd0f188aa6d0511f08fc3aedc86b4885a71183d",
    tree="c93efcfca5e95377c4ecd5a29b613e1f59237690",
    production_base="3804f48e9da24fbcb6c5473b257a5287285359db",
    historical_failure="0818154ea8329f0ab3569de1db5cb4f9b40f0e41",
    correcting_merge="82e9e90fe094a9686b028e2a98d1e44fa62dd22d",
    workflow_blob="cc4a53b95a23bc4f02e3e1cb1c50ea672679ae94",
    ci_blob="c8069b6d59d93c78ad7a6e1bbcf695ae4be7fb4a",
    run_id=46705397635,
    attempt=1,
    receipt_artifact_id=15519472549,
    receipt_digest="sha256:3f30949c5fd9d7e8bbcf354682ca7d25ecb7f74d40b98ec475033e353c1ab3e4",
    incident_blob="f0c9c4369f3c34754b2045ccac0df4104b009780",
)
HISTORICAL_BASE_FLY_APP = "peaceful-meadowstone-6944"
# Read from the Fly Machines API on 2026-12-01: app and worker both on v0.1.1371-3804f48e.
HISTORICAL_BASE_IMAGE_DIGEST = "sha256:c91731ce811ff476e0a52552dad4b532ba3141be592e2665120a4eaad8c5d381"
HISTORICAL_BASE_DB_REVISION = "d2a6c81f3e57"
HISTORICAL_BASE_FLY_GROUPS = ("app", "worker")
class LiveRelease(NamedTuple):
    """A release that is already serving production but whose deploy never recorded its commit."""

    repository: str
    commit: str
    version: str
    image_digest: str
    db_revision: str
    recorded_base: str
    rollout_run_id: int
    rollout_attempt: int
    rollout_job_id: int


# Deploy hosted run 46719796281 (attempt 1) built, migrated and rolled out
# 02c66928 (0.1.1399) on 2026-12-01 and then failed its last check, "Verify
# seller inventory and draft save", because the release seller's account had
# been deleted; "Record the deployed commit" was skipped. Production runs that
# release while the recorded commit is still 3804f48e, so the pinned checkpoint
# above rejects every later deploy. The reconcile job in deploy-hosted.yml may
# record this one commit, after proving the identity below and passing the
# same seller check. It builds, migrates and deploys nothing. Remove this once
# a later deploy has recorded a newer commit.
LIVE_RELEASE_RECONCILE: LiveRelease | None = LiveRelease(
    repository="btxbtwn/anteroom",
    commit="02c66928603d478bb2635a57c192fbe17fc2467b",
    version="0.1.1399",
    image_digest="sha256:1400a3864a76b21ec2ab81168b96c587858fb02e0008563617731b5aa48178aa",
    db_revision="5d83c1a9f4e2",
    recorded_base="3804f48e9da24fbcb6c5473b257a5287285359db",
    rollout_run_id=46719796281,
    rollout_attempt=1,
    rollout_job_id=142901766234,
)
DEPLOY_WORKFLOW_PATH = ".github/workflows/deploy-hosted.yml"
DEPLOY_JOB_NAME = "Migrate and deploy"
DEPLOY_TARGET_TITLE = "Deploy target"
# What the original attempt must show: everything up to and including the
# rollout checks passed, the seller check failed, and nothing was recorded.
ROLLOUT_STEPS_PASSED = (
    "Choose the newest tested commit on main",
    "Wait for CI on the code being shipped",
    "Build the image",
    "Apply pending migrations",
    "Refresh category trees when the seed changed",
    "Deploy to Fly.io",
    "Confirm the live version",
    "Confirm every Machine runs the new image",
)
ROLLOUT_STEP_FAILED = "Verify seller inventory and draft save"
ROLLOUT_STEP_SKIPPED = "Record the deployed commit"

ALEMBIC_CURRENT_RE = re.compile(r"([0-9a-f]{12})(?: \(head\))?")
FLY_APP_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def _load_fly_machine_checker():
    spec = importlib.util.spec_from_file_location(
        "check_fly_machines",
        Path(__file__).resolve().parent / "check-fly-machines.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load check-fly-machines.py.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_github_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def gh_api(path: str):
    return json.loads(subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout)


def is_release(sha: str) -> bool:
    return git("log", "-1", "--format=%s", sha).startswith(RELEASE_PREFIX)


def code_commit(head: str) -> str:
    """The nearest first-parent commit at or before head that is not a release commit."""
    sha = git("rev-parse", head)
    while is_release(sha):
        sha = git("rev-parse", f"{sha}^")
    return sha


class ProductionCommitUnknown(RuntimeError):
    """Deploys have run, but the last one that shipped is older than the runs read."""


def production_commit(repo: str, limit: int = 50, pages: int = 6) -> str | None:
    """The commit the newest successful deploy recorded, or None when no deploy ever recorded one.

    A run's head_sha is main's tip when it was queued, not what it shipped, and
    runs that skip at the gate or defer on pending CI succeed too, so the
    deploy records its commit. Those runs can outnumber deploys while a slow
    merge or a hold keeps production where it is, so this reads back several
    pages. When even those hold no record and older runs remain unread, the
    commit is unknown, which is not the same as "never deployed": it raises
    rather than let the caller check less than the whole span.
    """
    runs: list[dict] = []
    for page in range(1, pages + 1):
        suffix = f"&page={page}" if page > 1 else ""
        runs = gh_api(
            f"repos/{repo}/actions/workflows/deploy-hosted.yml/runs?status=success&per_page={limit}{suffix}"
        )["workflow_runs"]
        for run in runs:
            for job in gh_api(f"repos/{repo}/actions/runs/{run['id']}/jobs")["jobs"]:
                for note in gh_api(f"repos/{repo}/check-runs/{job['id']}/annotations"):
                    if note.get("title") == DEPLOYED_TITLE:
                        return note["message"].strip()
        if len(runs) < limit:
            return None
    raise ProductionCommitUnknown(
        f"No deploy among the newest {limit * pages} successful Deploy hosted runs recorded the commit it shipped."
    )


def oldest_commit_at_version(head: str, version: str, limit: int = 5000) -> str | None:
    """The oldest first-parent commit at or below head whose VERSION is version, or None.

    Production was built from a commit carrying the version it reports, so it
    runs this commit or a later one: every merge production does not have yet
    comes after it. Using it as the baseline can only check more merges than
    the recorded commit would, never fewer.
    """
    found: str | None = None
    for sha in git("rev-list", "--first-parent", f"--max-count={limit}", head).splitlines():
        at = _version_at(_read_git, sha)
        if at == version:
            found = sha
        elif found:
            return found
    return None


def production_baseline(repo: str, head: str, health_url: str) -> tuple[str | None, str]:
    """(the commit to count merges from, a note for the log); raises when it cannot be known.

    Normally the last deploy's recorded commit. When that record is older than
    the runs read, the baseline comes from what production itself reports.
    """
    try:
        return production_commit(repo), ""
    except ProductionCommitUnknown as unknown:
        version = live_health_version(health_url)
        base = oldest_commit_at_version(head, version)
        if base is None:
            raise ValueError(
                f"{unknown} Production reports version {version}, which no commit below {head[:8]} on main carries."
            ) from unknown
        return base, (
            f"{unknown} Production reports version {version}; counting merges from {base[:8]}, "
            "the oldest commit on main at that version."
        )


def commits_to_check(head: str, production: str | None) -> tuple[list[str], str]:
    """(code commits after production up to head, oldest first; why)."""
    head = git("rev-parse", head)
    if production is None:
        why = "No deploy recorded which commit production runs"
    elif production == head:
        why = f"Production already runs {head[:8]}"
    elif subprocess.run(["git", "merge-base", "--is-ancestor", production, head], capture_output=True).returncode:
        why = f"Production's commit {production[:8]} is not below {head[:8]} on main"
    else:
        span = git("rev-list", "--first-parent", "--reverse", f"{production}..{head}").splitlines()
        shas = [sha for sha in span if not is_release(sha)]
        listed = ", ".join(sha[:8] for sha in shas) or "none"
        return shas, f"Production runs {production[:8]}; checking CI on every merge since: {listed}."
    nearest = code_commit(head)
    return [nearest], f"{why}; checking only the nearest merge, {nearest[:8]}."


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


def live_health_version(url: str) -> str:
    """Read the live hosted web version from HTTPS HEALTH_URL; fail closed on any mismatch."""
    parsed = urllib.parse.urlparse(url) if isinstance(url, str) else None
    if not parsed or parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("An explicit HTTPS HEALTH_URL is required to corroborate live production.")
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "anteroom-deploy-gate"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            final = urllib.parse.urlparse(response.geturl())
            if final.scheme != "https" or final.netloc != parsed.netloc:
                raise ValueError("Live health endpoint redirected off its expected HTTPS host.")
            if response.status != 200:
                raise ValueError(f"Live health endpoint returned HTTP {response.status}.")
            raw = response.read(MAX_HEALTH_BYTES + 1)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
        raise ValueError("Live health endpoint could not be read.") from error
    if len(raw) > MAX_HEALTH_BYTES:
        raise ValueError("Live health response exceeded its size bound.")
    payload = json.loads(
        raw,
        object_pairs_hook=recovery_evidence.unique_object,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON.")),
    )
    if (
        not isinstance(payload, dict)
        or payload.get("status") != "ok"
        or payload.get("service") != "anteroom-hosted"
        or not isinstance(payload.get("version"), str)
        or not payload["version"].strip()
    ):
        raise ValueError("Live health payload did not report a healthy anteroom-hosted version.")
    return payload["version"].strip()


def _read_git(*args: str) -> str:
    return recovery_evidence.read_command(["git", *args]).decode("utf-8", errors="surrogateescape").rstrip("\n")


def checkpoint_eligible(
    repo: str,
    head: str,
    production: str | None,
    failed_sha: str,
    pin: recovery_evidence.EvidencePin | None = HISTORICAL_RECOVERY_CHECKPOINT,
    git_fn=None,
) -> tuple[bool, str]:
    """Cheap local fail-closed eligibility check before waiting on later commits."""
    if pin is None:
        return False, "No recovery checkpoint is configured."
    if repo != pin.repository:
        return False, f"Repository {repo!r} does not match pinned repository {pin.repository!r}."
    if production is None or production != pin.production_base:
        return False, "Recorded production commit does not match the pinned recovery base."
    if failed_sha not in HISTORICAL_RECOVERY_FAILURES:
        return False, f"Commit {failed_sha[:8]} is outside the diagnosed historical failures."
    if (
        pin.historical_failure != verification_evidence.HISTORICAL
        or pin.correcting_merge != verification_evidence.CORRECTED
    ):
        return False, "Recovery checkpoint pair does not match the active historical failure and correcting merge."
    if pin.incident_blob is None:
        return False, "Recovery checkpoint must bind the reviewed incident manifest."
    run_git = git_fn or _read_git
    resolved_head = run_git("rev-parse", head)
    main_line = run_git("rev-list", "--first-parent", "origin/main").splitlines()
    if resolved_head not in main_line:
        return False, f"Target {resolved_head[:8]} is not on origin/main first-parent history."
    span = run_git("rev-list", "--first-parent", "--reverse", f"{production}..{resolved_head}").splitlines()
    if HISTORICAL_RECOVERY_CORRECTION not in span or pin.target not in span:
        return False, "The correcting merge and verified checkpoint must follow production at or before HEAD."
    correction_index = span.index(HISTORICAL_RECOVERY_CORRECTION)
    if (
        not HISTORICAL_RECOVERY_FAILURES.issubset(span[:correction_index])
        or correction_index > span.index(pin.target)
    ):
        return False, "Every diagnosed failure must precede the correcting merge and verified checkpoint on main."
    return True, ""


def _version_at(run_git, sha: str) -> str:
    """Read VERSION at a commit, falling back to the pre-rename path for historical commits."""
    for path in ("anteroom/VERSION", "vendoo-studio/VERSION"):
        try:
            version = run_git("show", f"{sha}:{path}").strip()
        except (KeyError, RuntimeError, subprocess.SubprocessError):
            continue
        if version:
            return version
    return ""


def verify_historical_checkpoint(
    repo: str,
    head: str,
    production: str | None,
    failed_sha: str,
    *,
    pin: recovery_evidence.EvidencePin | None = HISTORICAL_RECOVERY_CHECKPOINT,
    health_url: str = "",
    fetch=None,
    download=None,
    git_fn=None,
    live_version_fn=None,
) -> dict:
    """Live-verify the pinned receipt and live production base before allowing recovery."""
    run_git = git_fn or _read_git
    eligible, reason = checkpoint_eligible(repo, head, production, failed_sha, pin=pin, git_fn=run_git)
    if not eligible:
        raise ValueError(reason)
    assert pin is not None

    expected_version = _version_at(run_git, pin.production_base)
    if not expected_version:
        raise ValueError("Could not read expected VERSION for the pinned production base.")
    live_version = (live_version_fn or live_health_version)(health_url)
    if live_version != expected_version:
        raise ValueError(
            f"Live production version {live_version!r} does not match pinned base "
            f"{pin.production_base[:8]} version {expected_version!r}."
        )

    def default_fetch(path: str):
        return json.loads(
            recovery_evidence.read_command(["gh", "api", "--method", "GET", f"repos/{pin.repository}/{path}"])
        )

    def default_download(artifact_id: int) -> bytes:
        return recovery_evidence.read_command(
            ["gh", "api", "--method", "GET", f"repos/{pin.repository}/actions/artifacts/{artifact_id}/zip"]
        )

    report = recovery_evidence.verify(pin, fetch or default_fetch, download or default_download, run_git)
    proven = report.get("browser_inventory", {}).get("regressions")
    if (
        report.get("target") != pin.target
        or report.get("production_base") != pin.production_base
        or report.get("run_id") != pin.run_id
        or report.get("attempt") != pin.attempt
        or report.get("receipt_artifact_id") != pin.receipt_artifact_id
        or report.get("receipt_digest") != pin.receipt_digest
        or report.get("incident_blob") != pin.incident_blob
        # The receipt must be about exactly the failures this gate would supersede.
        or not isinstance(report.get("incident_failures"), list)
        or len(report["incident_failures"]) != len(HISTORICAL_RECOVERY_FAILURES)
        or set(report["incident_failures"]) != HISTORICAL_RECOVERY_FAILURES
        or not isinstance(report.get("failure_runs"), list)
        or [run.get("sha") for run in report["failure_runs"]] != report["incident_failures"]
        or any(run.get("conclusion") != "failure" for run in report["failure_runs"])
        # Corrected browser cases on both engines, each passed on its first attempt.
        or not isinstance(proven, list)
        or not proven
        or any(case.get("passed") is not True or type(case.get("attempts")) is not int
               or case.get("attempts") != 1 for case in proven)
        or "phone-webkit" not in {case.get("project") for case in proven}
        or not {"desktop", "phone"} & {case.get("project") for case in proven}
    ):
        raise ValueError("Verified receipt report did not match the pinned checkpoint.")
    return {**report, "live_base_version": live_version}


def parse_alembic_current(output: str) -> str:
    """Parse stdout of `python -m alembic current`; require a single unambiguous revision."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError(f"Expected exactly one live Alembic revision line, got {len(lines)}.")
    match = ALEMBIC_CURRENT_RE.fullmatch(lines[0])
    if not match:
        raise ValueError(f"Unrecognized live Alembic current output: {lines[0]!r}.")
    return match.group(1)


def live_fly_machines(fly_app: str) -> list[dict]:
    """Read live Fly Machines JSON via bounded read-only flyctl command without logging stderr."""
    if not isinstance(fly_app, str) or not FLY_APP_RE.fullmatch(fly_app):
        raise ValueError(f"Invalid Fly app name {fly_app!r}.")
    raw = recovery_evidence.read_command(["flyctl", "machines", "list", "--app", fly_app, "--json"])
    payload = json.loads(
        raw,
        object_pairs_hook=recovery_evidence.unique_object,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON.")),
    )
    if not isinstance(payload, list):
        raise ValueError("Live Fly Machines payload must be a JSON list.")
    return payload


def live_alembic_revision(
    alembic_cwd: str | Path,
    *,
    env: dict[str, str] | None = None,
    retries: int = 3,
    retry_delay: float = 15.0,
) -> str:
    """Read live hosted Postgres Alembic revision without logging credentials or raw stderr."""
    source_env = dict(os.environ if env is None else env)
    db_url = source_env.get("ANTEROOM_DATABASE_URL", "")
    if not db_url.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
        raise ValueError("A Postgres ANTEROOM_DATABASE_URL is required to reconcile live DB schema.")
    if source_env.get("PGSSLMODE") != "verify-full":
        raise ValueError("PGSSLMODE=verify-full is required to reconcile live DB schema.")
    ca_path = source_env.get("PGSSLROOTCERT", "")
    if not ca_path or not Path(ca_path).is_file():
        raise ValueError("An existing PGSSLROOTCERT file is required to reconcile live DB schema.")
    cwd = Path(alembic_cwd)
    if not (cwd / "alembic.ini").is_file():
        raise ValueError(f"Alembic config not found in {cwd}.")
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        try:
            result = subprocess.run(
                [sys.executable, "-m", "alembic", "current"],
                cwd=str(cwd),
                env=source_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=30,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as error:
            if attempt == attempts:
                raise ValueError("Live database Alembic revision query failed or timed out.") from error
            time.sleep(retry_delay)
            continue
        if result.returncode == 0:
            return parse_alembic_current(result.stdout)
        if attempt == attempts:
            raise ValueError("Live database Alembic revision query exited non-zero.")
        time.sleep(retry_delay)
    raise ValueError("Live database Alembic revision query did not succeed.")


def reconcile_live_production_base(
    repo: str,
    *,
    fly_app: str,
    alembic_cwd: str | Path = "anteroom",
    health_url: str = "",
    pin: recovery_evidence.EvidencePin | None = HISTORICAL_RECOVERY_CHECKPOINT,
    expected_fly_app: str = HISTORICAL_BASE_FLY_APP,
    expected_image_digest: str = HISTORICAL_BASE_IMAGE_DIGEST,
    expected_db_revision: str = HISTORICAL_BASE_DB_REVISION,
    required_groups: tuple[str, ...] = HISTORICAL_BASE_FLY_GROUPS,
    production_fn=None,
    git_fn=None,
    live_version_fn=None,
    fly_machines_fn=None,
    db_revision_fn=None,
) -> dict:
    """Fail closed before any deploy effect if recorded SHA, live web/worker Machines, or DB schema drifted."""
    if pin is None:
        raise ValueError("No recovery checkpoint is configured.")
    if repo != pin.repository:
        raise ValueError(f"Repository {repo!r} does not match pinned repository {pin.repository!r}.")
    if fly_app != expected_fly_app:
        raise ValueError(f"Fly app {fly_app!r} does not match pinned app {expected_fly_app!r}.")

    current_production = (production_fn or production_commit)(repo)
    if current_production != pin.production_base:
        raise ValueError(
            f"Recorded production commit {current_production!r} does not match pinned recovery base "
            f"{pin.production_base[:8]}."
        )

    run_git = git_fn or _read_git
    expected_version = _version_at(run_git, pin.production_base)
    if not expected_version:
        raise ValueError("Could not read expected VERSION for the pinned production base.")
    live_version = (live_version_fn or live_health_version)(health_url)
    if live_version != expected_version:
        raise ValueError(
            f"Live production version {live_version!r} does not match pinned base "
            f"{pin.production_base[:8]} version {expected_version!r}."
        )

    expected_label = f"v{expected_version}-{pin.production_base[:8]}"
    machines = (fly_machines_fn or live_fly_machines)(fly_app)
    checker = _load_fly_machine_checker()
    groups, wrong = checker.problems(
        machines,
        expected_label,
        required_groups=required_groups,
        expected_digest=expected_image_digest,
    )
    if wrong:
        raise ValueError("Live Fly Machines do not match proven recovery base: " + "; ".join(wrong))

    live_revision = (db_revision_fn or live_alembic_revision)(alembic_cwd)
    if live_revision != expected_db_revision:
        raise ValueError(
            f"Live database Alembic revision {live_revision!r} does not match proven recovery base "
            f"{expected_db_revision!r}; refusing to reuse recovery checkpoint."
        )

    return {
        "production_base": pin.production_base,
        "live_base_version": live_version,
        "fly_app": fly_app,
        "fly_label": expected_label,
        "fly_groups": groups,
        "fly_digest": expected_image_digest,
        "db_revision": live_revision,
    }


def verify_rollout_run(release: LiveRelease, fetch) -> None:
    """The original attempt, unchanged, really rolled the release out and stopped at the seller check."""
    run = fetch(f"actions/runs/{release.rollout_run_id}")
    expected = {
        "id": release.rollout_run_id,
        # A re-run replaces the attempt: its steps would no longer be the ones that rolled this out.
        "run_attempt": release.rollout_attempt,
        "path": DEPLOY_WORKFLOW_PATH,
        "event": "workflow_run",
        "head_branch": "main",
        "head_sha": release.commit,
        "status": "completed",
        "conclusion": "failure",
    }
    if (
        not isinstance(run, dict)
        or any(type(run.get(key)) is not type(value) or run.get(key) != value for key, value in expected.items())
        or (run.get("repository") or {}).get("full_name") != release.repository
    ):
        raise ValueError("The rollout run is not the recorded original attempt of Deploy hosted on main.")
    jobs = verification_evidence.all_jobs(fetch, str(release.rollout_run_id), str(release.rollout_attempt))
    matches = [job for job in jobs if job.get("name") == DEPLOY_JOB_NAME]
    if len(matches) != 1 or matches[0].get("id") != release.rollout_job_id or matches[0].get("conclusion") != "failure":
        raise ValueError("The rollout run does not contain the recorded failed deploy job.")
    steps = matches[0].get("steps")
    if not isinstance(steps, list):
        raise ValueError("The rollout job has no step record.")
    by_name: dict[str, list] = {}
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("name"), str):
            raise ValueError("Malformed rollout step record.")
        by_name.setdefault(step["name"], []).append(step.get("conclusion"))
    wanted = {name: "success" for name in ROLLOUT_STEPS_PASSED}
    wanted[ROLLOUT_STEP_FAILED] = "failure"
    wanted[ROLLOUT_STEP_SKIPPED] = "skipped"
    for name, conclusion in wanted.items():
        if by_name.get(name) != [conclusion]:
            raise ValueError(f"Rollout step {name!r} is not recorded as {conclusion!r}.")
    notes = fetch(f"check-runs/{release.rollout_job_id}/annotations")
    if not isinstance(notes, list):
        raise ValueError("The rollout job's notices could not be read.")
    targets = [note.get("message", "").strip() for note in notes if note.get("title") == DEPLOY_TARGET_TITLE]
    if targets != [release.commit] or any(note.get("title") == DEPLOYED_TITLE for note in notes):
        raise ValueError("The rollout job did not target exactly this commit, or it already recorded one.")


def reconcile_live_release(
    repo: str,
    *,
    fly_app: str,
    alembic_cwd: str | Path = "anteroom",
    health_url: str = "",
    release: LiveRelease | None = LIVE_RELEASE_RECONCILE,
    expected_fly_app: str = HISTORICAL_BASE_FLY_APP,
    required_groups: tuple[str, ...] = HISTORICAL_BASE_FLY_GROUPS,
    production_fn=None,
    fetch=None,
    git_fn=None,
    live_version_fn=None,
    fly_machines_fn=None,
    db_revision_fn=None,
) -> dict:
    """Prove production already runs the pinned release; never builds, migrates or deploys.

    Returns ``{"state": "recorded"}`` when its commit is already the recorded
    one (nothing left to do), or ``{"state": "verified", ...}`` when every
    identity check passed and the caller may run the seller check and record
    it. Anything else raises.
    """
    if release is None:
        raise ValueError("No live release reconciliation is configured.")
    if repo != release.repository:
        raise ValueError(f"Repository {repo!r} does not match the pinned repository {release.repository!r}.")
    if fly_app != expected_fly_app:
        raise ValueError(f"Fly app {fly_app!r} does not match pinned app {expected_fly_app!r}.")

    recorded = (production_fn or production_commit)(repo)
    if recorded == release.commit:
        return {"state": "recorded", "commit": release.commit}
    if recorded != release.recorded_base:
        raise ValueError(
            f"Recorded production commit {recorded!r} is neither the pinned base {release.recorded_base[:8]} "
            f"nor the release {release.commit[:8]}."
        )

    run_git = git_fn or _read_git
    main_line = run_git("rev-list", "--first-parent", "origin/main").splitlines()
    if (
        release.commit not in main_line
        or release.recorded_base not in main_line
        or main_line.index(release.commit) >= main_line.index(release.recorded_base)
    ):
        raise ValueError("The release must follow the recorded base on origin/main first-parent history.")
    if _version_at(run_git, release.commit) != release.version:
        raise ValueError("VERSION at the release commit does not match the pinned version.")

    def default_fetch(path: str):
        return json.loads(
            recovery_evidence.read_command(["gh", "api", "--method", "GET", f"repos/{release.repository}/{path}"])
        )

    verify_rollout_run(release, fetch or default_fetch)

    live_version = (live_version_fn or live_health_version)(health_url)
    if live_version != release.version:
        raise ValueError(f"Live production version {live_version!r} is not the pinned release {release.version!r}.")
    label = f"v{release.version}-{release.commit[:8]}"
    machines = (fly_machines_fn or live_fly_machines)(fly_app)
    groups, wrong = _load_fly_machine_checker().problems(
        machines, label, required_groups=required_groups, expected_digest=release.image_digest
    )
    if wrong:
        raise ValueError("Live Fly Machines do not run the pinned release: " + "; ".join(wrong))
    live_revision = (db_revision_fn or live_alembic_revision)(alembic_cwd)
    if live_revision != release.db_revision:
        raise ValueError(
            f"Live database Alembic revision {live_revision!r} is not the pinned release's {release.db_revision!r}."
        )
    return {
        "state": "verified",
        "commit": release.commit,
        "version": live_version,
        "fly_label": label,
        "fly_groups": groups,
        "fly_digest": release.image_digest,
        "db_revision": live_revision,
    }


def _load_changed_components():
    spec = importlib.util.spec_from_file_location(
        "changed_components",
        Path(__file__).resolve().parent / "changed-components.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load changed-components.py.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parse_strict_json(raw: bytes):
    return json.loads(
        raw,
        object_pairs_hook=recovery_evidence.unique_object,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON.")),
    )


def _normalize_pre_rename_path(path: str, *, pre_rename: bool) -> str:
    if not pre_rename:
        return path
    for old_prefix, new_prefix in PRE_RENAME_PREFIXES:
        if path.startswith(old_prefix):
            return new_prefix + path[len(old_prefix):]
    return path


def _without_version_for_commit(changed_mod, norm_path: str, text: str, *, pre_rename: bool) -> object:
    if pre_rename and norm_path.endswith("uv.lock"):
        text = re.sub(r'(?m)^(name = "vendoo-studio"\nversion = )"[^"]*"', r"\1", text)
    return changed_mod.without_version(norm_path, text)


def _is_version_only(changed_mod, run_git, before: str, tip: str, path: str, *, pre_rename: bool) -> bool:
    norm_path = _normalize_pre_rename_path(path, pre_rename=pre_rename)
    if norm_path in changed_mod.VERSION_ONLY:
        return True
    if norm_path not in changed_mod.VERSIONED:
        return False
    try:
        old_text = run_git("show", f"{before}:{path}")
        new_text = run_git("show", f"{tip}:{path}")
        return _without_version_for_commit(
            changed_mod, norm_path, old_text, pre_rename=pre_rename
        ) == _without_version_for_commit(
            changed_mod, norm_path, new_text, pre_rename=pre_rename
        )
    except (KeyError, ValueError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError):
        return False


def _backend_jobs_for_commit(run_git, tip: str) -> tuple[str, ...]:
    try:
        ci_text = run_git("show", f"{tip}:{CI_WORKFLOW_PATH}")
    except (subprocess.SubprocessError, OSError, KeyError, ValueError):
        return CI_COMPONENT_JOBS["backend"]
    sq = re.search(r"^\s+name: Studio backend \(\$\{\{ matrix\.group \}\}/(\d+)\)$", ci_text, re.MULTILINE)
    pg = re.search(r"^\s+name: Studio backend Postgres \(\$\{\{ matrix\.group \}\}/(\d+)\)$", ci_text, re.MULTILINE)
    if sq is None or pg is None:
        return CI_COMPONENT_JOBS["backend"]
    return (
        *(f"Studio backend ({i}/{sq.group(1)})" for i in range(1, int(sq.group(1)) + 1)),
        *(f"Studio backend Postgres ({i}/{pg.group(1)})" for i in range(1, int(pg.group(1)) + 1)),
    )


def _required_push_jobs(changed_mod, run_git, before: str, tip: str, local_files: list[str]) -> set[str]:
    top_level = set(run_git("ls-tree", "--name-only", tip).splitlines())
    pre_rename = "vendoo-studio" in top_level and "anteroom" not in top_level
    relevant_files = [
        _normalize_pre_rename_path(path, pre_rename=pre_rename)
        for path in local_files
        if not _is_version_only(changed_mod, run_git, before, tip, path, pre_rename=pre_rename)
    ]
    selected = changed_mod.components(relevant_files)
    if not isinstance(selected, dict) or set(selected) != set(CI_COMPONENT_JOBS):
        raise ValueError("Changed-component selector does not match the deploy gate CI job contract.")
    required = set(CI_ALWAYS_REQUIRED_JOBS)
    for component, needed in selected.items():
        if needed:
            if component == "backend":
                required.update(_backend_jobs_for_commit(run_git, tip))
            else:
                required.update(CI_COMPONENT_JOBS[component])
    return required


def _validate_push_run(
    run: object,
    *,
    repo: str,
    tip: str,
    expected_tree: str,
    expected_run_id: int | None = None,
    expected_attempt: int | None = None,
    expected_check_suite_id: int | None = None,
) -> tuple[int, int, int, str, str]:
    if not isinstance(run, dict):
        raise ValueError("CI workflow run payload must be a JSON object.")
    run_id = run.get("id")
    attempt = run.get("run_attempt")
    check_suite_id = run.get("check_suite_id")
    if (
        type(run_id) is not int or run_id < 1
        or type(attempt) is not int or attempt < 1
        or type(check_suite_id) is not int or check_suite_id < 1
    ):
        raise ValueError("CI run must report positive integer run, attempt, and check suite IDs.")
    if expected_run_id is not None and run_id != expected_run_id:
        raise ValueError("CI run ID changed during verification.")
    if expected_attempt is not None and attempt != expected_attempt:
        raise ValueError("CI run attempt changed during verification.")
    if expected_check_suite_id is not None and check_suite_id != expected_check_suite_id:
        raise ValueError("CI check suite ID changed during verification.")
    repository = run.get("repository")
    head_repository = run.get("head_repository")
    head_commit = run.get("head_commit")
    if (
        not isinstance(repository, dict)
        or not isinstance(head_repository, dict)
        or not isinstance(head_commit, dict)
    ):
        raise ValueError("CI run is missing repository or head_commit provenance.")
    repo_id = repository.get("id")
    head_repo_id = head_repository.get("id")
    if (
        run.get("event") != "push"
        or run.get("head_branch") != "main"
        or run.get("head_sha") != tip
        or run.get("path") != CI_WORKFLOW_PATH
        or repository.get("full_name") != repo
        or head_repository.get("full_name") != repo
        or type(repo_id) is not int or repo_id < 1
        or head_repo_id != repo_id
        or head_commit.get("id") != tip
        or head_commit.get("tree_id") != expected_tree
    ):
        raise ValueError("CI push run provenance does not match the exact trusted repository, branch, workflow, and tree.")
    status = run.get("status")
    conclusion = run.get("conclusion")
    if not isinstance(status, str) or not status:
        raise ValueError("CI push run is missing a valid status.")
    if conclusion is not None and not isinstance(conclusion, str):
        raise ValueError("CI push run reported a non-string conclusion.")
    return run_id, attempt, check_suite_id, status, conclusion or ""


def _validate_check_suite(suite: object, *, check_suite_id: int, tip: str) -> str:
    if not isinstance(suite, dict):
        raise ValueError("Check suite payload must be a JSON object.")
    app = suite.get("app")
    if not isinstance(app, dict):
        raise ValueError("Check suite payload is missing app metadata.")
    before = suite.get("before")
    if (
        suite.get("id") != check_suite_id
        or app.get("slug") != "github-actions"
        or suite.get("head_branch") != "main"
        or suite.get("head_sha") != tip
        or suite.get("after") != tip
    ):
        raise ValueError("Check suite provenance does not match the GitHub Actions main push at tip.")
    verification_evidence.require_sha(before)
    if set(before) == {"0"} or before == tip:
        raise ValueError("Check suite before SHA is not a valid ancestor commit.")
    return before


def _validate_compare_diff(
    compare: object,
    *,
    before: str,
    tip: str,
    before_tree: str,
    tip_tree: str,
    push_span: list[str],
    local_files: list[str],
) -> None:
    if not isinstance(compare, dict):
        raise ValueError("GitHub compare payload must be a JSON object.")
    if (
        compare.get("status") != "ahead"
        or compare.get("behind_by") != 0
        or compare.get("ahead_by") != len(push_span)
        or compare.get("total_commits") != len(push_span)
    ):
        raise ValueError("GitHub compare commit counts do not match the exact local base..tip push span.")
    base_commit = compare.get("base_commit")
    merge_base = compare.get("merge_base_commit")
    commits = compare.get("commits")
    files = compare.get("files")
    if (
        not isinstance(base_commit, dict)
        or not isinstance(merge_base, dict)
        or not isinstance(commits, list)
        or not isinstance(files, list)
    ):
        raise ValueError("GitHub compare payload is missing commit or file evidence.")
    base_commit_obj = base_commit.get("commit")
    base_tree_obj = base_commit_obj.get("tree") if isinstance(base_commit_obj, dict) else None
    base_tree_sha = base_tree_obj.get("sha") if isinstance(base_tree_obj, dict) else None
    if (
        base_commit.get("sha") != before
        or merge_base.get("sha") != before
        or base_tree_sha != before_tree
    ):
        raise ValueError("GitHub compare base commit or tree does not match local Git.")
    if len(commits) != len(push_span):
        raise ValueError("GitHub compare commit list is truncated or mismatched.")
    if any(not isinstance(item, dict) for item in commits):
        raise ValueError("GitHub compare commit entry must be a JSON object.")
    if [item.get("sha") for item in commits] != push_span:
        raise ValueError("GitHub compare commit sequence does not match local main first-parent history.")
    last_commit_obj = commits[-1].get("commit")
    last_tree_obj = last_commit_obj.get("tree") if isinstance(last_commit_obj, dict) else None
    last_tree_sha = last_tree_obj.get("sha") if isinstance(last_tree_obj, dict) else None
    if last_tree_sha != tip_tree:
        raise ValueError("GitHub compare tip tree does not match local Git.")
    compare_files: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("GitHub compare file entry must be a JSON object.")
        filename = entry.get("filename")
        if not isinstance(filename, str) or not filename:
            raise ValueError("GitHub compare file entry is missing a filename.")
        compare_files.add(filename)
        previous = entry.get("previous_filename")
        if previous is not None:
            if not isinstance(previous, str) or not previous:
                raise ValueError("GitHub compare file entry has an invalid previous_filename.")
            compare_files.add(previous)
    local_file_set = set(local_files)
    if len(files) < 300 or compare_files == local_file_set:
        if len(files) > 300 or compare_files != local_file_set:
            raise ValueError("GitHub compare changed file set does not match local base..tip diff.")
    else:
        if len(files) != 300 or not compare_files <= local_file_set:
            raise ValueError("GitHub compare truncated file set is inconsistent with local base..tip diff.")


class EvidenceReadError(RuntimeError):
    """A bounded API command could not supply evidence; retry on the next poll."""


def _compare_pages(fetch, before: str, tip: str, commit_count: int) -> dict:
    """Read ordered commit pages; GitHub supplies file evidence only on page 1."""
    combined = None
    commits = []
    for page in range(1, (commit_count + 99) // 100 + 1):
        data = fetch(f"compare/{before}...{tip}?per_page=100&page={page}")
        if not isinstance(data, dict) or not isinstance(data.get("commits"), list):
            raise ValueError("Invalid GitHub compare page.")
        if combined is None:
            combined = dict(data)
        elif any(data.get(key) != combined.get(key) for key in (
            "status", "behind_by", "ahead_by", "total_commits", "base_commit", "merge_base_commit"
        )):
            raise ValueError("GitHub compare metadata changed between pages.")
        if len(data["commits"]) != min(100, commit_count - len(commits)):
            raise ValueError("GitHub compare commit page is truncated or excessive.")
        commits.extend(data["commits"])
    combined["commits"] = commits
    return combined


def _validate_push_jobs(
    jobs: list[dict],
    *,
    run_id: int,
    attempt: int,
    tip: str,
    required_jobs: set[str],
) -> None:
    seen_names: set[str] = set()
    succeeded: set[str] = set()
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("CI job entry must be a JSON object.")
        if (
            job.get("run_id") != run_id
            or job.get("run_attempt") != attempt
            or job.get("head_sha") != tip
        ):
            raise ValueError("CI job provenance does not match the verified push run attempt and tip commit.")
        name = job.get("name")
        if not isinstance(name, str) or not name or name in seen_names:
            raise ValueError("CI job inventory has a missing or duplicate job name.")
        seen_names.add(name)
        status = job.get("status")
        conclusion = job.get("conclusion")
        if status != "completed" or conclusion not in ("success", "skipped"):
            raise ValueError(f"CI job {name!r} did not succeed or cleanly skip (status={status!r}, conclusion={conclusion!r}).")
        if conclusion == "success":
            succeeded.add(name)
    missing_or_skipped = sorted(required_jobs - succeeded)
    if missing_or_skipped:
        raise ValueError(
            "Required CI checks for the base..tip diff were not exercised and passing: "
            + ", ".join(missing_or_skipped)
        )


def _evaluate_tip_push(
    repo: str,
    tip: str,
    full_span: list[str],
    production: str,
    *,
    fetch,
    run_git,
    changed_mod,
) -> dict:
    try:
        tip_tree = verification_evidence.require_sha(run_git("rev-parse", f"{tip}^{{tree}}"))
        runs_payload = fetch(f"actions/workflows/ci.yml/runs?head_sha={tip}&event=push&per_page=1")
        if not isinstance(runs_payload, dict) or not isinstance(runs_payload.get("workflow_runs"), list):
            raise ValueError("Invalid workflow_runs response for candidate push tip.")
        runs = runs_payload["workflow_runs"]
        if not runs:
            return {"status": "none", "reason": f"No push CI run on {tip[:8]}."}
        run_id, attempt, check_suite_id, run_status, run_conclusion = _validate_push_run(
            runs[0], repo=repo, tip=tip, expected_tree=tip_tree
        )
        suite = fetch(f"check-suites/{check_suite_id}")
        before = _validate_check_suite(suite, check_suite_id=check_suite_id, tip=tip)
        if before != production and before not in full_span:
            raise ValueError(f"Check suite base {before[:8]} is outside the production..HEAD deploy span.")
        before_tree = verification_evidence.require_sha(run_git("rev-parse", f"{before}^{{tree}}"))
        push_span = run_git("rev-list", "--first-parent", "--reverse", f"{before}..{tip}").splitlines()
        if not push_span or push_span[-1] != tip:
            raise ValueError(f"Local Git span {before[:8]}..{tip[:8]} is empty or does not end at {tip[:8]}.")
        if len(push_span) == 1:
            return {"status": "none", "reason": f"Push CI on {tip[:8]} tested only {tip[:8]}."}
        if run_git("rev-parse", f"{push_span[0]}^1") != before:
            raise ValueError(f"First-parent base of {push_span[0][:8]} does not match push base {before[:8]}.")
        if push_span[0] not in full_span:
            raise ValueError(f"Push span start {push_span[0][:8]} is outside production..HEAD.")
        start = full_span.index(push_span[0])
        if full_span[start : start + len(push_span)] != push_span:
            raise ValueError(f"Push span {before[:8]}..{tip[:8]} is not contiguous on main first-parent history.")
        local_raw = run_git("diff", "--no-renames", "--name-only", "-z", before, tip)
        local_files = sorted({path for path in local_raw.split("\0") if path})
        compare = _compare_pages(fetch, before, tip, len(push_span))
        _validate_compare_diff(
            compare,
            before=before,
            tip=tip,
            before_tree=before_tree,
            tip_tree=tip_tree,
            push_span=push_span,
            local_files=local_files,
        )
    except (KeyError, ValueError, TypeError, RuntimeError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        return {"status": "invalid", "reason": f"Push coverage check at {tip[:8]} failed: {error}"}

    covered_intermediates = set(push_span[:-1])
    if run_status != "completed":
        return {
            "status": "waiting",
            "covered": covered_intermediates,
            "detail": f"push CI on {tip[:8]} (run {run_id}, covering {before[:8]}..{tip[:8]}) is {run_status}",
        }
    if run_conclusion != "success":
        return {
            "status": "failed",
            "covered": covered_intermediates,
            "detail": f"covering push CI on {tip[:8]} (run {run_id}, {before[:8]}..{tip[:8]}) finished as {run_conclusion!r}",
        }
    try:
        required_jobs = _required_push_jobs(changed_mod, run_git, before, tip, local_files)
        jobs = verification_evidence.all_jobs(fetch, str(run_id), str(attempt))
        _validate_push_jobs(jobs, run_id=run_id, attempt=attempt, tip=tip, required_jobs=required_jobs)
        # Re-read the run after reading attempt jobs to reject TOCTOU re-runs.
        latest_run = fetch(f"actions/runs/{run_id}")
        _, latest_attempt, _, latest_status, latest_conclusion = _validate_push_run(
            latest_run,
            repo=repo,
            tip=tip,
            expected_tree=tip_tree,
            expected_run_id=run_id,
            expected_check_suite_id=check_suite_id,
        )
        if latest_attempt > attempt:
            # Never reuse old jobs for a replacement attempt, even if it completed.
            # The next bounded poll reads and verifies that attempt's own inventory.
            return {
                "status": "waiting",
                "covered": covered_intermediates,
                "detail": f"push CI run {run_id} changed to attempt {latest_attempt}; awaiting fresh evidence",
            }
        if latest_attempt != attempt:
            raise ValueError("CI run attempt moved backwards during verification.")
        if latest_status != "completed" or latest_conclusion != "success":
            raise ValueError(
                f"Covering push run {run_id} changed state to status={latest_status!r}, conclusion={latest_conclusion!r}."
            )
    except EvidenceReadError as error:
        return {"status": "waiting", "covered": covered_intermediates, "detail": str(error)}
    except (KeyError, ValueError, TypeError, RuntimeError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        return {
            "status": "failed",
            "covered": covered_intermediates,
            "detail": f"covering push CI on {tip[:8]} (run {run_id} attempt {attempt}, {before[:8]}..{tip[:8]}): {error}",
        }
    return {
        "status": "covered",
        "covered": covered_intermediates,
        "detail": (
            f"verified push CI on {tip[:8]} (run {run_id} attempt {attempt}, "
            f"{before[:8]}..{tip[:8]}, {len(required_jobs)} required checks passed)"
        ),
    }


def verify_push_coverage(
    repo: str,
    sha: str,
    all_checked: list[str],
    production: str | None,
    head_sha: str,
    *,
    fetch=None,
    git_fn=None,
    cache: dict[str, dict] | None = None,
) -> tuple[str, str]:
    """Fail-closed check whether a missing commit was tested by a verified multi-commit push at a later tip.

    Returns ``(state, detail)`` where ``state`` is one of:
    - ``"covered"``: exact trusted push/run, identical ``base..tip`` diff, and all required checks passed.
    - ``"waiting"``: exact verified covering push run at a later tip is still queued or running.
    - ``"failed"``: exact verified covering push run completed without all required checks passing.
    - ``"missing"``: no later tip proved coverage (caller must continue failing closed).
    """
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
        return "missing", f"Invalid repository {repo!r}."
    if production is None:
        return "missing", "Recorded production commit is unknown."
    try:
        verification_evidence.require_sha(sha)
        verification_evidence.require_sha(production)
        verification_evidence.require_sha(head_sha)
    except ValueError as error:
        return "missing", str(error)
    if sha not in all_checked:
        return "missing", f"Commit {sha[:8]} is not in the deploy span."
    candidates = all_checked[all_checked.index(sha) + 1 :]
    if not candidates:
        return "missing", f"No later commit after {sha[:8]} in the deploy span."

    run_git = git_fn or _read_git
    try:
        full_span = run_git("rev-list", "--first-parent", "--reverse", f"{production}..{head_sha}").splitlines()
        if not full_span or full_span[-1] != head_sha or sha not in full_span:
            return "missing", f"Commit {sha[:8]} is not on first-parent history {production[:8]}..{head_sha[:8]}."
        changed_mod = _load_changed_components()
    except (KeyError, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        return "missing", f"Could not inspect local deploy span: {error}"

    def default_fetch(path: str):
        limit = MAX_COMPARE_BYTES if path.startswith("compare/") else recovery_evidence.MAX_ARCHIVE
        try:
            raw = recovery_evidence.read_command(
                ["gh", "api", "--method", "GET", f"repos/{repo}/{path}"], limit=limit
            )
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise EvidenceReadError("Could not read push CI evidence; awaiting next poll.") from error
        return _parse_strict_json(raw)

    api_fetch = fetch or default_fetch
    tip_cache = {} if cache is None else cache
    last_reason = f"No verified multi-commit push covered {sha[:8]}."
    for tip in candidates:
        if tip not in tip_cache:
            tip_cache[tip] = _evaluate_tip_push(
                repo,
                tip,
                full_span,
                production,
                fetch=api_fetch,
                run_git=run_git,
                changed_mod=changed_mod,
            )
        result = tip_cache[tip]
        covered = result.get("covered", ())
        if sha in covered:
            return result["status"], result["detail"]
        if result.get("status") == "invalid" and result.get("reason"):
            last_reason = result["reason"]
    return "missing", last_reason


SOURCE_CONTRACT_STEP = "Cross-component backend contract tests"
SOURCE_CONTRACT_TOKEN = f"Studio code health / {SOURCE_CONTRACT_STEP}"
COMMIT_SCOPED_GITLEAKS_STEP = "Scan the commits this change adds"
PG_INVENTORY_VERIFY_STEP = "Verify exact Postgres shard coverage and observations"
PG_INVENTORY_VERIFY_TOKEN = f"CI / {PG_INVENTORY_VERIFY_STEP}"


def _step_conclusion(job: dict, step_name: str) -> str | None:
    """Return the conclusion of a named completed step in a GitHub job payload, or None if absent/incomplete."""
    steps = job.get("steps")
    if not isinstance(steps, list):
        return None
    for step in steps:
        if isinstance(step, dict) and step.get("name") == step_name:
            if step.get("status") != "completed":
                return "incomplete"
            conclusion = step.get("conclusion")
            return conclusion if isinstance(conclusion, str) else "unknown"
    return None


def _inspect_failed_push_jobs(
    repo: str,
    sha: str,
    *,
    fetch,
    run_git,
) -> tuple[int, int, set[str]]:
    """Return ``(run_id, attempt, failed_job_names)`` for a completed failed push CI run."""
    sha_tree = verification_evidence.require_sha(run_git("rev-parse", f"{sha}^{{tree}}"))
    runs_payload = fetch(f"actions/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=1")
    if not isinstance(runs_payload, dict) or not isinstance(runs_payload.get("workflow_runs"), list):
        raise ValueError(f"Invalid workflow_runs response for failed commit {sha[:8]}.")
    runs = runs_payload["workflow_runs"]
    if not runs:
        raise ValueError(f"No push CI run found for failed commit {sha[:8]}.")
    run_id, attempt, _, run_status, run_conclusion = _validate_push_run(
        runs[0], repo=repo, tip=sha, expected_tree=sha_tree
    )
    if run_status != "completed" or run_conclusion != "failure":
        raise ValueError(
            f"Push CI on {sha[:8]} is status={run_status!r}, conclusion={run_conclusion!r}; expected completed/failure."
        )
    jobs = verification_evidence.all_jobs(fetch, str(run_id), str(attempt))
    if not jobs:
        raise ValueError(f"Push CI run {run_id} attempt {attempt} on {sha[:8]} reported no jobs.")
    seen_names: set[str] = set()
    failed_jobs: set[str] = set()
    jobs_by_name: dict[str, dict] = {}
    for job in jobs:
        if (
            not isinstance(job, dict)
            or job.get("run_id") != run_id
            or job.get("run_attempt") != attempt
            or job.get("head_sha") != sha
        ):
            raise ValueError(f"CI job provenance mismatch for failed run {run_id} on {sha[:8]}.")
        name = job.get("name")
        if not isinstance(name, str) or not name or name in seen_names:
            raise ValueError(f"CI job inventory for {sha[:8]} has a missing or duplicate job name.")
        seen_names.add(name)
        jobs_by_name[name] = job
        status = job.get("status")
        conclusion = job.get("conclusion")
        if status != "completed" or conclusion not in ("success", "skipped"):
            failed_jobs.add(name)
    if not failed_jobs:
        raise ValueError(f"Push CI run {run_id} on {sha[:8]} failed without any non-passing job.")
    if "Changed components" in failed_jobs:
        raise ValueError(
            f"Changed components failed on {sha[:8]}, so required check groups cannot be determined."
        )
    if "Changelog" in failed_jobs:
        raise ValueError(f"Changelog check failed on {sha[:8]} and is commit-scoped.")
    if "Repo checks" in failed_jobs:
        gitleaks_conclusion = _step_conclusion(jobs_by_name["Repo checks"], COMMIT_SCOPED_GITLEAKS_STEP)
        if gitleaks_conclusion != "success":
            raise ValueError(
                f"Repo checks commit-scoped secret scan ({COMMIT_SCOPED_GITLEAKS_STEP!r}) did not pass on {sha[:8]}."
            )
    if "Studio code health" in failed_jobs:
        contract_conclusion = _step_conclusion(jobs_by_name["Studio code health"], SOURCE_CONTRACT_STEP)
        if contract_conclusion not in ("success", "skipped"):
            failed_jobs.add(SOURCE_CONTRACT_TOKEN)
    if "CI" in failed_jobs:
        pg_ran = any(
            jobs_by_name.get(name, {}).get("conclusion") not in (None, "skipped")
            for name in ("Studio backend Postgres (1/2)", "Studio backend Postgres (2/2)")
        )
        pg_verify_conclusion = _step_conclusion(jobs_by_name["CI"], PG_INVENTORY_VERIFY_STEP)
        if pg_verify_conclusion not in (None, "success", "skipped") or (
            (pg_ran or failed_jobs == {"CI"}) and pg_verify_conclusion != "success"
        ):
            failed_jobs.add(PG_INVENTORY_VERIFY_TOKEN)
    return run_id, attempt, failed_jobs


def _inspect_passed_push_jobs(
    repo: str,
    later_sha: str,
    *,
    fetch,
    run_git,
) -> dict:
    """Return verified passing job names for a later commit's push CI run."""
    try:
        later_tree = verification_evidence.require_sha(run_git("rev-parse", f"{later_sha}^{{tree}}"))
        runs_payload = fetch(f"actions/workflows/ci.yml/runs?head_sha={later_sha}&event=push&per_page=1")
        if not isinstance(runs_payload, dict) or not isinstance(runs_payload.get("workflow_runs"), list):
            raise ValueError(f"Invalid workflow_runs response for {later_sha[:8]}.")
        runs = runs_payload["workflow_runs"]
        if not runs:
            return {"status": "none"}
        run_id, attempt, check_suite_id, run_status, run_conclusion = _validate_push_run(
            runs[0], repo=repo, tip=later_sha, expected_tree=later_tree
        )
        if run_status != "completed":
            return {"status": "waiting"}
        if run_conclusion != "success":
            return {"status": "not_passed"}
        jobs = verification_evidence.all_jobs(fetch, str(run_id), str(attempt))
        if not jobs:
            raise ValueError(f"Push CI run {run_id} attempt {attempt} on {later_sha[:8]} reported no jobs.")
        seen_names: set[str] = set()
        succeeded: set[str] = set()
        jobs_by_name: dict[str, dict] = {}
        for job in jobs:
            if (
                not isinstance(job, dict)
                or job.get("run_id") != run_id
                or job.get("run_attempt") != attempt
                or job.get("head_sha") != later_sha
            ):
                raise ValueError(f"CI job provenance mismatch for passing run {run_id} on {later_sha[:8]}.")
            name = job.get("name")
            if not isinstance(name, str) or not name or name in seen_names:
                raise ValueError(f"CI job inventory for {later_sha[:8]} has a missing or duplicate job name.")
            seen_names.add(name)
            jobs_by_name[name] = job
            status = job.get("status")
            conclusion = job.get("conclusion")
            if status != "completed" or conclusion not in ("success", "skipped"):
                raise ValueError(
                    f"CI job {name!r} on {later_sha[:8]} did not succeed or cleanly skip "
                    f"(status={status!r}, conclusion={conclusion!r})."
                )
            if conclusion == "success":
                succeeded.add(name)
        if "CI" not in succeeded:
            raise ValueError(f"Push CI run {run_id} on {later_sha[:8]} did not report a passing 'CI' job.")
        if (
            ("Studio code health" in succeeded
             and _step_conclusion(jobs_by_name["Studio code health"], SOURCE_CONTRACT_STEP) == "success")
            or {"Studio backend (1/2)", "Studio backend (2/2)"} <= succeeded
        ):
            succeeded.add(SOURCE_CONTRACT_TOKEN)
        if _step_conclusion(jobs_by_name["CI"], PG_INVENTORY_VERIFY_STEP) == "success":
            succeeded.add(PG_INVENTORY_VERIFY_TOKEN)
        # TOCTOU re-read: ensure the passing run was not rerun or altered while reading its jobs.
        latest_run = fetch(f"actions/runs/{run_id}")
        _, latest_attempt, _, latest_status, latest_conclusion = _validate_push_run(
            latest_run,
            repo=repo,
            tip=later_sha,
            expected_tree=later_tree,
            expected_run_id=run_id,
            expected_check_suite_id=check_suite_id,
        )
        if latest_attempt != attempt or latest_status != "completed" or latest_conclusion != "success":
            return {"status": "waiting"}
        return {"status": "passed", "run_id": run_id, "attempt": attempt, "succeeded": succeeded}
    except (
        EvidenceReadError,
        KeyError,
        ValueError,
        TypeError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
    ) as error:
        return {"status": "invalid", "reason": str(error)}


def verify_later_ci_supersedes_failure(
    repo: str,
    sha: str,
    all_checked: list[str],
    production: str | None,
    head_sha: str,
    *,
    fetch=None,
    git_fn=None,
    cache: dict[str, dict] | None = None,
) -> tuple[str, str]:
    """Fail-closed check whether every failed job on ``sha`` ran and passed on later push CI in ``production..HEAD``.

    Returns ``(state, detail)`` where ``state`` is one of:
    - ``"superseded"``: every non-passing job on ``sha`` (including conditional contract tests) ran and passed
      on later verified passing push CI in ``all_checked``.
    - ``"waiting"``: some failed jobs are not yet covered, and at least one later commit's push CI is still running.
    - ``"failed"``: cannot be superseded (caller must fail closed).
    """
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
        return "failed", f"Invalid repository {repo!r}."
    if sha not in all_checked:
        return "failed", f"Commit {sha[:8]} is not in the deploy span."
    later_commits = all_checked[all_checked.index(sha) + 1 :]
    if not later_commits:
        return "failed", f"No later commit after {sha[:8]} in the deploy span."
    try:
        verification_evidence.require_sha(sha)
        verification_evidence.require_sha(head_sha)
        if production is not None:
            verification_evidence.require_sha(production)
    except ValueError as error:
        return "failed", str(error)

    run_git = git_fn or _read_git
    try:
        if production is not None:
            full_span = run_git("rev-list", "--first-parent", "--reverse", f"{production}..{head_sha}").splitlines()
            if not full_span or full_span[-1] != head_sha or sha not in full_span:
                return "failed", f"Commit {sha[:8]} is not on first-parent history {production[:8]}..{head_sha[:8]}."
            sha_idx = full_span.index(sha)
            later_set = set(full_span[sha_idx + 1 :])
            if any(later_sha not in later_set for later_sha in later_commits):
                return "failed", f"Later commits after {sha[:8]} are not on first-parent history."
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        return "failed", f"Could not inspect local deploy span: {error}"

    def default_fetch(path: str):
        limit = MAX_COMPARE_BYTES if path.startswith("compare/") else recovery_evidence.MAX_ARCHIVE
        try:
            raw = recovery_evidence.read_command(
                ["gh", "api", "--method", "GET", f"repos/{repo}/{path}"], limit=limit
            )
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise EvidenceReadError("Could not read push CI evidence.") from error
        return _parse_strict_json(raw)

    api_fetch = fetch or default_fetch
    try:
        failed_run_id, failed_attempt, failed_jobs = _inspect_failed_push_jobs(
            repo, sha, fetch=api_fetch, run_git=run_git
        )
    except (
        EvidenceReadError,
        KeyError,
        ValueError,
        TypeError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
    ) as error:
        return "failed", f"Could not verify failed jobs on {sha[:8]}: {error}"

    passed_cache = {} if cache is None else cache
    covered_jobs: set[str] = set()
    sources: list[str] = []
    waiting_shas: list[str] = []
    for later_sha in later_commits:
        if later_sha not in passed_cache:
            passed_cache[later_sha] = _inspect_passed_push_jobs(
                repo, later_sha, fetch=api_fetch, run_git=run_git
            )
        entry = passed_cache[later_sha]
        if entry.get("status") == "waiting":
            waiting_shas.append(later_sha[:8])
            continue
        if entry.get("status") != "passed":
            continue
        newly_covered = (failed_jobs - covered_jobs) & entry["succeeded"]
        if newly_covered:
            covered_jobs |= newly_covered
            sources.append(f"{later_sha[:8]} (run {entry['run_id']} attempt {entry['attempt']})")
        if failed_jobs <= covered_jobs:
            break

    missing = sorted(failed_jobs - covered_jobs)
    if missing:
        if waiting_shas:
            return (
                "waiting",
                f"later push CI ({', '.join(waiting_shas)}) still running; awaiting: {', '.join(missing)}",
            )
        return "failed", f"Later passing push CI did not run and pass: {', '.join(missing)}"
    return (
        "superseded",
        f"failed jobs ({', '.join(sorted(failed_jobs))}) on run {failed_run_id} attempt {failed_attempt} "
        f"passed on later push CI: {', '.join(sources)}",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--timeout", type=int, default=40 * 60)
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument(
        "--defer-pending",
        action="store_true",
        help="Stop without deploying when CI is queued or running, instead of waiting for it.",
    )
    parser.add_argument("--health-url", default=os.environ.get("HEALTH_URL", ""))
    parser.add_argument("--reconcile-live-base", action="store_true")
    parser.add_argument(
        "--reconcile-live-release",
        choices=("before-check", "after-check"),
        help="Prove production already runs the pinned release, before and again after the seller check.",
    )
    parser.add_argument("--fly-app", default=os.environ.get("FLY_APP", ""))
    parser.add_argument("--alembic-cwd", default="anteroom")
    args = parser.parse_args()

    if args.reconcile_live_release:
        try:
            summary = reconcile_live_release(
                args.repo, fly_app=args.fly_app, alembic_cwd=args.alembic_cwd, health_url=args.health_url
            )
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, subprocess.SubprocessError,
                json.JSONDecodeError) as error:
            print(f"::error::Live release reconciliation refused: {error}")
            return 1
        if summary["state"] == "recorded":
            if args.reconcile_live_release == "after-check":
                # Another run recorded it while this one was checking the seller: do not record twice.
                print(f"::error::{summary['commit'][:8]} was recorded while this run was in progress.")
                return 1
            _write_github_output("record", "false")
            print(f"::notice::{summary['commit'][:8]} is already the recorded production commit; nothing to do.")
            return 0
        groups_text = ", ".join(f"{group}={count}" for group, count in sorted(summary["fly_groups"].items()))
        print(
            f"Production runs {summary['commit'][:8]} ({summary['version']}): Fly {args.fly_app} ({groups_text}) on "
            f"{summary['fly_label']}, DB Alembic revision={summary['db_revision']}; its rollout run is the "
            "original attempt and stopped at the seller check."
        )
        if args.reconcile_live_release == "before-check":
            _write_github_output("record", "true")
            _write_github_output("commit", summary["commit"])
        return 0

    if args.reconcile_live_base:
        try:
            summary = reconcile_live_production_base(
                args.repo,
                fly_app=args.fly_app,
                alembic_cwd=args.alembic_cwd,
                health_url=args.health_url,
                pin=HISTORICAL_RECOVERY_CHECKPOINT,
            )
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
            print(f"::error::Live recovery base reconciliation failed: {error}")
            return 1
        groups_text = ", ".join(f"{group}={count}" for group, count in sorted(summary["fly_groups"].items()))
        print(
            f"Reconciled live recovery base {summary['production_base'][:8]}: "
            f"health={summary['live_base_version']}, Fly {summary['fly_app']} ({groups_text}) "
            f"on {summary['fly_label']}, DB Alembic revision={summary['db_revision']}."
        )
        return 0

    head_sha = git("rev-parse", args.head)
    try:
        production, baseline_note = production_baseline(args.repo, head_sha, args.health_url)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        # Never the nearest-merge fallback here: that is for a repository that
        # has not deployed yet, and would skip CI on merges production lacks.
        print(
            f"::error::Cannot tell which commit production runs, so nothing is deployed: {error} "
            "Check that the health URL answers, then run Deploy hosted again; see deploy/fly/README.md."
        )
        return 1
    if baseline_note:
        print(f"::warning title=Production baseline from live version::{baseline_note}")
    all_checked, why = commits_to_check(head_sha, production)
    pending = list(all_checked)
    print(why)
    deadline = time.monotonic() + args.timeout
    missing_since: dict[str, float] = {}
    superseded_historical: list[str] = []
    superseded_by_later_ci: set[str] = set()
    covered_commits: set[str] = set()
    while True:
        waiting = []
        coverage_cache: dict[str, dict] = {}
        supersede_cache: dict[str, dict] = {}
        for sha in pending:
            status, conclusion = ci_state(args.repo, sha)
            if status == "completed":
                if conclusion == "success":
                    print(f"CI passed on {sha[:8]}.")
                    continue
                eligible, reason = False, ""
                if conclusion == "failure":
                    try:
                        eligible, reason = checkpoint_eligible(
                            args.repo, head_sha, production, sha, pin=HISTORICAL_RECOVERY_CHECKPOINT
                        )
                    except (ValueError, subprocess.SubprocessError) as error:
                        reason = str(error)
                else:
                    reason = f"Expected historical failure conclusion 'failure', got {conclusion!r}."
                if eligible:
                    superseded_historical.append(sha)
                    print(
                        f"CI on {sha[:8]} finished as '{conclusion}'; deferring to live verification "
                        f"of pinned Descendant verification checkpoint {HISTORICAL_RECOVERY_CHECKPOINT.target[:8]} "
                        "once every other commit in the deploy span passes CI."
                    )
                    continue
                if conclusion == "failure":
                    sup_state, sup_detail = verify_later_ci_supersedes_failure(
                        args.repo,
                        sha,
                        all_checked,
                        production,
                        head_sha,
                        cache=supersede_cache,
                    )
                    if sup_state == "superseded":
                        superseded_by_later_ci.add(sha)
                        print(f"CI on {sha[:8]} finished as 'failure', superseded by later passing push CI ({sup_detail}).")
                        continue
                    if sup_state == "waiting":
                        waiting.append((sha, f"waiting ({sup_detail})"))
                        continue
                detail = f" Recovery checkpoint ineligible: {reason}" if sha in HISTORICAL_RECOVERY_FAILURES and reason else ""
                print(
                    f"::error::CI on {sha[:8]} finished as '{conclusion}', and this deploy ships its code. "
                    f"Re-run CI for a transient failure. For a regression fixed on main, see the hosted recovery "
                    f"procedure in docs/ci.md.{detail}"
                )
                return 1
            if status == "missing":
                cov_state, cov_detail = verify_push_coverage(
                    args.repo,
                    sha,
                    all_checked,
                    production,
                    head_sha,
                    cache=coverage_cache,
                )
                if cov_state == "covered":
                    covered_commits.add(sha)
                    missing_since.pop(sha, None)
                    print(f"CI on {sha[:8]} is covered by {cov_detail}.")
                    continue
                if cov_state == "waiting":
                    missing_since.pop(sha, None)
                    waiting.append((sha, f"waiting ({cov_detail})"))
                    continue
                if cov_state == "failed":
                    print(
                        f"::error::CI on {sha[:8]} failed closed ({cov_detail}), and this deploy ships its code. "
                        "Re-run the covering CI run or fix main; its passing run deploys."
                    )
                    return 1
                since = missing_since.setdefault(sha, time.monotonic())
                # CI registers its check within seconds of a push; a long absence means it never ran.
                if time.monotonic() - since > 10 * 60:
                    print(
                        f"::error::No CI check on {sha[:8]}. Its CI never ran, so this code is untested. "
                        f"({cov_detail})"
                    )
                    return 1
            else:
                missing_since.pop(sha, None)
            waiting.append((sha, status))
        if not waiting and covered_commits:
            # Discard all earlier evidence before authorizing success. This also
            # catches reruns started while later direct checks were being read.
            final_cache: dict[str, dict] = {}
            for covered_sha in all_checked:
                if covered_sha not in covered_commits:
                    continue
                state, detail = verify_push_coverage(
                    args.repo, covered_sha, all_checked, production, head_sha, cache=final_cache
                )
                if state == "failed":
                    print(f"::error::Final push coverage verification failed: {detail}")
                    return 1
                if state != "covered":
                    waiting.append((covered_sha, f"awaiting fresh coverage ({detail})"))
        if not waiting and superseded_by_later_ci:
            final_supersede_cache: dict[str, dict] = {}
            for superseded_sha in all_checked:
                if superseded_sha not in superseded_by_later_ci:
                    continue
                sup_state, detail = verify_later_ci_supersedes_failure(
                    args.repo, superseded_sha, all_checked, production, head_sha, cache=final_supersede_cache
                )
                if sup_state == "failed":
                    print(f"::error::Final superseding CI verification failed for {superseded_sha[:8]}: {detail}")
                    return 1
                if sup_state != "superseded":
                    waiting.append((superseded_sha, f"awaiting fresh superseding CI ({detail})"))
        if not waiting:
            if not superseded_historical:
                _write_github_output("recovery_checkpoint", "false")
                return 0
            try:
                current_production = production_commit(args.repo)
                if current_production != production:
                    raise ValueError(
                        "Recorded production commit changed while waiting for CI; aborting recovery checkpoint."
                    )
                report = verify_historical_checkpoint(
                    args.repo,
                    head_sha,
                    current_production,
                    superseded_historical[0],
                    pin=HISTORICAL_RECOVERY_CHECKPOINT,
                    health_url=args.health_url,
                )
                if not set(superseded_historical) <= set(report.get("incident_failures") or ()):
                    raise ValueError("A failed commit in this span is outside the verified incident.")
            except (ValueError, TypeError, KeyError, RuntimeError, OSError, subprocess.SubprocessError,
                    json.JSONDecodeError) as error:
                print(f"::error::Recovery checkpoint rejected: {error}")
                return 1
            _write_github_output("recovery_checkpoint", "true")
            commits = ", ".join(sha[:8] for sha in superseded_historical)
            print(
                f"Historical CI failures on {commits} are superseded by verified Descendant "
                f"verification checkpoint {report['target'][:8]} (run {report['run_id']} attempt {report['attempt']}, "
                f"receipt artifact {report['receipt_artifact_id']}; live base {report['production_base'][:8]} "
                f"confirmed at {report['live_base_version']}). Every other commit through {head_sha[:8]} passed push CI."
            )
            return 0
        if args.defer_pending and not missing_since:
            # Everything left has a CI run that is queued or running. Each one
            # that passes starts its own deploy run, so holding a runner to
            # poll adds nothing; only a merge with no run at all keeps waiting,
            # for the ten minutes above.
            _write_github_output("deferred", "true")
            listed = ", ".join(f"{sha[:8]} ({status})" for sha, status in waiting)
            print(
                f"::notice title=Deploy deferred::CI has not finished on {listed}. Nothing was built, migrated "
                "or rolled out. The deploy starts again when one of those CI runs passes; a failed one is "
                "reported by the next deploy run."
            )
            return 0
        # Recheck accepted coverage on every poll, including the final poll.
        # Each fresh evaluation verifies the current covering run and attempt.
        pending = [
            sha
            for sha in all_checked
            if sha in covered_commits or sha in superseded_by_later_ci or any(sha == item[0] for item in waiting)
        ]
        if time.monotonic() > deadline:
            print(f"::error::CI on {', '.join(s[:8] for s in pending)} did not finish within {args.timeout // 60} minutes.")
            return 1
        for sha, status in waiting:
            print(f"CI on {sha[:8]} is {status}; waiting.")
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
