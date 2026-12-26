"""Regression tests for concurrent seller edits during chunked automation runs."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from anteroom.models.automation import Automation, AutomationApproval, AutomationRun, ItemPriceBaseline
from anteroom.models.conversation import Conversation
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.queries import RevisionConflict
from anteroom.services import automation_scheduler as sched
from anteroom.services import automations, listing_persistence

NOW = datetime(2026, 10, 26, 16, 0, tzinfo=UTC)


def _seed_items_and_run(session_factory, count: int) -> tuple[str, str, list[str]]:
    db = session_factory()
    try:
        conv_ids: list[str] = []
        for i in range(count):
            conv = Conversation(title=f"Chunk Item {i:02d}", status="active")
            db.add(conv)
            db.commit()
            db.refresh(conv)
            listing_persistence.save_revision(
                db,
                conv.id,
                {
                    "title": f"Chunk Item {i:02d}",
                    "description": f"Original description {i:02d}",
                    "price": 50.0,
                    "department": "Men",
                    "category_path": "Shirts",
                    "brand": "Nike",
                },
                "test",
            )
            db.add(
                MarketplaceListing(
                    conversation_id=conv.id,
                    marketplace="ebay",
                    state="published",
                    listing_id=f"100000000{i}",
                    listing_url=f"https://www.ebay.com/itm/100000000{i}",
                    created_at=(NOW - timedelta(days=75)).replace(tzinfo=None),
                )
            )
            db.commit()
            conv_ids.append(conv.id)

        created = automations.create_automation(
            db,
            {
                "name": "Chunk concurrency 60d price drop",
                "timezone": "UTC",
                "schedule": {"kind": "daily", "time": "09:00"},
                "filters": {"min_age_days": 60},
                "actions": [{"type": "price", "mode": "percent", "value": 10, "floor": 15, "repeat": "step"}],
                "marketplaces": ["ebay"],
                "activate": True,
            },
            now=NOW,
        )
        run = AutomationRun(
            automation_id=created["id"],
            scheduled_for=NOW.replace(tzinfo=None),
            origin="manual",
            status="running",
            dry_run=False,
            attempt_count=1,
            started_at=NOW.replace(tzinfo=None),
        )
        db.add(run)
        db.commit()
        return run.id, created["id"], conv_ids
    finally:
        db.close()


def test_chunked_apply_local_retries_on_concurrent_seller_edit_and_preserves_changes(migrated_engine, monkeypatch):
    """A seller edit committed after _preload_chunk must never be clobbered by stale preloaded data."""
    factory = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", factory)

    # 4 items: item 0 runs via _start_item; items 1..3 run in one _settle_chunk transaction.
    run_id, auto_id, conv_ids = _seed_items_and_run(factory, 4)
    chunk_ids = sorted(conv_ids[1:])
    target_id = chunk_ids[-1]
    earlier_chunk_ids = chunk_ids[:-1]

    orig_preload = sched._preload_chunk
    seller_rev_id: str | None = None

    def preload_then_concurrent_edit(db, run, automation, chunk, actions):
        nonlocal seller_rev_id
        preloaded, may_enqueue = orig_preload(db, run, automation, chunk, actions)
        # Simulate a seller saving an edit in a separate session after _preload_chunk
        # cached rev1, before the chunk settles earlier items and reaches target_id.
        seller_db = factory()
        try:
            _prev_rev, prev_doc = automations._current(seller_db, target_id)
            assert prev_doc is not None
            edited = dict(prev_doc)
            edited["title"] = "Seller Concurrent Title"
            edited["description"] = "Seller Concurrent Description"
            saved = listing_persistence.save_revision(seller_db, target_id, edited, "user_form")
            seller_rev_id = saved.id
        finally:
            seller_db.close()
        return preloaded, may_enqueue

    monkeypatch.setattr(sched, "_preload_chunk", preload_then_concurrent_edit)
    asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    assert seller_rev_id is not None

    verify_db = factory()
    try:
        run = verify_db.get(AutomationRun, run_id)
        assert run is not None
        assert run.status == "completed"
        outcomes = (run.summary or {}).get("items") or []
        assert len(outcomes) == 4
        assert all(entry["ok"] and entry["next_price"] == 45.0 for entry in outcomes)

        # Earlier items in the chunk must remain committed (savepoint rollback did not abort the chunk).
        for cid in earlier_chunk_ids:
            rev, doc = automations._current(verify_db, cid)
            assert rev is not None and doc is not None
            assert doc["price"] == 45.0

        # Target item must keep the seller's concurrent title/description AND apply the price drop on top.
        final_rev, final_doc = automations._current(verify_db, target_id)
        assert final_rev is not None and final_doc is not None
        assert final_rev.parent_revision_id == seller_rev_id
        assert final_doc["title"] == "Seller Concurrent Title"
        assert final_doc["description"] == "Seller Concurrent Description"
        assert final_doc["price"] == 45.0

        # Approval snapshot for target_id must match fresh DB state (Conversation refreshed after retry).
        approval = (
            verify_db.query(AutomationApproval)
            .filter(
                AutomationApproval.automation_id == auto_id,
                AutomationApproval.conversation_id == target_id,
            )
            .one()
        )
        fresh_basis, fresh_targets = automations.approval_snapshot(verify_db, target_id, ["ebay"])
        assert approval.review_basis == fresh_basis
        assert approval.targets == fresh_targets
    finally:
        verify_db.close()


def test_chunked_apply_local_exhausted_conflicts_fail_single_item_without_rolling_back_chunk(migrated_engine, monkeypatch):
    """Persistent RevisionConflict on one item fails only that item and keeps earlier chunk writes intact."""
    factory = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", factory)

    run_id, auto_id, conv_ids = _seed_items_and_run(factory, 4)
    chunk_ids = sorted(conv_ids[1:])
    target_id = chunk_ids[-1]
    earlier_chunk_ids = chunk_ids[:-1]

    orig_save = listing_persistence.save_revision
    conflict_attempts = 0

    def flaky_save(db, conv_id, *args, **kwargs):
        nonlocal conflict_attempts
        if conv_id == target_id:
            conflict_attempts += 1
            assert kwargs.get("expected_revision_id") is not None
            raise RevisionConflict("simulated persistent conflict")
        return orig_save(db, conv_id, *args, **kwargs)

    monkeypatch.setattr(listing_persistence, "save_revision", flaky_save)
    asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    assert conflict_attempts == automations._LOCAL_REVISION_RETRIES

    verify_db = factory()
    try:
        run = verify_db.get(AutomationRun, run_id)
        assert run is not None
        assert run.status == "completed"
        by_id = {entry["conversation_id"]: entry for entry in (run.summary or {}).get("items") or []}
        assert by_id[target_id]["ok"] is False
        assert "changed" in (by_id[target_id]["error"] or "").lower()

        # Earlier items in the same chunk must still be persisted.
        for cid in earlier_chunk_ids:
            assert by_id[cid]["ok"] is True
            _rev, doc = automations._current(verify_db, cid)
            assert doc is not None and doc["price"] == 45.0

        # Target item's price was not mutated.
        _rev, target_doc = automations._current(verify_db, target_id)
        assert target_doc is not None and target_doc["price"] == 50.0
    finally:
        verify_db.close()


def test_chunked_apply_local_skips_item_marked_sold_concurrently(migrated_engine, monkeypatch):
    """If an item is edited and marked sold after _preload_chunk, retry stops without mutating it."""
    factory = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", factory)

    run_id, auto_id, conv_ids = _seed_items_and_run(factory, 3)
    chunk_ids = sorted(conv_ids[1:])
    target_id = chunk_ids[-1]
    earlier_id = chunk_ids[0]

    orig_preload = sched._preload_chunk

    def preload_then_mark_sold(db, run, automation, chunk, actions):
        preloaded, may_enqueue = orig_preload(db, run, automation, chunk, actions)
        seller_db = factory()
        try:
            _prev_rev, prev_doc = automations._current(seller_db, target_id)
            assert prev_doc is not None
            edited = dict(prev_doc)
            edited["title"] = "Sold Item Title"
            listing_persistence.save_revision(seller_db, target_id, edited, "user_form")
            conv = seller_db.get(Conversation, target_id)
            assert conv is not None
            conv.status = "sold"
            seller_db.commit()
        finally:
            seller_db.close()
        return preloaded, may_enqueue

    monkeypatch.setattr(sched, "_preload_chunk", preload_then_mark_sold)
    asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    verify_db = factory()
    try:
        run = verify_db.get(AutomationRun, run_id)
        assert run is not None
        by_id = {entry["conversation_id"]: entry for entry in (run.summary or {}).get("items") or []}
        assert by_id[earlier_id]["ok"] is True
        assert by_id[target_id]["ok"] is False
        assert "sold" in (by_id[target_id]["error"] or "").lower()

        _rev, target_doc = automations._current(verify_db, target_id)
        assert target_doc is not None
        assert target_doc["title"] == "Sold Item Title"
        assert target_doc["price"] == 50.0
    finally:
        verify_db.close()


def test_chunked_rollback_undoes_earlier_item_price_revision_and_baseline(migrated_engine, monkeypatch):
    """Rolling back a failed chunk must undo earlier items' savepoint-released writes on SQLite too."""
    factory = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", factory)

    # 3 items: item 0 runs via _start_item; items 1..2 run in one _settle_chunk transaction.
    run_id, auto_id, conv_ids = _seed_items_and_run(factory, 3)
    chunk_ids = sorted(conv_ids[1:])
    first_chunk_id, second_chunk_id = chunk_ids[0], chunk_ids[1]

    seed_db = factory()
    try:
        initial_listing = seed_db.query(Listing).filter(Listing.conversation_id == first_chunk_id).one()
        initial_rev_id = initial_listing.current_revision_id
        assert initial_rev_id is not None
        assert (
            seed_db.query(ListingRevision).filter(ListingRevision.conversation_id == first_chunk_id).count()
            == 1
        )
        assert seed_db.get(ItemPriceBaseline, first_chunk_id) is None
    finally:
        seed_db.close()

    orig_settle_item = sched._settle_item

    def fail_on_second_chunk_item(db, run, automation, item, actions, now, stepped, **kwargs):
        if item["conversation_id"] == second_chunk_id:
            raise RuntimeError("boom on second chunk item")
        return orig_settle_item(db, run, automation, item, actions, now, stepped, **kwargs)

    monkeypatch.setattr(sched, "_settle_item", fail_on_second_chunk_item)

    with pytest.raises(RuntimeError, match="boom on second chunk item"):
        asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    verify_db = factory()
    try:
        run = verify_db.get(AutomationRun, run_id)
        assert run is not None
        # Only item 0 from _start_item was committed.
        assert [entry["conversation_id"] for entry in (run.summary or {}).get("items") or []] == [conv_ids[0]]

        # Item 1 in the rolled-back chunk must have ZERO persisted writes:
        # price, current_revision_id, ListingRevision count, ItemPriceBaseline, jobs, approvals.
        listing_after = verify_db.query(Listing).filter(Listing.conversation_id == first_chunk_id).one()
        assert listing_after.current_revision_id == initial_rev_id
        rev_after, doc_after = automations._current(verify_db, first_chunk_id)
        assert rev_after is not None and rev_after.id == initial_rev_id
        assert doc_after is not None and doc_after["price"] == 50.0
        assert (
            verify_db.query(ListingRevision).filter(ListingRevision.conversation_id == first_chunk_id).count()
            == 1
        )
        assert verify_db.get(ItemPriceBaseline, first_chunk_id) is None
        assert (
            verify_db.query(Job)
            .filter(Job.conversation_id == first_chunk_id, Job.current_step == "automation")
            .count()
            == 0
        )
        assert (
            verify_db.query(AutomationApproval)
            .filter(
                AutomationApproval.automation_id == auto_id,
                AutomationApproval.conversation_id == first_chunk_id,
            )
            .count()
            == 0
        )
    finally:
        verify_db.close()

    # Retrying without the fault must apply the 10% stepped price drop only once (50 -> 45, not 40.5).
    monkeypatch.setattr(sched, "_settle_item", orig_settle_item)
    asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    retry_db = factory()
    try:
        run = retry_db.get(AutomationRun, run_id)
        assert run is not None and run.status == "completed"
        for cid in chunk_ids:
            _rev, doc = automations._current(retry_db, cid)
            assert doc is not None and doc["price"] == 45.0
            baseline = retry_db.get(ItemPriceBaseline, cid)
            assert baseline is not None and baseline.original_price == 50.0
    finally:
        retry_db.close()


