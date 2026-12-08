"""Regression and invariant tests for #2812: leases, locks, strict confirm, permits, deadlines, and auditor."""
from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import pkgutil
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

import anteroom.providers as providers_pkg
import anteroom.routes as routes_pkg
import anteroom.services as services_pkg
from anteroom.database_pool import DiagnosticQueuePool
from anteroom.models.automation import MarketplaceRelistRule
from anteroom.models.conversation import Conversation
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import (
    api_job_lock,
    chrome_wait_connections,
    draft_scheduling,
    marketplace_delist,
    marketplace_write_permit as permits,
    native_marketplaces,
    process_handoff,
    provider_deadlines,
    runtime_invariant_auditor,
)


def _seed_conversation_and_revision(db: Session) -> tuple[Conversation, Listing, ListingRevision]:
    conv = Conversation(id=str(uuid.uuid4()), title="Vintage Jacket")
    db.add(conv)
    db.flush()
    rev = ListingRevision(
        id=str(uuid.uuid4()),
        conversation_id=conv.id,
        source="user",
        listing_json={"title": "Vintage Jacket", "price": 45.0},
    )
    db.add(rev)
    db.flush()
    listing = Listing(conversation_id=conv.id, current_revision_id=rev.id)
    db.add(listing)
    db.commit()
    return conv, listing, rev


# ---------------------------------------------------------------------------
# B1: _open_job cleanup when _store fails after repo.create + claim_api_job
# ---------------------------------------------------------------------------

def test_open_job_releases_lease_photos_and_fails_job_if_store_raises(migrated_engine, monkeypatch):
    SessionFactory = sessionmaker(bind=migrated_engine, expire_on_commit=False)
    with SessionFactory() as db:
        conv, _listing, rev = _seed_conversation_and_revision(db)

        released_snapshots: list[dict] = []
        monkeypatch.setattr("anteroom.services.approved_photos.release", lambda snap: released_snapshots.append(snap))
        monkeypatch.setattr(
            native_marketplaces,
            "_store",
            lambda *_a, **_kw: (_ for _ in ()).throw(native_marketplaces.NativeMarketplaceError(409, "conflict")),
        )

        snapshot = {"title": "Vintage Jacket", "_approved_photos": [{"id": "p1"}]}
        body = native_marketplaces.ListRequest(revision_id=rev.id, confirm=True)
        with pytest.raises(native_marketplaces.NativeMarketplaceError, match="conflict"):
            native_marketplaces._open_job(
                db, conv.id, "ebay", body, "list", snapshot, [], False, None, None, False,
            )

        jobs = db.scalars(select(Job).where(Job.conversation_id == conv.id)).all()
        assert len(jobs) == 1
        assert jobs[0].status == "failed"
        assert jobs[0].id not in api_job_lock.process_leases()._live
        assert released_snapshots == [snapshot]


def test_open_job_restores_listing_record_out_of_busy_state_if_progress_raises(migrated_engine, monkeypatch):
    SessionFactory = sessionmaker(bind=migrated_engine, expire_on_commit=False)
    with SessionFactory() as db:
        conv, _listing, rev = _seed_conversation_and_revision(db)

        released_snapshots: list[dict] = []
        monkeypatch.setattr("anteroom.services.approved_photos.release", lambda snap: released_snapshots.append(snap))
        monkeypatch.setattr(
            native_marketplaces,
            "_progress",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("progress db write failed")),
        )

        snapshot = {"title": "Vintage Jacket", "_approved_photos": [{"id": "p1"}]}
        body = native_marketplaces.ListRequest(revision_id=rev.id, confirm=True)
        with pytest.raises(RuntimeError, match="progress db write failed"):
            native_marketplaces._open_job(
                db, conv.id, "ebay", body, "list", snapshot, [], False, None, None, False,
            )

        jobs = db.scalars(select(Job).where(Job.conversation_id == conv.id)).all()
        assert len(jobs) == 1
        assert jobs[0].status == "failed"
        assert jobs[0].id not in api_job_lock.process_leases()._live
        row = db.scalar(
            select(MarketplaceListing).where(
                MarketplaceListing.conversation_id == conv.id,
                MarketplaceListing.marketplace == "ebay",
            )
        )
        assert row is not None and row.state == "not_saved"
        assert released_snapshots == [snapshot]


