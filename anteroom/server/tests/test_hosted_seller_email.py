"""Exercise automated seller alerts with a real delivery ledger and a fake mail provider."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from anteroom.database import Base, load_models
from anteroom.models.conversation import Conversation
from anteroom.models.assistant import AssistantMessage, AssistantThread
from anteroom.models.marketplace_sale import MarketplaceSale, SaleSyncEvent
from anteroom.models.seller_email import SellerEmailDelivery, SellerEmailPreference
from anteroom.services import hosted_seller_email as worker, weekly_review
from pydantic import ValidationError
from anteroom.services.sales_ledger import order_basis
from anteroom.services.seller_email_preferences import SellerEmailPreferences, save_preferences
from anteroom.services.seller_email_sender import EmailSendResult

OWNER = "11111111-1111-4111-8111-111111111111"
NOW = datetime(2026, 7, 1, 13, 0, tzinfo=UTC).replace(tzinfo=None)


@pytest.fixture
def alerts_db(tmp_path, monkeypatch):
    load_models()
    engine = create_engine(f"sqlite:///{tmp_path / 'alerts.db'}")
    Base.metadata.create_all(engine)

    class AlertSession(Session):
        user_id = OWNER

    factory = sessionmaker(engine, class_=AlertSession)
    settings = SimpleNamespace(
        read=lambda: {}, read_fresh=lambda: {}, load=lambda _db: {},
        write=lambda _payload: None, update=lambda _mutator: {},
    )
    monkeypatch.setattr(worker, "for_seller", lambda _owner: SimpleNamespace(session_factory=factory, settings=settings))
    monkeypatch.setattr(worker, "verified_address", lambda _db: "seller@example.test")
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_UNSUBSCRIBE_SECRET", "test-only-unsubscribe-key-123456")
    try:
        yield factory
    finally:
        engine.dispose()


def _set_preferences(factory, *, moment=NOW - timedelta(days=1), **values):
    with factory() as db:
        save_preferences(db, SellerEmailPreferences(**values))
        db.execute(update(SellerEmailPreference).values(
            updated_at=moment, next_check_at=moment if values.get("enabled") else None,
            sales_started_at=moment if values.get("kinds", {}).get("item_sold") in ("instant", "daily") else None,
        ))
        db.commit()


def test_weekly_review_runs_once_per_scheduled_week_and_saves_an_assistant_thread(alerts_db):
    _set_preferences(
        alerts_db, enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2,
        digest_hour=8, timezone="UTC",
    )
    calls, deliveries = _send(alerts_db, [NOW - timedelta(days=1)])
    assert calls == []
    calls, deliveries = _send(alerts_db, [NOW])
    assert len(calls) == 1
    assert [row.kind for row in deliveries] == ["weekly_review"]
    assert deliveries[0].dedup_key == "weekly:2026-06-29"
    mail = calls[0].kwargs["message"]
    assert "weekly business review" in mail.subject.lower()
    assert "$" not in mail.text
    for section in (
        "Sales:", "Goals and pace", "Sell-through and stale inventory",
        "Missing data", "Duplicates, floors, returns and offers",
        "Needs attention",
    ):
        assert section in mail.text
    with alerts_db() as db:
        thread = db.scalar(select(AssistantThread))
        assert thread is not None and thread.title == "Weekly business review — week of 2026-06-29"
        message = db.scalar(select(AssistantMessage))
        assert message is not None and message.role == "assistant" and "Weekly business review" in message.text
        assert "No marketplace listings were published" in message.text
        for heading in (
            "Sales and profit", "Goals and pace", "Sell-through and stale inventory", "Missing data",
            "Duplicate candidates and price-floor hits", "Unresolved returns and offers", "Needs attention",
        ):
            assert heading in message.text

    calls, _ = _send(alerts_db, [NOW + timedelta(hours=3), NOW + timedelta(days=2)])
    assert calls == []
    calls, deliveries = _send(alerts_db, [NOW + timedelta(days=7)])
    assert len(calls) == 1
    assert deliveries[-1].dedup_key == "weekly:2026-07-06"
    with alerts_db() as db:
        assert db.query(AssistantThread).count() == 2


def test_weekly_review_discloses_missing_data_and_hides_buyer_details(alerts_db):
    _set_preferences(
        alerts_db, enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2,
        digest_hour=8, timezone="UTC", format="plain",
    )
    with alerts_db() as db:
        db.add(Conversation(id="active-item", user_id=OWNER, title="Unpriced coat", status="active"))
        db.flush()
        from anteroom.services import listing_persistence
        listing_persistence.save_revision(
            db, "active-item", {"title": "Unpriced coat", "price": 80, "quantity": 1}, "test", commit=False,
        )
        from anteroom.models.marketplace_listing import MarketplaceListing
        db.add(MarketplaceListing(
            conversation_id="active-item", marketplace="ebay", state="published", listing_id="active-listing",
        ))
        sale = _sale("sale-1", NOW - timedelta(days=1), financials={
            "currency": "USD", "item_revenue": "50.00", "shipping_credit": "0.00",
            "refunds": "0.00", "fees": None, "shipping_cost": "4.00", "item_cost": None,
        })
        from anteroom.services.sales_ledger import order_basis
        sale.financials = {**sale.financials, "order_basis": order_basis(sale)}
        db.add(sale)
        db.commit()
    calls, _ = _send(alerts_db, [NOW])
    assert len(calls) == 1
    mail = calls[0].kwargs["message"]
    assert "Missing data" in mail.text
    assert "1 sales have incomplete" in mail.text
    assert "1 active listings lack cost" in mail.text
    assert "buyer-private" not in mail.text and "buyer-private" not in text_html(mail)
    with alerts_db() as db:
        message = db.scalar(select(AssistantMessage))
        assert message is not None and "1 of 1 active listings have no recorded cost" in message.text


def text_html(mail):
    return mail.html or ""


def test_weekly_review_build_failure_is_recorded_once_and_not_silently_retried(alerts_db, monkeypatch):
    _set_preferences(
        alerts_db, enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2,
        digest_hour=8, timezone="UTC",
    )

    def broken(*_args, **_kwargs):
        raise RuntimeError("shop read failed")

    monkeypatch.setattr(weekly_review, "build", broken)
    calls, deliveries = _send(alerts_db, [NOW])
    assert calls == []
    assert [(row.kind, row.status, row.error_class, row.dedup_key) for row in deliveries] == [
        ("weekly_review", "failed", "build", "weekly:2026-06-29"),
    ]
    calls, _ = _send(alerts_db, [NOW + timedelta(hours=3), NOW + timedelta(days=1)])
    assert calls == []


def test_weekly_review_preferences_validate_schedule_and_weekday():
    assert SellerEmailPreferences(
        enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=6, digest_hour=9,
    ).weekly_review_day == 6
    with pytest.raises(ValidationError):
        SellerEmailPreferences(kinds={"weekly_review": "instant"})
    with pytest.raises(ValidationError):
        SellerEmailPreferences(kinds={"item_sold": "weekly"})
    with pytest.raises(ValidationError):
        SellerEmailPreferences(weekly_review_day=7)
    preferences = SellerEmailPreferences(
        enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2, digest_hour=8,
        timezone="America/Los_Angeles",
    )
    # Wednesday 06:00 Pacific is before 08:00; 08:00 Pacific is due.
    before = datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
    after = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
    assert weekly_review.due_day(preferences, before) is None
    assert weekly_review.due_day(preferences, after).isoformat() == "2026-06-29"
    assert weekly_review.due_day(preferences, datetime(2026, 7, 1, 15, 0)).isoformat() == "2026-06-29"
    assert weekly_review.due_day(SellerEmailPreferences(enabled=False, kinds={"weekly_review": "weekly"},
                                                        weekly_review_day=2, digest_hour=8), after) is None


def test_weekly_review_keeps_currencies_separate_and_flags_missing_shipping_credit(alerts_db):
    _set_preferences(
        alerts_db, enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2,
        digest_hour=8, timezone="UTC", format="plain", include_prices=True,
    )
    with alerts_db() as db:
        missing = _sale("usd-missing", NOW - timedelta(days=1), financials={
            "currency": "USD", "item_revenue": "50.00", "shipping_credit": None,
            "refunds": "0.00", "fees": "5.00", "shipping_cost": "4.00", "item_cost": "10.00",
        })
        from anteroom.services.sales_ledger import order_basis
        missing.financials = {**missing.financials, "order_basis": order_basis(missing)}
        cad = _sale("cad-1", NOW - timedelta(days=2), financials={
            "currency": "CAD", "item_revenue": "100.00", "shipping_credit": "5.00",
            "refunds": "0.00", "fees": "10.00", "shipping_cost": "6.00", "item_cost": "25.00",
        })
        cad.financials = {**cad.financials, "order_basis": order_basis(cad)}
        db.add_all([missing, cad])
        db.commit()
    calls, _ = _send(alerts_db, [NOW])
    assert len(calls) == 1
    mail = calls[0].kwargs["message"]
    assert "USD 50.00 gross sales" in mail.text
    assert "CAD 100.00 gross sales" in mail.text
    assert "CAD 64.00 known profit" in mail.text
    assert "USD 150.00" not in mail.text
    assert "1 sales have incomplete figures" in mail.text
    with alerts_db() as db:
        message = db.scalar(select(AssistantMessage))
        assert message is not None and "1 of 2 sales have incomplete" in message.text


def test_weekly_review_counts_only_currently_unresolved_offer_states(alerts_db, monkeypatch):
    from anteroom.models.listing_promotion import ListingPromotion

    _set_preferences(
        alerts_db, enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2,
        digest_hour=8, timezone="UTC", format="plain",
    )
    with alerts_db() as db:
        base = {
            "user_id": OWNER, "batch_id": "batch", "marketplace": "poshmark", "action": "offer",
            "listing_id": "listing", "expires_at": NOW,
        }
        db.add_all([
            ListingPromotion(**base, state="done", created_at=NOW - timedelta(days=1)),
            ListingPromotion(**{**base, "listing_id": "old"}, state="unknown", created_at=NOW - timedelta(days=20)),
            ListingPromotion(**{**base, "listing_id": "preview"}, state="preview", created_at=NOW - timedelta(days=1)),
        ])
        db.commit()
    calls, _ = _send(alerts_db, [NOW])
    assert "2 unresolved offers" in calls[0].kwargs["message"].text


def test_weekly_review_discloses_duplicate_scan_failure(alerts_db, monkeypatch):
    _set_preferences(
        alerts_db, enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2,
        digest_hour=8, timezone="UTC", format="plain",
    )
    monkeypatch.setattr(weekly_review.similar_items, "find_similar", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("scan failed")))
    calls, _ = _send(alerts_db, [NOW])
    assert len(calls) == 1
    mail = calls[0].kwargs["message"]
    assert "duplicate scan unavailable" in mail.text
    assert "unknown, not zero" in mail.text


def test_weekly_review_stale_value_and_floor_match_use_price_cents_once(alerts_db):
    from anteroom.models.listing_promotion import MarketplaceOfferFloor
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services import listing_persistence

    _set_preferences(
        alerts_db, enabled=True, kinds={"weekly_review": "weekly"}, weekly_review_day=2,
        digest_hour=8, timezone="UTC", format="plain", include_prices=True,
    )
    with alerts_db() as db:
        db.add(Conversation(id="stale-item", user_id=OWNER, title="Stale coat", status="active"))
        db.flush()
        listing_persistence.save_revision(
            db, "stale-item", {"title": "Stale coat", "price": 80, "quantity": 1, "cost": 20}, "test", commit=False,
        )
        db.add(MarketplaceListing(
            user_id=OWNER, conversation_id="stale-item", marketplace="ebay", state="published",
            listing_id="stale-listing", listed_at=NOW - timedelta(days=120),
        ))
        db.add(MarketplaceOfferFloor(
            user_id=OWNER, conversation_id="stale-item", marketplace="ebay", listing_id="stale-listing",
            floor_cents=8000,
        ))
        db.commit()
    calls, _ = _send(alerts_db, [NOW])
    assert len(calls) == 1
    mail = calls[0].kwargs["message"]
    assert "USD 80.00 asking value" in mail.text
    assert "USD 8,000.00" not in mail.text
    assert "1 at/below an offer floor" in mail.text


def _sale(sale_id: str, at: datetime, **overrides):
    fields = {
        "id": sale_id, "user_id": OWNER, "marketplace": "ebay", "order_id": f"buyer-private-{sale_id}",
        "line_id": sale_id, "source": "marketplace", "received_at": at, "sold_at": at,
        "conversation_id": "sold-item", "quantity": 1, "order_status": "paid",
    }
    return MarketplaceSale(**(fields | overrides))


def _send(factory, moments):
    sender = SimpleNamespace(daily_limit=100, send=AsyncMock(return_value=EmailSendResult(True)))
    for moment in moments:
        asyncio.run(worker.check_owner(OWNER, sender, moment))
    with factory() as db:
        deliveries = db.scalars(select(SellerEmailDelivery).order_by(SellerEmailDelivery.created_at)).all()
    return sender.send.await_args_list, deliveries


def test_sale_waits_for_sync_or_timeout_and_respects_opt_in(alerts_db):
    _set_preferences(alerts_db, enabled=False, kinds={"item_sold": "instant"})
    with alerts_db() as db:
        db.add(Conversation(id="sold-item", user_id=OWNER, title="Vintage jacket", notes='{"sku":"J-104"}'))
        db.add_all([
            _sale("old", NOW - timedelta(days=3)), _sale("ready", NOW - timedelta(minutes=1)),
            _sale("waiting", NOW - timedelta(minutes=1)), _sale("cancelled", NOW, order_status="cancelled"),
            _sale("other-seller", NOW - timedelta(minutes=10), user_id="22222222-2222-4222-8222-222222222222"),
        ])
        db.add(SaleSyncEvent(user_id=OWNER, sale_id="ready", sold_marketplace="ebay", target_marketplace="poshmark",
                             action="delist", status="succeeded"))
        db.commit()
    assert _send(alerts_db, [NOW]) == ([], [])

    _set_preferences(alerts_db, enabled=True, kinds={"item_sold": "instant"}, include_sku=True,
                     include_marketplace_status=True)
    calls, records = _send(alerts_db, [NOW, NOW + timedelta(minutes=3)])
    assert len(calls) == 1
    assert [row.dedup_key for row in records] == ["ready"]
    mail = calls[0].kwargs["message"]
    assert "Vintage jacket" in mail.text and "SKU J-104" in mail.text
    assert "Poshmark delisted" in mail.text
    assert "buyer-private" not in mail.text and "buyer-private" not in mail.html
    assert calls[0].kwargs["recipient"] == "seller@example.test"
    assert calls[0].kwargs["delivery_id"] == records[0].id

    calls, records = _send(alerts_db, [NOW + timedelta(minutes=6), NOW + timedelta(minutes=9)])
    assert len(calls) == 1
    assert [row.dedup_key for row in records] == ["ready", "waiting"]
    assert all(row.status == "sent" for row in records)


def test_connection_email_deduplicates_until_the_issue_clears(alerts_db, monkeypatch):
    _set_preferences(alerts_db, enabled=True, kinds={"expired_session": "instant"}, format="plain")
    incident = {"kind": "expired_session", "key": "session:mercari", "title": "Mercari needs reconnect",
                "detail": "private provider diagnostic", "target": {"view": "settings"}}
    rows = [incident]
    monkeypatch.setattr(worker.home_dashboard, "email_attention_items", lambda *_args, **_kw: rows)
    calls, _ = _send(alerts_db, [NOW, NOW + timedelta(minutes=3)])
    assert len(calls) == 1
    assert calls[0].kwargs["message"].html is None
    assert "private provider diagnostic" not in calls[0].kwargs["message"].text
    assert "settings=connections" in calls[0].kwargs["message"].text

    rows.clear()
    assert _send(alerts_db, [NOW + timedelta(minutes=6)])[0] == []
    rows.append(incident)
    calls, records = _send(alerts_db, [NOW + timedelta(minutes=9)])
    assert len(calls) == 1
    assert len(records) == 2
    assert records[0].cleared_at == NOW + timedelta(minutes=6)
    assert records[1].cleared_at is None


def test_scheduled_waiting_email_names_the_waiting_marketplaces_and_clears(alerts_db, monkeypatch):
    _set_preferences(alerts_db, enabled=True, kinds={"scheduled_waiting": "instant"}, format="plain")
    incident = {"kind": "scheduled_waiting", "key": "scheduled-waiting:conv-1", "title": "Wool Coat",
                "detail": "Waiting for Chrome to list on Mercari. Keep Chrome open with Anteroom Bridge connected.",
                "target": {"view": "listings", "conversation_id": "conv-1"}}
    rows = [incident]
    monkeypatch.setattr(worker.home_dashboard, "email_attention_items", lambda *_args, **_kw: rows)
    calls, _ = _send(alerts_db, [NOW, NOW + timedelta(minutes=3)])
    assert len(calls) == 1
    text = calls[0].kwargs["message"].text
    assert "Scheduled listing waiting for Chrome" in text
    assert "Mercari" in text and "Wool Coat" in text

    rows.clear()
    assert _send(alerts_db, [NOW + timedelta(minutes=6)])[0] == []
    with alerts_db() as db:
        record = db.scalars(select(SellerEmailDelivery).where(
            SellerEmailDelivery.kind == "scheduled_waiting",
        )).one()
        assert record.cleared_at == NOW + timedelta(minutes=6)


def test_digest_follows_local_hour_and_sends_once(alerts_db, monkeypatch):
    _set_preferences(alerts_db, enabled=True, kinds={"daily_digest": "daily", "relist_gap": "daily"},
                     timezone="America/Chicago", digest_hour=8, include_prices=True)
    monkeypatch.setattr(worker.home_dashboard, "attention_inbox", lambda *_args, **_kw: {"needs_attention": [
        {"kind": "relist_gap", "key": "auto-relist:another-item:ebay"},
        {"kind": "failed_job", "key": "automation-run:task-1"},
    ]})
    monkeypatch.setattr(worker.home_dashboard, "email_attention_items", lambda *_args, **_kw: [
        {"kind": "relist_gap", "key": "gap:jacket", "title": "Vintage jacket", "target": {"conversation_id": "sold-item"}},
    ])
    with alerts_db() as db:
        yesterday = _sale("yesterday", NOW - timedelta(days=1))
        db.add_all([yesterday, _sale("today", NOW)])
        db.flush()
        yesterday.financials = {"currency": "USD", "item_revenue": "48.50", "shipping_credit": "0",
                                "fees": "5.90", "shipping_cost": "4.00", "item_cost": "9.00",
                                "order_basis": order_basis(yesterday)}
        db.commit()

    assert _send(alerts_db, [NOW - timedelta(minutes=3)])[0] == []
    calls, records = _send(alerts_db, [NOW, NOW + timedelta(minutes=3)])
    assert len(calls) == 1
    assert "1 sale yesterday" in calls[0].kwargs["message"].text
    assert "USD 48.50 recorded sales" in calls[0].kwargs["message"].text
    assert "USD 29.60 estimated profit" in calls[0].kwargs["message"].text
    assert "Vintage jacket" in calls[0].kwargs["message"].text
    assert "Auto-Relist attempts to review" in calls[0].kwargs["message"].text
    assert "Automation runs to review" in calls[0].kwargs["message"].text
    assert {(row.kind, row.status) for row in records} == {("daily_digest", "sent"), ("relist_gap", "skipped")}


def test_disabling_preferences_revokes_a_collected_email(alerts_db, monkeypatch):
    _set_preferences(alerts_db, enabled=True, kinds={"relist_gap": "instant"})
    monkeypatch.setattr(worker.home_dashboard, "email_attention_items", lambda *_args, **_kw: [
        {"kind": "relist_gap", "key": "gap:jacket", "title": "Vintage jacket", "target": {"conversation_id": "sold-item"}},
    ])
    with alerts_db() as db:
        check = worker._collect(db, OWNER, NOW)
    assert check is not None
    assert len(check.alerts) == 1
    _set_preferences(alerts_db, enabled=False, moment=NOW + timedelta(seconds=1))
    with alerts_db() as db:
        assert worker._reserve(db, OWNER, check, check.alerts[0], 100, NOW) is None
        assert db.scalars(select(SellerEmailDelivery)).all() == []


def test_postgres_email_scope_and_sale_wakeup():
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from anteroom.database import engine

    if engine.dialect.name != "postgresql":
        pytest.skip("Seller role and transactional wakeup run on Postgres.")

    other = "22222222-2222-4222-8222-222222222222"
    future = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    with engine.connect() as db:
        db.execute(text("CREATE SCHEMA IF NOT EXISTS auth"))
        db.execute(text(
            "CREATE TABLE IF NOT EXISTS auth.users (id uuid PRIMARY KEY, email text, email_confirmed_at timestamptz)"
        ))
        db.execute(text(
            "INSERT INTO auth.users(id, email, email_confirmed_at) "
            "VALUES (:owner, 'seller@example.test', CURRENT_TIMESTAMP), (:other, 'pending@example.test', NULL)"
        ), {"owner": OWNER, "other": other})
        db.execute(SellerEmailPreference.__table__.insert(), [
            {"user_id": OWNER, "enabled": True, "next_check_at": future, "sales_started_at": NOW, "updated_at": NOW},
            {"user_id": other, "enabled": True, "next_check_at": future, "sales_started_at": NOW, "updated_at": NOW},
        ])
        db.execute(text("SET LOCAL ROLE anteroom_seller"))
        db.execute(text("SELECT set_config('request.jwt.claims', :claims, true)"), {"claims": f'{{"sub":"{OWNER}"}}'})
        assert list(db.scalars(select(SellerEmailPreference.user_id))) == [OWNER]
        assert db.scalar(text("SELECT anteroom_private.seller_email_address()")) == "seller@example.test"
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(text("SELECT * FROM anteroom_private.due_seller_email_owners(:now)"), {"now": future})

        with db.begin_nested() as sale:
            db.execute(MarketplaceSale.__table__.insert().values(
                user_id=OWNER, marketplace="ebay", order_id="email-wakeup-order", line_id="email-wakeup-line", source="marketplace",
            ))
            assert db.scalar(select(SellerEmailPreference.next_check_at)) < future
            sale.rollback()
        assert db.scalar(select(SellerEmailPreference.next_check_at)) == future
        db.execute(text("SELECT set_config('request.jwt.claims', :claims, true)"), {"claims": f'{{"sub":"{other}"}}'})
        assert list(db.scalars(select(SellerEmailPreference.user_id))) == [other]
        assert db.scalar(text("SELECT anteroom_private.seller_email_address()")) is None


def test_postgres_reserve_delivery_checks_budget_and_enforces_daily_limit():
    from sqlalchemy import delete

    from anteroom.database import engine
    from anteroom.services.hosted_database import SellerDatabaseSession
    from anteroom.services.seller_email_deliveries import reserve_delivery

    if engine.dialect.name != "postgresql":
        pytest.skip("Postgres seller_email_budget_used runs on Postgres.")

    other = "22222222-2222-4222-8222-222222222222"
    try:
        with SellerDatabaseSession(bind=engine, user_id=OWNER) as db:
            first = reserve_delivery(db, "test", "pg-budget-1", daily_limit=2)
            assert first is not None
        with SellerDatabaseSession(bind=engine, user_id=other) as db:
            second = reserve_delivery(db, "test", "pg-budget-2", daily_limit=2)
            assert second is not None
            # Daily limit is shared across sellers via seller_email_budget_used().
            assert reserve_delivery(db, "test", "pg-budget-3", daily_limit=2) is None
    finally:
        with engine.begin() as conn:
            conn.execute(delete(SellerEmailDelivery).where(
                SellerEmailDelivery.dedup_key.in_(("pg-budget-1", "pg-budget-2", "pg-budget-3"))
            ))
