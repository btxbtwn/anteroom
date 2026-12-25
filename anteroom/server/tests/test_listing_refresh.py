"""End-to-end refresh scheduling with isolated persistence and simulated external calls."""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from test_hosted_service_storage import storage  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from sqlalchemy.orm import sessionmaker

from anteroom import database
from anteroom.models.automation import ListingRefresh, MarketplaceRefresh, MarketplaceRelistLog, MarketplaceRelistRule
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Photo, new_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import auto_relist, listing_persistence, listing_refresh, refresh_research

NOW = datetime(2026, 12, 14, 14)
COPY = {"title": "Refreshed wool coat", "description": "Wool coat in charcoal gray", "tags": ["coat"]}


@pytest.fixture
def db(migrated_engine, monkeypatch):
    sessions = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(refresh_research, "sold_prices", AsyncMock(return_value=(30, 40)))
    monkeypatch.setattr(refresh_research, "rewrite", AsyncMock(return_value=COPY))
    monkeypatch.setattr("anteroom.services.extension_connection.marketplace_actions_refusal", lambda *a, **kw: None)
    monkeypatch.setattr("anteroom.services.direct_preflight.gaps", lambda *a, **kw: [])
    with sessions() as session:
        yield session


def seed(db, market="poshmark", *, age=40, history_age=40, item=None):
    if item is None:
        item = new_id()
        db.add(Conversation(id=item, status="listed", title="Coat"))
        db.flush()
        db.add(Photo(conversation_id=item, stored_filename="coat.jpg", original_filename="coat.jpg",
                     mime_type="image/jpeg", size_bytes=100, display_order=0))
        listing_persistence.save_revision(db, item, {
            "title": "Coat", "description": "Charcoal coat", "price": 20, "sku": "AB-1",
            "quantity": 1, "brand": "Example", "seller_fields": ["sku", "brand"],
        }, "manual")
    rev = db.get(Listing, item).current_revision_id
    old = ("m123456789" if market == "mercari" else "123456789012" if market == "ebay" else "a"*24)
    url = {"poshmark": "https://poshmark.com/listing/", "mercari": "https://www.mercari.com/us/item/",
           "ebay": "https://www.ebay.com/itm/"}[market] + old
    if not db.query(MarketplaceRelistRule).filter_by(marketplace=market).first():
        db.add(MarketplaceRelistRule(marketplace=market, enabled=True, refresh_enabled=True, daily_cap=5,
                                     price_floor=20, price_adjust_mode="amount", price_adjust_value=2))
    db.add(MarketplaceListing(conversation_id=item, marketplace=market, state="published", revision_id=rev,
                              listed_at=NOW-timedelta(days=age), listed_price=20, listing_id=old, listing_url=url))
    db.add(MarketplaceRelistLog(conversation_id=item, marketplace=market, status="completed",
                                 old_price=22, new_price=20, new_listing_id=old, price_revision_id=rev,
                                 created_at=NOW-timedelta(days=history_age)))
    db.commit()
    return item


def prepare(db, now=NOW):
    listing_refresh.discover(db, db.query(MarketplaceRelistRule).all(), now)
    db.commit()
    return db.query(BackgroundTask).filter_by(kind="floor_refresh", status="queued").all()


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_shared_copy_confirmed_only_on_publish(db):
    item = seed(db)
    seed(db, "mercari", item=item)
    source = db.get(Listing, item).current_revision_id
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    db.expire_all()
    assert db.get(Listing, item).current_revision_id == source
    assert {r.status for r in db.query(MarketplaceRefresh)} == {"staged"}
    assert refresh_research.rewrite.await_count == 1
    delete = AsyncMock(return_value={"ok": True})
    publish = AsyncMock(return_value={"ok": True, "listing_id": "b"*24})
    results = await auto_relist.run_auto_relist(now=NOW, marketplace="poshmark", delister=delete, lister=publish)
    assert [r["status"] for r in results] == ["completed"]
    db.expire_all()
    rev = db.get(Listing, item).current_revision_id
    current = db.get(ListingRevision, rev)
    assert current.listing_json["title"] == COPY["title"]
    assert current.listing_json["sku"] == "AB-1"
    assert current.listing_json["price"] == 40
    assert db.query(MarketplaceListing).filter_by(marketplace="mercari").one().revision_id == source
    assert db.query(MarketplaceRefresh).filter_by(marketplace="poshmark").one().cycles == 1
    assert db.query(MarketplaceRefresh).filter_by(marketplace="mercari").one().source_revision_id == rev
    results = await auto_relist.run_auto_relist(now=NOW, marketplace="mercari", delister=delete, lister=publish)
    assert [r["status"] for r in results] == ["completed"]
    db.expire_all()
    assert db.get(Listing, item).current_revision_id == rev
    assert refresh_research.rewrite.await_count == 1