# ---------------------------------------------------------------------------
# B2: process_handoff anchors lease timestamp to call start, not return time
# ---------------------------------------------------------------------------

def test_process_handoff_anchors_renewed_timestamp_before_slow_hold(monkeypatch):
    process_handoff.reset()
    monkeypatch.setattr(process_handoff, "LEASE_S", 1.0)
    monkeypatch.setattr(process_handoff, "RENEW_S", 0.2)

    events: list[str] = []
    call_count = 0

    def slow_then_error_hold(_engine, _name="schedulers"):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # Takes 0.55s (< 0.8s safety margin), starts schedulers anchored to call_started.
            time.sleep(0.55)
            return True
        # 0.30s later, elapsed since call_started is 0.85s >= 0.8s (whereas elapsed since
        # return time would only be 0.30s < 0.8s): must stop immediately.
        time.sleep(0.30)
        raise SQLAlchemyError("temporary db blip")

    def start():
        events.append("start")
        return lambda: events.append("stop")

    monkeypatch.setattr(process_handoff, "hold", slow_then_error_hold)
    monkeypatch.setattr(process_handoff, "release", lambda _e: events.append("release"))
    monkeypatch.setattr(process_handoff, "release_routes", lambda _e: events.append("routes"))

    async def exercise():
        task = asyncio.create_task(
            process_handoff.lead("engine", {"schedulers": start}, lambda: events.append("drain"))
        )
        for _ in range(100):
            if "stop" in events:
                break
            await asyncio.sleep(0.02)
        assert "stop" in events, "Slow hold followed by DB error must stop schedulers immediately (no split-brain)"
        process_handoff.begin_draining()
        await asyncio.wait_for(task, 2)

    try:
        asyncio.run(exercise())
    finally:
        process_handoff.reset()


def test_process_handoff_stops_schedulers_when_slow_hold_returns_true_past_safety_margin(monkeypatch):
    process_handoff.reset()
    monkeypatch.setattr(process_handoff, "LEASE_S", 1.0)
    monkeypatch.setattr(process_handoff, "RENEW_S", 0.2)

    events: list[str] = []
    call_count = 0

    def fast_then_slow_true_hold(_engine, _name="schedulers"):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return True
        # Slow hold returns True after consuming >= LEASE_S - RENEW_S (0.8s): must stop!
        time.sleep(0.85)
        return True

    def start():
        events.append("start")
        return lambda: events.append("stop")

    monkeypatch.setattr(process_handoff, "hold", fast_then_slow_true_hold)
    monkeypatch.setattr(process_handoff, "release", lambda _e: events.append("release"))
    monkeypatch.setattr(process_handoff, "release_routes", lambda _e: events.append("routes"))

    async def exercise():
        task = asyncio.create_task(
            process_handoff.lead("engine", {"schedulers": start}, lambda: events.append("drain"))
        )
        for _ in range(150):
            if "stop" in events:
                break
            await asyncio.sleep(0.02)
        assert "stop" in events, "Slow hold returning True past LEASE_S - RENEW_S must stop schedulers immediately"
        process_handoff.begin_draining()
        await asyncio.wait_for(task, 2)

    try:
        asyncio.run(exercise())
    finally:
        process_handoff.reset()


# ---------------------------------------------------------------------------
# B3: Exhaustive StrictBool sweep across every Pydantic confirm field
# ---------------------------------------------------------------------------