def test_chunked_run_falls_back_to_per_item_executor_when_regenerate_added_mid_run(migrated_engine, monkeypatch):
    """Adding a regenerate action between chunks must bail out of chunking and run the per-item executor."""
    factory = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", factory)
    monkeypatch.setattr(sched, "ITEM_CHUNK_SIZE", 2)

    # 5 items: item 0 via _start_item, items 1..2 in chunk 1, items 3..4 in chunk 2.
    run_id, auto_id, conv_ids = _seed_items_and_run(factory, 5)
    chunk1_ids = conv_ids[1:3]
    chunk2_ids = conv_ids[3:5]

    orig_settle_chunk = sched._settle_chunk
    orig_settle_item = sched._settle_item
    chunk_results: list[tuple[list[str], bool]] = []
    settle_calls: list[tuple[str, bool]] = []
    executor_calls: list[tuple[str, dict, list[str]]] = []

    def spy_settle_chunk(db, rid, aid, chunk, now):
        settled = orig_settle_chunk(db, rid, aid, chunk, now)
        chunk_ids = [item["conversation_id"] for item in chunk]
        chunk_results.append((chunk_ids, settled))
        # After chunk 1 commits, simulate the seller adding a regenerate action before chunk 2 loads.
        if len(chunk_results) == 1:
            edit_db = factory()
            try:
                auto = edit_db.get(Automation, auto_id)
                assert auto is not None
                auto.actions = list(auto.actions or []) + [{"type": "regenerate"}]
                edit_db.commit()
            finally:
                edit_db.close()
        return settled

    def spy_settle_item(db, run, automation, item, actions, now, stepped, **kwargs):
        settle_calls.append((item["conversation_id"], stepped is not None))
        return orig_settle_item(db, run, automation, item, actions, now, stepped, **kwargs)

    async def fake_executor(item, action, markets, _context):
        executor_calls.append((item["conversation_id"], action, list(markets)))
        return {"ok": True, "revision_id": None}

    monkeypatch.setattr(sched, "_settle_chunk", spy_settle_chunk)
    monkeypatch.setattr(sched, "_settle_item", spy_settle_item)

    asyncio.run(sched._execute_items(run_id, auto_id, NOW, fake_executor))

    # Chunk 1 settled in bulk; chunk 2 bailed out cleanly without mutating items.
    assert chunk_results == [
        (chunk1_ids, True),
        (chunk2_ids, False),
    ]

    # Executor ran only for chunk 2 items, with the newly added regenerate action.
    assert [cid for cid, _action, _markets in executor_calls] == chunk2_ids
    assert all(action["type"] == "regenerate" and markets == ["ebay"] for _cid, action, markets in executor_calls)

    # Every item settled exactly once: item 0 and chunk 1 with stepped=None, chunk 2 with stepped!=None.
    assert len(settle_calls) == 5
    stepped_by_id = dict(settle_calls)
    assert stepped_by_id[conv_ids[0]] is False
    assert all(stepped_by_id[cid] is False for cid in chunk1_ids)
    assert all(stepped_by_id[cid] is True for cid in chunk2_ids)

    verify_db = factory()
    try:
        run = verify_db.get(AutomationRun, run_id)
        assert run is not None and run.status == "completed"
        outcomes = (run.summary or {}).get("items") or []
        assert [entry["conversation_id"] for entry in outcomes] == conv_ids
        assert all(entry["ok"] for entry in outcomes)

        by_id = {entry["conversation_id"]: entry for entry in outcomes}
        for cid in [conv_ids[0], *chunk1_ids]:
            assert all(r["type"] != "regenerate" for r in by_id[cid]["remote"])
        for cid in chunk2_ids:
            assert any(r["type"] == "regenerate" and r["ok"] is True for r in by_id[cid]["remote"])

        for cid in conv_ids:
            _rev, doc = automations._current(verify_db, cid)
            assert doc is not None and doc["price"] == 45.0
    finally:
        verify_db.close()
