"""Worker pressure measurements: counters, /proc samples and log lines (#2376)."""
from __future__ import annotations

import asyncio
import logging

import pytest

from anteroom.services import cloud_marketplace, worker_pressure
from anteroom.services.hosted_context import for_seller
from anteroom.services.service_context import use

SELLER = "0b9e2a8c-1d4f-4a1e-9c33-5b7f0e6d2a11"


@pytest.fixture(autouse=True)
def fresh_counters(monkeypatch):
    # A hosted lifespan test on the same worker may have run install(), which
    # stops propagation; give each test the logger as it is before install().
    monkeypatch.setattr(worker_pressure.log, "propagate", True)
    monkeypatch.setattr(worker_pressure.log, "handlers", [])
    monkeypatch.setattr(worker_pressure.log, "level", logging.NOTSET)
    worker_pressure.reset()
    yield
    worker_pressure.reset()


def _proc(tmp_path, *, steal=(0, 0)):
    root = tmp_path / "proc"
    (root / "100").mkdir(parents=True)
    (root / "100" / "status").write_text("Name:\tpython\nVmHWM:\t900000 kB\nVmRSS:\t819200 kB\n")
    (root / "100" / "stat").write_text("100 (python) S 1 100 100 0")
    # Two Node children and one catalog index child; 300 is someone else's.
    for pid, comm, ppid, rss in [(201, "node", 100, 204800), (202, "node", 100, 102400),
                                 (203, "python3", 100, 51200), (300, "node", 1, 999999)]:
        (root / str(pid)).mkdir()
        (root / str(pid) / "stat").write_text(f"{pid} ({comm}) S {ppid} {pid} {pid} 0")
        (root / str(pid) / "status").write_text(f"Name:\t{comm}\nVmHWM:\t{rss + 1024} kB\nVmRSS:\t{rss} kB\n")
    (root / "self").mkdir()
    (root / "meminfo").write_text("MemTotal: 2048000 kB\nMemAvailable:  153600 kB\n")
    user, stolen = steal
    (root / "stat").write_text(f"cpu  {user} 0 0 0 0 0 0 {stolen} 0 0\ncpu0 1 1 1 1\n")
    return root


def test_counts_queued_and_running_work_by_kind():
    first = worker_pressure.queued("marketplace.delete", payload_bytes=0)
    second = worker_pressure.queued("marketplace.execute", payload_bytes=4 * 1024 * 1024)
    worker_pressure.queued("not a kind; drop table", payload_bytes=0)
    worker_pressure.running(first)

    state = worker_pressure.runner_state()
    assert state["running"] == {"marketplace.delete": 1}
    assert state["waiting"] == {"marketplace.execute": 1, "other": 1}
    assert state["waiting_payload_mb"] == 4
    worker_pressure.finished(second, outcome="ok")
    assert worker_pressure.runner_state()["waiting"] == {"other": 1}


def test_sample_reads_parent_children_memory_and_steal(tmp_path):
    root = _proc(tmp_path, steal=(100, 0))
    previous = worker_pressure.cpu_times(root)
    (root / "stat").write_text("cpu  130 0 0 0 0 0 0 70 0 0\n")
    sample = worker_pressure.sample(root, pid=100, previous_cpu=previous)

    assert sample["rss_mb"] == 800
    assert sample["avail_mb"] == 150
    assert sample["steal_pct"] == 70
    assert sample["children"] == {"node": (2, 300), "python3": (1, 50)}


def test_sample_without_proc_reports_nothing(tmp_path):
    sample = worker_pressure.sample(tmp_path / "missing", pid=1, previous_cpu=None)
    assert sample["rss_mb"] is None and sample["children"] == {}


def test_pressure_line_has_fixed_fields_and_no_identifiers(tmp_path):
    root = _proc(tmp_path)
    ticket = worker_pressure.queued("marketplace.delete", payload_bytes=0)
    worker_pressure.running(ticket)
    worker_pressure.set_gauge("drafts", 3)
    line = worker_pressure.pressure_line(worker_pressure.sample(root, pid=100, previous_cpu=None), role="worker")
    assert line.startswith("worker pressure role=worker rss_mb=800 avail_mb=150 steal_pct=- ")
    assert "children=node:2/300mb,python3:1/50mb" in line
    assert "runner_running=marketplace.delete:1" in line
    assert "drafts=3" in line


