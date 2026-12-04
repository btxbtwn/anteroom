"""Offline tests for the external GCP hosted health watchdog (#2373)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx

WATCHDOG_PATH = Path(__file__).parents[3] / "deploy" / "gcp-watchdog" / "watchdog.py"
SPEC = importlib.util.spec_from_file_location("gcp_watchdog", WATCHDOG_PATH)
assert SPEC and SPEC.loader
watchdog = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watchdog)

NOW = 1_760_000_000.0
FAKE_FLY_TOKEN = "_".join(("FlyV1", "readonly", "0123456789abcdef"))
FAKE_RESEND_KEY = "_".join(("re", "watch", "0123456789abcdef"))
FAKE_GH_TOKEN = "_".join(("github", "pat", "0123456789abcdef"))


def _machine(
    *,
    role: str = "worker",
    machine_id: str = "aaaa1111bbbb22",
    state: str = "started",
    tag: str = "v0.1.1415-454ba973",
    checks: list | None = None,
    events: list | None = None,
) -> dict:
    return {
        "id": machine_id,
        "state": state,
        "image_ref": {"tag": tag},
        "config": {
            "metadata": {"fly_process_group": role},
            "env": {"ANTEROOM_DATABASE_URL": "postgres://secret:pw@host/db"},
        },
        "checks": checks if checks is not None else [{"name": "worker_alive", "status": "passing"}],
        "events": events or [],
    }


def _exit_event(at_ts: float, *, event_id: str = "evt-1", oom_killed: bool = False, requested_stop: bool = False) -> dict:
    return {
        "id": event_id,
        "type": "exit",
        "status": "stopped",
        "timestamp": int(at_ts * 1000),
        "request": {
            "exit_event": {
                "exit_code": 137 if oom_killed else 1,
                "oom_killed": oom_killed,
                "requested_stop": requested_stop,
            }
        },
    }


def _cfg(state_file: Path, **overrides) -> dict:
    base = {
        "fly_app": "peaceful-meadowstone-6944",
        "fly_token": FAKE_FLY_TOKEN,
        "resend_api_key": FAKE_RESEND_KEY,
        "email_from": "alerts@myanteroom.com",
        "operator_email": "ccanizares@myanteroom.com",
        "github_token": FAKE_GH_TOKEN,
        "github_repo": "btxbtwn/anteroom",
        "health_url": "https://myanteroom.com/api/health",
        "ready_url": "https://myanteroom.com/api/ready",
        "state_gcs_bucket": "",
        "state_gcs_object": "watchdog-state.json",
        "state_file": str(state_file),
        "heartbeat_interval_s": 86400,
        "dry_run": False,
    }
    base.update(overrides)
    return base


class _FakeNet:
    def __init__(self, *, machines=None, health_status=200, ready_status=200, resend_status=200, github_status=200):
        self.machines = machines if machines is not None else [_machine(role="app", machine_id="app1"), _machine(role="worker", machine_id="wrk1")]
        self.health_status = health_status
        self.ready_status = ready_status
        self.resend_status = resend_status
        self.github_status = github_status
        self.emails: list[dict] = []
        self.issues: list[dict] = []
        self.comments: list[tuple[int, str]] = []
        self.reopened: list[int] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://api.machines.dev/v1/apps/"):
            return httpx.Response(200, json=self.machines)
        if url == "https://myanteroom.com/api/health":
            return httpx.Response(self.health_status, json={"status": "ok" if self.health_status == 200 else "err"})
        if url == "https://myanteroom.com/api/ready":
            return httpx.Response(self.ready_status, json={"status": "ok" if self.ready_status == 200 else "err"})
        if url == "https://api.resend.com/emails":
            payload = json.loads(request.content.decode())
            self.emails.append(payload)
            return httpx.Response(self.resend_status, json={"id": "msg_1"} if self.resend_status < 300 else {"name": "daily_quota_exceeded"})
        if url.startswith("https://api.github.com/repos/btxbtwn/anteroom/issues"):
            if self.github_status >= 400:
                return httpx.Response(self.github_status, json={"message": "Bad credentials"})
            if request.method == "GET":
                state = request.url.params.get("state", "open")
                return httpx.Response(200, json=[i for i in self.issues if i["state"] == state])
            if request.method == "POST" and url.endswith("/comments"):
                num = int(url.split("/")[-2])
                body = json.loads(request.content.decode())["body"]
                self.comments.append((num, body))
                return httpx.Response(201, json={"id": len(self.comments)})
            if request.method == "POST":
                data = json.loads(request.content.decode())
                num = len(self.issues) + 100
                issue = {"number": num, "state": "open", **data}
                self.issues.append(issue)
                return httpx.Response(201, json=issue)
            if request.method == "PATCH":
                num = int(url.split("/")[-1])
                patch = json.loads(request.content.decode())
                for issue in self.issues:
                    if issue["number"] == num:
                        issue["state"] = patch["state"]
                if patch.get("state") == "open":
                    self.reopened.append(num)
                return httpx.Response(200, json={"number": num, "state": patch["state"]})
        raise AssertionError(f"Unexpected request: {request.method} {url}")

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def test_healthy_run_sends_daily_heartbeat_once_and_strips_machine_env(tmp_path):
    state_file = tmp_path / "state.json"
    net = _FakeNet()
    cfg = _cfg(state_file)

    first = watchdog.run_once(net.client(), cfg, now=NOW)
    assert first["status"] == "ok"
    assert first["email_sent"] is True
    assert len(net.emails) == 1
    assert "heartbeat" in net.emails[0]["subject"].lower()
    assert net.issues == []

    # Saved state strips config.env secrets.
    saved = json.loads(state_file.read_text())
    assert "ANTEROOM_DATABASE_URL" not in json.dumps(saved)

    # 5 minutes later: no second heartbeat.
    second = watchdog.run_once(net.client(), cfg, now=NOW + 300)
    assert second["status"] == "ok"
    assert second["email_sent"] is False
    assert len(net.emails) == 1

    # 24 hours later: next daily heartbeat fires.
    third = watchdog.run_once(net.client(), cfg, now=NOW + 86400)
    assert third["email_sent"] is True
    assert len(net.emails) == 2


def test_oom_kill_emails_and_deduplicates_github_issue_and_reopens_only_on_new_release(tmp_path):
    state_file = tmp_path / "state.json"
    cfg = _cfg(state_file)
    net = _FakeNet(machines=[
        _machine(role="app", machine_id="app1"),
        _machine(role="worker", machine_id="wrk1", tag="v0.1.1415-aaaaaaaa", events=[_exit_event(NOW - 60, event_id="e1", oom_killed=True)]),
    ])

    first = watchdog.run_once(net.client(), cfg, now=NOW)
    assert first["status"] == "act_now"
    assert first["email_sent"] is True
    assert len(net.emails) == 1
    assert "out of memory" in net.emails[0]["subject"].lower()
    # Machine IDs and secrets never appear in alerts or issues.
    assert "wrk1" not in net.emails[0]["text"]
    assert len(net.issues) == 1
    assert "wrk1" not in net.issues[0]["body"]

    # Repeat OOM on same release updates the existing issue instead of opening a second one.
    net.machines[1]["events"].append(_exit_event(NOW + 120, event_id="e2", oom_killed=True))
    second = watchdog.run_once(net.client(), cfg, now=NOW + 300)
    assert second["status"] == "act_now"
    assert len(net.issues) == 1
    assert len(net.comments) == 1

    # Operator closes the issue; another OOM on the same release stays closed.
    net.issues[0]["state"] = "closed"
    net.machines[1]["events"].append(_exit_event(NOW + 420, event_id="e3", oom_killed=True))
    watchdog.run_once(net.client(), cfg, now=NOW + 600)
    assert net.reopened == []

    # Same signal returning on a newer release reopens the issue.
    net.machines[1]["image_ref"]["tag"] = "v0.1.1416-bbbbbbbb"
    net.machines[1]["events"].append(_exit_event(NOW + 720, event_id="e4", oom_killed=True))
    watchdog.run_once(net.client(), cfg, now=NOW + 900)
    assert net.reopened == [net.issues[0]["number"]]


def test_health_check_and_ready_failures_escalate_to_act_now_after_two_minutes(tmp_path):
    state_file = tmp_path / "state.json"
    cfg = _cfg(state_file)
    # Seed a recent heartbeat so only signal alerts trigger emails.
    state_file.write_text(json.dumps({"last_email_ok_at": watchdog.signal.iso(NOW - 60)}))

    net = _FakeNet(
        machines=[
            _machine(role="app", machine_id="app1"),
            _machine(role="worker", machine_id="wrk1", checks=[{"name": "worker_alive", "status": "critical"}]),
        ],
        ready_status=503,
    )

    first = watchdog.run_once(net.client(), cfg, now=NOW)
    assert first["status"] == "watch"
    assert first["email_sent"] is False
    assert len(net.issues) == 2  # health_check_failing:worker + readiness_failing:app

    # 3 minutes later, still failing -> escalates to act_now and sends Resend alert.
    second = watchdog.run_once(net.client(), cfg, now=NOW + 180)
    assert second["status"] == "act_now"
    assert second["email_sent"] is True
    assert len(net.emails) == 1


def test_broken_resend_delivery_triggers_second_route_github_issue(tmp_path):
    state_file = tmp_path / "state.json"
    cfg = _cfg(state_file)
    net = _FakeNet(resend_status=429)

    result = watchdog.run_once(net.client(), cfg, now=NOW)
    assert result["status"] == "act_now"
    assert result["email_sent"] is False
    assert "429" in (result["email_failed"] or "")
    assert len(net.issues) == 1
    assert "alert_delivery_broken:watchdog" in net.issues[0]["body"]


def test_load_config_merges_single_json_secret_with_env_overrides():
    cfg = watchdog.load_config({
        "WATCHDOG_CONFIG_JSON": json.dumps({
            "FLY_READONLY_TOKEN": FAKE_FLY_TOKEN,
            "RESEND_API_KEY": FAKE_RESEND_KEY,
            "GITHUB_TOKEN": FAKE_GH_TOKEN,
        }),
        "STATE_GCS_BUCKET": "my-proj-anteroom-watchdog",
    })
    assert cfg["fly_token"] == FAKE_FLY_TOKEN
    assert cfg["resend_api_key"] == FAKE_RESEND_KEY
    assert cfg["github_token"] == FAKE_GH_TOKEN
    assert cfg["state_gcs_bucket"] == "my-proj-anteroom-watchdog"


def test_github_failure_still_persists_state_and_escalates_readiness_without_duplicate_heartbeat(tmp_path):
    state_file = tmp_path / "state.json"
    cfg = _cfg(state_file)
    net = _FakeNet(ready_status=503, github_status=401)

    first = watchdog.run_once(net.client(), cfg, now=NOW)
    assert first["status"] == "act_now"
    assert first["github_failed"] == "HTTP 401"
    assert first["email_sent"] is True  # initial daily heartbeat still succeeded
    assert len(net.emails) == 1
    assert state_file.exists()

    saved = json.loads(state_file.read_text())
    assert saved["last_email_ok_at"] is not None
    assert "readiness_failing" in saved["probes"]

    # Five minutes later, /api/ready is still failing -> escalates to act_now email,
    # and the heartbeat is NOT re-sent because last_email_ok_at was persisted.
    second = watchdog.run_once(net.client(), cfg, now=NOW + 300)
    assert second["status"] == "act_now"
    assert second["email_sent"] is True
    assert len(net.emails) == 2
    assert "ACT NOW" in net.emails[1]["subject"]
    assert "heartbeat" not in net.emails[1]["subject"].lower()


def test_oom_event_is_retried_on_github_after_transient_github_failure(tmp_path):
    state_file = tmp_path / "state.json"
    cfg = _cfg(state_file)
    net = _FakeNet(
        machines=[
            _machine(role="app", machine_id="app1"),
            _machine(role="worker", machine_id="wrk1", events=[_exit_event(NOW - 60, event_id="e1", oom_killed=True)]),
        ],
        github_status=401,
    )

    first = watchdog.run_once(net.client(), cfg, now=NOW)
    assert first["github_failed"] == "HTTP 401"
    assert first["email_sent"] is True
    assert len(net.emails) == 1
    assert net.issues == []
    saved = json.loads(state_file.read_text())
    assert saved["known"]["oom_kill:worker"]["github_pending"] is True

    # Once GitHub recovers, the same OOM event opens the GitHub issue WITHOUT re-sending email.
    net.github_status = 200
    second = watchdog.run_once(net.client(), cfg, now=NOW + 300)
    assert second["github_failed"] is None
    assert second["email_sent"] is False
    assert len(net.emails) == 1
    assert len(net.issues) == 1
    assert "oom_kill:worker" in net.issues[0]["body"]
    saved_after = json.loads(state_file.read_text())
    assert "github_pending" not in saved_after["known"]["oom_kill:worker"]