def _iter_pydantic_models_with_confirm() -> list[tuple[str, type[BaseModel]]]:
    found: dict[tuple[str, str], type[BaseModel]] = {}
    for pkg in (routes_pkg, services_pkg):
        for info in pkgutil.walk_packages(pkg.__path__, prefix=f"{pkg.__name__}."):
            try:
                module = importlib.import_module(info.name)
            except Exception:  # noqa: BLE001 - optional desktop-only modules on non-macOS
                continue
            for _name, obj in inspect.getmembers(module, inspect.isclass):
                if (
                    obj is not BaseModel
                    and issubclass(obj, BaseModel)
                    and obj.__module__ == module.__name__
                    and "confirm" in obj.model_fields
                ):
                    found[(obj.__module__, obj.__qualname__)] = obj
    return [(f"{mod}.{qual}", cls) for (mod, qual), cls in sorted(found.items())]


def test_every_pydantic_confirm_field_rejects_coerced_non_booleans():
    models = _iter_pydantic_models_with_confirm()
    assert len(models) >= 8, f"Expected >= 8 Pydantic models with confirm field, found {len(models)}"
    bad_models: list[str] = []
    for label, model_cls in models:
        field_info = model_cls.model_fields["confirm"]
        # Validate through TypeAdapter on the exact field definition or strict model config.
        strict_model = bool(model_cls.model_config.get("strict"))
        if strict_model:
            continue
        from pydantic import TypeAdapter

        adapter = TypeAdapter(field_info.annotation)
        # Re-attach field metadata (e.g. Strict())
        from typing import Annotated

        if field_info.metadata:
            adapter = TypeAdapter(Annotated[(field_info.annotation, *field_info.metadata)])
        for coerced in ("true", "yes", 1):
            try:
                adapter.validate_python(coerced)
            except ValidationError:
                continue
            bad_models.append(f"{label} accepted {coerced!r}")
            break
    assert not bad_models, f"Pydantic models with non-strict confirm fields: {bad_models}"


# ---------------------------------------------------------------------------
# B4: Cancellation during _open_delist and _open_check never leaks job leases
# ---------------------------------------------------------------------------

def test_delist_cancellation_during_open_delist_releases_lease_and_fails_job(migrated_engine, monkeypatch):
    SessionFactory = sessionmaker(bind=migrated_engine, expire_on_commit=False)
    entered = threading.Event()
    proceed = threading.Event()
    claimed_ids: list[str] = []

    with SessionFactory() as db:
        conv, _listing, rev = _seed_conversation_and_revision(db)
        conv_id = conv.id
        rev_id = rev.id

    def fake_in_worker(fn, *args, **kwargs):
        async def _run():
            def _work():
                with SessionFactory() as session:
                    return fn(session, *args, **kwargs)
            return await asyncio.to_thread(_work)
        return _run()

    def slow_open_delist(db, cid, markets, confirm, expected, sale_id, requested_by, relist_rule_id):
        job = Job(
            id=str(uuid.uuid4()),
            conversation_id=cid,
            approved_revision_id=rev_id,
            status="dispatched",
            current_step="native_delist",
            listing_snapshot={"delist": markets},
        )
        db.add(job)
        db.commit()
        api_job_lock.claim_api_job(db, job.id)
        claimed_ids.append(job.id)
        entered.set()
        proceed.wait(5)
        return markets, {"ebay": {"listing_id": "123", "url": "https://ebay.com/itm/123"}}, job.id, set()

    monkeypatch.setattr("anteroom.database.in_worker_session", fake_in_worker)
    monkeypatch.setattr(marketplace_delist, "_open_delist", slow_open_delist)

    async def exercise():
        task = asyncio.create_task(marketplace_delist.delist(conv_id, ["ebay"], confirm=True))
        await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert len(claimed_ids) == 1
    job_id = claimed_ids[0]
    assert job_id not in api_job_lock.process_leases()._live
    with SessionFactory() as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == "failed"


