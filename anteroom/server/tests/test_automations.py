"""Scheduled automations: schedule math, one run per slot, age, original price, dry run, CLI, assistant."""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from anteroom.services import listing_persistence
from anteroom.cli.catalog import build_catalog_from_app
from anteroom.database import Base, get_db, in_worker_session, load_models
from anteroom.models.automation import AutomationApproval, AutomationRun, ItemPriceBaseline
from anteroom.models.conversation import Conversation
from anteroom.models.job import Job, JobEvent
from anteroom.models.listing import ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.queries import ListingRepo
from anteroom.routes import assistant as assistant_route
from anteroom.routes import automations as automations_route
from anteroom.routes import errors as errors_route
from anteroom.services import assistant_memory, automations
from anteroom.services.automation_pricing import drop_price
from anteroom.services.automation_prompt import draft_from_prompt
from anteroom.services.automation_schedule import advance_after_run, first_due, next_after, normalize_schedule, parse_cron
from anteroom.services.automation_scheduler import tick
from anteroom.services.business_assistant import add_message
from anteroom.services.photo_store import LocalPhotoStore

NOW = datetime(2026, 10, 26, 16, 0, tzinfo=UTC)
PROMPT = (
    "When an item reaches 60 days listed on eBay and Poshmark, delist and relist it "
    "and drop the price by 10%. Don't go below $15."
)


@pytest.fixture
def db(monkeypatch, tmp_path):
    load_models()
    engine = create_engine(f"sqlite:///{tmp_path / 'automations.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    # Runs and approvals open their own short sessions (database.in_worker_session).
    monkeypatch.setattr("anteroom.database.SessionLocal", factory)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_concurrent_automation_sessions_have_separate_connections(db):
    # Marketplace tasks query on different threads; sharing one SQLite handle can crash Python.
    engine = db.get_bind()
    with engine.connect() as first, engine.connect() as second:
        assert first.connection.driver_connection is not second.connection.driver_connection


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(automations_route.router)
    app.include_router(errors_route.router)
    app.include_router(assistant_route.router)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client


def _item(db, *, title, price, department, category, marketplace, days, status="active", brand="Nike", live_url=False):
    conv = Conversation(title=title, status=status)
    db.add(conv)
    db.commit()
    db.refresh(conv)
    listing_persistence.save_revision(db, conv.id, {
        "title": title, "price": price, "department": department,
        "category_path": category, "brand": brand,
    }, "test")
    db.add(MarketplaceListing(
        conversation_id=conv.id, marketplace=marketplace, state="published", listing_id=f"live-{conv.id}",
        listing_url=_listing_url(marketplace, conv.id) if live_url else None,
        created_at=NOW - timedelta(days=days),
    ))
    db.commit()
    return conv


def _listing_url(marketplace, conv_id):
    digest = hashlib.sha256(f"{marketplace}:{conv_id}".encode()).hexdigest()
    if marketplace == "ebay":
        return f"https://www.ebay.com/itm/{int(digest[:12], 16):012d}"
    if marketplace == "etsy":
        return f"https://www.etsy.com/listing/{int(digest[:10], 16) + 1}"
    if marketplace == "poshmark":
        return f"https://poshmark.com/listing/{digest[:24]}"
    if marketplace == "mercari":
        return f"https://www.mercari.com/us/item/m{int(digest[:8], 16):08d}/"
    if marketplace == "depop":
        return f"https://www.depop.com/products/{digest[:12]}/"
    raise ValueError(marketplace)


def _approval_body(row, **changes):
    return {"confirm": True, **{key: row[key] for key in ("action", "marketplaces", "revision_id", "review_token")}, **changes}


def test_schedule_daily_weekly_once_and_cron():
    daily = normalize_schedule({"cron": "30 9 * * *"})
    assert daily == {"kind": "daily", "time": "09:30"}
    weekly = parse_cron("0 9 * * 1,0")
    assert weekly["weekdays"] == [0, 6]
    once = normalize_schedule({"kind": "once", "at": "2026-11-03T09:00"})
    due = first_due(once, "America/Los_Angeles", NOW)
    assert due == datetime(2026, 11, 3, 17, 0, tzinfo=UTC)
    nxt = next_after(daily, "UTC", datetime(2026, 10, 26, 9, 30, tzinfo=UTC))
    assert nxt == datetime(2026, 10, 27, 9, 30, tzinfo=UTC)
    # Three missed mornings collapse to the next future slot after one catch-up.
    jumped = advance_after_run(daily, "UTC", datetime(2026, 10, 23, 9, 30, tzinfo=UTC), NOW)
    assert jumped == datetime(2026, 10, 27, 9, 30, tzinfo=UTC)


def test_prompt_drafts_the_sixty_day_rule_and_refuses_every_marketplace():
    draft = draft_from_prompt(PROMPT, timezone="America/Los_Angeles", now=NOW)
    assert draft["ready"] is True
    assert draft["filters"]["min_age_days"] == 60
    assert draft["marketplaces"] == ["ebay", "poshmark"]
    price = next(action for action in draft["actions"] if action["type"] == "price")
    assert price == {"type": "price", "mode": "percent", "value": 10.0, "floor": 15.0, "repeat": "step"}
    one_time = draft_from_prompt(
        "On 2026-11-03 at 9:00am, drop men's t-shirts by 10% on eBay. Don't go below $15.",
        now=NOW,
    )
    once_price = next(action for action in one_time["actions"] if action["type"] == "price")
    assert once_price["repeat"] == "once"
    assert any(action["type"] == "relist" for action in draft["actions"])
    assert all(action["type"] != "delist" for action in draft["actions"])
    assert draft["schedule"]["kind"] == "daily"
    vague = draft_from_prompt("Delist everything on all marketplaces tomorrow at 9am.", now=NOW)
    assert vague["ready"] is False
    assert any("marketplace" in issue.lower() for issue in vague["issues"])


def test_price_drop_uses_the_original_and_does_not_compound():
    basis, first = drop_price(100, 100, mode="percent", value=10, floor=15)
    assert (basis, first) == (100.0, 90.0)
    _basis, second = drop_price(100, first, mode="percent", value=10, floor=15)
    assert second == 90.0
    _basis, floored = drop_price(100, 100, mode="percent", value=50, floor=60)
    assert floored == 60.0
    _basis, amount = drop_price(40, 40, mode="amount", value=5, floor=15)
    assert amount == 35.0
    _basis, again = drop_price(40, amount, mode="amount", value=5, floor=15)
    assert again == 35.0
    _basis, held = drop_price(100, 81, mode="percent", value=10, floor=15)
    assert held == 81.0
    _basis, first_step = drop_price(100, 100, mode="percent", value=10, floor=15, repeat="step")
    _basis, second_step = drop_price(100, first_step, mode="percent", value=10, floor=15, repeat="step")
    _basis, third_step = drop_price(100, second_step, mode="percent", value=10, floor=15, repeat="step")
    assert (first_step, second_step, third_step) == (90.0, 80.0, 70.0)
    assert second_step != round(first_step * 0.9, 2)
    _basis, floored_step = drop_price(100, 80, mode="percent", value=10, floor=75, repeat="step")
    assert floored_step == 75.0
    _basis, held_floor = drop_price(100, 75, mode="percent", value=10, floor=75, repeat="step")
    assert held_floor == 75.0


def test_price_drop_never_stalls_on_small_percent_or_deep_step():
    # Small percent on a low-priced listing must still step by at least $0.01.
    basis, dropped = drop_price(1.00, 1.00, mode="percent", value=0.4, floor=0.10, repeat="once")
    assert (basis, dropped) == (1.0, 0.99)
    # Sub-cent positive amount drops also clamp to at least $0.01 (never zero-step).
    _basis, tiny_amt = drop_price(1.00, 1.00, mode="amount", value=0.004, floor=0.10, repeat="step")
    assert tiny_amt == 0.99
    # Recurring step drops must not stall after 1,000 rungs from original.
    basis, deep_step = drop_price(200.00, 90.00, mode="amount", value=0.10, floor=10.00, repeat="step")
    assert (basis, deep_step) == (200.0, 89.90)
    # Already below original by a non-multiple of step lands on the next rung strictly below current.
    _basis, mid_rung = drop_price(200.00, 89.95, mode="amount", value=0.10, floor=10.00, repeat="step")
    assert mid_rung == 89.90
    # Already at or below floor holds current without raising it.
    _basis, below_floor = drop_price(200.00, 5.00, mode="amount", value=0.10, floor=10.00, repeat="step")
    assert below_floor == 5.0
    # When current > original, first rung (original - step) is still strictly below current.
    _basis, above_orig = drop_price(100.00, 120.00, mode="amount", value=10.00, floor=15.00, repeat="step")
    assert above_orig == 90.0


def test_a_saved_task_is_still_there_in_a_new_session(db):
    created = automations.create_automation(db, {"prompt": PROMPT, "timezone": "America/Los_Angeles", "activate": True}, now=NOW)
    assert created["status"] == "active"
    db.expire_all()
    again = automations.get_automation(db, created["id"])
    assert again.name
    assert again.next_run_at is not None
    assert again.marketplaces == ["ebay", "poshmark"]


def test_activating_an_ambiguous_draft_is_refused(db):
    with pytest.raises(automations.AutomationError):
        automations.create_automation(db, {
            "prompt": "Delist the old stuff.",
            "activate": True,
        }, now=NOW)
    saved = automations.create_automation(db, {"prompt": "Delist the old stuff."}, now=NOW)
    assert saved["status"] == "draft"
    assert saved["next_run_at"] is None


def test_age_filter_uses_marketplace_created_at_and_skips_sold_and_women(db):
    old = _item(db, title="Nike Men's Tee", price=40, department="Men", category="Tops > T-Shirts", marketplace="ebay", days=70)
    young = _item(db, title="Nike Men's Tee", price=40, department="Men", category="Tops > T-Shirts", marketplace="ebay", days=10)
    women = _item(db, title="Nike Women's Tee", price=40, department="Women", category="Tops > T-Shirts", marketplace="ebay", days=80)
    sold = _item(db, title="Nike Men's Tee", price=40, department="Men", category="Tops > T-Shirts", marketplace="ebay", days=90, status="sold")
    spec = automations.compile_spec({
        "prompt": "When a men's t-shirt reaches 60 days listed on eBay, delist and relist it and drop the price by 10%. Don't go below $15.",
        "timezone": "UTC",
    }, now=NOW)
    items = {item["conversation_id"]: item for item in automations.select_items(db, spec, NOW)}
    assert items[old.id]["include"] is True
    assert items[old.id]["age_days"] == 70
    assert items[old.id]["listed_source"] == "marketplace_listing"
    assert items[young.id]["include"] is False
    assert "under 60" in items[young.id]["skip_reason"]
    assert items[women.id]["include"] is False
    assert items[sold.id]["include"] is False
    assert "Sold" in items[sold.id]["skip_reason"]


def test_age_uses_the_real_listed_date_not_a_backfilled_row(db):
    """The shop's shape: Vendoo imports have no marketplace row, and the rows that exist were backfilled together."""
    imported = _conversation(db, title="Imported tee", price=40, listed="2026-08-01T12:00:00+00:00")
    _vendoo_job(db, imported.id, created_at=datetime(2026, 10, 26, 8, 0))
    _conversation(db, title="Notes only tee", price=40, listed="2026-07-01T12:00:00+00:00", job=False)
    backfilled = _item(db, title="Backfilled tee", price=40, department="Men", category="Tops > T-Shirts", marketplace="ebay", days=1)
    db.add(Job(
        conversation_id=backfilled.id, approved_revision_id="rev", listing_snapshot={},
        status="completed", current_step="native_ebay_list",
        created_at=datetime(2026, 8, 1, 12, 0), updated_at=datetime(2026, 8, 1, 12, 5),
    ))
    failed = _item(db, title="Failed publish tee", price=40, department="Men", category="Tops > T-Shirts", marketplace="ebay", days=1)
    failed_job = Job(
        conversation_id=failed.id, approved_revision_id="rev", listing_snapshot={},
        status="failed", current_step="native_ebay_list", created_at=datetime(2026, 8, 1, 12, 0),
    )
    db.add(failed_job)
    db.flush()
    db.add(JobEvent(
        job_id=failed_job.id, event_type="native_result", step="native_ebay_list",
        payload={"ok": False, "action": "list", "state": "unknown", "marketplace": "ebay"},
        created_at=datetime(2026, 8, 1, 12, 0),
    ))
    db.commit()

    spec = automations.compile_spec({"prompt": PROMPT, "timezone": "UTC"}, now=NOW)
    items = {item["title"]: item for item in automations.select_items(db, spec, NOW)}
    assert items["Imported tee"]["include"] is True
    assert items["Imported tee"]["listed_source"] == "vendoo_job"
    assert items["Imported tee"]["age_days"] == 86
    assert items["Imported tee"]["marketplaces"] == ["ebay", "poshmark"]
    assert items["Notes only tee"]["include"] is True
    assert items["Notes only tee"]["listed_source"] == "item_listed"
    assert items["Notes only tee"]["age_days"] == 117
    assert items["Backfilled tee"]["include"] is True
    assert items["Backfilled tee"]["listed_source"] == "publish_job"
    assert items["Backfilled tee"]["age_days"] == 86
    assert items["Failed publish tee"]["include"] is False
    assert items["Failed publish tee"]["listed_source"] == "marketplace_listing"
    assert "under 60" in items["Failed publish tee"]["skip_reason"]
    depop = _conversation(db, title="Depop only tee", price=40, listed="2026-08-01T12:00:00+00:00", markets=["depop"])
    _vendoo_job(db, depop.id, created_at=NOW)
    again = {item["title"]: item for item in automations.select_items(db, spec, NOW)}
    assert again["Depop only tee"]["include"] is False
    assert again["Depop only tee"]["age_days"] is None
    assert "not listed" in again["Depop only tee"]["skip_reason"]


def test_a_one_time_drop_does_not_step_on_the_next_cycle(db):
    conv = _item(db, title="Nike Men's Tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70)

    async def executor(*_args, **_kwargs):
        return {"ok": True}

    created = automations.create_automation(db, {
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conv.id]},
        "actions": [{"type": "price", "mode": "percent", "value": 10, "floor": 15, "repeat": "once"}],
        "marketplaces": ["ebay"],
        "activate": True,
    }, now=NOW)
    row = automations.get_automation(db, created["id"])
    row.next_run_at = NOW - timedelta(hours=1)
    db.commit()
    assert asyncio.run(tick(db, now=NOW, executor=executor)) == 1
    row = automations.get_automation(db, created["id"])
    row.next_run_at = NOW + timedelta(days=61)
    db.commit()
    assert asyncio.run(tick(db, now=NOW + timedelta(days=61, hours=1), executor=executor)) == 1
    price = ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"]
    assert price == 90.0