def test_floor_age_and_ebay_lookahead(db):
    seed(db, history_age=12)
    assert not prepare(db)
    ebay = seed(db, "ebay", age=29.1, history_age=29.1)
    [task] = prepare(db)
    assert task.conversation_id == ebay


@pytest.mark.anyio
@pytest.mark.parametrize("prices", [(19, 40), (25, 21), None])
async def test_guardrails_and_retries_leave_original_live(db, prices):
    item = seed(db)
    refresh_research.sold_prices.return_value = prices
    for attempt in range(3 if prices is None else 1):
        now = NOW + timedelta(hours=attempt*4)
        [task] = prepare(db, now)
        await listing_refresh.run_desktop(task.id, now)
        db.expire_all()
        assert not prepare(db, now)
    row = db.query(MarketplaceRefresh).one()
    assert row.status == "review_needed" and row.cycles == 0
    assert row.reason == ("comps_unavailable" if prices is None else "comps_below_threshold")
    assert db.query(ListingRefresh).one().attempts == (3 if prices is None else 1)
    refresh_research.rewrite.assert_not_awaited()
    if prices is None:
        listing_refresh.extra_cycle(db, row.id, confirm=True)
        assert row.status == "queued" and row.extra_cycles == 0
        assert db.query(ListingRefresh).one().attempts == 0
    delete = AsyncMock()
    await auto_relist.run_auto_relist(now=NOW, delister=delete)
    delete.assert_not_awaited()
    assert db.query(MarketplaceListing).filter_by(conversation_id=item).one().state == "published"


@pytest.mark.anyio
async def test_auto_relist_price_pin_follows_verified_restart(db):
    item = seed(db)
    source = db.get(Listing, item).current_revision_id
    higher = auto_relist._prepare_price_revision(db, item, "poshmark", 22, source)
    floor = auto_relist._prepare_price_revision(db, item, "poshmark", 20, higher)
    db.query(MarketplaceListing).one().revision_id = floor
    db.query(MarketplaceRelistLog).one().price_revision_id = floor
    floor_json = db.get(ListingRevision, floor).listing_json
    # An unrelated bookkeeping edit after Auto-Relist inherits the floor pin
    # and must not turn it into a seller-owned price override.
    listing_persistence.save_revision(
        db, item, {**floor_json, "cost": 7.5}, "user_form", parent_revision_id=floor, verbatim=True,
    )
    db.commit()
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    result = await auto_relist.run_auto_relist(
        now=NOW, marketplace="poshmark", delister=AsyncMock(return_value={"ok": True}),
        lister=AsyncMock(return_value={"ok": True, "listing_id": "b"*24}),
    )
    assert result[0]["status"] == "completed", result
    db.expire_all()
    assert db.query(MarketplaceListing).one().listed_price == 40


def test_young_floor_and_backlog_are_held_across_ticks(db):
    seed(db, history_age=1)
    rule = db.query(MarketplaceRelistRule).one()
    assert not auto_relist._eligible_candidates(db, rule, NOW)
    seed(db)
    seed(db)
    assert len(prepare(db)) == 1
    assert len(prepare(db)) == 1


@pytest.mark.anyio
async def test_hosted_claim_refresh(storage, monkeypatch):  # noqa: F811
    from uuid import uuid4

    from dataclasses import replace
    from test_service_context import runtime
    from anteroom.services import background_tasks, background_worker, service_context

    monkeypatch.setattr(refresh_research, "sold_prices", AsyncMock(return_value=(30, 40)))
    monkeypatch.setattr(refresh_research, "rewrite", AsyncMock(return_value=COPY))

    engine, sessions = storage
    owner = str(uuid4())
    with sessions(owner)() as db:
        seed(db)
        [task] = prepare(db)
        task_id = task.id
    claimed, seller, token = background_tasks.claim(engine)
    assert (claimed, seller) == (task_id, owner)

    def leased_session():
        session = sessions(owner)()
        session.info["background_lease"] = (claimed, token)
        return session

    context = replace(runtime(owner), session_factory=leased_session)
    with service_context.use(context):
        assert not await background_worker._execute(claimed, token)
        background_tasks.finish(claimed, token)
    with sessions(owner)() as db:
        assert db.query(MarketplaceRefresh).one().status == "staged"
    with sessions(str(uuid4()))() as db:
        assert db.query(MarketplaceRefresh).count() == db.query(ListingRefresh).count() == 0