def test_check_result_cancellation_during_open_check_releases_lease_and_fails_job(migrated_engine, monkeypatch):
    SessionFactory = sessionmaker(bind=migrated_engine, expire_on_commit=False)
    entered = threading.Event()
    proceed = threading.Event()
    claimed_ids: list[str] = []

    with SessionFactory() as db:
        conv, _listing, rev = _seed_conversation_and_revision(db)
        conv_id = conv.id
        rev_id = rev.id

    def fake_in_worker(fn, *args, **kwargs):
        async def _run():
            def _work():
                with SessionFactory() as session:
                    return fn(session, *args, **kwargs)
            return await asyncio.to_thread(_work)
        return _run()

    def slow_open_check(db, cid, marketplace, body, expected_job):
        job = Job(
            id=str(uuid.uuid4()),
            conversation_id=cid,
            approved_revision_id=rev_id,
            status="dispatched",
            current_step=f"native_{marketplace}_check",
            listing_snapshot={},
        )
        db.add(job)
        db.commit()
        api_job_lock.claim_api_job(db, job.id)
        claimed_ids.append(job.id)
        entered.set()
        proceed.wait(5)
        return {"job_id": job.id, "state": "unknown"}, {}, None, None, job.id, {}

    monkeypatch.setattr("anteroom.database.in_worker_session", fake_in_worker)
    monkeypatch.setattr(native_marketplaces, "in_worker_session", fake_in_worker)
    monkeypatch.setattr(native_marketplaces, "_open_check", slow_open_check)

    async def exercise():
        task = asyncio.create_task(native_marketplaces.check_result(conv_id, "ebay"))
        await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert len(claimed_ids) == 1
    job_id = claimed_ids[0]
    assert job_id not in api_job_lock.process_leases()._live
    with SessionFactory() as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == "failed"


# ---------------------------------------------------------------------------
# B5: Cross-machine start_gate(db) advisory lock + unschedule_on_edit row lock
# ---------------------------------------------------------------------------

def test_check_reset_mark_and_followup_use_cross_machine_start_gate():
    # Verify all five serialized entry points pass `db` to start_gate(db) (cross-machine pg_advisory_xact_lock).
    for fn in (
        native_marketplaces._open_check,
        native_marketplaces._settle_check,
        native_marketplaces.reset,
        marketplace_delist.mark,
        marketplace_delist._start_followup_delete,
    ):
        source = inspect.getsource(fn)
        assert "start_gate(db)" in source, f"{fn.__qualname__} must use start_gate(db) for cross-machine locking"
        assert "start_gate()" not in source, f"{fn.__qualname__} must not use process-local start_gate()"


def test_unschedule_on_edit_blocks_on_concurrent_row_lock_in_postgres(migrated_engine):
    SessionFactory = sessionmaker(bind=migrated_engine, expire_on_commit=False)
    with SessionFactory() as db:
        conv, listing, rev = _seed_conversation_and_revision(db)
        listing.scheduled_status = "scheduled"
        listing.scheduled_revision_id = rev.id
        listing.scheduled_confirmed_at = datetime.now(UTC)
        listing.scheduled_marketplaces = ["ebay"]
        listing.scheduled_publish_at = datetime.now(UTC) + timedelta(hours=2)
        db.commit()
        conv_id = conv.id

    if migrated_engine.dialect.name != "postgresql":
        # Verify the SQL query uses FOR UPDATE even on SQLite runs.
        assert ".with_for_update()" in inspect.getsource(draft_scheduling.unschedule_on_edit)
        with SessionFactory() as db:
            assert draft_scheduling.unschedule_on_edit(db, conv_id) is True
            db.commit()
        return

    # On Postgres: prove a concurrent FOR UPDATE lock on Listing actually blocks unschedule_on_edit.
    entered = threading.Event()
    finished = threading.Event()

    with SessionFactory() as holder:
        locked = holder.query(Listing).filter(Listing.conversation_id == conv_id).with_for_update().first()
        assert locked is not None

        def worker():
            with SessionFactory() as other:
                entered.set()
                draft_scheduling.unschedule_on_edit(other, conv_id)
                other.commit()
                finished.set()

        t = threading.Thread(target=worker)
        t.start()
        assert entered.wait(5)
        time.sleep(0.15)
        assert not finished.is_set(), "unschedule_on_edit must block until Listing FOR UPDATE lock releases"
        holder.rollback()
        t.join(timeout=5)
        assert finished.is_set()