def _conversation(db, *, title, price, listed, job=True, markets=("ebay", "poshmark")):
    conv = Conversation(title=title, status="active", notes=json.dumps({
        "vendooStatus": "active",
        "vendooItemId": f"vendoo-{title}",
        "vendooMarketplaces": list(markets),
        "vendooDates": {
            "listed": listed,
            "listedByMarketplace": {name: listed for name in markets},
        },
    }))
    db.add(conv)
    db.commit()
    db.refresh(conv)
    listing_persistence.save_revision(db, conv.id, {
        "title": title, "price": price, "department": "Men", "category_path": "Tops > T-Shirts", "brand": "Nike",
    }, "test")
    if job:
        _vendoo_job(db, conv.id, created_at=NOW)
    return conv


def _vendoo_job(db, conv_id, *, created_at):
    db.add(Job(
        conversation_id=conv_id, approved_revision_id="rev", listing_snapshot={"price": 40},
        status="imported", current_step="imported", vendoo_item_id=f"vendoo-{conv_id}",
        created_at=created_at, updated_at=created_at,
    ))
    db.commit()


def test_a_run_drops_from_the_stored_original_and_a_second_pass_does_not(db):
    conv = _item(db, title="Nike Men's Tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    calls = []

    async def executor(item, action, marketplaces, revision_id):
        calls.append((item["conversation_id"], action["type"], marketplaces, revision_id))
        return {"ok": True}

    created = automations.create_automation(db, {
        "name": "Sixty",
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"min_age_days": 60, "department": "men", "category": "t-shirt"},
        "actions": [
            {"type": "price", "mode": "percent", "value": 10, "floor": 15},
            {"type": "relist"},
        ],
        "marketplaces": ["ebay"],
        "activate": True,
    }, now=NOW)
    row = automations.get_automation(db, created["id"])
    row.next_run_at = NOW - timedelta(days=3)
    db.commit()

    assert asyncio.run(tick(db, now=NOW, executor=executor)) == 1
    price = ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"]
    assert price == 90.0
    baseline = db.get(ItemPriceBaseline, conv.id)
    assert baseline.original_price == 100.0
    assert calls == []
    assert automations.list_pending_approvals(db)[0]["action"] == "relist"
    jobs = db.query(Job).filter(Job.conversation_id == conv.id, Job.current_step == "automation").all()
    assert len(jobs) == 1
    assert jobs[0].status == "completed"
    assert jobs[0].listing_snapshot["original_price"] == 100.0
    runs = db.query(AutomationRun).all()
    assert len(runs) == 1
    assert runs[0].status == "completed"

    # The age cooldown keeps the next morning from touching it again.
    row = automations.get_automation(db, created["id"])
    row.next_run_at = NOW + timedelta(days=1)
    db.commit()
    later = NOW + timedelta(days=1, hours=1)
    assert asyncio.run(tick(db, now=later, executor=executor)) == 1
    price = ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"]
    assert price == 90.0
    assert calls == []

    # After the cooldown, the next rung is 80% of 100, not 90% of 90.
    row = automations.get_automation(db, created["id"])
    row.next_run_at = NOW + timedelta(days=61)
    db.commit()
    much_later = NOW + timedelta(days=61, hours=1)
    assert asyncio.run(tick(db, now=much_later, executor=executor)) == 1
    price = ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"]
    assert price == 80.0
    assert calls == []
    assert db.query(Job).filter(Job.current_step == "automation").count() == 2


@pytest.mark.parametrize("finished_status", ["completed", "failed"])
def test_once_schedule_recovers_a_finished_slot_without_replaying_it(db, finished_status):
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=80)
    created = automations.create_automation(db, {
        "timezone": "UTC",
        "schedule": {"kind": "once", "at": "2026-10-26T09:00"},
        "filters": {"conversation_ids": [conv.id]},
        "actions": [{"type": "delist"}],
        "marketplaces": ["ebay"],
        "activate": True,
    }, now=NOW)
    row = automations.get_automation(db, created["id"])
    # A restart after the run was committed but before its schedule advanced.
    db.add(AutomationRun(automation_id=row.id, scheduled_for=row.next_run_at, status=finished_status))
    db.commit()

    async def executor(*_args, **_kwargs):
        pytest.fail("A finished slot must never execute again")

    assert asyncio.run(tick(db, now=NOW, executor=executor)) == 0
    db.refresh(row)
    assert row.next_run_at is None
    assert row.status == ("completed" if finished_status == "completed" else "paused")
    assert db.query(AutomationRun).count() == 1
    assert db.query(Job).count() == 0
    assert automations.list_pending_approvals(db) == []
    assert asyncio.run(tick(db, now=NOW + timedelta(days=1), executor=executor)) == 0


def test_ticking_twice_does_not_run_the_same_slot_twice(db):
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=80)
    calls = []

    async def executor(*_args, **_kwargs):
        calls.append("go")
        return {"ok": True}

    created = automations.create_automation(db, {
        "timezone": "UTC",
        "schedule": {"kind": "once", "at": "2026-10-26T09:00"},
        "filters": {"conversation_ids": [conv.id]},
        "actions": [{"type": "delist"}],
        "marketplaces": ["ebay"],
        "activate": True,
    }, now=NOW)
    row = automations.get_automation(db, created["id"])
    assert asyncio.run(tick(db, now=NOW, executor=executor)) == 1
    assert asyncio.run(tick(db, now=NOW, executor=executor)) == 0
    assert calls == []
    assert len(automations.list_pending_approvals(db)) == 1
    db.refresh(row)
    assert row.status == "completed"
    assert db.query(AutomationRun).count() == 1


