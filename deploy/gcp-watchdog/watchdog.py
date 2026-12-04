#!/usr/bin/env python3
"""External hosted health watchdog for Anteroom (#2373).

Runs outside Fly.io (e.g. as a GCP Cloud Run Job triggered every 5 minutes by
Cloud Scheduler). Strictly read-only against production: it only reads Fly's
Machines list and public ``/api/health`` + ``/api/ready`` endpoints, never
changes capacity, never restarts Machines, and never touches seller data.

Notifications:
- ``act_now`` signals (OOM kill, unexpected exit, failing health check or
  stopped Machine for >= 2 min, or ``/api/health`` / ``/api/ready`` failing for
  >= 2 min) send an operator email via Resend AND open/update a deduplicated
  GitHub issue.
- ``watch`` signals open/update deduplicated GitHub issues (capped at 3 new
  watch issues per run).
- Daily proof that alerts arrive: if no Resend alert email succeeded in the
  last 24 hours, sends a short daily heartbeat email. If Resend fails on any
  alert or heartbeat, raises ``alert_delivery_broken`` through the second route
  (GitHub issue) and exits non-zero so GCP Cloud Monitoring also alerts.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

FLY_API_BASE = "https://api.machines.dev/v1"
RESEND_API_URL = "https://api.resend.com/emails"
GITHUB_API_BASE = "https://api.github.com"
GCS_API_BASE = "https://storage.googleapis.com"
GCP_METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
)

DEFAULT_FLY_APP = "peaceful-meadowstone-6944"
DEFAULT_HEALTH_URL = "https://myanteroom.com/api/health"
DEFAULT_READY_URL = "https://myanteroom.com/api/ready"
DEFAULT_EMAIL_FROM = "alerts@myanteroom.com"
DEFAULT_OPERATOR_EMAIL = "ccanizares@myanteroom.com"
DEFAULT_GITHUB_REPO = "btxbtwn/anteroom"
DEFAULT_HEARTBEAT_INTERVAL_S = 24 * 3600
DEFAULT_STATE_OBJECT = "watchdog-state.json"

ENDPOINT_FAILING_S = 120
SNAPSHOT_WINDOW_S = 1800
MAX_SNAPSHOTS = 6
ISSUE_LABEL = "hosted-watchdog"
HTTP_TIMEOUT_S = 15.0
PROBE_TIMEOUT_S = 10.0

EXTRA_SUMMARIES = {
    "endpoint_unhealthy": "Public /api/health check is failing",
    "readiness_failing": "Public /api/ready check is failing",
    "fly_api_unreachable": "Fly Machines API could not be read",
    "alert_delivery_broken": "Operator alert email could not be delivered via Resend",
}


def _load_signal_module():
    candidates = [
        Path(__file__).resolve().parent / "hosted-health-signal.py",
        Path(__file__).resolve().parents[2] / ".github" / "scripts" / "hosted-health-signal.py",
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("hosted_health_signal", path)
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
    raise RuntimeError("hosted-health-signal.py not found")


signal = _load_signal_module()


def load_config(environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Load watchdog configuration from env vars and optional WATCHDOG_CONFIG_JSON."""
    env = dict(os.environ if environ is None else environ)
    secret_blob: dict[str, Any] = {}
    raw_json = env.get("WATCHDOG_CONFIG_JSON", "").strip()
    if raw_json:
        parsed = json.loads(raw_json)
        if not isinstance(parsed, dict):
            raise ValueError("WATCHDOG_CONFIG_JSON must be a JSON object")
        secret_blob = parsed

    def get(key: str, default: str = "") -> str:
        value = env.get(key)
        if value is not None and value.strip():
            return value.strip()
        blob_val = secret_blob.get(key)
        if isinstance(blob_val, str) and blob_val.strip():
            return blob_val.strip()
        return default

    return {
        "fly_app": get("FLY_APP", DEFAULT_FLY_APP),
        "fly_token": get("FLY_READONLY_TOKEN"),
        "resend_api_key": get("RESEND_API_KEY"),
        "email_from": get("EMAIL_FROM", DEFAULT_EMAIL_FROM),
        "operator_email": get("OPERATOR_EMAIL", DEFAULT_OPERATOR_EMAIL),
        "github_token": get("GITHUB_TOKEN"),
        "github_repo": get("GITHUB_REPO", DEFAULT_GITHUB_REPO),
        "health_url": get("HEALTH_URL", DEFAULT_HEALTH_URL),
        "ready_url": get("READY_URL", DEFAULT_READY_URL),
        "state_gcs_bucket": get("STATE_GCS_BUCKET"),
        "state_gcs_object": get("STATE_GCS_OBJECT", DEFAULT_STATE_OBJECT),
        "state_file": get("STATE_FILE"),
        "heartbeat_interval_s": int(get("HEARTBEAT_INTERVAL_S", str(DEFAULT_HEARTBEAT_INTERVAL_S))),
        "dry_run": get("DRY_RUN", "0") in {"1", "true", "yes"},
    }