# ---------------------------------------------------------------------------
# Runtime guard: MarketplaceWritePermit choke-point
# ---------------------------------------------------------------------------

def test_marketplace_write_permit_blocks_unsealed_mismatched_and_unconfirmed_writes():
    with pytest.raises(permits.InvariantViolationError):
        permits.require_permit(None, marketplace="ebay", action="list")

    forged = permits.MarketplaceWritePermit(
        source="seller_confirm",
        marketplace="ebay",
        action="list",
        conversation_id="c1",
        confirm=True,
        _seal=object(),
    )
    with pytest.raises(permits.InvariantViolationError):
        permits.require_permit(forged, marketplace="ebay", action="list")

    with pytest.raises(permits.InvariantViolationError):
        permits.for_seller_confirm("ebay", "list", "c1", confirm=False)

    with pytest.raises(permits.InvariantViolationError):
        permits.for_seller_confirm("all", "list", "c1", confirm=True)

    valid = permits.for_sale_delist_followup("poshmark", "c1", sale_id="s1", expected_listing_id="item-1")
    assert permits.require_permit(valid, marketplace="poshmark", action="delist", listing_id="item-1") is valid
    with pytest.raises(permits.InvariantViolationError):
        permits.require_permit(valid, marketplace="ebay", action="delist", listing_id="item-1")
    with pytest.raises(permits.InvariantViolationError):
        permits.require_permit(valid, marketplace="poshmark", action="delist", listing_id="item-2")

    # Calling _execute_step directly without a valid permit must fail immediately.
    with pytest.raises(permits.InvariantViolationError):
        asyncio.run(
            native_marketplaces._execute_step("j1", "c1", "ebay", "list", {}, {}, {}, permit=None)
        )


# ---------------------------------------------------------------------------
# Runtime guard: provider_deadlines total stream cap & method coverage
# ---------------------------------------------------------------------------

def test_provider_deadlines_enforces_total_stream_cap_on_slow_trickle(monkeypatch):
    monkeypatch.setattr(provider_deadlines, "STREAM_IDLE_SEC", 5.0)
    monkeypatch.setattr(provider_deadlines, "STREAM_TOTAL_DEADLINE_SEC", 0.08)

    class TrickleProvider:
        name = "chatgpt"

        async def chat(self):
            for i in range(50):
                await asyncio.sleep(0.03)
                yield f"chunk-{i}"

    wrapped = provider_deadlines.with_deadlines(TrickleProvider())

    async def consume():
        out = []
        async for chunk in wrapped.chat():
            out.append(chunk)
        return out

    with pytest.raises(provider_deadlines.ProviderStalled):
        asyncio.run(consume())


def test_all_provider_public_async_methods_are_covered_by_provider_deadlines():
    covered = provider_deadlines.COVERED_STREAM_METHODS | provider_deadlines.COVERED_CALL_METHODS
    # Explicit lifecycle/auth/session helpers that are not AI generation/search calls.
    allowed_non_deadline = {"close", "aclose", "login", "logout", "status", "check_auth", "refresh", "start", "stop"}
    uncovered: list[str] = []
    for info in pkgutil.iter_modules(providers_pkg.__path__, prefix=f"{providers_pkg.__name__}."):
        try:
            module = importlib.import_module(info.name)
        except Exception:  # noqa: BLE001 - optional desktop SDKs
            continue
        for cls_name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__ or not cls_name.endswith("Provider"):
                continue
            for method_name, member in inspect.getmembers(cls):
                if method_name.startswith("_") or method_name in covered or method_name in allowed_non_deadline:
                    continue
                if inspect.iscoroutinefunction(member) or inspect.isasyncgenfunction(member):
                    uncovered.append(f"{cls.__module__}.{cls_name}.{method_name}")
    assert not uncovered, f"Provider async methods bypassing provider_deadlines: {uncovered}"