def test_a_dry_run_preview_does_not_save_a_price_or_a_job(db, client):
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=80)
    before = db.query(ListingRevision).filter(ListingRevision.conversation_id == conv.id).count()
    response = client.post("/api/automations/preview", json={
        "prompt": "Delist men's t-shirts on eBay and drop the price by $5. Don't go below $15. On 2026-11-03 at 9:00am.",
        "timezone": "America/Los_Angeles",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    matched = [item for item in body["items"] if item["conversation_id"] == conv.id]
    assert matched and matched[0]["include"] is True
    assert matched[0]["next_price"] == 35.0
    assert db.query(ListingRevision).filter(ListingRevision.conversation_id == conv.id).count() == before
    assert db.query(Job).count() == 0
    assert db.query(ItemPriceBaseline).count() == 0


def test_cli_catalog_exposes_automation_commands_and_pause_needs_confirm():
    catalog = build_catalog_from_app()
    names = {command["name"] for command in catalog["commands"]}
    for action in ("list", "create", "update", "pause", "resume", "delete", "run", "history", "draft", "preview", "approvals"):
        assert f"automations {action}" in names
    assert "automations approvals-approve" in names
    assert "errors list" in names
    by_name = {command["name"]: command for command in catalog["commands"]}
    assert by_name["automations pause"]["destructive"] is True
    assert by_name["automations delete"]["destructive"] is True
    assert by_name["automations run"]["destructive"] is False
    assert by_name["automations create"]["destructive"] is False
    flags = {item["name"] for item in by_name["automations create"]["parameters"]}
    assert "prompt" in flags
    assert "activate" in flags
    assert "confirm" not in flags
    approve_flags = {item["name"] for item in by_name["automations approvals-approve"]["parameters"]}
    assert "confirm" in approve_flags
    assert by_name["automations approvals-approve"]["destructive"] is True
    assert "price_repeat" in flags or "price-repeat" in flags
    assert not {"require_approval", "require-approval"} & flags
    assert {"action", "marketplaces", "revision_id", "review_token"} <= {name.replace("-", "_") for name in approve_flags}


def test_assistant_block_becomes_a_task_only_after_confirm(db, client):
    words, _memory, _changes, block, _visuals = assistant_memory.peel(
        'I drafted it.\n```automation\n{"prompt": "' + PROMPT.replace('"', "") + '", "timezone": "America/Los_Angeles"}\n```'
    )
    assert words == "I drafted it."
    proposal = automations.proposal_from_block(db, block, now=NOW)
    assert proposal["ready"] is True
    message = add_message(db, "assistant", "I drafted it.", automation={"status": "proposed", "proposal": proposal})
    response = client.post(f"/api/assistant/messages/{message.id}/automation/confirm")
    assert response.status_code == 200, response.text
    confirmed = response.json()["automation"]
    assert confirmed["status"] == "confirmed"
    saved = client.get("/api/automations").json()
    assert saved[0]["status"] == "active"
    assert saved[0]["marketplaces"] == ["ebay", "poshmark"]
    again = client.post(f"/api/assistant/messages/{message.id}/automation/confirm")
    assert again.status_code == 409


def test_run_now_dry_run_logs_a_job_without_calling_the_marketplace(db, client):
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=90)
    created = client.post("/api/automations", json={
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conv.id]},
        "actions": [{"type": "delist"}],
        "marketplaces": ["ebay"],
        "activate": True,
    })
    assert created.status_code == 200, created.text
    automation_id = created.json()["id"]
    ran = client.post(f"/api/automations/{automation_id}/run", json={"dry_run": True})
    assert ran.status_code == 200, ran.text
    body = ran.json()
    assert body["dry_run"] is True
    assert body["status"] == "completed"
    assert body["items"][0]["ok"] is True
    assert body["items"][0]["dry_run"] is True
    job = db.query(Job).one()
    assert job.status == "dry_run"
    assert job.listing_snapshot["dry_run"] is True
    history = client.get(f"/api/automations/{automation_id}/history").json()
    assert history["runs"][0]["id"] == body["id"]
    assert history["runs"][0]["dry_run"] is True


def _second_market(db, conv, marketplace, *, live_url=False):
    db.add(MarketplaceListing(
        conversation_id=conv.id, marketplace=marketplace, state="published", listing_id=f"live-{marketplace}-{conv.id}",
        listing_url=_listing_url(marketplace, conv.id) if live_url else None,
        created_at=NOW - timedelta(days=70),
    ))
    db.commit()


def test_relist_continues_after_one_marketplace_fails_without_retrying(db, monkeypatch):
    """A failure on the first marketplace still lists the next one without a retry."""
    from anteroom.services import automation_actions
    from anteroom.services.native_marketplaces import NativeMarketplaceError

    calls = []

    async def fake_delist(_conv_id, marketplaces, confirm):
        calls.append(("delist", tuple(marketplaces), confirm))
        return {name: {"state": "deleted"} for name in marketplaces}

    async def fake_list(_conv_id, name, _body, **_kwargs):
        calls.append(("list", name))
        if name == "ebay":
            raise NativeMarketplaceError(502, "ebay refused")
        return {"ok": True, "state": "published"}

    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", fake_delist)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", fake_list)
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    revision_id = ListingRepo(db).get_current(conv.id).current_revision_id

    result = asyncio.run(automation_actions._relist(conv.id, ["ebay", "poshmark"], revision_id))

    assert result["ok"] is False
    assert result["state"] == "down, needs relist"
    assert result["down"] == ["ebay"]
    assert "down, needs relist" in result["error"]
    assert any(item.get("marketplace") == "poshmark" and item.get("ok") for item in result["detail"])
    listed = [entry[1] for entry in calls if entry[0] == "list"]
    assert listed.count("ebay") == 1
    assert listed.count("poshmark") == 1
    assert calls[0][0] == "delist"
    # Both marketplaces start at once after the delist.
    assert sorted(calls[1:]) == [("list", "ebay"), ("list", "poshmark")]


def test_a_failed_relist_requires_a_new_seller_request_before_another_attempt(db, monkeypatch):
    from anteroom.services import automation_actions
    from anteroom.services.native_marketplaces import NativeMarketplaceError

    attempts = {"ebay": 0}

    async def fake_delist(_conv_id, marketplaces, _confirm):
        return {name: {"state": "deleted"} for name in marketplaces}

    async def fake_list(_conv_id, name, _body, **_kwargs):
        if name == "ebay":
            attempts["ebay"] += 1
            if attempts["ebay"] == 1:
                raise NativeMarketplaceError(502, "ebay refused")
        return {"ok": True, "state": "published"}

    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", fake_delist)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", fake_list)
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    revision_id = ListingRepo(db).get_current(conv.id).current_revision_id

    result = asyncio.run(automation_actions._relist(conv.id, ["ebay", "poshmark"], revision_id))

    assert result["ok"] is False
    assert result["down"] == ["ebay"] and attempts["ebay"] == 1
    # A separately requested retry names only the marketplace that failed.
    retried = asyncio.run(automation_actions._list_remaining(conv.id, ["ebay"], revision_id))
    assert retried["ok"] is True and attempts["ebay"] == 2


def test_a_failed_delist_does_not_mark_the_item_down(db, monkeypatch):
    from anteroom.services import automation_actions

    from anteroom.services.marketplace_delist import DelistError

    async def fake_delist(*_args, **_kwargs):
        raise DelistError(409, "Anteroom has no ebay listing link for this item.")

    async def fake_list(*_args, **_kwargs):
        raise AssertionError("list should not run when delist failed")

    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", fake_delist)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", fake_list)
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    revision_id = ListingRepo(db).get_current(conv.id).current_revision_id

    result = asyncio.run(automation_actions._relist(conv.id, ["ebay"], revision_id))

    assert result["ok"] is False
    assert result.get("state") is None
    assert "listing link" in result["error"]
    assert automations.list_open_gaps(db) == []


def test_a_mid_run_failure_stays_down_in_history_and_errors_and_the_run_continues(db, client, monkeypatch):
    from anteroom.models.automation import AutomationApplication
    from anteroom.services.native_marketplaces import NativeMarketplaceError

    first = _item(db, title="First tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    _second_market(db, first, "poshmark")
    second = _item(db, title="Second tee", price=50, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    _second_market(db, second, "poshmark")
    calls = []

    async def fake_delist(_conv_id, marketplaces, _confirm):
        return {name: {"state": "deleted"} for name in marketplaces}

    async def fake_list(conv_id, name, _body, **_kwargs):
        calls.append((conv_id, name))
        if conv_id == first.id and name == "ebay":
            raise NativeMarketplaceError(502, "ebay refused")
        return {"ok": True, "state": "published"}

    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", fake_delist)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", fake_list)

    created = client.post("/api/automations", json={
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [first.id, second.id], "min_age_days": 60},
        "actions": [{"type": "relist"}],
        "marketplaces": ["ebay", "poshmark"],
        "activate": True,
    })
    assert created.status_code == 200, created.text
    ran = client.post(f"/api/automations/{created.json()['id']}/run", json={})
    assert ran.status_code == 200, ran.text
    assert calls == []
    waiting = client.get("/api/automations/approvals").json()
    assert len(waiting) == 2
    results = {}
    for approval in waiting:
        response = client.post(f"/api/automations/approvals/{approval['id']}/approve", json=_approval_body(approval))
        assert response.status_code == 200, response.text
        results[approval["title"]] = response.json()["result"]
    assert results["First tee"]["ok"] is False and results["First tee"]["down"] == ["ebay"]
    assert results["Second tee"]["ok"] is True
    history = client.get(f"/api/automations/{created.json()['id']}/history").json()
    saved = {item["title"]: item for item in history["runs"][0]["items"]}
    assert saved["First tee"]["state"] == "down, needs relist" and saved["First tee"]["down"] == ["ebay"]
    gaps = client.get("/api/errors").json()
    assert len(gaps) == 1 and gaps[0]["marketplace"] == "ebay" and gaps[0]["conversation_id"] == first.id
    listed = [name for conv_id, name in calls if conv_id == first.id]
    assert listed.count("ebay") == 1 and listed.count("poshmark") == 1
    assert db.query(AutomationApplication).filter(AutomationApplication.conversation_id == first.id).count() == 0
    assert db.query(AutomationApplication).filter(AutomationApplication.conversation_id == second.id).count() == 1