def test_seller_budget_is_shared_across_marketplaces(db):
    from anteroom.models.automation import RelistScheduleCadence

    seed(db)
    seed(db, "mercari")
    db.add(RelistScheduleCadence(preparation_daily_cap=1))
    db.commit()
    assert len(prepare(db)) == 1
    assert len(prepare(db)) == 1


@pytest.mark.anyio
async def test_expired_comps_reuse_copy_only_for_30_days(db):
    seed(db)
    for days, rewrites in [(0, 1), (1, 1), (30, 2)]:
        moment = NOW + timedelta(days=days)
        [task] = prepare(db, moment)
        await listing_refresh.run_desktop(task.id, moment)
        db.expire_all()
        assert refresh_research.rewrite.await_count == rewrites
    assert refresh_research.sold_prices.await_count == 3


@pytest.mark.anyio
async def test_review_actions_and_rule_change_before_execution(db):
    seed(db)
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    db.expire_all()
    row = db.query(MarketplaceRefresh).one()
    row.cycles = 1
    db.commit()
    assert not prepare(db)
    assert row.reason == "cycle_cap_reached"
    listing_refresh.extra_cycle(db, row.id, confirm=True)
    assert not prepare(db)
    assert row.status == "staged" and row.extra_cycles == 1
    db.query(MarketplaceListing).one().listed_price = 19
    db.query(MarketplaceRelistRule).one().price_floor = 18
    db.commit()
    assert not listing_refresh.holds(db, db.query(MarketplaceRelistRule).one(), NOW)
    listing_refresh.review(row, "comps_below_threshold")
    listing_refresh.extra_cycle(db, row.id, confirm=True, keep=True)
    assert row.status == "keep_at_floor" and row.extra_cycles == 1


@pytest.mark.anyio
@pytest.mark.parametrize("opted_in", [True, False])
async def test_later_marketplace_keeps_its_sent_revision_and_authorization(db, opted_in):
    from anteroom.services.pending_edits import pending_edits

    item = seed(db)
    seed(db, "mercari", item=item, history_age=2)
    mercari = db.query(MarketplaceRelistRule).filter_by(marketplace="mercari").one()
    mercari.refresh_enabled = opted_in
    db.commit()
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    await auto_relist.run_auto_relist(
        now=NOW, marketplace="poshmark", delister=AsyncMock(return_value={"ok": True}),
        lister=AsyncMock(return_value={"ok": True, "listing_id": "b"*24}),
    )
    db.expire_all()
    [delta] = pending_edits(db, item)[0]["marketplaces"]
    assert delta["classification"] == ("refresh_pending" if opted_in else "manual_pending")
    assert not auto_relist._eligible_candidates(db, mercari, NOW)
    current = db.get(Listing, item).current_revision_id
    auto_relist._prepare_price_revision(db, item, "poshmark", 38, current)
    assert not auto_relist._eligible_candidates(db, mercari, NOW)
    assert refresh_research.rewrite.await_count == 1


def test_missing_ebay_window_waits_for_next_lookahead(db):
    seed(db, "ebay", age=29.99, history_age=29.99)
    assert not prepare(db)
    assert not auto_relist._eligible_candidates(db, db.query(MarketplaceRelistRule).one(), NOW)
    assert len(prepare(db, NOW + timedelta(days=29.5))) == 1


@pytest.mark.anyio
async def test_scheduled_refresh_waits_for_day_slot_and_shows_restart_price(db):
    seed(db)
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    db.expire_all()
    auto_relist.save_cadence(db, enabled=True, window_start="15:00", window_end="17:00",
                             weekdays=[0], timezone="UTC", start_next_day=False, now=NOW)
    [slot] = auto_relist.list_scheduled_relists(db)
    assert slot["proposed_price"] == 40
    delete = AsyncMock(return_value={"ok": True})
    publish = AsyncMock(return_value={"ok": True, "listing_id": "b"*24})
    assert not await auto_relist.run_auto_relist(now=NOW, scheduled=True, delister=delete, lister=publish)
    delete.assert_not_awaited()
    result = await auto_relist.run_auto_relist(now=NOW + timedelta(hours=1), scheduled=True,
                                              delister=delete, lister=publish)
    assert [r["status"] for r in result] == ["completed"]
    db.expire_all()
    assert listing_refresh.remaining(db, db.query(MarketplaceRelistRule).one(), NOW + timedelta(hours=1)) == 0