# ---------------------------------------------------------------------------
# Runtime guard: external wait connection check & DiagnosticQueuePool slow warn
# ---------------------------------------------------------------------------

def test_external_wait_connection_guard_flags_ai_and_http_waits(migrated_engine, monkeypatch):
    chrome_wait_connections.watch(migrated_engine)
    monkeypatch.setattr(chrome_wait_connections, "strict", True)
    try:
        async def exercise():
            with migrated_engine.connect():
                with pytest.raises(chrome_wait_connections.ConnectionHeldDuringExternalWait, match="AI provider"):
                    chrome_wait_connections.check_released("AI provider")
                with pytest.raises(chrome_wait_connections.ConnectionHeldDuringExternalWait, match="HTTP"):
                    chrome_wait_connections.check_released("HTTP")

        asyncio.run(exercise())
    finally:
        chrome_wait_connections.unwatch(migrated_engine)


def test_diagnostic_queue_pool_warns_on_slow_checkout(monkeypatch, caplog):
    import anteroom.database_pool as pool_mod

    class _DummyConnection:
        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(pool_mod, "SLOW_HOLD_WARNING_SEC", 0.02)
    pool = DiagnosticQueuePool(creator=_DummyConnection, pool_size=2, max_overflow=0)
    try:
        with caplog.at_level(logging.WARNING, logger="anteroom.database_pool"):
            conn = pool.connect()
            try:
                time.sleep(0.05)
            finally:
                conn.close()
        assert any("Database connection held for" in rec.getMessage() for rec in caplog.records)
    finally:
        pool.dispose()


# ---------------------------------------------------------------------------
# Runtime guard: runtime_invariant_auditor & hosted /api/health scheduler status
# ---------------------------------------------------------------------------

