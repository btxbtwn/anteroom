#!/usr/bin/env python3
"""Merge-quality outer loop: track real post-merge outcomes over a lookback window.

Measures empirical quality signals on ``main`` so regressions can be turned into
automated tests and pre-PR review rules without requiring manual code review:

* merged changes (excluding automated ``Release Anteroom`` version commits);
* reverts (and reverts per 1,000 merged changes);
* fix-forward / regression-recovery merges (including ``fix-main`` PRs);
* failed ``CI`` push runs on ``main``;
* failed ``Deploy hosted`` runs on ``main``;
* ``production-hold`` issues opened in the window;
* hotspot areas where regressions clustered.

Strictly read-only: never approves, merges, reverts, edits, or opens issues.
Every external ``git`` / ``gh`` call is bounded by a timeout and page cap.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_REPO = "btxbtwn/anteroom"
DEFAULT_DAYS = 7
DEFAULT_TIMEOUT_SECONDS = 30
MAX_API_PAGES = 5
PER_PAGE = 100

RELEASE_COMMIT_RE = re.compile(r"^Release Anteroom\b")
MERGE_PR_RE = re.compile(r"^Merge pull request #(\d+)\b")
SUBJECT_PR_RE = re.compile(r"\(#(\d+)\)\s*$")
REVERT_PATTERNS = (
    re.compile(r'^Revert\s+"', re.IGNORECASE),
    re.compile(r"^Merge pull request #\d+ from [^/\s]+/revert[-/]", re.IGNORECASE),
    re.compile(r"^revert(?:\([^)]+\))?:\s", re.IGNORECASE),
    re.compile(r"\bThis reverts commit [0-9a-f]{7,40}\b", re.IGNORECASE),
    re.compile(r"\bReverts\s+[a-z0-9_.-]+/[a-z0-9_.-]+#\d+\b", re.IGNORECASE),
)
FIX_FORWARD_PATTERNS = (
    re.compile(r"\bfix[- ]forward\b", re.IGNORECASE),
    re.compile(r"\bhotfix\b", re.IGNORECASE),
    re.compile(r"\bfix(?:es|ed|ing)?\s+(?:a\s+)?regression\b", re.IGNORECASE),
    re.compile(r"\bbroken\s+main\b", re.IGNORECASE),
    re.compile(r"\bfix(?:es|ed|ing)?\s+main\s+ci\b", re.IGNORECASE),
    re.compile(r"\bfollow[- ]up\s+fix\b", re.IGNORECASE),
    re.compile(r"\brestore\s+(?:broken|red)\s+(?:main|ci|deploy)\b", re.IGNORECASE),
    re.compile(r"\bafter\s+#\d+\b", re.IGNORECASE),
)

AREA_RULES: tuple[tuple[str, str], ...] = (
    ("anteroom/server/anteroom/migrations/", "Database migrations"),
    ("anteroom/server/anteroom/services/", "Backend services"),
    ("anteroom/server/anteroom/routes/", "Backend routes"),
    ("anteroom/server/tests/", "Backend tests"),
    ("anteroom/server/", "Backend"),
    ("anteroom/src/", "Web UI"),
    ("anteroom/public/", "Web UI"),
    ("anteroom/e2e/", "Browser E2E tests"),
    ("anteroom/hosted-e2e/", "Browser E2E tests"),
    ("anteroom-extension/", "Chrome extension"),
    ("anteroom-ios/", "iPhone app"),
    ("deploy/fly/", "Hosted deploy (Fly.io)"),
    ("webhook-relay/", "Webhook relay"),
    (".github/", "CI & workflows"),
    ("skills/", "Listing skills"),
    ("docs/", "Docs"),
)

AREA_PROMOTION_TARGETS: dict[str, tuple[str, str]] = {
    "Database migrations": (
        "anteroom/server/tests/test_schema_migrations.py",
        "Add a dual-dialect (SQLite + Postgres) migration regression test and verify single-head Alembic history.",
    ),
    "Backend services": (
        "anteroom/server/tests/test_repo_invariants.py",
        "Promote the recurring failure mode into a deterministic invariant test or TLA+ model under docs/formal/.",
    ),
    "Backend routes": (
        "anteroom/server/tests/test_repo_invariants.py",
        "Add a route contract / async-session / seller-isolation invariant test covering the failing endpoint.",
    ),
    "Web UI": (
        "anteroom/scripts/capture-evidence.mjs",
        "Capture desktop + phone sandbox evidence and add a Playwright or check-design.py guard for the UI regression.",
    ),
    "Browser E2E tests": (
        "anteroom/e2e/",
        "Stabilize the selector or fixture and verify under concurrent browser shards.",
    ),
    "Chrome extension": (
        "anteroom-extension/tests/",
        "Add a unit or form-sweep regression test and keep extension tsc green.",
    ),
    "Hosted deploy (Fly.io)": (
        ".github/scripts/deploy-gate.py",
        "Tighten pre-deploy validation or hosted-image smoke checks before rollout.",
    ),
    "CI & workflows": (
        "check.sh",
        "Mirror the CI failure locally in check.sh and add a script unit test under .github/scripts/.",
    ),
}


@dataclass(frozen=True)
class CommitRecord:
    sha: str
    committed_at: datetime
    subject: str
    body: str = ""
    files: tuple[str, ...] = ()

    @property
    def short_sha(self) -> str:
        return self.sha[:9]

    @property
    def pr_number(self) -> int | None:
        return extract_pr_number(self.subject, self.body)


@dataclass(frozen=True)
class WorkflowRunRecord:
    run_id: int
    workflow: str
    conclusion: str
    created_at: datetime
    head_sha: str
    title: str
    html_url: str


@dataclass(frozen=True)
class IssueRecord:
    number: int
    title: str
    state: str
    created_at: datetime
    html_url: str
    labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class OutcomeReport:
    repo: str
    window_start: datetime
    window_end: datetime
    days: int
    verdict: str
    verdict_reason: str
    merged_changes: int
    release_commits: int
    reverts: tuple[CommitRecord, ...]
    reverts_per_1000: float
    fix_forwards: tuple[CommitRecord, ...]
    fix_forward_rate_pct: float
    main_ci_total: int
    main_ci_failures: tuple[WorkflowRunRecord, ...]
    main_ci_failure_rate_pct: float
    deploy_total: int
    deploy_failures: tuple[WorkflowRunRecord, ...]
    production_holds: tuple[IssueRecord, ...]
    hotspots: tuple[tuple[str, int], ...]
    incident_manifests: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    truncated_sources: tuple[str, ...] = ()


def parse_iso_datetime(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def extract_pr_number(subject: str, body: str = "") -> int | None:
    for pattern in (MERGE_PR_RE, SUBJECT_PR_RE):
        match = pattern.search(subject.strip())
        if match:
            return int(match.group(1))
    first_line = body.strip().splitlines()[0] if body.strip() else ""
    match = SUBJECT_PR_RE.search(first_line)
    return int(match.group(1)) if match else None


def is_release_commit(subject: str) -> bool:
    return bool(RELEASE_COMMIT_RE.search(subject.strip()))


def is_revert_commit(subject: str, body: str = "") -> bool:
    combined = f"{subject.strip()}\n{body.strip()}"
    if any(pattern.search(subject.strip()) for pattern in REVERT_PATTERNS[:3]):
        return True
    return any(pattern.search(combined) for pattern in REVERT_PATTERNS[3:])


def is_fix_forward_commit(
    subject: str,
    body: str = "",
    *,
    pr_number: int | None = None,
    fix_main_prs: set[int] | frozenset[int] = frozenset(),
) -> bool:
    if pr_number is not None and pr_number in fix_main_prs:
        return True
    if is_revert_commit(subject, body):
        return False
    combined = f"{subject.strip()}\n{body.strip()}"
    return any(pattern.search(combined) for pattern in FIX_FORWARD_PATTERNS)


def classify_area(path: str) -> str:
    normalized = path.removeprefix("./").lstrip("/")
    for prefix, label in AREA_RULES:
        if normalized.startswith(prefix):
            return label
    return "Other"


def commit_areas(files: tuple[str, ...]) -> set[str]:
    areas = {classify_area(path) for path in files if path and not path.startswith("changelog.d/")}
    return areas or {"Other"}


def evaluate_verdict(
    *,
    merged_changes: int,
    reverts_count: int,
    reverts_per_1000: float,
    fix_forwards_count: int,
    fix_forward_rate_pct: float,
    main_ci_failures_count: int,
    main_ci_failure_rate_pct: float,
    deploy_failures_count: int,
    production_holds_count: int,
    warnings_count: int = 0,
    github_skipped: bool = False,
) -> tuple[str, str]:
    incomplete_note = (
        f"; incomplete data ({warnings_count} GitHub API warning(s))" if warnings_count > 0 else ""
    )
    reasons: list[str] = []
    if production_holds_count > 0:
        reasons.append(f"{production_holds_count} production hold(s) opened")
    if deploy_failures_count > 0:
        reasons.append(f"{deploy_failures_count} failed hosted deploy(s)")
    if reverts_count >= 1 and reverts_per_1000 > 10.0:
        reasons.append(f"revert rate {reverts_per_1000:.1f} per 1,000 changes (> 10.0 baseline)")
    if main_ci_failures_count >= 2 and main_ci_failure_rate_pct > 10.0:
        reasons.append(f"broken main CI rate {main_ci_failure_rate_pct:.1f}% (> 10% baseline)")
    if reasons:
        return "action_needed", "; ".join(reasons) + incomplete_note

    watch_reasons: list[str] = []
    if reverts_count > 0:
        watch_reasons.append(f"{reverts_count} revert(s)")
    if main_ci_failures_count > 0:
        watch_reasons.append(f"{main_ci_failures_count} failed main push CI run(s)")
    if fix_forwards_count >= 2 and fix_forward_rate_pct > 10.0:
        watch_reasons.append(f"fix-forward rate {fix_forward_rate_pct:.1f}% (> 10%)")
    if watch_reasons:
        return "watch", "; ".join(watch_reasons) + incomplete_note

    if warnings_count > 0:
        return (
            "incomplete",
            f"Could not verify all signals ({warnings_count} GitHub API warning(s)); see Data collection warnings.",
        )

    if github_skipped:
        if merged_changes == 0:
            return "healthy", "No non-release changes merged in local git history (GitHub checks skipped)."
        return "healthy", "Zero reverts in local git history (GitHub CI, deploy, and hold checks skipped)."

    if merged_changes == 0:
        return "healthy", "No non-release changes merged in this window."
    return "healthy", "Zero reverts, zero failed main CI runs, and zero deploy holds in this window."


def build_report(
    *,
    repo: str,
    window_start: datetime,
    window_end: datetime,
    commits: list[CommitRecord],
    fix_main_prs: set[int],
    main_ci_runs: list[WorkflowRunRecord],
    deploy_runs: list[WorkflowRunRecord],
    production_holds: list[IssueRecord],
    incident_manifests: list[str] | None = None,
    warnings: list[str] | None = None,
    truncated_sources: list[str] | None = None,
    github_skipped: bool = False,
) -> OutcomeReport:
    window_commits = [c for c in commits if window_start <= c.committed_at <= window_end]
    release_commits = [c for c in window_commits if is_release_commit(c.subject)]
    non_release = [c for c in window_commits if not is_release_commit(c.subject)]

    reverts = tuple(c for c in non_release if is_revert_commit(c.subject, c.body))
    revert_shas = {c.sha for c in reverts}
    fix_forwards = tuple(
        c
        for c in non_release
        if c.sha not in revert_shas
        and is_fix_forward_commit(c.subject, c.body, pr_number=c.pr_number, fix_main_prs=fix_main_prs)
    )

    merged_changes = len(non_release)
    reverts_per_1000 = (len(reverts) / merged_changes * 1000.0) if merged_changes else 0.0
    fix_forward_rate_pct = (len(fix_forwards) / merged_changes * 100.0) if merged_changes else 0.0

    completed_main_ci = [
        r
        for r in main_ci_runs
        if window_start <= r.created_at <= window_end
        and r.conclusion not in ("", "cancelled", "skipped")
        and (not is_release_commit(r.title) or r.conclusion not in ("success", "neutral"))
    ]
    main_ci_failures = tuple(r for r in completed_main_ci if r.conclusion not in ("success", "neutral"))
    main_ci_failure_rate_pct = (
        (len(main_ci_failures) / len(completed_main_ci) * 100.0) if completed_main_ci else 0.0
    )

    completed_deploys = [
        r
        for r in deploy_runs
        if window_start <= r.created_at <= window_end
        and r.conclusion not in ("", "cancelled", "skipped")
    ]
    deploy_failures = tuple(r for r in completed_deploys if r.conclusion not in ("success", "neutral"))

    window_holds = tuple(
        issue for issue in production_holds if window_start <= issue.created_at <= window_end
    )

    commits_by_sha = {c.sha: c for c in non_release}
    regression_shas: set[str] = {c.sha for c in reverts} | {c.sha for c in fix_forwards}
    for run in main_ci_failures:
        if run.head_sha in commits_by_sha:
            regression_shas.add(run.head_sha)

    area_counts: Counter[str] = Counter()
    for sha in regression_shas:
        commit = commits_by_sha.get(sha)
        if not commit:
            continue
        for area in commit_areas(commit.files):
            area_counts[area] += 1

    hotspots = tuple(sorted(area_counts.items(), key=lambda item: (-item[1], item[0])))

    verdict, verdict_reason = evaluate_verdict(
        merged_changes=merged_changes,
        reverts_count=len(reverts),
        reverts_per_1000=reverts_per_1000,
        fix_forwards_count=len(fix_forwards),
        fix_forward_rate_pct=fix_forward_rate_pct,
        main_ci_failures_count=len(main_ci_failures),
        main_ci_failure_rate_pct=main_ci_failure_rate_pct,
        deploy_failures_count=len(deploy_failures),
        production_holds_count=len(window_holds),
        warnings_count=len(warnings or ()),
        github_skipped=github_skipped,
    )

    days = max(1, round((window_end - window_start).total_seconds() / 86400))
    return OutcomeReport(
        repo=repo,
        window_start=window_start,
        window_end=window_end,
        days=days,
        verdict=verdict,
        verdict_reason=verdict_reason,
        merged_changes=merged_changes,
        release_commits=len(release_commits),
        reverts=reverts,
        reverts_per_1000=round(reverts_per_1000, 2),
        fix_forwards=fix_forwards,
        fix_forward_rate_pct=round(fix_forward_rate_pct, 2),
        main_ci_total=len(completed_main_ci),
        main_ci_failures=main_ci_failures,
        main_ci_failure_rate_pct=round(main_ci_failure_rate_pct, 2),
        deploy_total=len(completed_deploys),
        deploy_failures=deploy_failures,
        production_holds=window_holds,
        hotspots=hotspots,
        incident_manifests=tuple(sorted(incident_manifests or ())),
        warnings=tuple(warnings or ()),
        truncated_sources=tuple(truncated_sources or ()),
    )


def build_promotion_actions(report: OutcomeReport) -> list[dict[str, Any]]:
    """Turn recurring regression hotspots and reverts into concrete mechanical-check promotion actions."""
    actions: list[dict[str, Any]] = []
    for area, count in report.hotspots:
        if count < 2:
            continue
        target, guidance = AREA_PROMOTION_TARGETS.get(
            area,
            (
                "anteroom/server/tests/test_repo_invariants.py",
                "Promote the recurring failure into a deterministic check or regression test instead of adding prose.",
            ),
        )
        actions.append(
            {
                "kind": "hotspot",
                "area": area,
                "regressions": count,
                "target": target,
                "action": guidance,
            }
        )
    if report.reverts:
        actions.append(
            {
                "kind": "revert_pattern",
                "area": "Codebase memory",
                "regressions": len(report.reverts),
                "target": "anteroom/server/tests/test_repo_invariants.py",
                "action": (
                    "Inspect what existing pattern each reverted PR copied, remove the misleading example, "
                    "and add a mechanical check so future agents cannot reintroduce it."
                ),
            }
        )
    return actions


def report_to_dict(report: OutcomeReport) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "repo": report.repo,
        "window": {
            "start": report.window_start.isoformat(),
            "end": report.window_end.isoformat(),
            "days": report.days,
        },
        "verdict": {
            "status": report.verdict,
            "reason": report.verdict_reason,
        },
        "metrics": {
            "merged_changes": report.merged_changes,
            "release_commits": report.release_commits,
            "reverts": len(report.reverts),
            "reverts_per_1000": report.reverts_per_1000,
            "fix_forwards": len(report.fix_forwards),
            "fix_forward_rate_pct": report.fix_forward_rate_pct,
            "main_ci_total": report.main_ci_total,
            "main_ci_failures": len(report.main_ci_failures),
            "main_ci_failure_rate_pct": report.main_ci_failure_rate_pct,
            "deploy_total": report.deploy_total,
            "deploy_failures": len(report.deploy_failures),
            "production_holds": len(report.production_holds),
        },
        "hotspots": [{"area": area, "regressions": count} for area, count in report.hotspots],
        "promotion_actions": build_promotion_actions(report),
        "reverts": [
            {
                "sha": c.sha,
                "pr_number": c.pr_number,
                "committed_at": c.committed_at.isoformat(),
                "subject": c.subject,
                "areas": sorted(commit_areas(c.files)),
            }
            for c in report.reverts
        ],
        "fix_forwards": [
            {
                "sha": c.sha,
                "pr_number": c.pr_number,
                "committed_at": c.committed_at.isoformat(),
                "subject": c.subject,
                "areas": sorted(commit_areas(c.files)),
            }
            for c in report.fix_forwards
        ],
        "main_ci_failures": [
            {
                "run_id": r.run_id,
                "head_sha": r.head_sha,
                "conclusion": r.conclusion,
                "created_at": r.created_at.isoformat(),
                "title": r.title,
                "html_url": r.html_url,
            }
            for r in report.main_ci_failures
        ],
        "deploy_failures": [
            {
                "run_id": r.run_id,
                "head_sha": r.head_sha,
                "conclusion": r.conclusion,
                "created_at": r.created_at.isoformat(),
                "title": r.title,
                "html_url": r.html_url,
            }
            for r in report.deploy_failures
        ],
        "production_holds": [
            {
                "number": i.number,
                "title": i.title,
                "state": i.state,
                "created_at": i.created_at.isoformat(),
                "html_url": i.html_url,
            }
            for i in report.production_holds
        ],
        "incident_manifests": list(report.incident_manifests),
        "warnings": list(report.warnings),
        "truncated_sources": list(report.truncated_sources),
    }


def group_deploy_failures(
    deploy_failures: tuple[WorkflowRunRecord, ...],
) -> list[tuple[WorkflowRunRecord, int]]:
    """Collapse repeated scheduled deploy failures on the same head_sha into one entry with a count."""
    grouped: dict[str, tuple[WorkflowRunRecord, int]] = {}
    order: list[str] = []
    for run in deploy_failures:
        key = run.head_sha or str(run.run_id)
        if key not in grouped:
            grouped[key] = (run, 1)
            order.append(key)
        else:
            latest, count = grouped[key]
            grouped[key] = (latest if latest.created_at >= run.created_at else run, count + 1)
    return [grouped[key] for key in order]


def render_markdown(report: OutcomeReport) -> str:
    verdict_label = {
        "healthy": "Healthy",
        "watch": "Watch",
        "action_needed": "Action needed",
        "incomplete": "Incomplete",
    }.get(report.verdict, report.verdict)

    grouped_deploys = group_deploy_failures(report.deploy_failures)
    deploy_summary = (
        f"{len(grouped_deploys)} commit(s) ({len(report.deploy_failures)} / {report.deploy_total} runs)"
        if report.deploy_failures
        else f"0 / {report.deploy_total} runs"
    )

    lines = [
        f"# Merge quality outer loop ({report.days}d)",
        "",
        f"**Window:** {report.window_start.strftime('%Y-%m-%d')} to {report.window_end.strftime('%Y-%m-%d')} UTC (`{report.repo}`)",
        f"**Status:** **{verdict_label}** — {report.verdict_reason}",
        "",
        "## Outcome summary",
        "",
        "| Signal | Value |",
        "| --- | --- |",
        f"| Merged changes (excluding release commits) | {report.merged_changes} |",
        f"| Reverts | {len(report.reverts)} ({report.reverts_per_1000:.1f} per 1,000 changes) |",
        f"| Fix-forward / regression fixes | {len(report.fix_forwards)} ({report.fix_forward_rate_pct:.1f}%) |",
        f"| Broken `main` push CI runs | {len(report.main_ci_failures)} / {report.main_ci_total} ({report.main_ci_failure_rate_pct:.1f}%) |",
        f"| Failed `Deploy hosted` | {deploy_summary} |",
        f"| `production-hold` issues opened | {len(report.production_holds)} |",
        "",
    ]

    if report.hotspots:
        lines.extend([
            "## Where regressions clustered",
            "",
            "| Area | Regressions |",
            "| --- | --- |",
        ])
        for area, count in report.hotspots:
            lines.append(f"| {area} | {count} |")
        lines.append("")

    if (
        report.reverts
        or report.fix_forwards
        or report.main_ci_failures
        or report.deploy_failures
        or report.production_holds
    ):
        lines.extend([
            "## Regressions to feed back into tests and review rules",
            "",
        ])
        for c in report.reverts:
            ref = f"#{c.pr_number}" if c.pr_number else f"`{c.short_sha}`"
            areas = ", ".join(sorted(commit_areas(c.files)))
            lines.append(f"- **Revert** ({ref}, {areas}): {c.subject}")
        for c in report.fix_forwards:
            ref = f"#{c.pr_number}" if c.pr_number else f"`{c.short_sha}`"
            areas = ", ".join(sorted(commit_areas(c.files)))
            lines.append(f"- **Fix-forward** ({ref}, {areas}): {c.subject}")
        for r in report.main_ci_failures:
            lines.append(
                f"- **Broken `main` CI** ([run {r.run_id}]({r.html_url}), `{r.head_sha[:9]}`): {r.title}"
            )
        for r, count in grouped_deploys:
            suffix = f", {count} runs" if count > 1 else ""
            lines.append(
                f"- **Failed hosted deploy** ([run {r.run_id}]({r.html_url}), `{r.head_sha[:9]}`{suffix}): {r.title}"
            )
        for issue in report.production_holds:
            lines.append(
                f"- **Production hold** ([#{issue.number}]({issue.html_url}), {issue.state}): {issue.title}"
            )
        lines.extend([
            "",
            "Next step for agents: for each recurring item above, promote it into a mechanical guard (regression test, `scripts/verify_change.py` trigger, or `capture-evidence.mjs` flow per `scripts/agent-skills/verify/SKILL.md`) or tighten the pre-PR review checklist in `AGENTS.md`.",
            "",
        ])
    else:
        lines.extend([
            "## Regressions to feed back into tests and review rules",
            "",
            "None in this window.",
            "",
        ])

    promotion_actions = build_promotion_actions(report)
    if promotion_actions:
        lines.extend([
            "## Suggested mechanical checks to promote",
            "",
        ])
        for item in promotion_actions:
            lines.append(
                f"- **{item['area']}** ({item['regressions']}x) -> `{item['target']}`: {item['action']}"
            )
        lines.append("")

    if report.incident_manifests:
        lines.append(
            f"_Recorded incident manifests in `.github/recovery/`: {len(report.incident_manifests)} "
            f"(latest: `{report.incident_manifests[-1]}`)._"
        )
        lines.append("")

    if report.truncated_sources:
        lines.append(
            f"> Note: bounded API pagination reached on: {', '.join(report.truncated_sources)}. "
            "Counts for those sources may be lower bounds."
        )
        lines.append("")

    if report.warnings:
        lines.append("## Data collection warnings")
        lines.append("")
        for warning in report.warnings:
            lines.append(f"- {warning}")
        lines.append("")

    return "\n".join(lines)


def _run_cmd(cmd: list[str], *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> str:
    result = subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return result.stdout


def parse_git_log(raw: str) -> list[CommitRecord]:
    """Parse ``git log --first-parent --name-only`` output delimited by ASCII record separators."""
    records: list[CommitRecord] = []
    for entry in raw.split("\x1e"):
        entry = entry.strip()
        if not entry:
            continue
        header, _, files_block = entry.partition("\x1d")
        parts = header.split("\x1f")
        if len(parts) < 4:
            continue
        sha, committed_iso, subject, body = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
        files = tuple(line.strip() for line in files_block.splitlines() if line.strip())
        records.append(
            CommitRecord(
                sha=sha,
                committed_at=parse_iso_datetime(committed_iso),
                subject=subject,
                body=body,
                files=files,
            )
        )
    return records


def load_git_commits(ref: str, since: datetime, *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> list[CommitRecord]:
    fmt = "%x1e%H%x1f%cI%x1f%s%x1f%b%x1d"
    raw = _run_cmd(
        [
            "git",
            "log",
            "--first-parent",
            f"--since={since.isoformat()}",
            f"--pretty=format:{fmt}",
            "--name-only",
            ref,
        ],
        timeout=timeout,
    )
    return parse_git_log(raw)


def _gh_api_paginated(
    endpoint: str,
    *,
    items_key: str | None = None,
    stop_before: datetime | None = None,
    max_pages: int = MAX_API_PAGES,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[dict[str, Any]], bool]:
    collected: list[dict[str, Any]] = []
    truncated = False
    for page in range(1, max_pages + 1):
        sep = "&" if "?" in endpoint else "?"
        url = f"{endpoint}{sep}per_page={PER_PAGE}&page={page}"
        raw = _run_cmd(["gh", "api", url], timeout=timeout)
        payload = json.loads(raw)
        items = payload.get(items_key, []) if items_key else payload
        if not isinstance(items, list):
            break
        collected.extend(items)
        if stop_before is not None and items:
            last_created = items[-1].get("created_at")
            if last_created and parse_iso_datetime(str(last_created)) < stop_before:
                break
        if len(items) < PER_PAGE:
            break
        if page == max_pages:
            truncated = True
    return collected, truncated


def workflow_run_page_cap(days: int) -> int:
    """Scale bounded workflow-run pagination with the lookback window (48+ deploy runs/day)."""
    return max(MAX_API_PAGES, min(25, (days * 80 + PER_PAGE - 1) // PER_PAGE))


def load_workflow_runs(
    repo: str,
    workflow_file: str,
    *,
    event: str | None = None,
    branch: str = "main",
    since: datetime,
    max_pages: int = MAX_API_PAGES,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[WorkflowRunRecord], bool]:
    params: dict[str, str] = {"branch": branch}
    if event:
        params["event"] = event
    query = urllib.parse.urlencode(params)
    endpoint = f"repos/{repo}/actions/workflows/{workflow_file}/runs?{query}"
    rows, truncated = _gh_api_paginated(
        endpoint, items_key="workflow_runs", stop_before=since, max_pages=max_pages, timeout=timeout
    )
    runs: list[WorkflowRunRecord] = []
    for row in rows:
        created_raw = row.get("created_at")
        if not created_raw:
            continue
        created_at = parse_iso_datetime(created_raw)
        if created_at < since:
            # GitHub returns workflow runs newest-first; once older than window we have everything.
            truncated = False
            break
        runs.append(
            WorkflowRunRecord(
                run_id=int(row["id"]),
                workflow=workflow_file,
                conclusion=(row.get("conclusion") or "").lower(),
                created_at=created_at,
                head_sha=str(row.get("head_sha") or ""),
                title=str(row.get("display_title") or row.get("name") or ""),
                html_url=str(row.get("html_url") or ""),
            )
        )
    return runs, truncated


def load_labeled_issues(
    repo: str,
    label: str,
    *,
    since: datetime,
    include_prs: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[IssueRecord], bool]:
    query = urllib.parse.urlencode(
        {
            "labels": label,
            "state": "all",
            "sort": "created",
            "direction": "desc",
        }
    )
    endpoint = f"repos/{repo}/issues?{query}"
    rows, truncated = _gh_api_paginated(
        endpoint, items_key=None, stop_before=since, timeout=timeout
    )
    records: list[IssueRecord] = []
    for row in rows:
        is_pr = "pull_request" in row
        if not include_prs and is_pr:
            continue
        created_raw = row.get("created_at")
        if not created_raw:
            continue
        created_at = parse_iso_datetime(created_raw)
        if created_at < since:
            truncated = False
            break
        labels = tuple(
            str(item.get("name") or "") for item in (row.get("labels") or []) if isinstance(item, dict)
        )
        records.append(
            IssueRecord(
                number=int(row["number"]),
                title=str(row.get("title") or ""),
                state=str(row.get("state") or ""),
                created_at=created_at,
                html_url=str(row.get("html_url") or ""),
                labels=labels,
            )
        )
    return records, truncated


def discover_incident_manifests(repo_root: Path) -> list[str]:
    recovery_dir = repo_root / ".github" / "recovery"
    if not recovery_dir.is_dir():
        return []
    return sorted(p.name for p in recovery_dir.glob("incident-*.json") if p.is_file())


def collect_report(
    *,
    repo: str,
    days: int,
    git_ref: str,
    repo_root: Path,
    now: datetime | None = None,
    skip_github: bool = False,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> OutcomeReport:
    window_end = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    window_start = window_end - timedelta(days=days)
    warnings: list[str] = []
    truncated_sources: list[str] = []

    commits = load_git_commits(git_ref, window_start, timeout=timeout)
    fix_main_prs: set[int] = set()
    main_ci_runs: list[WorkflowRunRecord] = []
    deploy_runs: list[WorkflowRunRecord] = []
    production_holds: list[IssueRecord] = []

    if not skip_github:
        run_pages = workflow_run_page_cap(days)
        try:
            main_ci_runs, ci_trunc = load_workflow_runs(
                repo,
                "ci.yml",
                event="push",
                branch="main",
                since=window_start,
                max_pages=run_pages,
                timeout=timeout,
            )
            if ci_trunc:
                truncated_sources.append("ci.yml push runs")
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            warnings.append(f"Could not read main push CI runs: {exc}")

        try:
            deploy_runs, deploy_trunc = load_workflow_runs(
                repo,
                "deploy-hosted.yml",
                event=None,
                branch="main",
                since=window_start,
                max_pages=run_pages,
                timeout=timeout,
            )
            if deploy_trunc:
                truncated_sources.append("deploy-hosted.yml runs")
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            warnings.append(f"Could not read Deploy hosted runs: {exc}")

        try:
            production_holds, hold_trunc = load_labeled_issues(
                repo, "production-hold", since=window_start, include_prs=False, timeout=timeout
            )
            if hold_trunc:
                truncated_sources.append("production-hold issues")
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            warnings.append(f"Could not read production-hold issues: {exc}")

        try:
            fix_main_items, fix_trunc = load_labeled_issues(
                repo, "fix-main", since=window_start, include_prs=True, timeout=timeout
            )
            fix_main_prs = {item.number for item in fix_main_items}
            if fix_trunc:
                truncated_sources.append("fix-main PRs")
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            warnings.append(f"Could not read fix-main PRs: {exc}")

    return build_report(
        repo=repo,
        window_start=window_start,
        window_end=window_end,
        commits=commits,
        fix_main_prs=fix_main_prs,
        main_ci_runs=main_ci_runs,
        deploy_runs=deploy_runs,
        production_holds=production_holds,
        incident_manifests=discover_incident_manifests(repo_root),
        warnings=warnings,
        truncated_sources=truncated_sources,
        github_skipped=skip_github,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repository (owner/name)")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help="Lookback window in days (default: 7)")
    parser.add_argument("--git-ref", default="origin/main", help="Git ref to scan (default: origin/main)")
    parser.add_argument("--skip-github", action="store_true", help="Read local git history only (no gh api calls)")
    parser.add_argument("--json-out", type=Path, help="Optional path to write the structured JSON report")
    parser.add_argument("--markdown-out", type=Path, help="Optional path to write the Markdown report")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS, help="Per-command timeout in seconds")
    args = parser.parse_args(argv)

    if args.days < 1 or args.days > 366:
        parser.error("--days must be between 1 and 366")

    repo_root = Path(__file__).resolve().parents[2]
    report = collect_report(
        repo=args.repo,
        days=args.days,
        git_ref=args.git_ref,
        repo_root=repo_root,
        skip_github=args.skip_github,
        timeout=args.timeout,
    )
    markdown = render_markdown(report)
    if args.markdown_out:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(markdown, encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report_to_dict(report), indent=2) + "\n", encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
