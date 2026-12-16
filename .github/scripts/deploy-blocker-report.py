#!/usr/bin/env python3
"""Report the exact hosted deploy blocker when main CI first fails (#2344).

Read-only diagnostics for the hosted release owner. It reuses the hosted
gate's exact production..candidate span logic from deploy_span.py (the same
first-parent span, release-commit filtering, baseline lookup, and latest push
CI run selection as wait-for-tested-code.py), then explains:

* the last verified deployed SHA/version and the current candidate SHA;
* the first blocking commit SHA/PR, failed check/test, and direct CI run link;
* whether the gate stopped before build or migrations;
* whether CI is pending, a failed current candidate, or a failed ancestor; and
* the next step: inspect first, retry only for a demonstrated transient
  failure, or use the reviewed descendant-evidence path for a real regression
  already fixed in a descendant.

It produces one Markdown summary and, when publishing is requested for a
failure, one deduplicated GitHub issue per blocker fingerprint. It never
reruns CI, merges, deploys, adds exemptions, or changes the gate.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Callable

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import deploy_span
import recovery_evidence

TITLE_PREFIX = "Hosted deploy blocked"
DOCS_DESCENDANT = "docs/ci.md#corrected-descendant-verification-evidence-only"
DESCENDANT_WORKFLOW = ".github/workflows/verify-corrected-descendant.yml"
RUNBOOK = "deploy/fly/README.md#hosted-release-owner"
MAX_JSON = 4 * 1024 * 1024
MAX_LOG = 3 * 1024 * 1024
MAX_LISTED_COMMITS = 20
MAX_LISTED_TESTS = 12

FAILED_STATES = ("failed_current_candidate", "failed_ancestor")
STOP_BEFORE_BUILD = (
    "Before build and migrations (the gate checks CI at `Wait for CI on the code being shipped`, "
    "before `Build the image` and `Apply pending migrations`; nothing was built or migrated for this candidate)."
)
CI_GATE_STOP = STOP_BEFORE_BUILD

_MERGE_PR_RE = re.compile(r"Merge pull request #(\d+)\b")
_SUBJECT_PR_RE = re.compile(r"\(#(\d+)\)\s*$")
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\S+Z\s+")
_PYTEST_FAILED_RE = re.compile(r"^FAILED\s+(\S+::\S+)(?:\s+-\s+(.*))?$")
_PLAYWRIGHT_FAILED_RE = re.compile(r"^\s*\d+\)\s+(.*\.e2e\.ts(?::\d+:\d+)?.*?)(?:\s+─+)?$")


@dataclass(frozen=True)
class SpanCommit:
    sha: str
    status: str
    conclusion: str
    pr: int | None = None
    subject: str = ""
    run_id: int | None = None
    attempt: int | None = None
    run_url: str = ""
    note: str = ""


@dataclass(frozen=True)
class FailedCheck:
    job: str
    tests: tuple[str, ...] = ()


@dataclass(frozen=True)
class BlockerReport:
    repo: str
    server_url: str
    state: str
    production_sha: str | None
    production_version: str
    baseline_note: str
    candidate_sha: str
    span_note: str
    span: tuple[SpanCommit, ...]
    first_blocking_sha: str | None
    first_blocking_pr: int | None
    first_blocking_subject: str
    pending_sha: str | None
    pending_pr: int | None
    pending_status: str
    pending_run_url: str
    failed_run_id: int | None
    failed_run_attempt: int | None
    failed_run_url: str
    failed_checks: tuple[FailedCheck, ...]
    failed_tests: tuple[str, ...]
    gate_stop: str
    gate_stop_known: bool
    owner: str = ""
    fingerprint: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class PublishResult:
    action: str
    issue_number: int | None
    fingerprint: str


def extract_pr_number(subject: str) -> int | None:
    text = (subject or "").strip()
    match = _MERGE_PR_RE.search(text) or _SUBJECT_PR_RE.search(text)
    return int(match.group(1)) if match else None


def short(sha: str | None) -> str:
    return sha[:8] if sha else "unknown"


def direct_run_url(
    repo: str,
    run_id: int | None,
    attempt: int | None = None,
    *,
    server_url: str = "https://github.com",
) -> str:
    if not run_id:
        return ""
    base = f"{server_url.rstrip('/')}/{repo}/actions/runs/{run_id}"
    if attempt and attempt > 1:
        return f"{base}/attempts/{attempt}"
    return base


def _run_identity(run: dict) -> tuple[int | None, int | None, str, str]:
    run_id = run.get("id")
    attempt = run.get("run_attempt") or 1
    status = str(run.get("status") or "missing")
    conclusion = str(run.get("conclusion") or "")
    return (
        run_id if isinstance(run_id, int) else None,
        attempt if isinstance(attempt, int) else None,
        status,
        conclusion,
    )


def _strip_log_prefix(line: str) -> str:
    return _TIMESTAMP_RE.sub("", line.rstrip("\r\n")).strip()


def parse_failed_tests(log_text: str) -> tuple[str, ...]:
    """Failed pytest node IDs and Playwright spec cases from one job log."""
    found: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        cleaned = " ".join(value.split()).strip(" -")
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        found.append(cleaned)

    for raw_line in (log_text or "").splitlines():
        line = _strip_log_prefix(raw_line)
        match = _PYTEST_FAILED_RE.match(line)
        if match:
            nodeid, reason = match.groups()
            value = f"{nodeid} — {reason}" if reason else nodeid
            add(value[:240])
            continue
        match = _PLAYWRIGHT_FAILED_RE.match(line)
        if match:
            add(match.group(1))
    return tuple(found[:MAX_LISTED_TESTS])


def describe_stop_point(steps: list[dict], *, job_conclusion: str = "") -> str | None:
    """Where a Deploy hosted attempt stopped, relative to build and migrations."""
    names = [step.get("name") for step in steps if isinstance(step, dict)]
    failed = [
        step.get("name")
        for step in steps
        if isinstance(step, dict)
        and step.get("conclusion") in ("failure", "cancelled", "timed_out")
    ]
    if not failed:
        if job_conclusion in ("failure", "cancelled", "timed_out"):
            return STOP_BEFORE_BUILD
        return None
    failed_name = failed[0]
    failed_index = names.index(failed_name) if failed_name in names else len(names)
    build_index = names.index("Build the image") if "Build the image" in names else len(names)
    migration_index = (
        names.index("Apply pending migrations") if "Apply pending migrations" in names else len(names)
    )
    if failed_index < build_index:
        return (
            f"Before build and migrations (the latest Deploy hosted attempt stopped at `{failed_name}`, "
            "before `Build the image` and `Apply pending migrations`)."
        )
    if failed_index < migration_index:
        return (
            f"After build, before migrations (the latest Deploy hosted attempt stopped at `{failed_name}`, "
            "after `Build the image` and before `Apply pending migrations`)."
        )
    return (
        f"At or after migrations (the latest Deploy hosted attempt stopped at `{failed_name}`, "
        "after `Apply pending migrations`)."
    )


def _fingerprint(
    *,
    state: str,
    production_sha: str | None,
    first_blocking_sha: str | None,
    pending_sha: str | None,
    run_id: int | None,
    failed_checks: tuple[FailedCheck, ...],
    failed_tests: tuple[str, ...],
) -> str:
    payload = {
        "state": state,
        "production": production_sha or "",
        "blocking": first_blocking_sha or pending_sha or "",
        "run_id": run_id or 0,
        "failed_jobs": sorted(check.job for check in failed_checks),
        "failed_tests": sorted(failed_tests),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def analyze(
    repo: str,
    *,
    head: str = "HEAD",
    health_url: str = "",
    owner: str = "",
    server_url: str = "https://github.com",
    git_fn: Callable[..., str],
    show_git_fn: Callable[..., str],
    production_fn: Callable[[str], str | None],
    live_version_fn: Callable[[str], str],
    ci_run_fn: Callable[[str, str], dict | None],
    supersede_fn: Callable[[str, list[str], str | None, str], tuple[str, str]] | None = None,
    failed_checks_fn: Callable[[str, dict], tuple[FailedCheck, ...]] | None = None,
    deploy_stop_fn: Callable[[str], str | None] | None = None,
    is_ancestor_fn: Callable[[str, str], bool] | None = None,
) -> BlockerReport:
    """Inspect the hosted gate's exact span and build one deterministic report."""
    production_sha, baseline_note = deploy_span.production_baseline(
        repo,
        head,
        health_url,
        production_fn=production_fn,
        live_version_fn=live_version_fn,
        git_fn=git_fn,
        show_git_fn=show_git_fn,
    )
    candidate_sha = git_fn("rev-parse", head)
    production_version = (
        deploy_span.version_at(show_git_fn, production_sha) if production_sha else ""
    )

    def is_release(sha: str) -> bool:
        return deploy_span.is_release(git_fn, sha)

    span_shas, span_note = deploy_span.commits_to_check(
        head,
        production_sha,
        git_fn=git_fn,
        is_release_fn=is_release,
        is_ancestor_fn=is_ancestor_fn,
    )

    span: list[SpanCommit] = []
    first_failed: tuple[str, dict, int | None, int | None, str] | None = None
    first_pending: tuple[str, dict | None, str, int | None] | None = None
    notes: list[str] = []

    for sha in span_shas:
        subject = git_fn("log", "-1", "--format=%s", sha)
        pr = extract_pr_number(subject)
        run = ci_run_fn(repo, sha)
        if run is None:
            commit = SpanCommit(
                sha=sha,
                status="missing",
                conclusion="",
                pr=pr,
                subject=subject,
                note="No push CI run registered for this commit.",
            )
            span.append(commit)
            if first_pending is None:
                first_pending = (sha, None, "missing", pr)
            continue

        run_id, attempt, status, conclusion = _run_identity(run)
        url = direct_run_url(repo, run_id, attempt, server_url=server_url)
        if status == "completed" and conclusion == "success":
            span.append(
                SpanCommit(sha, status, conclusion, pr, subject, run_id, attempt, url)
            )
            continue
        if status == "completed":
            superseded = False
            if conclusion == "failure" and supersede_fn is not None:
                sup_state, sup_detail = supersede_fn(sha, span_shas, production_sha, candidate_sha)
                if sup_state == "superseded":
                    superseded = True
                    span.append(
                        SpanCommit(
                            sha, "superseded", conclusion, pr, subject, run_id, attempt, url,
                            note=f"Superseded by later passing push CI: {sup_detail}",
                        )
                    )
                elif sup_state == "waiting":
                    span.append(
                        SpanCommit(
                            sha, "pending", conclusion, pr, subject, run_id, attempt, url,
                            note=f"Failed check may be superseded by later push CI still running: {sup_detail}",
                        )
                    )
                    if first_pending is None:
                        first_pending = (sha, run, "waiting for later push CI", pr)
                    superseded = True
            if superseded:
                continue
            span.append(
                SpanCommit(sha, status, conclusion, pr, subject, run_id, attempt, url)
            )
            if first_failed is None:
                first_failed = (sha, run, run_id, attempt, url)
            continue

        # queued, in_progress, waiting, requested, or any other non-completed state
        shown = conclusion if status == "completed" else status
        span.append(
            SpanCommit(
                sha, "pending", conclusion, pr, subject, run_id, attempt, url,
                note=f"CI is {shown}.",
            )
        )
        if first_pending is None:
            first_pending = (sha, run, status, pr)

    if first_failed is not None:
        failed_sha, failed_run, failed_run_id, failed_run_attempt, failed_run_url = first_failed
        state = "failed_current_candidate" if failed_sha == candidate_sha else "failed_ancestor"
        failed_sha_subject = next(
            item.subject for item in span if item.sha == failed_sha
        )
        failed_pr = extract_pr_number(failed_sha_subject)
        failed_checks: tuple[FailedCheck, ...] = ()
        if failed_checks_fn is not None:
            try:
                failed_checks = failed_checks_fn(repo, failed_run)
            except (
                ValueError,
                KeyError,
                TypeError,
                RuntimeError,
                OSError,
                subprocess.SubprocessError,
                json.JSONDecodeError,
            ) as error:
                notes.append(f"Could not read failed job details: {error}")
        failed_tests: list[str] = []
        for check in failed_checks:
            failed_tests.extend(check.tests)
        failed_tests_tuple = tuple(dict.fromkeys(failed_tests))
        first_blocking_sha = failed_sha
        first_blocking_pr = failed_pr
        first_blocking_subject = failed_sha_subject
    else:
        first_blocking_sha = None
        first_blocking_pr = None
        first_blocking_subject = ""
        failed_checks = ()
        failed_tests_tuple = ()
        failed_run_id = failed_run_attempt = None
        failed_run_url = ""
        state = "pending_ci" if first_pending is not None else "clear"

    pending_sha = None
    pending_pr = None
    pending_status = ""
    pending_run_url = ""
    pending_run_id: int | None = None
    if state in ("pending_ci", "failed_ancestor", "failed_current_candidate") and first_pending is not None:
        pending_sha, pending_run, pending_status, pending_pr = first_pending
        if pending_run is not None:
            p_id, p_attempt, _, _ = _run_identity(pending_run)
            pending_run_id = p_id
            pending_run_url = direct_run_url(repo, p_id, p_attempt, server_url=server_url)
        elif pending_status == "missing":
            pending_run_url = ""

    if state in ("failed_current_candidate", "failed_ancestor"):
        stop = None
        if deploy_stop_fn is not None:
            try:
                stop = deploy_stop_fn(candidate_sha)
            except (
                ValueError,
                KeyError,
                TypeError,
                RuntimeError,
                OSError,
                subprocess.SubprocessError,
                json.JSONDecodeError,
            ) as error:
                notes.append(f"Could not read the latest Deploy hosted stop point: {error}")
        gate_stop = stop or CI_GATE_STOP
        gate_stop_known = True
    elif state == "pending_ci":
        stop = None
        if deploy_stop_fn is not None:
            try:
                stop = deploy_stop_fn(candidate_sha)
            except (
                ValueError,
                KeyError,
                TypeError,
                RuntimeError,
                OSError,
                subprocess.SubprocessError,
                json.JSONDecodeError,
            ) as error:
                notes.append(f"Could not read the latest Deploy hosted stop point: {error}")
        gate_stop = stop or CI_GATE_STOP
        gate_stop_known = True
    else:
        gate_stop = "Not applicable: no blocking CI in the current span."
        gate_stop_known = False

    blocking_run_id = failed_run_id if state in FAILED_STATES else pending_run_id
    fingerprint = _fingerprint(
        state=state,
        production_sha=production_sha,
        first_blocking_sha=first_blocking_sha,
        pending_sha=pending_sha if state == "pending_ci" else None,
        run_id=blocking_run_id,
        failed_checks=failed_checks,
        failed_tests=failed_tests_tuple,
    )
    return BlockerReport(
        repo=repo,
        server_url=server_url,
        state=state,
        production_sha=production_sha,
        production_version=production_version or "unknown",
        baseline_note=baseline_note,
        candidate_sha=candidate_sha,
        span_note=span_note,
        span=tuple(span),
        first_blocking_sha=first_blocking_sha,
        first_blocking_pr=first_blocking_pr,
        first_blocking_subject=first_blocking_subject,
        pending_sha=pending_sha,
        pending_pr=pending_pr,
        pending_status=pending_status,
        pending_run_url=pending_run_url,
        failed_run_id=failed_run_id,
        failed_run_attempt=failed_run_attempt,
        failed_run_url=failed_run_url,
        failed_checks=failed_checks,
        failed_tests=failed_tests_tuple,
        gate_stop=gate_stop,
        gate_stop_known=gate_stop_known,
        owner=owner,
        fingerprint=fingerprint,
        notes=tuple(notes),
    )