def test_regenerate_waits_for_approval_and_approve_publishes(db, client, monkeypatch):
    from anteroom.services import automation_actions

    published = []

    async def fake_regenerate(_conv_id):
        return {"ok": True}

    async def fake_delist(*_args, **_kwargs):
        published.append("delist")
        return {"ok": True}

    async def fake_list(_conv_id, name, body, **_kwargs):
        published.append(("list", name, body.confirm))
        return {"ok": True, "state": "published"}

    monkeypatch.setattr(automation_actions, "_regenerate", fake_regenerate)
    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", fake_delist)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", fake_list)
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=10)
    created = client.post("/api/automations", json={
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conv.id]},
        "actions": [{"type": "regenerate"}],
        "marketplaces": ["ebay"],
        "activate": True,
    })
    assert created.status_code == 200, created.text
    assert "require_approval" not in created.json()
    ran = client.post(f"/api/automations/{created.json()['id']}/run", json={})
    assert ran.status_code == 200, ran.text
    assert ran.json()["items"][0]["ok"] is True
    assert ran.json()["items"][0]["state"] == "waiting for approval"
    assert published == []
    waiting = client.get("/api/automations/approvals").json()
    assert len(waiting) == 1
    assert waiting[0]["state"] == "waiting for approval"
    assert waiting[0]["title"] == "Nike Men's Tee"
    assert waiting[0]["marketplaces"] == ["ebay"]
    refused = client.post(f"/api/automations/approvals/{waiting[0]['id']}/approve", json=_approval_body(waiting[0], confirm=False))
    assert refused.status_code == 400
    assert client.get("/api/automations/approvals").json()[0]["status"] == "pending"
    approved = client.post(f"/api/automations/approvals/{waiting[0]['id']}/approve", json=_approval_body(waiting[0]))
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert published == [("list", "ebay", True)]
    assert client.get("/api/automations/approvals").json() == []


def test_approval_cannot_be_turned_off(db, client, monkeypatch):
    from anteroom.services import automation_actions

    published = []

    async def fake_regenerate(_conv_id):
        return {"ok": True}

    async def fake_list(_conv_id, name, body, **_kwargs):
        published.append((name, body.confirm))
        return {"ok": True, "state": "published"}

    monkeypatch.setattr(automation_actions, "_regenerate", fake_regenerate)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", fake_list)
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=10)
    created = client.post("/api/automations", json={
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conv.id]},
        "actions": [{"type": "regenerate"}],
        "marketplaces": ["ebay"],
        "require_approval": False,
        "activate": True,
    })
    assert created.status_code == 422
    assert published == [] and automations.list_automations(db) == []


def test_the_task_price_mode_flips_a_daily_drop_from_step_to_once(db):
    conv = _item(db, title="Nike Men's Tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70)

    async def executor(*_args, **_kwargs):
        return {"ok": True}

    created = automations.create_automation(db, {
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conv.id]},
        "actions": [{"type": "price", "mode": "percent", "value": 10, "floor": 15}],
        "marketplaces": ["ebay"],
        "activate": True,
    }, now=NOW)
    assert created["price_repeat"] == "step"
    row = automations.get_automation(db, created["id"])
    row.next_run_at = NOW - timedelta(hours=1)
    db.commit()
    assert asyncio.run(tick(db, now=NOW, executor=executor)) == 1
    price = ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"]
    assert price == 90.0

    updated = automations.update_automation(db, created["id"], {"price_repeat": "once"}, now=NOW)
    assert updated["price_repeat"] == "once"
    assert updated["actions"][0]["repeat"] == "once"
    row = automations.get_automation(db, created["id"])
    row.next_run_at = NOW + timedelta(days=1)
    db.commit()
    assert asyncio.run(tick(db, now=NOW + timedelta(days=1, hours=1), executor=executor)) == 1
    price = ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"]
    assert price == 90.0