def test_finished_runner_logs_kind_wait_outcome_and_peak_without_seller(caplog, monkeypatch):
    monkeypatch.setenv("ANTEROOM_CLOUD_MARKETPLACES", "poshmark")
    monkeypatch.setenv("ANTEROOM_PROCESS_ROLE", "worker")

    async def creds(*_args):
        return ({"cookies": [], "user_agent": "UA"}, "", 1)

    async def runner(marketplace, seller_id, job_id, run_payload, timeout):
        state = worker_pressure.runner_state()
        assert state["running"] == {"marketplace.delete": 1}
        return {"result": {"ok": False, "error_code": "rejected", "error": f"seller {seller_id} listing 991"},
                "peak_rss_kb": 150 * 1024}

    async def worker_session(fn, *args):
        return ({"cookies": [], "user_agent": "UA"}, "", 1) if fn is cloud_marketplace.cloud_sessions.read_credentials_fresh else {}

    monkeypatch.setattr(cloud_marketplace, "in_worker_session", worker_session)
    monkeypatch.setattr(cloud_marketplace, "_run_subprocess", runner)
    caplog.set_level(logging.INFO, logger=worker_pressure.log.name)
    with use(for_seller(SELLER)):
        result = asyncio.run(cloud_marketplace.execute_local(
            "poshmark", {"type": "marketplace.delete", "job_id": "job-991", "payload": {"listing_id": "991"}},
        ))
    assert result["error_code"] == "rejected"
    lines = [r.getMessage() for r in caplog.records if r.name == worker_pressure.log.name]
    assert len(lines) == 1
    assert lines[0].startswith("cloud runner done kind=marketplace.delete marketplace=poshmark outcome=rejected wait_ms=")
    assert "peak_rss_mb=150" in lines[0]
    assert SELLER not in lines[0] and "991" not in lines[0]
    assert worker_pressure.runner_state()["running"] == {}


def test_runner_slot_released_counts_even_when_runner_raises(monkeypatch):
    monkeypatch.setenv("ANTEROOM_CLOUD_MARKETPLACES", "poshmark")
    monkeypatch.setenv("ANTEROOM_PROCESS_ROLE", "worker")

    async def worker_session(fn, *args):
        return ({"cookies": [], "user_agent": "UA"}, "", 1) if fn is cloud_marketplace.cloud_sessions.read_credentials_fresh else {}

    async def runner(*_args):
        raise asyncio.CancelledError

    monkeypatch.setattr(cloud_marketplace, "in_worker_session", worker_session)
    monkeypatch.setattr(cloud_marketplace, "_run_subprocess", runner)
    with use(for_seller(SELLER)), pytest.raises(asyncio.CancelledError):
        asyncio.run(cloud_marketplace.execute_local("poshmark", {"type": "marketplace.form", "payload": {}}))
    assert worker_pressure.runner_state() == {"running": {}, "waiting": {}, "waiting_payload_mb": 0, "oldest_wait_s": 0}


def test_child_peak_rss_reads_vmhwm(tmp_path):
    root = _proc(tmp_path)
    assert worker_pressure.peak_rss_kb(201, root) == 205824
    assert worker_pressure.peak_rss_kb(999, root) is None


def test_samples_closely_while_the_process_starts():
    assert worker_pressure.next_wait(0) == worker_pressure.next_wait(119) == 5
    assert worker_pressure.next_wait(120) == 60