@pytest.mark.anyio
async def test_seller_price_override_below_threshold_stays_live(db):
    item = seed(db)
    source = db.get(Listing, item).current_revision_id
    original = db.get(ListingRevision, source).listing_json
    locked = listing_persistence.save_revision(db, item, {
        **original, "poshmark_specifics": {"poshmarkPrice": 20},
        "seller_fields": [*original["seller_fields"], "poshmark_specifics.poshmarkPrice"],
    }, "manual", parent_revision_id=source, verbatim=True)
    db.query(MarketplaceListing).one().revision_id = locked.id
    db.commit()
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    delete = AsyncMock()
    await auto_relist.run_auto_relist(now=NOW, delister=delete)
    delete.assert_not_awaited()
    db.expire_all()
    assert db.query(MarketplaceRefresh).one().reason == "comps_below_threshold"
    assert db.get(Listing, item).current_revision_id == locked.id


def test_cancelled_preparation_unwedges_parent_and_allows_retry(db):
    item = seed(db)
    seed(db, "mercari", item=item)
    [task] = prepare(db)
    task.status = "cancelled"
    db.commit()
    assert not prepare(db)
    db.expire_all()
    parent = db.query(ListingRefresh).one()
    rows = db.query(MarketplaceRefresh).order_by(MarketplaceRefresh.marketplace).all()
    assert parent.status == "review_needed" and parent.reason == "preparation_stopped"
    assert all(row.status == "review_needed" and row.reason == "preparation_stopped" for row in rows)
    listing_refresh.extra_cycle(db, rows[0].id, confirm=True)
    db.expire_all()
    assert db.query(ListingRefresh).one().status == "queued"
    assert len(prepare(db)) == 1


@pytest.mark.anyio
async def test_second_marketplace_refresh_preserves_first_price_and_future_relists(db):
    from anteroom.services.pending_edits import pending_edits

    item = seed(db)
    seed(db, "mercari", item=item)
    source = db.get(Listing, item).current_revision_id
    posh_floor = auto_relist._prepare_price_revision(db, item, "poshmark", 20, source)
    merc_floor = auto_relist._prepare_price_revision(db, item, "mercari", 20, posh_floor)
    for ml in db.query(MarketplaceListing).filter_by(conversation_id=item):
        ml.revision_id = merc_floor
    for log in db.query(MarketplaceRelistLog).filter_by(conversation_id=item):
        log.price_revision_id = merc_floor
    db.commit()
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    delete = AsyncMock(return_value={"ok": True})
    results = await auto_relist.run_auto_relist(
        now=NOW, marketplace="poshmark", delister=delete,
        lister=AsyncMock(return_value={"ok": True, "listing_id": "b"*24,
                                       "listing_url": "https://poshmark.com/listing/" + "b"*24}),
    )
    assert [r["status"] for r in results] == ["completed"]
    day2 = NOW + timedelta(days=2)
    refresh_research.sold_prices.return_value = (30, 36)
    [task2] = prepare(db, day2)
    await listing_refresh.run_desktop(task2.id, day2)
    results = await auto_relist.run_auto_relist(
        now=day2, marketplace="mercari", delister=delete,
        lister=AsyncMock(return_value={"ok": True, "listing_id": "m987654321",
                                       "listing_url": "https://www.mercari.com/us/item/m987654321"}),
    )
    assert [r["status"] for r in results] == ["completed"]
    db.expire_all()
    assert not pending_edits(db, item)
    current = db.get(ListingRevision, db.get(Listing, item).current_revision_id)
    assert current.listing_json["poshmark_specifics"]["poshmarkPrice"] == 40
    posh_rule = db.query(MarketplaceRelistRule).filter_by(marketplace="poshmark").one()
    eligible = auto_relist._eligible_candidates(db, posh_rule, day2 + timedelta(days=35))
    assert [c["conversation_id"] for c in eligible] == [item]