def _span_lines(report: BlockerReport) -> list[str]:
    lines = []
    for commit in report.span[:MAX_LISTED_COMMITS]:
        pr = f" PR #{commit.pr}" if commit.pr else ""
        status = commit.status if commit.conclusion == "" else f"{commit.status}/{commit.conclusion}"
        if commit.status == "pending" and commit.conclusion == "":
            status = "pending/missing"
        suffix = f" — {commit.note}" if commit.note else ""
        lines.append(f"  - `{short(commit.sha)}`{pr}: {status}{suffix}")
    if len(report.span) > MAX_LISTED_COMMITS:
        lines.append(f"  - … {len(report.span) - MAX_LISTED_COMMITS} more commit(s) in the span.")
    return lines


def render_markdown(report: BlockerReport, *, include_marker: bool = True) -> str:
    repo_base = f"{report.server_url.rstrip('/')}/{report.repo}/blob/main"
    descendant_url = f"{repo_base}/{DOCS_DESCENDANT}"
    descendant_workflow_url = f"{repo_base}/{DESCENDANT_WORKFLOW}"
    runbook_url = f"{repo_base}/{RUNBOOK}"
    if report.state == "clear":
        heading = "Hosted deploy is not blocked by main CI"
    elif report.state == "pending_ci":
        heading = "Hosted deploy is waiting on pending CI"
    else:
        heading = "Hosted deploy blocked: main CI failure"
    lines = [f"## {heading}", ""]
    if include_marker:
        lines.append(f"<!-- deploy-blocker:{report.fingerprint} -->")
        lines.append("")
    if report.owner:
        if report.state in FAILED_STATES:
            lines.append(
                f"@{report.owner} the hosted deploy is blocked; please inspect the exact blocker below."
            )
        elif report.state == "pending_ci":
            lines.append(f"@{report.owner} the hosted deploy is waiting on pending CI; no failure yet.")
        else:
            lines.append(f"@{report.owner} main CI is not blocking the hosted deploy right now.")
        lines.append("")

    deployed = f"`{report.production_sha}`" if report.production_sha else "unknown"
    lines.append(f"- **Last verified deployed SHA/version:** {deployed} (version `{report.production_version}`)")
    if report.baseline_note:
        lines.append(f"  - Baseline note: {report.baseline_note}")
    lines.append(f"- **Candidate SHA:** `{report.candidate_sha}`")
    lines.append(f"- **Span:** {report.span_note}")

    if report.state == "failed_current_candidate":
        lines.append(
            f"- **State:** Failed current candidate — the candidate's own push CI failed on `{report.first_blocking_sha}`."
        )
    elif report.state == "failed_ancestor":
        lines.append(
            "- **State:** Failed ancestor — the candidate is not the first failing commit; an earlier merge in "
            f"the hosted gate's production..candidate span failed on `{report.first_blocking_sha}`."
        )
    elif report.state == "pending_ci":
        where = "the candidate itself" if report.pending_sha == report.candidate_sha else "an ancestor"
        lines.append(
            f"- **State:** Pending CI — {where} (`{report.pending_sha}`) has not finished yet; this is not a failure."
        )
    else:
        lines.append("- **State:** Clear — no failed or pending CI in the hosted gate's current span.")

    if report.state in FAILED_STATES:
        pr = f" (PR #{report.first_blocking_pr})" if report.first_blocking_pr else ""
        lines.append(
            f"- **First blocking SHA/PR:** `{report.first_blocking_sha}`{pr}"
            + (f" — {report.first_blocking_subject}" if report.first_blocking_subject else "")
        )
        if report.failed_checks:
            lines.append("- **Failed check/test:**")
            for check in report.failed_checks:
                lines.append(f"  - `{check.job}`")
                for test in check.tests:
                    lines.append(f"    - `{test}`")
        elif report.failed_tests:
            lines.append("- **Failed test(s):**")
            for test in report.failed_tests:
                lines.append(f"  - `{test}`")
        else:
            lines.append("- **Failed check/test:** see the linked CI run (no failed job details were available).")
        if report.failed_run_url:
            attempt = f" attempt {report.failed_run_attempt}" if report.failed_run_attempt else ""
            lines.append(
                f"- **Direct run link:** [CI run {report.failed_run_id}{attempt}]({report.failed_run_url})"
            )
        lines.append(f"- **Gate stop:** {report.gate_stop}")
    elif report.state == "pending_ci":
        pr = f" (PR #{report.pending_pr})" if report.pending_pr else ""
        lines.append(f"- **Pending CI SHA/PR:** `{report.pending_sha}`{pr} (status `{report.pending_status}`)")
        if report.pending_run_url:
            lines.append(f"- **CI run link:** [pending CI run]({report.pending_run_url})")
        lines.append(f"- **Gate stop:** {report.gate_stop}")
    if report.span:
        lines.append("- **Span commits (oldest first):**")
        lines.extend(_span_lines(report))
    for note in report.notes:
        lines.append(f"- **Note:** {note}")

    lines.append("")
    if report.state in FAILED_STATES:
        lines.extend(
            [
                "### Next step",
                "",
                "1. **Inspect first:** open the failed check/test and the direct CI run link above. Do not act on "
                "the summary alone.",
                "2. **Retry only a demonstrated transient failure:** use the normal CI retry only when the log shows "
                "a transient runner, network, or flaky-test failure. A real regression will fail again.",
                "3. **Real regression already fixed in a descendant:** follow the documented reviewed "
                f"descendant-evidence path in [Descendant verification]({descendant_url}) using the "
                f"[Descendant verification workflow]({descendant_workflow_url}). That path is verification evidence "
                "only; it does not rerun, merge, exempt, or deploy automatically.",
                "",
                f"Release owner runbook: [Hosted release owner]({runbook_url}).",
            ]
        )
    elif report.state == "pending_ci":
        lines.extend(
            [
                "### Next step",
                "",
                "**Wait:** CI is queued or running, not failed. Do not retry it as a failure. The hosted deploy "
                "resumes when the pending CI run finishes; if it fails, this report names the failure and the "
                f"reviewed descendant-evidence path in [Descendant verification]({descendant_url}).",
                "",
                f"Release owner runbook: [Hosted release owner]({runbook_url}).",
            ]
        )
    else:
        lines.extend(
            [
                "### Next step",
                "",
                "No action is needed for hosted deploy blocking right now.",
                "",
                f"Release owner runbook: [Hosted release owner]({runbook_url}).",
            ]
        )
    lines.extend(
        [
            "",
            "_Diagnostics only: this report never reruns CI, merges, deploys, exempts a blocker, or changes the "
            "hosted deploy gate._",
        ]
    )
    return "\n".join(lines).strip() + "\n"


