"""The read-only hosted health signal (#2430), on made-up Fly data and log lines."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / ".github" / "scripts" / "hosted-health-signal.py"
SPEC = importlib.util.spec_from_file_location("hosted_health_signal", SCRIPT)
assert SPEC and SPEC.loader
signal = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(signal)

NOW_TEXT = "2026-01-02T12:00:00Z"
NOW = signal.parse_time(NOW_TEXT)


def at(seconds_ago: float) -> str:
    return signal.iso(NOW - seconds_ago)


def machine(*, role: str = "worker", events: list | None = None, checks: list | None = None,
            state: str = "started", machine_id: str = "aaaa1111bbbb22", tag: str = "v-100", **config) -> dict:
    return {
        "id": machine_id, "state": state, "image_ref": {"tag": tag},
        "config": {"metadata": {"fly_process_group": role}, **config},
        "events": events or [], "checks": checks or [],
    }


def exit_event(seconds_ago: float, *, event_id: str = "evt1", **fields) -> dict:
    return {
        "id": event_id, "type": "exit", "status": "stopped", "source": "flyd",
        "timestamp": int((NOW - seconds_ago) * 1000),
        "request": {"exit_event": {"exit_code": 137, "oom_killed": False, "requested_stop": False, **fields}},
    }


CRITICAL = [{"name": "worker_alive", "status": "critical", "output": "503", "updated_at": at(5)}]


def kinds(rows: list[dict]) -> dict[str, str]:
    return {row["fingerprint"]: row["level"] for row in rows}


def run(snapshots=(), lines=(), known=None, **options) -> dict:
    return signal.report(list(snapshots), list(lines), known or {}, NOW, **options)


def test_healthy_machines_and_quiet_logs_give_no_signal() -> None:
    result = run(
        [(NOW, [machine(checks=[{"name": "worker_alive", "status": "passing"}]), machine(role="app")])],
        [f"{at(600)} app[aaaa1111bbbb22] iad [info]hosted process started role=worker",
         f"{at(60)} app[aaaa1111bbbb22] iad [info]worker pressure role=worker rss_mb=700 oldest_wait_s=0 drafts=1"],
    )
    assert result["status"] == "ok"
    assert result["signals"] == [] and result["state"] == {}


def test_oom_kill_and_unrequested_exit_need_acting_on_now() -> None:
    result = run([(NOW, [
        machine(events=[exit_event(300, oom_killed=True)]),
        machine(role="app", machine_id="cccc3333dddd44", events=[exit_event(200, exit_code=1)]),
    ])])
    assert kinds(result["signals"]) == {"oom_kill:worker": "act_now", "unexpected_exit:app": "act_now"}
    assert result["status"] == "act_now"
    assert {row["action"] for row in result["signals"]} == {"open"}


def test_exit_event_nested_under_monitor_event_is_read() -> None:
    event = exit_event(300)
    event["request"] = {"MonitorEvent": {"exit_event": {"oom_killed": True, "requested_stop": False}}}
    assert kinds(run([(NOW, [machine(events=[event])])])["signals"]) == {"oom_kill:worker": "act_now"}


@pytest.mark.parametrize(
    "events",
    [
        [exit_event(300, requested_stop=True)],  # a deploy or an operator stop
        [exit_event(2 * 24 * 3600, oom_killed=True)],  # older than the window
        [{"id": "s", "type": "start", "status": "started", "timestamp": int(NOW * 1000) - 5000}],
        [{"id": "x", "type": "exit", "status": "stopped", "timestamp": int(NOW * 1000) - 5000}],  # no exit details
    ],
)
def test_requested_stops_old_exits_and_other_events_are_not_signals(events: list) -> None:
    assert run([(NOW, [machine(events=events)])])["signals"] == []


def test_one_off_machines_are_left_out() -> None:
    result = run([(NOW, [
        machine(role="fly_app_console", events=[exit_event(60, oom_killed=True)]),
        machine(auto_destroy=True, state="stopped"),
    ])])
    assert result["signals"] == []


def test_several_kills_are_one_signal_with_a_count() -> None:
    events = [exit_event(400 - 100 * n, event_id=f"e{n}", oom_killed=True) for n in range(3)]
    result = run([
        (NOW - 30, [machine(events=events[:2])]),
        (NOW, [machine(events=events)]),  # the same events again in a later snapshot
    ])
    [row] = result["signals"]
    assert (row["fingerprint"], row["new"], row["count"]) == ("oom_kill:worker", 3, 3)
    assert (row["first_at"], row["last_at"]) == (at(400), at(200))


def test_failing_check_in_one_snapshot_is_only_watched() -> None:
    result = run([(NOW, [machine(checks=CRITICAL)])])
    assert kinds(result["signals"]) == {"health_check_failing:worker": "watch"}
    assert result["status"] == "watch"


@pytest.mark.parametrize(("earlier", "level"), [(119, "watch"), (120, "act_now")])
def test_failing_check_needs_two_minutes_across_snapshots(earlier: int, level: str) -> None:
    failing = machine(checks=CRITICAL)
    result = run([(NOW - earlier, [failing]), (NOW - 60, [failing]), (NOW, [failing])])
    assert kinds(result["signals"]) == {"health_check_failing:worker": level}


def test_a_check_that_passed_in_between_starts_the_two_minutes_again() -> None:
    failing, passing = machine(checks=CRITICAL), machine(checks=[{"name": "worker_alive", "status": "passing"}])
    result = run([(NOW - 300, [failing]), (NOW - 60, [passing]), (NOW, [failing])])
    assert kinds(result["signals"]) == {"health_check_failing:worker": "watch"}


def test_machine_that_stays_stopped_needs_acting_on_now() -> None:
    stopped = machine(state="stopped")
    result = run([(NOW - 180, [stopped]), (NOW, [stopped])])
    assert kinds(result["signals"]) == {"not_running:worker": "act_now"}


def test_second_start_without_a_stop_line_is_a_kill() -> None:
    lines = [
        f"{at(900)} app[aaaa1111bbbb22] iad [info]hosted process started role=worker",
        f"{at(600)} app[aaaa1111bbbb22] iad [info]hosted process started role=worker",
        # Another Machine starting for the first time is a deploy, not a kill.
        f"{at(500)} app[cccc3333dddd44] iad [info]hosted process started role=app",
    ]
    result = run(lines=lines, release="v-100")
    [row] = result["signals"]
    assert (row["fingerprint"], row["level"], row["release"]) == ("restart_without_stop:worker", "act_now", "v-100")
    assert row["last_at"] == at(600)


def test_start_after_a_clean_stop_is_not_a_kill_but_a_failed_work_loop_is_reported() -> None:
    lines = [
        f"{at(900)} app[aaaa1111bbbb22] iad [info]hosted process started role=worker",
        f"{at(800)} app[aaaa1111bbbb22] iad [info]hosted process stopped role=worker reason=signal",
        f"{at(790)} app[aaaa1111bbbb22] iad [info]hosted process started role=worker",
        f"{at(700)} app[aaaa1111bbbb22] iad [info]hosted process stopped role=worker reason=worker_failed",
        f"{at(690)} app[aaaa1111bbbb22] iad [info]hosted process started role=worker",
    ]
    assert kinds(run(lines=lines)["signals"]) == {"worker_failed:worker": "act_now"}


def pressure(seconds_ago: float, oldest_wait: int, instance: str = "aaaa1111bbbb22") -> str:
    return (
        f"{at(seconds_ago)} app[{instance}] iad [info]worker pressure role=worker rss_mb=900 avail_mb=2000 "
        f"steal_pct=1 children=node:2/300mb runner_running=list:2 runner_waiting=list:4 waiting_payload_mb=12 "
        f"oldest_wait_s={oldest_wait} drafts=2 catalog_builds=0"
    )


DONE = "cloud runner done kind=list marketplace=poshmark outcome=ok wait_ms=5 run_ms=900 payload_kb=10 peak_rss_mb=200"


def test_long_wait_with_nothing_finishing_is_a_stall() -> None:
    result = run(lines=[pressure(120, 240), pressure(60, 300)])
    assert kinds(result["signals"]) == {"work_stalled:worker": "watch"}


@pytest.mark.parametrize(
    "lines",
    [
        [pressure(60, 299)],  # not five minutes yet
        [f"{at(200)} app[aaaa1111bbbb22] iad [info]{DONE}", pressure(60, 400)],  # work is finishing
        [pressure(900, 400)],  # an old reading says nothing about now
        [pressure(120, 400), pressure(60, 0)],  # it cleared
    ],
)
def test_short_waits_finishing_work_and_stale_readings_are_not_stalls(lines: list) -> None:
    assert run(lines=lines)["signals"] == []


def test_completions_on_another_machine_do_not_hide_a_stall() -> None:
    lines = [f"{at(100)} app[cccc3333dddd44] iad [info]{DONE}", pressure(60, 400)]
    assert kinds(run(lines=lines)["signals"]) == {"work_stalled:worker": "watch"}


def test_json_log_lines_are_read_and_lines_without_a_time_are_counted() -> None:
    lines = [
        json.dumps({"timestamp": at(900), "instance": "aaaa1111bbbb22", "message": "hosted process started role=worker"}),
        json.dumps({"timestamp": at(600), "instance": "aaaa1111bbbb22", "message": "hosted process started role=worker"}),
        "hosted process started role=worker",
        "",
    ]
    result = run(lines=lines)
    assert kinds(result["signals"]) == {"restart_without_stop:worker": "act_now"}
    assert result["read"]["log_lines_without_time"] == 1


def test_running_again_with_what_was_reported_gives_nothing_new() -> None:
    snapshots = [(NOW, [machine(events=[exit_event(300, oom_killed=True)], checks=CRITICAL)])]
    lines = [pressure(60, 400)]
    first = run(snapshots, lines)
    assert first["status"] == "act_now"
    again = run(snapshots, lines, known=first["state"])
    assert again["status"] == "ok"
    assert {row["action"] for row in again["signals"]} == {"none"}
    assert again["state"] == first["state"]


def test_an_event_with_a_fraction_of_a_second_is_reported_once() -> None:
    event = exit_event(300, oom_killed=True)
    event["timestamp"] += 615  # Fly stamps events in milliseconds
    snapshots = [(NOW, [machine(events=[event])])]
    first = run(snapshots)
    assert signal.parse_time(first["state"]["oom_kill:worker"]["last_at"]) == event["timestamp"] / 1000
    again = run(snapshots, known=first["state"])
    assert again["status"] == "ok" and again["signals"][0]["action"] == "none"


def test_a_repeat_updates_the_same_signal() -> None:
    first = run([(NOW, [machine(events=[exit_event(300, oom_killed=True)])])])
    events = [exit_event(300, oom_killed=True), exit_event(20, event_id="evt2", oom_killed=True)]
    again = run([(NOW, [machine(events=events)])], known=first["state"])
    [row] = again["signals"]
    assert (row["action"], row["new"], row["count"]) == ("update", 1, 2)
    assert list(again["state"]) == ["oom_kill:worker"]
    assert again["state"]["oom_kill:worker"]["first_at"] == at(300)
    assert again["status"] == "act_now"


@pytest.mark.parametrize(("tag", "action", "is_open"), [("v-100", "update", False), ("v-101", "reopen", True)])
def test_a_closed_signal_reopens_only_on_another_release(tag: str, action: str, is_open: bool) -> None:
    known = {"oom_kill:worker": {"open": False, "release": "v-100", "count": 4, "last_at": at(3600)}}
    result = run([(NOW, [machine(tag=tag, events=[exit_event(60, oom_killed=True)])])], known=known)
    assert result["signals"][0]["action"] == action
    assert result["state"]["oom_kill:worker"]["open"] is is_open
    assert result["state"]["oom_kill:worker"]["count"] == 5


def test_new_watch_signals_are_capped_but_urgent_ones_never_are() -> None:
    roles = ["alpha", "beta", "gamma", "delta"]
    machines = [machine(role=role, machine_id=f"{n}" * 14, checks=CRITICAL) for n, role in enumerate(roles)]
    machines += [
        machine(role=f"kill{n}", machine_id=f"{n + 5}" * 14, events=[exit_event(60, oom_killed=True)])
        for n in range(3)
    ]
    result = run([(NOW, machines)], max_new=2)
    actions = {row["fingerprint"]: row["action"] for row in result["signals"]}
    assert [actions[f"oom_kill:kill{n}"] for n in range(3)] == ["open"] * 3
    assert sorted(actions[f"health_check_failing:{role}"] for role in roles) == ["deferred", "deferred", "open", "open"]
    # A deferred signal is not remembered, so the next run can open it.
    deferred = {name for name, action in actions.items() if action == "deferred"}
    assert deferred.isdisjoint(result["state"])
    later = run([(NOW, machines)], known=result["state"], max_new=2)
    assert {row["fingerprint"] for row in later["signals"] if row["action"] == "open"} == deferred


def test_report_holds_no_identifiers_or_log_text() -> None:
    result = run(
        [(NOW, [machine(events=[exit_event(60, oom_killed=True)], checks=CRITICAL)])],
        [f"{at(900)} app[aaaa1111bbbb22] iad [info]hosted process started role=seller-4821@example.com",
         f"{at(600)} app[aaaa1111bbbb22] iad [info]hosted process started role=seller-4821@example.com",
         pressure(60, 400)],
    )
    text = json.dumps(result)
    assert "aaaa1111bbbb22" not in text and "seller-4821" not in text and "503" not in text
    assert "restart_without_stop:other" in text
    allowed = {"fingerprint", "kind", "role", "level", "action", "summary", "new", "count", "release",
               "first_at", "last_at"}
    assert all(set(row) == allowed for row in result["signals"])


def test_times_are_read_from_fly_stamps_and_iso_text() -> None:
    assert signal.parse_time(1767355200000) == NOW
    assert signal.parse_time("2026-01-02T12:00:00.123456789Z") == pytest.approx(NOW + 0.123456)
    assert signal.parse_time("2026-01-02T13:00:00.5+01:00") == NOW + 0.5
    assert signal.parse_time("2026-01-02T07:00:00-0500 app[x]") == NOW
    assert signal.parse_time("not a time") is None and signal.parse_time(None) is None


def cli(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--now", NOW_TEXT, *args],
        capture_output=True, text=True, cwd=tmp_path, timeout=30, check=False,
    )


def test_command_line_reads_files_and_exits_1_only_when_something_new_is_urgent(tmp_path: Path) -> None:
    earlier, latest, logs, known = (tmp_path / name for name in ("a.json", "b.json", "logs.txt", "known.json"))
    failing = machine(checks=CRITICAL, events=[exit_event(300, oom_killed=True)])
    earlier.write_text(json.dumps({"captured_at": at(150), "machines": [failing]}))
    latest.write_text(json.dumps([failing]))  # plain `flyctl machines list --json`
    logs.write_text(pressure(60, 400) + "\n")
    before = sorted(path.name for path in tmp_path.iterdir())

    first = cli(tmp_path, "--machines", str(earlier), "--machines", str(latest), "--logs", str(logs))
    assert first.returncode == 1, first.stderr
    result = json.loads(first.stdout)
    assert kinds(result["signals"]) == {
        "health_check_failing:worker": "act_now", "oom_kill:worker": "act_now", "work_stalled:worker": "watch",
    }
    assert sorted(path.name for path in tmp_path.iterdir()) == before  # it writes nothing

    known.write_text(json.dumps(result["state"]))
    again = cli(tmp_path, "--machines", str(earlier), "--machines", str(latest), "--logs", str(logs),
                "--known", str(known))
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["status"] == "ok"

    assert cli(tmp_path).returncode == 0  # nothing to read is not an alarm


@pytest.mark.parametrize("content", ["{not json", '{"machines": []}', '{"captured_at": "2026-01-02T12:00:00Z"}', '"x"'])
def test_command_line_rejects_input_it_cannot_read(tmp_path: Path, content: str) -> None:
    bad = tmp_path / "machines.json"
    bad.write_text(content)
    result = cli(tmp_path, "--machines", str(bad))
    assert result.returncode == 2
    assert result.stdout == "" and "hosted-health-signal:" in result.stderr


def test_script_reaches_nothing_outside_itself() -> None:
    source = SCRIPT.read_text()
    for name in ("subprocess", "urllib", "socket", "http.client", "requests", "smtplib", "os.environ", "write_text"):
        assert name not in source, name