@pytest.mark.anyio
async def test_general_price_lock_handled_before_credits_and_after_auto_relist(db):
    locked_item = seed(db)
    source = db.get(Listing, locked_item).current_revision_id
    original = db.get(ListingRevision, source).listing_json
    locked_rev = listing_persistence.save_revision(db, locked_item, {
        **original, "seller_fields": [*original["seller_fields"], "price"],
    }, "manual", parent_revision_id=source, verbatim=True)
    db.query(MarketplaceListing).filter_by(conversation_id=locked_item).one().revision_id = locked_rev.id
    db.commit()
    assert not prepare(db)
    row = db.query(MarketplaceRefresh).filter_by(conversation_id=locked_item).one()
    assert row.status == "review_needed" and row.reason == "locked_price"

    dropped_item = seed(db)
    source2 = db.get(Listing, dropped_item).current_revision_id
    orig2 = db.get(ListingRevision, source2).listing_json
    manual_priced = listing_persistence.save_revision(db, dropped_item, {
        **orig2, "price": 24, "seller_fields": [*orig2["seller_fields"], "price"],
    }, "manual", parent_revision_id=source2, verbatim=True)
    floor_rev = auto_relist._prepare_price_revision(db, dropped_item, "poshmark", 20, manual_priced.id)
    db.query(MarketplaceListing).filter_by(conversation_id=dropped_item).one().revision_id = floor_rev
    db.query(MarketplaceRelistLog).filter_by(conversation_id=dropped_item).one().price_revision_id = floor_rev
    db.commit()
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    results = await auto_relist.run_auto_relist(
        now=NOW, marketplace="poshmark", delister=AsyncMock(return_value={"ok": True}),
        lister=AsyncMock(return_value={"ok": True, "listing_id": "c"*24}),
    )
    assert [r["status"] for r in results] == ["completed"], results
    db.expire_all()
    assert db.query(MarketplaceListing).filter_by(conversation_id=dropped_item).one().listed_price == 40