def blocker_marker(report: BlockerReport) -> str:
    return f"<!-- deploy-blocker:{report.fingerprint} -->"


def publish_report(
    repo: str,
    report: BlockerReport,
    markdown: str,
    *,
    list_issues_fn: Callable[[str], list[dict]],
    create_issue_fn: Callable[[str, str, str], int | None],
) -> PublishResult:
    """Publish one GitHub issue for a failed blocker, deduplicated by fingerprint."""
    marker = blocker_marker(report)
    for issue in list_issues_fn(repo):
        if not isinstance(issue, dict) or "pull_request" in issue:
            continue
        title = str(issue.get("title") or "")
        body = str(issue.get("body") or "")
        if title.startswith(TITLE_PREFIX) and marker in body:
            number = issue.get("number")
            return PublishResult("deduplicated", number if isinstance(number, int) else None, report.fingerprint)
    pr = f" (PR #{report.first_blocking_pr})" if report.first_blocking_pr else ""
    title = f"{TITLE_PREFIX}: main CI failed on {short(report.first_blocking_sha)}{pr}"
    issue_number = create_issue_fn(repo, title, markdown)
    return PublishResult("created", issue_number, report.fingerprint)


def parse_failed_checks_from_routes(
    repo: str,
    run: dict,
    *,
    api_fn: Callable[[str], object],
    log_fn: Callable[[int], str],
) -> tuple[FailedCheck, ...]:
    """Read the exact-attempt failed jobs and failed test names from a CI run."""
    run_id, attempt, _, _ = _run_identity(run)
    if not run_id:
        raise ValueError("Failed CI run has no run ID.")
    attempt = attempt or 1
    jobs: list[dict] = []
    page = 1
    while True:
        payload = api_fn(
            f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}"
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ValueError("Invalid CI jobs response.")
        jobs.extend(item for item in payload["jobs"] if isinstance(item, dict))
        total = payload.get("total_count")
        if not isinstance(total, int) or len(jobs) >= total or not payload["jobs"]:
            break
        page += 1
        if page > 10:
            raise ValueError("CI jobs pagination exceeded its bound.")
    failed = [
        job
        for job in jobs
        if job.get("status") != "completed" or job.get("conclusion") not in ("success", "skipped")
    ]
    specifics = [job for job in failed if job.get("name") != "CI"]
    if specifics:
        failed = specifics
    checks: list[FailedCheck] = []
    for job in failed[:10]:
        name = str(job.get("name") or "unknown check")
        job_id = job.get("id")
        tests: tuple[str, ...] = ()
        if isinstance(job_id, int):
            try:
                tests = parse_failed_tests(log_fn(job_id))
            except (ValueError, OSError, subprocess.SubprocessError):
                tests = ()
        checks.append(FailedCheck(name, tests))
    return tuple(checks)