def trim_machine(machine: dict[str, Any]) -> dict[str, Any]:
    """Retain only the minimal fields hosted-health-signal.py reads (no env or secrets)."""
    config = machine.get("config") or {}
    metadata = config.get("metadata") or {}
    trimmed_events: list[dict[str, Any]] = []
    for event in (machine.get("events") or [])[:50]:
        if not isinstance(event, dict):
            continue
        req = event.get("request") or {}
        trimmed_req: dict[str, Any] = {}
        if isinstance(req.get("exit_event"), dict):
            ev = req["exit_event"]
            trimmed_req["exit_event"] = {
                "exit_code": ev.get("exit_code"),
                "oom_killed": bool(ev.get("oom_killed")),
                "requested_stop": bool(ev.get("requested_stop")),
            }
        monitor = req.get("MonitorEvent")
        if isinstance(monitor, dict) and isinstance(monitor.get("exit_event"), dict):
            ev = monitor["exit_event"]
            trimmed_req["MonitorEvent"] = {
                "exit_event": {
                    "exit_code": ev.get("exit_code"),
                    "oom_killed": bool(ev.get("oom_killed")),
                    "requested_stop": bool(ev.get("requested_stop")),
                }
            }
        trimmed_events.append({
            "id": event.get("id"),
            "type": event.get("type"),
            "status": event.get("status"),
            "timestamp": event.get("timestamp"),
            **({"request": trimmed_req} if trimmed_req else {}),
        })
    trimmed_checks = [
        {"name": c.get("name"), "status": c.get("status"), "updated_at": c.get("updated_at")}
        for c in (machine.get("checks") or [])
        if isinstance(c, dict)
    ]
    return {
        "id": machine.get("id"),
        "state": machine.get("state"),
        "image_ref": {"tag": (machine.get("image_ref") or {}).get("tag")},
        "config": {
            "auto_destroy": bool(config.get("auto_destroy")),
            "metadata": {
                "fly_process_group": metadata.get("fly_process_group"),
                "fly_release_version": metadata.get("fly_release_version"),
            },
        },
        "checks": trimmed_checks,
        "events": trimmed_events,
    }


def _fly_auth_header(token: str) -> str:
    return token if token.startswith("FlyV1 ") else f"Bearer {token}"