@pytest.mark.anyio
async def test_rewrite_credit_limit_preserves_paid_comps_on_retry(db, monkeypatch):
    from anteroom.services import subscriptions

    seed(db)
    calls = 0
    real_charge = subscriptions.charge_ai_listing

    def fail_once(session, cid, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise subscriptions.PlanLimitError("No credits left", reason="plan_credit_limit")
        return real_charge(session, cid, **kw)

    monkeypatch.setattr(subscriptions, "charge_ai_listing", fail_once)
    [task] = prepare(db)
    await listing_refresh.run_desktop(task.id, NOW)
    db.expire_all()
    parent = db.query(ListingRefresh).one()
    row = db.query(MarketplaceRefresh).one()
    assert row.status == "review_needed" and row.reason == "credit_limit"
    assert parent.comps_at is not None and parent.price == 40 and parent.midpoint == 30
    assert refresh_research.sold_prices.await_count == 1

    listing_refresh.extra_cycle(db, row.id, confirm=True)
    [retry_task] = prepare(db, NOW + timedelta(minutes=5))
    await listing_refresh.run_desktop(retry_task.id, NOW + timedelta(minutes=5))
    db.expire_all()
    assert db.query(MarketplaceRefresh).one().status == "staged"
    assert refresh_research.sold_prices.await_count == 1
    assert refresh_research.rewrite.await_count == 1


def _count_discover_queries(migrated_engine, n: int, mode: str) -> int:
    from sqlalchemy import event
    from anteroom.models.automation import RelistScheduleCadence

    sessions = sessionmaker(bind=migrated_engine)
    with sessions() as db:
        db.add(MarketplaceRelistRule(
            marketplace="poshmark", enabled=True, refresh_enabled=True,
            daily_cap=50, max_regenerations_per_day=50,
            price_floor=20, price_adjust_mode="amount", price_adjust_value=2,
        ))
        db.add(RelistScheduleCadence(preparation_daily_cap=10))
        for i in range(n):
            item = new_id()
            db.add(Conversation(id=item, status="listed", title=f"Coat {i}"))
            db.flush()
            db.add(Photo(
                conversation_id=item, stored_filename=f"coat_{i}.jpg",
                original_filename=f"coat_{i}.jpg", mime_type="image/jpeg",
                size_bytes=100, display_order=0,
            ))
            base_doc = {
                "title": f"Coat {i}", "description": "Charcoal coat", "price": 20,
                "sku": f"AB-{i}", "quantity": 1, "brand": "Example",
                "seller_fields": ["sku", "brand"],
            }
            rev = listing_persistence.save_revision(db, item, base_doc, "manual").id
            live_rev = rev
            published_rev = None
            if mode == "manual_diff":
                pub = listing_persistence.save_revision(
                    db, item, {**base_doc, "title": f"Coat {i} refreshed"},
                    "auto_relist_refresh", parent_revision_id=rev,
                ).id
                rev2 = listing_persistence.save_revision(
                    db, item, {**base_doc, "title": f"Coat {i} seller edit"},
                    "auto_relist", parent_revision_id=pub,
                ).id
                published_rev = pub
                rev = rev2
            old = f"a{i:023d}"
            db.add(MarketplaceListing(
                conversation_id=item, marketplace="poshmark", state="published",
                revision_id=live_rev, listed_at=NOW - timedelta(days=40),
                listed_price=20, listing_id=old,
                listing_url="https://poshmark.com/listing/" + old,
            ))
            db.add(MarketplaceRelistLog(
                conversation_id=item, marketplace="poshmark", status="completed",
                old_price=22, new_price=20, new_listing_id=old, price_revision_id=live_rev,
                created_at=NOW - timedelta(days=40),
            ))
            parent = ListingRefresh(
                id=new_id(), conversation_id=item, source_revision_id=rev,
                input_fingerprint=listing_refresh.fingerprint(db, item, base_doc),
                status="review_needed" if mode == "review_needed" else "queued",
                reason="comps_unavailable" if mode == "review_needed" else None,
                published_revision_id=published_rev,
                midpoint=30.0 if mode == "ready_staged" else None,
                price=40.0 if mode == "ready_staged" else None,
                comps_at=NOW if mode == "ready_staged" else None,
                copy_json=COPY if mode == "ready_staged" else None,
                copy_at=NOW if mode == "ready_staged" else None,
            )
            db.add(parent)
            db.flush()
            db.add(MarketplaceRefresh(
                conversation_id=item, marketplace="poshmark", listing_id=old,
                refresh_id=parent.id, source_revision_id=rev,
                status="review_needed" if mode == "review_needed" else "queued",
                reason="comps_unavailable" if mode == "review_needed" else None,
                cycles=0, extra_cycles=0,
            ))
        db.commit()
        db.expire_all()
        rules = db.query(MarketplaceRelistRule).all()
        queries: list[str] = []

        def on_exec(conn, cursor, statement, params, context, executemany):
            queries.append(statement)

        event.listen(migrated_engine, "before_cursor_execute", on_exec)
        try:
            listing_refresh.discover(db, rules, NOW)
        finally:
            event.remove(migrated_engine, "before_cursor_execute", on_exec)

        rows = db.query(MarketplaceRefresh).all()
        if mode == "ready_staged":
            assert len(rows) == n and all(r.status == "staged" for r in rows)
        elif mode == "manual_diff":
            assert len(rows) == n and all(r.status == "review_needed" and r.reason == "manual_pending" for r in rows)
        elif mode == "review_needed":
            assert len(rows) == n and all(r.status == "review_needed" for r in rows)
        return len(queries)


@pytest.mark.parametrize("mode", ["review_needed", "ready_staged", "manual_diff"])
def test_discover_staging_query_count_is_constant(tmp_path, migrated_engine, mode):
    from sqlalchemy import create_engine

    def run_for(n: int) -> int:
        path = tmp_path / f"{mode}_{n}.db"
        with migrated_engine.connect() as conn:
            conn.exec_driver_sql(f"VACUUM INTO '{path}'")
        engine = create_engine(f"sqlite:///{path}")
        try:
            return _count_discover_queries(engine, n, mode)
        finally:
            engine.dispose()

    q5 = run_for(5)
    q25 = run_for(25)
    assert q25 == q5, f"{mode}: expected O(1) queries (5 items={q5}, 25 items={q25})"


def test_discover_shares_listing_refresh_across_rules_in_single_pass(db):
    from anteroom.models.automation import RelistScheduleCadence

    item_queued = seed(db)
    seed(db, "mercari", item=item_queued)
    # Even when preparation_daily_cap=0 (no task admitted during Rule 1),
    # Rule 2's per-rule preload must see Rule 1's flushed ListingRefresh and share it.
    db.add(RelistScheduleCadence(preparation_daily_cap=0))
    db.commit()
    assert not prepare(db)
    db.expire_all()
    parents = db.query(ListingRefresh).filter_by(conversation_id=item_queued).all()
    rows = db.query(MarketplaceRefresh).filter_by(conversation_id=item_queued).all()
    assert len(parents) == 1
    assert {r.marketplace for r in rows} == {"poshmark", "mercari"}
    assert {r.refresh_id for r in rows} == {parents[0].id}