def default_git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()


def default_api_json(path: str):
    raw = recovery_evidence.read_command(
        ["gh", "api", "--method", "GET", path], limit=MAX_JSON
    )
    return json.loads(raw)


def default_job_log(repo: str, job_id: int) -> str:
    raw = recovery_evidence.read_command(
        ["gh", "api", "--method", "GET", f"repos/{repo}/actions/jobs/{job_id}/logs"],
        limit=MAX_LOG,
    )
    return raw.decode("utf-8", errors="replace")


def default_deploy_stop(repo: str, candidate: str, *, api_fn) -> str | None:
    runs_payload = api_fn(
        f"repos/{repo}/actions/workflows/deploy-hosted.yml/runs?head_sha={candidate}&per_page=1"
    )
    if not isinstance(runs_payload, dict) or not runs_payload.get("workflow_runs"):
        return None
    run = runs_payload["workflow_runs"][0]
    run_id = run.get("id")
    attempt = run.get("run_attempt") or 1
    if not isinstance(run_id, int):
        return None
    jobs_payload = api_fn(
        f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
    )
    if not isinstance(jobs_payload, dict):
        return None
    for job in jobs_payload.get("jobs") or []:
        if isinstance(job, dict) and job.get("name") == "Migrate and deploy":
            return describe_stop_point(
                job.get("steps") or [], job_conclusion=str(job.get("conclusion") or "")
            )
    return None