def test_process_slot_gate_caps_concurrency_across_event_loops():
    import threading
    import time

    gate = cloud_marketplace._ProcessSlotGate(1)
    active = 0
    peak = 0
    lock = threading.Lock()
    entered_first = threading.Event()
    release_first = threading.Event()

    async def worker(is_first: bool) -> None:
        nonlocal active, peak
        async with gate:
            with lock:
                active += 1
                peak = max(peak, active)
            if is_first:
                entered_first.set()
                await asyncio.to_thread(release_first.wait, 5)
            else:
                await asyncio.sleep(0.02)
            with lock:
                active -= 1

    t1 = threading.Thread(target=lambda: asyncio.run(worker(True)))
    t2 = threading.Thread(target=lambda: asyncio.run(worker(False)))
    t1.start()
    assert entered_first.wait(timeout=5)
    t2.start()
    time.sleep(0.05)
    assert peak == 1
    release_first.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert peak == 1 and active == 0


@pytest.mark.parametrize("when", ["queued", "in_transit", "delivered"])
def test_cancelled_runner_hands_off_exactly_one_slot(when):
    async def run():
        gate = cloud_marketplace._ProcessSlotGate(1)
        await gate.acquire()
        first = asyncio.create_task(gate.acquire())
        second = asyncio.create_task(gate.acquire())
        await asyncio.sleep(0)  # Both waiters have queued.
        if when == "queued":
            first.cancel()
        gate.release()
        if when == "delivered":
            await asyncio.sleep(0)  # Future resolved, task has not resumed yet.
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert await asyncio.wait_for(second, timeout=1)
        third = asyncio.create_task(gate.acquire())
        await asyncio.sleep(0)
        assert not third.done()
        gate.release()
        assert await asyncio.wait_for(third, timeout=1)
        gate.release()

    asyncio.run(run())


def test_approved_photos_load_only_after_runner_slot_acquired(monkeypatch):
    monkeypatch.setenv("ANTEROOM_CLOUD_MARKETPLACES", "poshmark")
    monkeypatch.setenv("ANTEROOM_PROCESS_ROLE", "worker")
    load_calls: list[int] = []
    gate = cloud_marketplace._ProcessSlotGate(1)

    async def worker_session(fn, *args):
        return ({"cookies": [], "user_agent": "UA"}, "", 1) if fn is cloud_marketplace.cloud_sessions.read_credentials_fresh else {}

    def fake_load(approved):
        load_calls.append(len(approved))
        return [{"id": "p1", "base64": "YWJj", "mime_type": "image/jpeg"}]

    async def runner(*_args):
        return {"result": {"ok": True}}

    monkeypatch.setattr(cloud_marketplace, "in_worker_session", worker_session)
    monkeypatch.setattr(cloud_marketplace, "_load_approved_photos", fake_load)
    monkeypatch.setattr(cloud_marketplace, "_run_subprocess", runner)
    monkeypatch.setattr(cloud_marketplace, "_runner_slots", lambda: gate)

    async def run():
        await gate.acquire()
        task = asyncio.create_task(
            cloud_marketplace.execute_local(
                "poshmark",
                {"type": "marketplace.execute", "job_id": "job-photo", "payload": {}},
                approved_photos=[{"id": "p1", "storage_key": "k1"}],
            )
        )
        await asyncio.sleep(0.05)
        # While queued waiting for the slot, no photos are read or base64-encoded.
        assert load_calls == []
        assert worker_pressure.runner_state()["waiting_payload_mb"] == 0
        gate.release()
        result = await task
        assert result == {"ok": True}
        assert load_calls == [1]

    with use(for_seller(SELLER)):
        asyncio.run(run())


def test_check_cloud_sellers_bounds_concurrent_sellers(monkeypatch):
    from anteroom.services import cloud_sessions, hosted_sale_checks

    monkeypatch.setattr(hosted_sale_checks, "MAX_CONCURRENT_CLOUD_SELLERS", 2)
    monkeypatch.setattr(cloud_sessions, "SUPPORTED_CLOUD_MARKETPLACES", ("poshmark",))
    monkeypatch.setattr(cloud_sessions, "active_owners", lambda _engine, _mp: [f"seller-{i}" for i in range(6)])

    active = 0
    peak = 0

    async def fake_check(seller: str, markets: tuple[str, ...]) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1

    monkeypatch.setattr(hosted_sale_checks, "check_cloud_seller", fake_check)
    asyncio.run(hosted_sale_checks.check_cloud_sellers(object()))
    assert peak == 2