def fetch_fly_machines(client: httpx.Client, app: str, token: str) -> list[dict[str, Any]]:
    response = client.get(
        f"{FLY_API_BASE}/apps/{quote(app, safe='')}/machines",
        headers={"Authorization": _fly_auth_header(token)},
        timeout=HTTP_TIMEOUT_S,
        follow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        raise ValueError("Fly Machines API returned unexpected payload")
    return [trim_machine(m) for m in data if isinstance(m, dict)]


def probe_endpoint(client: httpx.Client, url: str) -> tuple[bool, str]:
    """Return ``(ok, detail)`` with a safe status summary and no response body."""
    try:
        response = client.get(url, timeout=PROBE_TIMEOUT_S, follow_redirects=False)
    except httpx.HTTPError as exc:
        return False, type(exc).__name__
    if response.status_code == 200:
        return True, "200"
    return False, f"HTTP {response.status_code}"


def _gcp_access_token(client: httpx.Client) -> str:
    response = client.get(
        GCP_METADATA_TOKEN_URL,
        headers={"Metadata-Flavor": "Google"},
        timeout=5.0,
        follow_redirects=False,
    )
    response.raise_for_status()
    token = response.json().get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("GCP metadata server returned no access token")
    return token


def load_state(client: httpx.Client, cfg: dict[str, Any]) -> dict[str, Any]:
    if cfg["state_file"]:
        path = Path(cfg["state_file"])
        if not path.exists():
            return {}
        data = json.loads(path.read_text() or "{}")
        return data if isinstance(data, dict) else {}
    if cfg["state_gcs_bucket"]:
        token = _gcp_access_token(client)
        bucket = quote(cfg["state_gcs_bucket"], safe="")
        obj = quote(cfg["state_gcs_object"], safe="")
        response = client.get(
            f"{GCS_API_BASE}/storage/v1/b/{bucket}/o/{obj}",
            params={"alt": "media"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=HTTP_TIMEOUT_S,
            follow_redirects=False,
        )
        if response.status_code == 404:
            return {}
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}
    return {}


def save_state(client: httpx.Client, cfg: dict[str, Any], state: dict[str, Any]) -> None:
    payload = json.dumps(state, indent=2, sort_keys=True).encode()
    if cfg["state_file"]:
        path = Path(cfg["state_file"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return
    if cfg["state_gcs_bucket"]:
        token = _gcp_access_token(client)
        bucket = quote(cfg["state_gcs_bucket"], safe="")
        response = client.post(
            f"{GCS_API_BASE}/upload/storage/v1/b/{bucket}/o",
            params={"uploadType": "media", "name": cfg["state_gcs_object"]},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            content=payload,
            timeout=HTTP_TIMEOUT_S,
            follow_redirects=False,
        )
        response.raise_for_status()


def send_resend_email(
    client: httpx.Client,
    *,
    api_key: str,
    sender_email: str,
    operator_email: str,
    subject: str,
    body: str,
) -> None:
    if not api_key:
        raise RuntimeError("RESEND_API_KEY is not configured")
    response = client.post(
        RESEND_API_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "from": f"Anteroom Watchdog <{sender_email}>",
            "to": [operator_email],
            "subject": subject,
            "text": body,
        },
        timeout=HTTP_TIMEOUT_S,
        follow_redirects=False,
    )
    if not (200 <= response.status_code < 300):
        raise RuntimeError(f"Resend returned HTTP {response.status_code}")


def _issue_marker(fingerprint: str) -> str:
    return f"<!-- hosted-watchdog-fingerprint:{fingerprint} -->"


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _find_matching_issue(client: httpx.Client, repo: str, token: str, fingerprint: str) -> dict[str, Any] | None:
    """Find an existing watchdog issue for ``fingerprint`` (open first, else most recent closed)."""
    marker = _issue_marker(fingerprint)
    for issue_state in ("open", "closed"):
        response = client.get(
            f"{GITHUB_API_BASE}/repos/{repo}/issues",
            params={"labels": ISSUE_LABEL, "state": issue_state, "per_page": 100},
            headers=_github_headers(token),
            timeout=HTTP_TIMEOUT_S,
            follow_redirects=False,
        )
        response.raise_for_status()
        items = response.json()
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and "pull_request" not in item and marker in str(item.get("body") or ""):
                return item
    return None


def _issue_body(row: dict[str, Any], *, extra_detail: str = "") -> str:
    lines = [
        _issue_marker(row["fingerprint"]),
        "",
        f"**Signal:** `{row['fingerprint']}` (`{row['level']}`)",
        f"**Summary:** {row['summary']}",
        f"**Release:** `{row.get('release') or 'unknown'}`",
        f"**Occurrences:** {row['count']} (+{row['new']} new)",
        f"**First seen:** {row['first_at']}",
        f"**Last seen:** {row['last_at']}",
    ]
    if extra_detail:
        lines.extend(["", f"**Detail:** {extra_detail}"])
    lines.extend([
        "",
        "Reported automatically by `deploy/gcp-watchdog/watchdog.py` (read-only external watch, #2373).",
    ])
    return "\n".join(lines)


def upsert_github_issue(
    client: httpx.Client,
    *,
    repo: str,
    token: str,
    row: dict[str, Any],
    prior_release: str = "",
    extra_detail: str = "",
) -> dict[str, Any] | None:
    """Open, comment on, or reopen (only on a new release) a deduplicated GitHub issue."""
    if not token:
        return None
    existing = _find_matching_issue(client, repo, token, row["fingerprint"])
    action = row["action"]
    if existing is None:
        title = f"[Hosted Watchdog] {row['summary']} ({row['role']})"
        response = client.post(
            f"{GITHUB_API_BASE}/repos/{repo}/issues",
            headers=_github_headers(token),
            json={"title": title, "body": _issue_body(row, extra_detail=extra_detail), "labels": [ISSUE_LABEL]},
            timeout=HTTP_TIMEOUT_S,
            follow_redirects=False,
        )
        response.raise_for_status()
        return {"op": "opened", "number": response.json().get("number")}

    number = existing["number"]
    was_closed = existing.get("state") == "closed"
    new_release = bool(row.get("release") and prior_release and row["release"] != prior_release)
    should_reopen = was_closed and (action == "reopen" or new_release)
    if was_closed and not should_reopen:
        return {"op": "kept_closed", "number": number}

    if should_reopen:
        reopen = client.patch(
            f"{GITHUB_API_BASE}/repos/{repo}/issues/{number}",
            headers=_github_headers(token),
            json={"state": "open"},
            timeout=HTTP_TIMEOUT_S,
            follow_redirects=False,
        )
        reopen.raise_for_status()

    comment_lines = [
        f"Updated by hosted watchdog (`{row['level']}`):",
        f"- Release: `{row.get('release') or 'unknown'}`",
        f"- Count: {row['count']} (+{row['new']} new)",
        f"- Last seen: {row['last_at']}",
    ]
    if extra_detail:
        comment_lines.append(f"- Detail: {extra_detail}")
    comment = client.post(
        f"{GITHUB_API_BASE}/repos/{repo}/issues/{number}/comments",
        headers=_github_headers(token),
        json={"body": "\n".join(comment_lines)},
        timeout=HTTP_TIMEOUT_S,
        follow_redirects=False,
    )
    comment.raise_for_status()
    return {"op": "reopened" if was_closed else "updated", "number": number}


def _evaluate_probe_signals(
    probes: dict[str, tuple[bool, str]],
    probe_state: dict[str, dict[str, Any]],
    now: float,
    release: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    signals: list[dict[str, Any]] = []
    next_state: dict[str, dict[str, Any]] = {}
    for kind, (ok, detail) in probes.items():
        if ok:
            continue
        prior = probe_state.get(kind) or {}
        since = signal.parse_time(prior.get("failing_since")) or now
        next_state[kind] = {"failing_since": signal.iso(since), "detail": detail}
        lasting = now - since >= ENDPOINT_FAILING_S
        signals.append({
            "kind": kind,
            "role": "watchdog" if kind == "fly_api_unreachable" else "app",
            "release": release,
            "level": signal.ACT_NOW if lasting else signal.WATCH,
            "at": now,
            "detail": detail,
        })
    return signals, next_state


def _latest_release(machines: list[dict[str, Any]]) -> str:
    for m in machines:
        tag = (m.get("image_ref") or {}).get("tag")
        if isinstance(tag, str) and tag:
            return tag
    return ""


def _safe_error(exc: Exception) -> str:
    """Safe error label without tokens, URLs, or provider response bodies."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


def _render_alert_email(rows: list[dict[str, Any]], checked_at: str) -> tuple[str, str]:
    if len(rows) == 1:
        row = rows[0]
        subject = f"[Anteroom hosted] ACT NOW: {row['summary']} ({row['role']})"
    else:
        subject = f"[Anteroom hosted] ACT NOW: {len(rows)} hosted health signals"
    lines = [
        f"Checked at: {checked_at}",
        "",
    ]
    for row in rows:
        lines.extend([
            f"- {row['fingerprint']} [{row['level']} / {row['action']}]",
            f"  Summary:     {row['summary']}",
            f"  Release:     {row.get('release') or 'unknown'}",
            f"  Occurrences: {row['count']} (+{row['new']} new)",
            f"  Window:      {row['first_at']} -> {row['last_at']}",
            "",
        ])
    lines.append("Source: external GCP watchdog (deploy/gcp-watchdog/watchdog.py, #2373).")
    return subject, "\n".join(lines)


def run_once(
    client: httpx.Client,
    cfg: dict[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Run one complete external watchdog cycle and return a JSON-serializable summary."""
    ts = datetime.now(UTC).timestamp() if now is None else float(now)
    state = load_state(client, cfg)
    known: dict[str, Any] = dict(state.get("known") or {})
    raw_snapshots: list[dict[str, Any]] = list(state.get("snapshots") or [])
    probe_state: dict[str, dict[str, Any]] = dict(state.get("probes") or {})
    last_email_ok = signal.parse_time(state.get("last_email_ok_at"))

    # 1. Read-only Fly Machines snapshot.
    machines: list[dict[str, Any]] = []
    fly_ok, fly_detail = True, "ok"
    if cfg["fly_token"]:
        try:
            machines = fetch_fly_machines(client, cfg["fly_app"], cfg["fly_token"])
        except Exception as exc:  # noqa: BLE001
            fly_ok, fly_detail = False, type(exc).__name__
    else:
        fly_ok, fly_detail = False, "FLY_READONLY_TOKEN not configured"

    snapshots: list[tuple[float, list[dict[str, Any]]]] = []
    for snap in raw_snapshots:
        if not isinstance(snap, dict):
            continue
        at = signal.parse_time(snap.get("captured_at"))
        items = snap.get("machines")
        if at is not None and ts - SNAPSHOT_WINDOW_S <= at <= ts and isinstance(items, list):
            snapshots.append((at, items))
    if fly_ok:
        snapshots.append((ts, machines))
    snapshots = sorted(snapshots, key=lambda item: item[0])[-MAX_SNAPSHOTS:]

    # 2. Public health & readiness probes.
    health_ok, health_detail = probe_endpoint(client, cfg["health_url"])
    ready_ok, ready_detail = probe_endpoint(client, cfg["ready_url"])
    release = _latest_release(machines) or (
        _latest_release(snapshots[-1][1]) if snapshots else ""
    )

    probes = {
        "endpoint_unhealthy": (health_ok, health_detail),
        "readiness_failing": (ready_ok, ready_detail),
        "fly_api_unreachable": (fly_ok, fly_detail),
    }
    probe_signals, next_probe_state = _evaluate_probe_signals(probes, probe_state, ts, release)
    probe_details = {f"{s['kind']}:{s['role']}": s["detail"] for s in probe_signals}

    # 3. Evaluate all signals with hosted-health-signal.py's deduplication & cap rules.
    all_summaries = {**signal.SUMMARIES, **EXTRA_SUMMARIES}
    original_summaries = signal.SUMMARIES
    try:
        signal.SUMMARIES = all_summaries
        machine_sigs = signal.machine_signals(snapshots, ts)
        combined = machine_sigs + [
            {k: v for k, v in s.items() if k != "detail"} for s in probe_signals
        ]
        rows, next_known = signal.plan(combined, known)
    finally:
        signal.SUMMARIES = original_summaries

    acting = [r for r in rows if r["action"] in ("open", "update", "reopen")]
    act_now_rows = [r for r in acting if r["level"] == signal.ACT_NOW]

    # 4. Notifications: Resend email for act_now + daily heartbeat proof.
    email_sent = False
    email_failed_reason: str | None = None
    github_failed_reason: str | None = None
    heartbeat_due = last_email_ok is None or (ts - last_email_ok) >= cfg["heartbeat_interval_s"]
    issues_acted: list[dict[str, Any]] = []

    if not cfg["dry_run"]:
        if act_now_rows:
            subject, body = _render_alert_email(act_now_rows, signal.iso(ts))
            try:
                send_resend_email(
                    client,
                    api_key=cfg["resend_api_key"],
                    sender_email=cfg["email_from"],
                    operator_email=cfg["operator_email"],
                    subject=subject,
                    body=body,
                )
                email_sent = True
                last_email_ok = ts
            except Exception as exc:  # noqa: BLE001
                email_failed_reason = str(exc) or type(exc).__name__
        elif heartbeat_due:
            subject = "[Anteroom hosted] Daily alert-delivery heartbeat"
            body = "\n".join([
                f"Checked at: {signal.iso(ts)}",
                f"Release:    {release or 'unknown'}",
                f"Machines:   {len(machines)} watched (all healthy)",
                f"Probes:     /api/health={health_detail}, /api/ready={ready_detail}",
                "",
                "This daily message proves Resend alert delivery is working (#2373).",
            ])
            try:
                send_resend_email(
                    client,
                    api_key=cfg["resend_api_key"],
                    sender_email=cfg["email_from"],
                    operator_email=cfg["operator_email"],
                    subject=subject,
                    body=body,
                )
                email_sent = True
                last_email_ok = ts
            except Exception as exc:  # noqa: BLE001
                email_failed_reason = str(exc) or type(exc).__name__

        # Second route: deduplicated GitHub issues for acting signals plus any
        # fingerprints whose previous GitHub call failed (tracked via github_pending
        # so email deduplication via next_known[fp].last_at is never rolled back).
        acting_fps = {row["fingerprint"] for row in acting}
        github_rows: list[tuple[dict[str, Any], str]] = [
            (row, probe_details.get(row["fingerprint"], "")) for row in acting
        ]
        for fp, entry in known.items():
            if not isinstance(entry, dict) or not entry.get("github_pending") or fp in acting_fps:
                continue
            kind, _, role = fp.partition(":")
            github_rows.append((
                {
                    "fingerprint": fp,
                    "kind": kind,
                    "role": role or "other",
                    "level": entry.get("level") or signal.WATCH,
                    "action": entry.get("github_action") or "open",
                    "summary": all_summaries.get(kind, kind),
                    "new": 0,
                    "count": int(entry.get("count") or 1),
                    "release": str(entry.get("release") or ""),
                    "first_at": str(entry.get("first_at") or signal.iso(ts)),
                    "last_at": str(entry.get("last_at") or signal.iso(ts)),
                },
                str(entry.get("github_detail") or ""),
            ))

        for row, detail in github_rows:
            fp = row["fingerprint"]
            prior_release = str((known.get(fp) or {}).get("release") or "")
            try:
                res = upsert_github_issue(
                    client,
                    repo=cfg["github_repo"],
                    token=cfg["github_token"],
                    row=row,
                    prior_release=prior_release,
                    extra_detail=detail,
                )
            except Exception as exc:  # noqa: BLE001
                github_failed_reason = _safe_error(exc)
                # Keep next_known[fp]'s watermark so ACT NOW emails are never re-sent;
                # mark github_pending so later runs retry GitHub once it recovers.
                if fp in next_known:
                    next_known[fp]["github_pending"] = True
                    next_known[fp]["github_action"] = row["action"]
                    if detail:
                        next_known[fp]["github_detail"] = detail
                continue
            if res:
                issues_acted.append({"fingerprint": fp, **res})
                if fp in next_known:
                    next_known[fp]["open"] = res["op"] != "kept_closed"
                    next_known[fp].pop("github_pending", None)
                    next_known[fp].pop("github_action", None)
                    next_known[fp].pop("github_detail", None)

        # Second route alarm when alert mail could not be delivered.
        if email_failed_reason is not None:
            broken_fp = "alert_delivery_broken:watchdog"
            broken_row = {
                "fingerprint": broken_fp,
                "kind": "alert_delivery_broken",
                "role": "watchdog",
                "level": signal.ACT_NOW,
                "action": "open" if broken_fp not in next_known else "update",
                "summary": EXTRA_SUMMARIES["alert_delivery_broken"],
                "new": 1,
                "count": int((next_known.get(broken_fp) or {}).get("count", 0)) + 1,
                "release": release,
                "first_at": (next_known.get(broken_fp) or {}).get("first_at") or signal.iso(ts),
                "last_at": signal.iso(ts),
            }
            next_known[broken_fp] = {
                "open": True,
                "level": signal.ACT_NOW,
                "release": release,
                "count": broken_row["count"],
                "first_at": broken_row["first_at"],
                "last_at": broken_row["last_at"],
            }
            try:
                res = upsert_github_issue(
                    client,
                    repo=cfg["github_repo"],
                    token=cfg["github_token"],
                    row=broken_row,
                    extra_detail=email_failed_reason,
                )
            except Exception as exc:  # noqa: BLE001
                github_failed_reason = _safe_error(exc)
                next_known[broken_fp]["github_pending"] = True
                next_known[broken_fp]["github_action"] = broken_row["action"]
                next_known[broken_fp]["github_detail"] = email_failed_reason
                res = None
            if res:
                next_known[broken_fp]["open"] = res["op"] != "kept_closed"
                next_known[broken_fp].pop("github_pending", None)
                next_known[broken_fp].pop("github_action", None)
                next_known[broken_fp].pop("github_detail", None)
                issues_acted.append({"fingerprint": broken_fp, **res})

    # 5. Persist next state.
    next_state = {
        "checked_at": signal.iso(ts),
        "known": next_known,
        "probes": next_probe_state,
        "snapshots": [
            {"captured_at": signal.iso(at), "machines": items}
            for at, items in snapshots
        ],
        "last_email_ok_at": signal.iso(last_email_ok) if last_email_ok is not None else None,
    }
    if not cfg["dry_run"]:
        save_state(client, cfg, next_state)

    status = (
        signal.ACT_NOW
        if act_now_rows or email_failed_reason is not None or github_failed_reason is not None
        else signal.WATCH
        if acting
        else "ok"
    )
    return {
        "checked_at": signal.iso(ts),
        "status": status,
        "release": release,
        "machines_checked": len(machines),
        "probes": {
            "health": health_detail,
            "ready": ready_detail,
            "fly_api": fly_detail,
        },
        "signals": rows,
        "email_sent": email_sent,
        "email_failed": email_failed_reason,
        "github_failed": github_failed_reason,
        "heartbeat_due": heartbeat_due,
        "issues": issues_acted,
    }


def main() -> int:
    cfg = load_config()
    with httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=False) as client:
        result = run_once(client, cfg)
    print(json.dumps(result, indent=2))
    # Exit non-zero only on email delivery failure or persistent act_now so GCP
    # Cloud Monitoring's job-failure alert also fires as an independent route.
    return 1 if result["status"] == signal.ACT_NOW else 0


if __name__ == "__main__":
    sys.exit(main())