def default_list_issues(repo: str) -> list[dict]:
    issues: list[dict] = []
    for page in range(1, 6):
        payload = default_api_json(
            f"repos/{repo}/issues?state=open&per_page=100&page={page}"
        )
        if not isinstance(payload, list):
            raise ValueError("Invalid open issues response.")
        issues.extend(item for item in payload if isinstance(item, dict))
        if len(payload) < 100:
            break
    return issues


def default_create_issue(repo: str, title: str, body: str) -> int | None:
    process = subprocess.run(
        [
            "gh",
            "api",
            "--method",
            "POST",
            f"repos/{repo}/issues",
            "--input",
            "-",
        ],
        input=json.dumps({"title": title, "body": body}),
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    payload = json.loads(process.stdout)
    number = payload.get("number")
    return number if isinstance(number, int) else None


def _load_wait_gate():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "wait_for_tested_code_diagnostics",
        Path(__file__).resolve().parent / "wait-for-tested-code.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load wait-for-tested-code.py.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _default_supersede_fn(repo: str) -> Callable[[str, list[str], str | None, str], tuple[str, str]]:
    gate = _load_wait_gate()

    def fetch(path: str):
        return default_api_json(f"repos/{repo}/{path}")

    def show_git(*args: str) -> str:
        return default_git(*args)

    def supersede(sha: str, all_checked: list[str], production: str | None, head: str):
        return gate.verify_later_ci_supersedes_failure(
            repo,
            sha,
            all_checked,
            production,
            head,
            fetch=fetch,
            git_fn=show_git,
        )

    return supersede


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--health-url", default=os.environ.get("HEALTH_URL", ""))
    parser.add_argument("--owner", default=os.environ.get("OWNER", ""))
    parser.add_argument("--server-url", default=os.environ.get("GITHUB_SERVER_URL", "https://github.com"))
    parser.add_argument("--markdown-out", default="")
    parser.add_argument(
        "--publish-issue",
        action="store_true",
        help="Create one deduplicated GitHub issue for a failed blocker.",
    )
    args = parser.parse_args()
    if not args.repo:
        parser.error("--repo or GITHUB_REPOSITORY is required")

    repo = args.repo
    api_json = default_api_json

    def ci_run_fn(_repo: str, sha: str):
        return deploy_span.latest_push_ci_run(repo, sha, api_fn=api_json)

    def failed_checks_fn(_repo: str, run: dict):
        return parse_failed_checks_from_routes(
            repo,
            run,
            api_fn=api_json,
            log_fn=lambda job_id: default_job_log(repo, job_id),
        )

    report = analyze(
        repo,
        head=args.head,
        health_url=args.health_url,
        owner=args.owner,
        server_url=args.server_url,
        git_fn=default_git,
        show_git_fn=default_git,
        production_fn=lambda r: deploy_span.production_commit(r, api_fn=api_json),
        live_version_fn=lambda url: gate_live_version(url),
        ci_run_fn=ci_run_fn,
        supersede_fn=_default_supersede_fn(repo),
        failed_checks_fn=failed_checks_fn,
        deploy_stop_fn=lambda candidate: default_deploy_stop(repo, candidate, api_fn=api_json),
    )
    markdown = render_markdown(report)
    publish_result: PublishResult | None = None
    if args.publish_issue and report.state in FAILED_STATES:
        publish_result = publish_report(
            repo,
            report,
            markdown,
            list_issues_fn=default_list_issues,
            create_issue_fn=default_create_issue,
        )
        if publish_result.action == "deduplicated":
            print(
                f"Blocker {report.fingerprint} is already summarized in open issue "
                f"#{publish_result.issue_number}; no duplicate summary created."
            )
        else:
            print(
                f"Created hosted deploy blocker summary issue #{publish_result.issue_number} "
                f"(fingerprint {report.fingerprint})."
            )
    if args.markdown_out:
        Path(args.markdown_out).write_text(markdown, encoding="utf-8")
    print(markdown, end="")
    return 0


def gate_live_version(url: str) -> str:
    gate = _load_wait_gate()
    return gate.live_health_version(url)


if __name__ == "__main__":
    sys.exit(main())