def test_publishing_a_live_listing_requires_explicit_relist_instead_of_delisting_as_a_side_effect(db, monkeypatch):
    from anteroom.services import automation_actions

    calls = []

    async def fake_delist(_conv_id, marketplaces, confirm):
        calls.append(("delist", tuple(marketplaces), confirm))
        return {name: {"state": "deleted"} for name in marketplaces}

    async def fake_list(_conv_id, name, body, **_kwargs):
        calls.append(("list", name, body.confirm))
        return {"ok": True, "state": "published"}

    def fake_listings(_db, _conv_id):
        return {
            "ebay": {"listing_id": "123", "state": "live", "sold_here": False},
            "poshmark": {"listing_id": "sold-1", "state": "live", "sold_here": True},
        }

    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", fake_delist)
    monkeypatch.setattr("anteroom.services.marketplace_delist.listings", fake_listings)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", fake_list)
    conv = _item(db, title="Nike Men's Tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    revision_id = ListingRepo(db).get_current(conv.id).current_revision_id

    result = asyncio.run(automation_actions.publish_revision(conv.id, ["ebay", "poshmark"], revision_id))

    assert result["ok"] is False and "Relist explicitly" in result["error"]
    assert calls == []


def test_scheduled_delist_never_writes_until_the_exact_item_action_is_confirmed(db, client, monkeypatch):
    from anteroom.services import automation_actions
    calls = []
    async def remove(key, markets, confirm):
        calls.append((key, markets, confirm))
        return {name: {"state": "deleted"} for name in markets}
    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", remove)
    conv = _item(db, title="Coat", price=40, department="Men", category="Coats", marketplace="ebay", days=70)
    task = client.post("/api/automations", json={"schedule":{"kind":"daily","time":"09:00"},"filters":{"conversation_ids":[conv.id]},"actions":[{"type":"delist"}],"marketplaces":["ebay"],"activate":True}).json()
    assert client.post(f"/api/automations/{task['id']}/run",json={}).status_code == 200
    assert calls == []
    approval = client.get("/api/automations/approvals").json()[0]
    assert approval["action"] == "delist" and approval["marketplaces"] == ["ebay"]
    path = f"/api/automations/approvals/{approval['id']}/approve"
    for body in ({"confirm":True},_approval_body(approval,confirm=False),_approval_body(approval,action="publish"),_approval_body(approval,marketplaces=["etsy"]),_approval_body(approval,review_token="0"*64)):
        assert client.post(path,json=body).status_code in (400,409,422)
        assert calls == []
    result = client.post(path,json=_approval_body(approval))
    assert result.status_code == 200, result.text
    assert calls == [(conv.id,["ebay"],True)]
    assert client.post(path,json=_approval_body(approval)).status_code == 409
    assert len(calls) == 1
    denied = asyncio.run(automation_actions.perform({"conversation_id":conv.id},{"type":"delist"},["ebay"],None))
    assert denied["ok"] is False and len(calls) == 1


@pytest.mark.parametrize("change",["revision","notes","photo","link"])
def test_changed_item_context_cannot_use_a_stale_marketplace_approval(db, client, monkeypatch, change):
    from anteroom.models.conversation import Photo
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    calls = []
    async def remove(*_args,**_kwargs):
        calls.append("removed")
        return {"ok":True}
    monkeypatch.setattr("anteroom.services.marketplace_delist.delist",remove)
    conv = _item(db,title="Coat",price=40,department="Men",category="Coats",marketplace="ebay",days=70)
    task = automations.create_automation(db,{"schedule":{"kind":"daily","time":"09:00"},"filters":{"conversation_ids":[conv.id]},"actions":[{"type":"delist"}],"marketplaces":["ebay"],"activate":True})
    client.post(f"/api/automations/{task['id']}/run",json={})
    approval = client.get("/api/automations/approvals").json()[0]
    if change == "revision":
        listing_persistence.save_revision(db, conv.id,{"title":"New coat","price":30},"user_form")
    elif change == "notes":
        conv.notes = '{"sku":"NEW"}'
    elif change == "photo":
        db.add(Photo(conversation_id=conv.id,stored_filename="new.png",original_filename="new.png",mime_type="image/png",size_bytes=1,checksum="new"))
    else:
        MarketplaceListingRepo(db).save(conv.id,"ebay",{"state":"published","listing_id":"123456789012","listing_url":"https://www.ebay.com/itm/123456789012"})
    db.commit()
    response=client.post(f"/api/automations/approvals/{approval['id']}/approve",json=_approval_body(approval))
    assert response.status_code == 409 and calls == []


def test_editing_a_photo_cannot_use_a_stale_marketplace_approval(db, client, monkeypatch, tmp_path):
    from io import BytesIO

    from PIL import Image

    from anteroom.repositories.queries import ConversationRepo
    from anteroom.services import photo_edits
    calls = []
    async def remove(*_args,**_kwargs):
        calls.append("removed")
        return {"ok":True}
    monkeypatch.setattr("anteroom.services.marketplace_delist.delist",remove)
    monkeypatch.setattr("anteroom.services.photo_store._store", LocalPhotoStore(str(tmp_path)))
    buffer = BytesIO()
    Image.new("RGB",(40,30),"gray").save(buffer,"JPEG")
    (tmp_path/"coat.jpg").write_bytes(buffer.getvalue())
    conv = _item(db,title="Coat",price=40,department="Men",category="Coats",marketplace="ebay",days=70)
    photo = listing_persistence.add_photo(db, conv.id,"coat.jpg","coat.jpg","image/jpeg",len(buffer.getvalue()),checksum="c"*64,width=40,height=30)
    task = automations.create_automation(db,{"schedule":{"kind":"daily","time":"09:00"},"filters":{"conversation_ids":[conv.id]},"actions":[{"type":"delist"}],"marketplaces":["ebay"],"activate":True})
    client.post(f"/api/automations/{task['id']}/run",json={})
    approval = client.get("/api/automations/approvals").json()[0]
    edited = photo_edits.apply_photo_edit(
        ConversationRepo(db), photo.conversation_id, photo.id, lambda _: photo_edits.PhotoEdits(exposure=0.5),
    )
    assert edited.id == photo.id and edited.source_filename == "coat.jpg"
    response=client.post(f"/api/automations/approvals/{approval['id']}/approve",json=_approval_body(approval))
    assert response.status_code == 409 and calls == []


def test_new_proposals_supersede_old_cards_without_rewriting_them(db, client):
    from anteroom.models.automation import AutomationApproval
    conv = _item(db,title="Coat",price=40,department="Men",category="Coats",marketplace="ebay",days=70)
    task = automations.create_automation(db,{"schedule":{"kind":"daily","time":"09:00"},"filters":{"conversation_ids":[conv.id]},"actions":[{"type":"delist"}],"marketplaces":["ebay"],"activate":True})
    client.post(f"/api/automations/{task['id']}/run",json={})
    old = client.get("/api/automations/approvals").json()[0]
    revision=listing_persistence.save_revision(db, conv.id,{"title":"Changed coat","price":35},"user_form")
    client.post(f"/api/automations/{task['id']}/run",json={})
    new=client.get("/api/automations/approvals").json()[0]
    assert new["id"] != old["id"] and new["revision_id"] == revision.id
    prior=db.get(AutomationApproval,old["id"])
    assert prior.status == "superseded" and prior.revision_id == old["revision_id"]
    assert client.post(f"/api/automations/approvals/{old['id']}/approve",json=_approval_body(old)).status_code == 409


def test_local_regeneration_without_marketplaces_stops_at_a_saved_draft(db, client, monkeypatch):
    calls = []
    async def regenerate(conv_id):
        calls.append(conv_id)
        await in_worker_session(lambda session: listing_persistence.save_revision(
            session, conv_id, {"title": "New draft", "price": 45}, "generated"))
        return {"ok": True}
    monkeypatch.setattr("anteroom.services.automation_actions._regenerate", regenerate)
    conv = _item(db, title="Coat", price=40, department="Men", category="Coats", marketplace="ebay", days=70)
    task = automations.create_automation(db, {"schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conv.id]}, "actions": [{"type": "regenerate"}], "activate": True})
    response = client.post(f"/api/automations/{task['id']}/run", json={})
    assert response.status_code == 200 and response.json()["items"][0]["ok"]
    assert calls == [conv.id] and automations.list_pending_approvals(db) == []
    assert ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["title"] == "New draft"


def _post_daily(client, conversation_id, action, *, marketplaces=None):
    body = {
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conversation_id]},
        "actions": [action],
        "activate": True,
    }
    if marketplaces is not None:
        body["marketplaces"] = marketplaces
    return client.post("/api/automations", json=body)


def _price_drop(repeat="once"):
    return {"type": "price", "mode": "percent", "value": 10, "floor": 15, "repeat": repeat}


def test_scheduled_price_drop_queues_an_update_approval_and_sends_only_after_confirmation(db, client, monkeypatch):
    from anteroom.services import native_marketplaces

    updates = []

    async def fake_update(conv_id, name, body, **_kwargs):
        updates.append((conv_id, name, body.revision_id, body.confirm))
        return {"ok": True, "state": "published"}

    monkeypatch.setattr(native_marketplaces, "update_live", fake_update)
    conv = _item(db, title="Nike Men's Tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    _second_market(db, conv, "poshmark", live_url=True)
    created = _post_daily(client, conv.id, _price_drop(), marketplaces=["ebay", "poshmark"])
    assert created.status_code == 200, created.text
    response = client.post(f"/api/automations/{created.json()['id']}/run", json={})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["state"] == "waiting for approval"
    assert updates == []
    current = ListingRepo(db).get_current(conv.id)
    revision = ListingRepo(db).get_revision(current.current_revision_id)
    assert revision.listing_json["price"] == 90.0
    waiting = client.get("/api/automations/approvals").json()
    assert len(waiting) == 1
    approval = waiting[0]
    assert approval["action"] == "update"
    assert approval["marketplaces"] == ["ebay", "poshmark"]
    assert approval["revision_id"] == current.current_revision_id
    assert approval["changes"]["price"] == {"before": 100.0, "after": 90.0}
    assert approval["changes"]["fields"] == []
    assert approval["changes"]["marketplaces"] == [
        {"marketplace": "ebay", "before": 100.0, "after": 90.0},
        {"marketplace": "poshmark", "before": 100.0, "after": 90.0},
    ]
    path = f"/api/automations/approvals/{approval['id']}/approve"
    refused = client.post(path, json=_approval_body(approval, confirm=False))
    assert refused.status_code == 400 and updates == []
    assert client.get("/api/automations/approvals").json()[0]["status"] == "pending"
    approved = client.post(path, json=_approval_body(approval))
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert sorted(updates) == sorted([
        (conv.id, "ebay", revision.id, True),
        (conv.id, "poshmark", revision.id, True),
    ])
    assert client.get("/api/automations/approvals").json() == []
    assert client.post(path, json=_approval_body(approval)).status_code == 409
    assert len(updates) == 2


def test_scheduled_field_change_queues_update_only_for_live_named_marketplaces(db, client, monkeypatch):
    from anteroom.services import native_marketplaces

    updates = []

    async def fake_update(conv_id, name, body, **_kwargs):
        updates.append((conv_id, name, body.revision_id, body.confirm))
        return {"ok": True, "state": "published"}

    monkeypatch.setattr(native_marketplaces, "update_live", fake_update)
    conv = _item(db, title="Old coat", price=40, department="Men", category="Coats", marketplace="ebay", days=70, live_url=True)
    created = _post_daily(client, conv.id, {"type": "update_fields", "fields": {"title": "New coat", "brand": "Patagonia"}}, marketplaces=["ebay", "poshmark"])
    assert created.status_code == 200, created.text
    response = client.post(f"/api/automations/{created.json()['id']}/run", json={})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["state"] == "waiting for approval"
    waiting = client.get("/api/automations/approvals").json()
    assert len(waiting) == 1
    approval = waiting[0]
    assert approval["action"] == "update" and approval["marketplaces"] == ["ebay"]
    assert approval["changes"]["price"] is None
    assert approval["changes"]["fields"] == [
        {"field": "title", "before": "Old coat", "after": "New coat"},
        {"field": "brand", "before": "Nike", "after": "Patagonia"},
    ]
    assert approval["changes"]["marketplaces"] == [{"marketplace": "ebay", "before": 40.0, "after": 40.0}]
    approved = client.post(f"/api/automations/approvals/{approval['id']}/approve", json=_approval_body(approval))
    assert approved.status_code == 200, approved.text
    assert approved.json()["result"]["ok"] is True
    assert updates == [(conv.id, "ebay", approval["revision_id"], True)]


def test_scheduled_local_changes_stay_local_without_named_marketplaces_or_a_live_listing(db, client):
    live = _item(db, title="Live tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70)
    local_only = _post_daily(client, live.id, _price_drop())
    assert local_only.status_code == 200, local_only.text
    response = client.post(f"/api/automations/{local_only.json()['id']}/run", json={})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0].get("state") is None
    assert ListingRepo(db).get_revision(ListingRepo(db).get_current(live.id).current_revision_id).listing_json["price"] == 90.0
    assert client.get("/api/automations/approvals").json() == []

    draft = Conversation(title="Draft coat", status="draft")
    db.add(draft)
    db.commit()
    db.refresh(draft)
    listing_persistence.save_revision(db, draft.id, {
        "title": "Draft coat", "price": 50, "department": "Men", "category_path": "Coats", "brand": "Nike",
    }, "test")
    named = _post_daily(client, draft.id, _price_drop(), marketplaces=["ebay"])
    assert named.status_code == 200, named.text
    response = client.post(f"/api/automations/{named.json()['id']}/run", json={})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0].get("state") is None
    assert ListingRepo(db).get_revision(ListingRepo(db).get_current(draft.id).current_revision_id).listing_json["price"] == 45.0
    assert client.get("/api/automations/approvals").json() == []


def test_scheduled_price_with_no_change_does_not_queue_an_update_approval(db, client):
    conv = _item(db, title="Floor tee", price=15, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    task = _post_daily(client, conv.id, _price_drop(), marketplaces=["ebay"])
    assert task.status_code == 200, task.text
    response = client.post(f"/api/automations/{task.json()['id']}/run", json={})
    assert response.status_code == 200, response.text
    assert ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"] == 15.0
    assert client.get("/api/automations/approvals").json() == []


def test_dry_run_reports_an_update_approval_without_saving_or_queueing(db, client):
    conv = _item(db, title="Dry tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    task = _post_daily(client, conv.id, _price_drop(), marketplaces=["ebay"])
    assert task.status_code == 200, task.text
    response = client.post(f"/api/automations/{task.json()['id']}/run", json={"dry_run": True})
    assert response.status_code == 200, response.text
    assert response.json()["dry_run"] is True
    assert response.json()["items"][0]["state"] == "waiting for approval"
    assert response.json()["items"][0]["next_price"] == 90.0
    assert ListingRepo(db).get_revision(ListingRepo(db).get_current(conv.id).current_revision_id).listing_json["price"] == 100.0
    assert client.get("/api/automations/approvals").json() == []
    job = db.query(Job).one()
    assert job.status == "dry_run"


def test_update_approval_shows_marketplace_prices_after_pricing_rules(db, client, monkeypatch):
    from anteroom.services import pricing_rules

    rules = pricing_rules.normalize({"enabled": True, "anchor": "general"})
    rules["rules"]["ebay"] = {"percent": 10, "fixed": 0, "rounding": "none"}
    monkeypatch.setattr(pricing_rules, "active_rules", lambda *_args, **_kwargs: rules)
    conv = _item(db, title="Rules tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    task = _post_daily(client, conv.id, _price_drop(), marketplaces=["ebay"])
    assert task.status_code == 200, task.text
    assert client.post(f"/api/automations/{task.json()['id']}/run", json={}).status_code == 200
    approval = client.get("/api/automations/approvals").json()[0]
    assert approval["changes"]["marketplaces"] == [{"marketplace": "ebay", "before": 110.0, "after": 99.0}]


def test_scheduled_update_that_normalizes_to_the_saved_listing_queues_no_approval(db, client):
    conv = _item(db, title="No-op tee", price=40, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    listing_persistence.save_revision(db, conv.id, {
        "title": "No-op tee", "price": 40, "department": "Men", "category_path": "T-Shirts", "brand": "Nike",
        "condition": "Pre-Owned - Good",
    }, "user_form")
    task = _post_daily(client, conv.id, {"type": "update_fields", "fields": {"condition": "Good"}}, marketplaces=["ebay"])
    assert task.status_code == 200, task.text
    response = client.post(f"/api/automations/{task.json()['id']}/run", json={})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0].get("state") is None
    assert client.get("/api/automations/approvals").json() == []

    dry = client.post(f"/api/automations/{task.json()['id']}/run", json={"dry_run": True})
    assert dry.status_code == 200, dry.text
    assert dry.json()["items"][0].get("state") is None
    assert client.get("/api/automations/approvals").json() == []


def test_update_approval_reviews_hidden_unsent_edits_and_earlier_runs(db, client, monkeypatch):
    from anteroom.services import native_marketplaces

    updates = []

    async def fake_update(conv_id, name, body, **_kwargs):
        updates.append((conv_id, name, body.revision_id, body.confirm))
        return {"ok": True, "state": "published"}

    monkeypatch.setattr(native_marketplaces, "update_live", fake_update)
    conv = _item(db, title="Unsent tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    current = ListingRepo(db).get_current(conv.id)
    live = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").one()
    live.revision_id = current.current_revision_id
    db.commit()
    listing_persistence.save_revision(db, conv.id, {
        "title": "Unsent tee", "price": 100, "department": "Men", "category_path": "T-Shirts", "brand": "Nike",
        "description": "Unsent description",
    }, "user_form")
    task = _post_daily(client, conv.id, _price_drop("step"), marketplaces=["ebay"])
    assert task.status_code == 200, task.text
    first = client.post(f"/api/automations/{task.json()['id']}/run", json={})
    assert first.status_code == 200, first.text
    approval = client.get("/api/automations/approvals").json()[0]
    assert approval["changes"]["price"] == {"before": 100.0, "after": 90.0}
    assert {"field": "description", "before": None, "after": "Unsent description"} in approval["changes"]["fields"]
    assert approval["changes"]["marketplaces"] == [{"marketplace": "ebay", "before": 100.0, "after": 90.0}]

    second = client.post(f"/api/automations/{task.json()['id']}/run", json={})
    assert second.status_code == 200, second.text
    waiting = client.get("/api/automations/approvals").json()
    assert len(waiting) == 1
    assert waiting[0]["id"] != approval["id"]
    assert waiting[0]["changes"]["price"] == {"before": 100.0, "after": 80.0}
    assert {"field": "description", "before": None, "after": "Unsent description"} in waiting[0]["changes"]["fields"]
    assert waiting[0]["changes"]["marketplaces"] == [{"marketplace": "ebay", "before": 100.0, "after": 80.0}]
    assert updates == []


def test_update_approval_collects_common_fields_from_every_marketplace_baseline(db, client):
    conv = _item(db, title="Two market tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    db.add(MarketplaceListing(
        conversation_id=conv.id, marketplace="poshmark", state="published", listing_id=f"live-{conv.id}",
        listing_url=_listing_url("poshmark", conv.id), created_at=NOW - timedelta(days=70),
    ))
    db.commit()
    base = {
        "title": "Two market tee", "price": 100, "department": "Men", "category_path": "T-Shirts",
        "brand": "Nike", "description": "Original",
    }
    listing_persistence.save_revision(db, conv.id, base, "user_form")
    ebay = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").one()
    ebay.revision_id = ListingRepo(db).get_current(conv.id).current_revision_id
    listing_persistence.save_revision(db, conv.id, {**base, "description": "Edited"}, "user_form")
    posh = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="poshmark").one()
    posh.revision_id = ListingRepo(db).get_current(conv.id).current_revision_id
    listing_persistence.save_revision(db, conv.id, {**base, "description": "Final"}, "user_form")
    db.commit()
    task = _post_daily(client, conv.id, _price_drop("step"), marketplaces=["ebay", "poshmark"])
    assert task.status_code == 200, task.text
    run = client.post(f"/api/automations/{task.json()['id']}/run", json={})
    assert run.status_code == 200, run.text
    changes = client.get("/api/automations/approvals").json()[0]["changes"]
    assert changes["price"] == {"before": 100.0, "after": 90.0}
    description = next(item for item in changes["fields"] if item["field"] == "description")
    assert description == {
        "field": "description",
        "before": "eBay: Original; Poshmark: Edited",
        "after": "Final",
    }


def test_update_approval_handles_list_valued_changes(db, client):
    conv = _item(db, title="Tagged tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    current = ListingRepo(db).get_current(conv.id)
    live = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").one()
    live.revision_id = current.current_revision_id
    base = {
        "title": "Tagged tee", "price": 100, "department": "Men", "category_path": "T-Shirts",
        "brand": "Nike", "tags": ["old"],
    }
    listing_persistence.save_revision(db, conv.id, base, "user_form")
    live.revision_id = ListingRepo(db).get_current(conv.id).current_revision_id
    listing_persistence.save_revision(db, conv.id, {**base, "tags": ["new"]}, "user_form")
    db.commit()
    task = _post_daily(client, conv.id, _price_drop("step"), marketplaces=["ebay"])
    assert task.status_code == 200, task.text
    assert client.post(f"/api/automations/{task.json()['id']}/run", json={}).status_code == 200
    response = client.get("/api/automations/approvals")
    assert response.status_code == 200, response.text
    changes = response.json()[0]["changes"]
    assert any(
        "old" in str(item["before"]) and "new" in str(item["after"])
        for item in changes["fields"]
    )


def test_shared_proposal_updates_every_run_history_once_and_is_not_replayed(db, client, monkeypatch):
    calls = []
    async def remove(_conv_id, marketplaces, _confirm):
        calls.append(marketplaces)
        return {name: {"state": "deleted"} for name in marketplaces}
    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", remove)
    conv = _item(db, title="Coat", price=40, department="Men", category="Coats", marketplace="ebay", days=70)
    task = automations.create_automation(db, {"schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": [conv.id]}, "actions": [{"type": "delist"}], "marketplaces": ["ebay"], "activate": True})
    for _ in range(2):
        assert client.post(f"/api/automations/{task['id']}/run", json={}).status_code == 200
    approvals = client.get("/api/automations/approvals").json()
    assert len(approvals) == 1
    path = f"/api/automations/approvals/{approvals[0]['id']}/approve"
    assert client.post(path, json=_approval_body(approvals[0])).status_code == 200
    assert client.post(path, json=_approval_body(approvals[0])).status_code == 409 and calls == [["ebay"]]
    runs = client.get(f"/api/automations/{task['id']}/history").json()["runs"]
    assert len(runs) == 2
    for run in runs:
        assert run["items"][0]["state"] == "approved"
        assert len([step for step in run["items"][0]["remote"] if step["type"] == "delist"]) == 1


@pytest.mark.parametrize("partial", [False, True])
def test_failed_delete_response_cannot_start_republication(db, monkeypatch, partial):
    from anteroom.services import automation_actions
    async def remove(*_args):
        return {"ebay": {"state": "failed", "error": "Delete refused"}, "poshmark": {"state": "deleted" if partial else "failed"}}
    async def publish(*_args, **_kwargs):
        pytest.fail("No publish after an unconfirmed delete")
    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", remove)
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", publish)
    conv = _item(db, title="Coat", price=40, department="Men", category="Coats", marketplace="ebay", days=70)
    revision = ListingRepo(db).get_current(conv.id).current_revision_id
    result = asyncio.run(automation_actions._relist(conv.id, ["ebay", "poshmark"], revision))
    assert result["ok"] is False and "Delete refused" in result["error"]
    assert result.get("down", []) == (["poshmark"] if partial else [])


def _update_task(client, conversation_ids):
    response = client.post("/api/automations", json={
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"conversation_ids": conversation_ids},
        "actions": [{"type": "price", "mode": "percent", "value": 10, "floor": 15, "repeat": "step"}],
        "marketplaces": ["ebay"],
        "activate": True,
    })
    assert response.status_code == 200, response.text
    task = response.json()
    run = client.post(f"/api/automations/{task['id']}/run", json={})
    assert run.status_code == 200, run.text
    return task


def test_dismissing_pending_approval_is_local_and_updates_history(db, client, monkeypatch):
    from anteroom.services import native_marketplaces

    calls = []

    async def fake_update(*args, **kwargs):
        calls.append((args, kwargs))
        return {"ok": True, "state": "published"}

    monkeypatch.setattr(native_marketplaces, "update_live", fake_update)
    conv = _item(db, title="Dismiss tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    task = _update_task(client, [conv.id])
    approval = client.get("/api/automations/approvals").json()[0]
    dismissed = client.post(f"/api/automations/approvals/{approval['id']}/dismiss")
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()["status"] == "dismissed" and dismissed.json()["state"] == "dismissed"
    assert client.get("/api/automations/approvals").json() == []
    assert calls == []
    live = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").one()
    assert live.state == "published"
    runs = client.get(f"/api/automations/{task['id']}/history").json()["runs"]
    item = runs[0]["items"][0]
    assert item["state"] == "dismissed"
    assert any(remote.get("approval_id") == approval["id"] and remote.get("state") == "dismissed" for remote in item["remote"])
    again = client.post(f"/api/automations/approvals/{approval['id']}/dismiss")
    assert again.status_code == 409


def test_dismiss_refuses_to_overwrite_an_approval_being_executed(db, client):
    conv = _item(db, title="Running tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    _update_task(client, [conv.id])
    approval = client.get("/api/automations/approvals").json()[0]
    row = db.get(AutomationApproval, approval["id"])
    row.status = "executing"
    db.commit()
    response = client.post(f"/api/automations/approvals/{approval['id']}/dismiss")
    assert response.status_code == 409
    db.refresh(row)
    assert row.status == "executing"


def test_bulk_dismiss_requires_confirmation_and_refuses_any_stale_approval(db, client):
    convs = [
        _item(db, title=f"Dismiss set {i}", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
        for i in range(2)
    ]
    task = _update_task(client, [conv.id for conv in convs])
    approvals = client.get("/api/automations/approvals").json()
    assert len(approvals) == 2
    no_confirm = client.post("/api/automations/approvals/bulk-dismiss", json={"approval_ids": [row["id"] for row in approvals]})
    assert no_confirm.status_code == 400
    assert len(client.get("/api/automations/approvals").json()) == 2
    assert client.post(f"/api/automations/approvals/{approvals[0]['id']}/dismiss").status_code == 200
    stale = client.post("/api/automations/approvals/bulk-dismiss", json={
        "approval_ids": [row["id"] for row in approvals], "confirm": True,
    })
    assert stale.status_code == 409
    assert [row["id"] for row in client.get("/api/automations/approvals").json()] == [approvals[1]["id"]]
    done = client.post("/api/automations/approvals/bulk-dismiss", json={
        "approval_ids": [approvals[1]["id"]], "confirm": True,
    })
    assert done.status_code == 200, done.text
    assert done.json()["results"][0]["status"] == "dismissed"
    assert client.get("/api/automations/approvals").json() == []
    runs = client.get(f"/api/automations/{task['id']}/history").json()["runs"]
    assert all(item["state"] == "dismissed" for item in runs[0]["items"])


def test_bulk_approve_sends_once_per_reviewed_item_and_refuses_stale_or_repeat(db, client, monkeypatch):
    from anteroom.services import native_marketplaces

    calls = []

    async def fake_update(conv_id, name, body, **_kwargs):
        calls.append((conv_id, name, body.revision_id))
        return {"ok": True, "state": "published"}

    monkeypatch.setattr(native_marketplaces, "update_live", fake_update)
    convs = [
        _item(db, title=f"Bulk tee {i}", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
        for i in range(2)
    ]
    _update_task(client, [conv.id for conv in convs])
    approvals = client.get("/api/automations/approvals").json()
    assert len(approvals) == 2
    items = [{
        "approval_id": row["id"], "action": row["action"], "marketplaces": row["marketplaces"],
        "revision_id": row["revision_id"], "review_token": row["review_token"],
    } for row in approvals]
    no_confirm = client.post("/api/automations/approvals/bulk-approve", json={"items": items})
    assert no_confirm.status_code == 400
    assert calls == []
    approved = client.post("/api/automations/approvals/bulk-approve", json={"items": items, "confirm": True})
    assert approved.status_code == 200, approved.text
    results = approved.json()["results"]
    assert [row["ok"] for row in results] == [True, True]
    assert sorted(call[0] for call in calls) == sorted(conv.id for conv in convs)
    assert all(call[1] == "ebay" for call in calls)
    assert len(calls) == 2
    assert client.get("/api/automations/approvals").json() == []
    repeated = client.post("/api/automations/approvals/bulk-approve", json={"items": items, "confirm": True})
    assert repeated.status_code == 200
    assert [row["ok"] for row in repeated.json()["results"]] == [False, False]
    assert len(calls) == 2
    stale_items = [{**items[0], "review_token": "0" * 64}]
    stale = client.post("/api/automations/approvals/bulk-approve", json={"items": stale_items, "confirm": True})
    assert stale.status_code == 200
    assert stale.json()["results"][0]["ok"] is False
    assert len(calls) == 2


def test_bulk_approve_reports_marketplace_failure(db, client, monkeypatch):
    from anteroom.services import native_marketplaces

    calls = []

    async def rejected(conv_id, name, body, **_kwargs):
        calls.append((conv_id, name, body.revision_id))
        return {"ok": False, "error": "Marketplace refused the update."}

    monkeypatch.setattr(native_marketplaces, "update_live", rejected)
    conv = _item(db, title="Failed bulk tee", price=100, department="Men", category="T-Shirts", marketplace="ebay", days=70, live_url=True)
    _update_task(client, [conv.id])
    approval = client.get("/api/automations/approvals").json()[0]
    response = client.post("/api/automations/approvals/bulk-approve", json={
        "items": [{
            "approval_id": approval["id"], "action": approval["action"], "marketplaces": approval["marketplaces"],
            "revision_id": approval["revision_id"], "review_token": approval["review_token"],
        }],
        "confirm": True,
    })
    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    assert result["ok"] is False
    assert "Marketplace refused" in result["error"]
    assert len(calls) == 1


def test_failed_background_publish_is_not_reported_as_a_success(db, monkeypatch):
    from anteroom.services import automation_actions
    conv = _item(db, title="Coat", price=40, department="Men", category="Coats", marketplace="ebay", days=70)
    revision = ListingRepo(db).get_current(conv.id).current_revision_id
    job = Job(conversation_id=conv.id, approved_revision_id=revision, status="failed", listing_snapshot={}, last_error="Marketplace refused")
    db.add(job)
    db.commit()
    async def publish(*_args, **_kwargs):
        return {"job_id": job.id, "state": "publishing", "running": True}
    monkeypatch.setattr("anteroom.services.native_marketplaces.list_now", publish)
    result = asyncio.run(automation_actions._list_remaining(conv.id, ["ebay"], revision))
    assert result["ok"] is False and result["down"] == ["ebay"]
    assert result["errors"]["ebay"] == "Marketplace refused"


def test_the_assistant_cannot_propose_a_sku_the_seller_did_not_type(db):
    block = json.dumps({"name": "SKUs", "schedule": {"kind": "daily", "time": "09:00"},
                        "actions": [{"type": "update_fields", "fields": {"sku": "ZZ9"}}]})
    made_up = automations.proposal_from_block(db, block, question="Give them a SKU each day", now=NOW)
    assert made_up["ready"] is False and made_up["actions"] == []
    typed = automations.proposal_from_block(db, block, question="Set the SKU to ZZ9", now=NOW)
    assert typed["actions"][0]["fields"] == {"sku": "ZZ9"}


def _seed_update_approvals(db, count: int) -> tuple[str, list[str]]:
    """Seed ``count`` pending update approvals (each with 2 marketplaces and distinct parent vs sent revisions)."""
    from anteroom.models.automation import Automation

    task = automations.create_automation(db, {
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "actions": [{"type": "price", "mode": "percent", "value": 10, "floor": 15, "repeat": "step"}],
        "marketplaces": ["ebay", "poshmark"],
        "activate": True,
    }, now=NOW)
    auto_row = db.get(Automation, task["id"])
    assert auto_row is not None
    run = automations.open_manual_run(db, auto_row, dry_run=False, now=NOW)
    run_items = []
    approval_ids: list[str] = []
    for i in range(count):
        conv = Conversation(title=f"Batch item {i}", status="active")
        db.add(conv)
        db.flush()
        rev1 = listing_persistence.save_revision(db, conv.id, {
            "title": f"Batch item {i}", "price": 100.0, "department": "Men",
            "category_path": "T-Shirts", "brand": "Nike", "description": f"Sent ebay {i}",
        }, "user_form", commit=False)
        rev2 = listing_persistence.save_revision(db, conv.id, {
            "title": f"Batch item {i}", "price": 100.0, "department": "Men",
            "category_path": "T-Shirts", "brand": "Nike", "description": f"Unsent intermediate {i}",
        }, "user_form", rev1.id, commit=False)
        for mp in ("ebay", "poshmark"):
            db.add(MarketplaceListing(
                conversation_id=conv.id, marketplace=mp, state="published",
                listing_id=f"{mp}-{conv.id}", listing_url=_listing_url(mp, conv.id),
                revision_id=rev1.id if mp == "ebay" else None,
                created_at=NOW.replace(tzinfo=None) - timedelta(days=70),
            ))
        rev3 = listing_persistence.save_revision(db, conv.id, {
            "title": f"Batch item {i}", "price": 90.0, "department": "Men",
            "category_path": "T-Shirts", "brand": "Nike", "description": f"Final {i}",
        }, "automation", rev2.id, commit=False)
        db.commit()
        app = automations.enqueue_approval(
            db, auto_row, run.id,
            {"conversation_id": conv.id, "title": f"Batch item {i}"},
            rev3.id, ["ebay", "poshmark"], action="update",
        )
        approval_ids.append(app.id)
        run_items.append({
            "conversation_id": conv.id,
            "state": "waiting for approval",
            "remote": [{"type": "approval", "approval_id": app.id, "state": "waiting for approval"}],
        })
    run.summary = {"items": run_items, "job_ids": []}
    db.commit()
    return run.id, approval_ids


def _count_sql(db, fn):
    queries: list[str] = []
    engine = db.get_bind()

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _before)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", _before)
    return result, len(queries)


def test_list_pending_approvals_and_bulk_dismiss_use_constant_query_count(db):
    _run1_id, ids_small = _seed_update_approvals(db, 1)
    listed_small, list_queries_small = _count_sql(db, lambda: automations.list_pending_approvals(db))
    assert len(listed_small) == 1
    _dismissed_small, dismiss_queries_small = _count_sql(
        db, lambda: automations.bulk_dismiss_approvals(db, ids_small),
    )

    _run20_id, ids_large = _seed_update_approvals(db, 20)
    listed_large, list_queries_large = _count_sql(db, lambda: automations.list_pending_approvals(db))
    assert len(listed_large) == 20
    # Batched views must match per-row _approval_view output identically.
    rows_large = (
        db.query(AutomationApproval)
        .filter(AutomationApproval.status == "pending")
        .order_by(AutomationApproval.created_at.asc())
        .all()
    )
    expected_views = [automations._approval_view(row, db=db) for row in rows_large]
    assert listed_large == expected_views

    reversed_ids = list(reversed(ids_large))
    dismissed_large, dismiss_queries_large = _count_sql(
        db, lambda: automations.bulk_dismiss_approvals(db, reversed_ids),
    )
    assert [row["id"] for row in dismissed_large] == reversed_ids
    assert all(row["status"] == "dismissed" and row["state"] == "dismissed" for row in dismissed_large)

    assert list_queries_large == list_queries_small
    assert dismiss_queries_large == dismiss_queries_small
    assert list_queries_large <= 5
    assert dismiss_queries_large <= 10


def test_bulk_dismiss_updates_shared_run_summaries_even_when_run_id_differs_and_preserves_order(db):
    from anteroom.models.automation import Automation

    run1_id, ids = _seed_update_approvals(db, 3)
    run1 = db.get(AutomationRun, run1_id)
    assert run1 is not None
    auto_row = db.get(Automation, run1.automation_id)
    assert auto_row is not None
    # A second run for the same automation referencing the same pending approval IDs
    # (approval.run_id points to run1, NOT run2).
    run2 = automations.open_manual_run(db, auto_row, dry_run=False, now=NOW + timedelta(hours=1))
    run2.summary = {
        "items": [
            {
                "conversation_id": item["conversation_id"],
                "state": "waiting for approval",
                "remote": [{"type": "approval", "approval_id": item["remote"][0]["approval_id"], "state": "waiting for approval"}],
            }
            for item in run1.summary["items"]
        ],
        "job_ids": [],
    }
    db.commit()

    ordered = [ids[2], ids[0], ids[1], ids[0]]
    results = automations.bulk_dismiss_approvals(db, ordered)
    assert [row["id"] for row in results] == [ids[2], ids[0], ids[1]]
    assert all(row["changes"] is not None for row in results)

    for rid in (run1_id, run2.id):
        refreshed_run = db.get(AutomationRun, rid)
        assert refreshed_run is not None
        assert len(refreshed_run.summary["items"]) == 3
        for item in refreshed_run.summary["items"]:
            assert item["state"] == "dismissed"
            assert all(remote["state"] == "dismissed" for remote in item["remote"])


def _seed_batch_run(db, count: int, *, dry_run: bool) -> tuple[str, str, list[str]]:
    from anteroom.models.conversation import Photo

    convs = [
        _item(
            db,
            title=f"Batch Item {i:02d}",
            price=50.0,
            department="Men",
            category="Shirts",
            marketplace="ebay",
            days=75,
            live_url=True,
        )
        for i in range(count)
    ]
    # Add both general and marketplace-specific photos on an item inside the chunk
    # to prove preloaded approval_snapshot matches fresh approval_snapshot identically.
    if count >= 2:
        db.add(Photo(
            conversation_id=convs[1].id, original_filename="a.jpg", stored_filename="a.jpg",
            mime_type="image/jpeg", size_bytes=10, checksum="chk-general", display_order=0, marketplace=None,
        ))
        db.add(Photo(
            conversation_id=convs[1].id, original_filename="b.jpg", stored_filename="b.jpg",
            mime_type="image/jpeg", size_bytes=10, checksum="chk-ebay", display_order=1, marketplace="ebay",
        ))
        db.commit()

    created = automations.create_automation(db, {
        "name": "Batch 60d price drop",
        "timezone": "UTC",
        "schedule": {"kind": "daily", "time": "09:00"},
        "filters": {"min_age_days": 60},
        "actions": [{"type": "price", "mode": "percent", "value": 10, "floor": 15, "repeat": "step"}],
        "marketplaces": ["ebay"],
        "activate": True,
    }, now=NOW)
    run = AutomationRun(
        automation_id=created["id"],
        scheduled_for=NOW.replace(tzinfo=None),
        origin="manual",
        status="running",
        dry_run=dry_run,
        attempt_count=1,
        started_at=NOW.replace(tzinfo=None),
    )
    db.add(run)
    db.commit()
    return run.id, created["id"], [conv.id for conv in convs]


def test_chunked_non_regenerate_run_batches_sessions_commits_and_queries(db, monkeypatch):
    import anteroom.database as db_mod
    from anteroom.models.automation import AutomationApplication
    from anteroom.services import automation_scheduler as sched

    run_id, auto_id, expected_ids = _seed_batch_run(db, 25, dry_run=False)
    raw_factory = db_mod.SessionLocal
    sessions = 0
    queries = 0
    commits = 0

    def counting_factory():
        nonlocal sessions
        sessions += 1
        return raw_factory()

    engine = db.get_bind()

    def on_sql(_conn, _cursor, _statement, _params, _context, _executemany):
        nonlocal queries
        queries += 1

    def on_commit(_conn):
        nonlocal commits
        commits += 1

    monkeypatch.setattr(db_mod, "SessionLocal", counting_factory)
    event.listen(engine, "before_cursor_execute", on_sql)
    event.listen(engine, "commit", on_commit)
    try:
        asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))
    finally:
        event.remove(engine, "before_cursor_execute", on_sql)
        event.remove(engine, "commit", on_commit)

    # 4 sessions: _pending_items, _start_item (item 0), _settle_chunk (items 1..24), _finish_completed.
    # 3 commits total: 2 item-execution commits (item 0 + chunk) + 1 finish_run commit (vs 176 before).
    assert sessions <= 4
    assert commits <= 3
    assert queries < 600

    db.expire_all()
    run = db.get(AutomationRun, run_id)
    assert run is not None
    assert run.status == "completed"
    items = (run.summary or {}).get("items") or []
    assert [entry["conversation_id"] for entry in items] == expected_ids
    assert all(entry["ok"] and entry["next_price"] == 45.0 for entry in items)

    approvals = db.query(AutomationApproval).filter(AutomationApproval.automation_id == auto_id).all()
    assert len(approvals) == 25
    for approval in approvals:
        fresh_basis, fresh_targets = automations.approval_snapshot(db, approval.conversation_id, approval.marketplaces)
        assert approval.review_basis == fresh_basis
        assert approval.targets == fresh_targets
    assert db.query(AutomationApplication).filter(AutomationApplication.automation_id == auto_id).count() == 25
    assert db.query(Job).filter(Job.current_step == "automation").count() == 25
    assert db.query(JobEvent).filter(JobEvent.event_type == "automation_item").count() == 25


def test_chunked_dry_run_batches_sessions_commits_and_preserves_parity(db, monkeypatch):
    import anteroom.database as db_mod
    from anteroom.models.automation import AutomationApplication
    from anteroom.services import automation_scheduler as sched

    run_id, auto_id, expected_ids = _seed_batch_run(db, 25, dry_run=True)
    raw_factory = db_mod.SessionLocal
    sessions = 0
    queries = 0
    commits = 0

    def counting_factory():
        nonlocal sessions
        sessions += 1
        return raw_factory()

    engine = db.get_bind()

    def on_sql(_conn, _cursor, _statement, _params, _context, _executemany):
        nonlocal queries
        queries += 1

    def on_commit(_conn):
        nonlocal commits
        commits += 1

    monkeypatch.setattr(db_mod, "SessionLocal", counting_factory)
    event.listen(engine, "before_cursor_execute", on_sql)
    event.listen(engine, "commit", on_commit)
    try:
        asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))
    finally:
        event.remove(engine, "before_cursor_execute", on_sql)
        event.remove(engine, "commit", on_commit)

    assert sessions <= 4
    assert commits <= 3
    assert queries < 550

    db.expire_all()
    run = db.get(AutomationRun, run_id)
    assert run is not None
    assert run.status == "completed"
    items = (run.summary or {}).get("items") or []
    assert [entry["conversation_id"] for entry in items] == expected_ids
    assert all(entry["dry_run"] is True and entry["ok"] and entry["next_price"] == 45.0 for entry in items)
    assert db.query(AutomationApproval).count() == 0
    assert db.query(AutomationApplication).count() == 0
    assert db.query(ItemPriceBaseline).count() == 0
    assert db.query(Job).filter(Job.status == "dry_run").count() == 25
    # Verify prices were never mutated on disk.
    for conv_id in expected_ids:
        _rev, doc = automations._current(db, conv_id)
        assert doc is not None and doc["price"] == 50.0


def test_chunked_run_yields_on_automation_busy_between_chunks_and_resumes(db, monkeypatch):
    from anteroom.services import automation_scheduler as sched

    # 27 items: item 0 (_start_item) + chunk 1 (25 items) + chunk 2 (1 item).
    run_id, auto_id, expected_ids = _seed_batch_run(db, 27, dry_run=False)
    orig_settle_chunk = sched._settle_chunk
    chunk_calls = 0
    blocker_job_id: str | None = None

    def spy_settle_chunk(session, rid, aid, chunk, now):
        nonlocal chunk_calls, blocker_job_id
        chunk_calls += 1
        if chunk_calls == 2:
            blocker = Job(
                conversation_id=expected_ids[0],
                approved_revision_id="rev-busy",
                listing_snapshot={"title": "Busy"},
                status="dispatched",
                current_step="publishing",
            )
            session.add(blocker)
            session.commit()
            blocker_job_id = blocker.id
        return orig_settle_chunk(session, rid, aid, chunk, now)

    monkeypatch.setattr(sched, "_settle_chunk", spy_settle_chunk)
    with pytest.raises(automations.AutomationBusy):
        asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    db.expire_all()
    run = db.get(AutomationRun, run_id)
    assert run is not None
    assert len((run.summary or {}).get("items") or []) == 26
    assert blocker_job_id is not None

    # Clear the active job and resume: only item 26 runs, completing all 27 in order.
    blocker_row = db.get(Job, blocker_job_id)
    assert blocker_row is not None
    blocker_row.status = "completed"
    db.commit()

    monkeypatch.setattr(sched, "_settle_chunk", orig_settle_chunk)
    asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    db.expire_all()
    run = db.get(AutomationRun, run_id)
    assert run is not None
    assert run.status == "completed"
    assert [entry["conversation_id"] for entry in (run.summary or {}).get("items") or []] == expected_ids
    assert db.query(AutomationApproval).filter(AutomationApproval.automation_id == auto_id).count() == 27


def test_chunked_run_rolls_back_whole_chunk_atomically_on_error(db, monkeypatch):
    from anteroom.services import automation_scheduler as sched

    run_id, auto_id, expected_ids = _seed_batch_run(db, 5, dry_run=False)
    orig_settle_item = sched._settle_item
    seen = 0

    def failing_settle_item(session, run, automation, item, actions, now, stepped, **kwargs):
        nonlocal seen
        seen += 1
        # Item 0 succeeds in _start_item (seen == 1); fail on the 3rd item inside the chunk (seen == 4).
        if seen == 4:
            raise RuntimeError("boom mid-chunk")
        return orig_settle_item(session, run, automation, item, actions, now, stepped, **kwargs)

    monkeypatch.setattr(sched, "_settle_item", failing_settle_item)
    with pytest.raises(RuntimeError, match="boom mid-chunk"):
        asyncio.run(sched._execute_items(run_id, auto_id, NOW, None))

    db.expire_all()
    run = db.get(AutomationRun, run_id)
    assert run is not None
    # Only item 0 from _start_item was committed; the entire failed chunk rolled back atomically.
    assert [entry["conversation_id"] for entry in (run.summary or {}).get("items") or []] == [expected_ids[0]]
    assert db.query(AutomationApproval).filter(AutomationApproval.automation_id == auto_id).count() == 1
    assert db.query(Job).filter(Job.current_step == "automation").count() == 1