def test_runtime_invariant_auditor_detects_all_five_impossible_states(migrated_engine, caplog):
    SessionFactory = sessionmaker(bind=migrated_engine, expire_on_commit=False)
    now = datetime.now(UTC)

    with SessionFactory() as db:
        conv, listing, rev = _seed_conversation_and_revision(db)
        rev2 = ListingRevision(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            source="user",
            listing_json={"title": "Secret Seller Item Title", "price": 55.0},
        )
        db.add(rev2)
        db.flush()

        # 1. Orphaned dispatched job with expired lease (> 15m ago)
        orphan_job = Job(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            approved_revision_id=rev.id,
            listing_snapshot={},
            status="dispatched",
            current_step="native_ebay_list",
            leased_until=now - timedelta(minutes=30),
        )
        # Completed job referenced by a busy listing
        done_job = Job(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            approved_revision_id=rev.id,
            listing_snapshot={},
            status="completed",
            current_step="native_poshmark_list",
        )
        db.add_all([orphan_job, done_job])
        db.flush()

        # 2. Stuck busy listing pointing to completed job
        db.add(MarketplaceListing(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            marketplace="poshmark",
            state="publishing",
            job_id=done_job.id,
        ))
        # 3. Stale scheduled draft (scheduled_revision_id != current_revision_id)
        listing.current_revision_id = rev2.id
        listing.scheduled_status = "scheduled"
        listing.scheduled_revision_id = rev.id
        listing.scheduled_confirmed_at = now
        # 4. Published listing missing BOTH listing_id and listing_url (breach)
        #    plus a healthy direct-published listing with listing_url only (must NOT trigger)
        db.add(MarketplaceListing(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            marketplace="ebay",
            state="published",
            listing_id=None,
            listing_url=None,
        ))
        db.add(MarketplaceListing(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            marketplace="depop",
            state="published",
            listing_id=None,
            listing_url="https://www.depop.com/products/seller-vintage-jacket/",
        ))
        # 5. Enabled relist rule exceeding hard cap 100
        db.add(MarketplaceRelistRule(
            id=str(uuid.uuid4()),
            marketplace="mercari",
            enabled=True,
            daily_cap=250,
        ))
        db.commit()

    with caplog.at_level(logging.ERROR, logger="anteroom.services.runtime_invariant_auditor"):
        counts = runtime_invariant_auditor.audit_once(migrated_engine, now=now)

    assert counts == {
        "orphaned_dispatched_jobs": 1,
        "stuck_busy_listings": 1,
        "stale_scheduled_drafts": 1,
        "published_without_listing_id": 1,
        "relist_cap_over_limit": 1,
    }
    assert any("Runtime state invariant breach detected:" in rec.getMessage() for rec in caplog.records)
    # Never leak seller titles into operator logs.
    assert all("Secret Seller Item Title" not in rec.getMessage() for rec in caplog.records)

    # On Postgres, also verify the restricted anteroom_api role can execute the SECURITY DEFINER function.
    if migrated_engine.dialect.name == "postgresql":
        from sqlalchemy import text

        with migrated_engine.begin() as conn:
            has_api_role = conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'"))
            if has_api_role:
                conn.execute(text("SET LOCAL ROLE anteroom_api"))
                row = conn.execute(
                    text("SELECT * FROM anteroom_private.audit_runtime_invariants(:cutoff)"),
                    {"cutoff": now - runtime_invariant_auditor.ORPHANED_LEASE_GRACE},
                ).mappings().one()
                assert int(row["orphaned_dispatched_jobs"]) == 1
                assert int(row["stuck_busy_listings"]) == 1
                assert int(row["stale_scheduled_drafts"]) == 1
                assert int(row["published_without_listing_id"]) == 1
                assert int(row["relist_cap_over_limit"]) == 1


def test_hosted_health_reports_scheduler_degraded_without_503():
    from anteroom.hosted import create_app

    app = create_app("https://health-test.supabase.co")
    with TestClient(app) as client:
        ok = client.get("/api/health")
        assert ok.status_code == 200
        assert ok.json()["status"] == "ok"
        assert ok.json()["scheduler_degraded"] is False
        app.state.scheduler_status["anteroom-sales"] = {"alive": False, "reason": "RuntimeError"}
        degraded = client.get("/api/health")
        # Stays HTTP 200 so Fly does not pull the sole web Machine out of service without restarting it.
        assert degraded.status_code == 200
        body = degraded.json()
        assert body["status"] == "ok"
        assert body["scheduler_degraded"] is True
        assert body["failed_schedulers"] == ["anteroom-sales"]


# ---------------------------------------------------------------------------
# Formal verification specs exist and define core invariants
# ---------------------------------------------------------------------------

def test_tla_formal_specs_exist_with_expected_invariants():
    formal_dir = Path(__file__).resolve().parents[3] / "docs" / "formal"
    handoff = (formal_dir / "ProcessHandoff.tla").read_text(encoding="utf-8")
    job_lock = (formal_dir / "MarketplaceJobLock.tla").read_text(encoding="utf-8")
    assert "SingleLeaderExclusion" in handoff
    assert "RunningImpliesDbLeaseUnexpired" in handoff
    assert "MutualExclusion" in job_lock
    assert "NoOrphanedLiveLease" in job_lock
    assert (formal_dir / "ProcessHandoff.cfg").is_file()
    assert (formal_dir / "MarketplaceJobLock.cfg").is_file()
