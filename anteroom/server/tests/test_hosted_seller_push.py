"""Exercise opted-in hosted seller push alerts with a real journal and fake APNs sender."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from anteroom.database import Base, load_models
from anteroom.models.buyer_inbox import BuyerInboxMessage, BuyerInboxThread
from anteroom.models.conversation import Conversation
from anteroom.models.listing_promotion import MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale, SaleSyncEvent
from anteroom.models.push_notification import (
    SellerPushDelivery,
    SellerPushDevice,
    SellerPushPreference,
)
from anteroom.services import hosted_seller_push as worker
from anteroom.services import listing_persistence
from anteroom.services.apns_sender import PushSendResult
from anteroom.services.push_preferences import SellerPushPreferences, save_preferences
from anteroom.services.seller_push_devices import register_device

OWNER = "11111111-1111-4111-8111-111111111111"
NOW = datetime(2026, 7, 1, 13, 0).replace(tzinfo=None)
TOKEN = "ab" * 32
TOKEN_TWO = "cd" * 32
pytestmark = pytest.mark.sqlite_only("push worker tests use a local SQLite fixture")


class FakeSender:
    def __init__(self, handler=None):
        self.calls: list[SimpleNamespace] = []
        self.handler = handler or (lambda _token: PushSendResult(True))

    async def send(self, *, device_token, message, delivery_id):
        self.calls.append(SimpleNamespace(
            device_token=device_token, message=message, delivery_id=delivery_id,
        ))
        return self.handler(device_token)


@pytest.fixture
def push_db(tmp_path, monkeypatch):
    load_models()
    engine = create_engine(f"sqlite:///{tmp_path / 'push.db'}")
    Base.metadata.create_all(engine)

    class PushSession(Session):
        user_id = OWNER

    factory = sessionmaker(engine, class_=PushSession)
    settings = SimpleNamespace(
        read=lambda: {}, read_fresh=lambda: {}, load=lambda _db: {},
        write=lambda _payload: None, update=lambda _mutator: {},
    )
    monkeypatch.setattr(worker, "for_seller", lambda _owner: SimpleNamespace(session_factory=factory, settings=settings))
    try:
        yield factory
    finally:
        engine.dispose()


def _set_preferences(factory, *, moment=NOW - timedelta(days=1), **values):
    with factory() as db:
        save_preferences(db, SellerPushPreferences(**values))
        db.execute(update(SellerPushPreference).values(
            updated_at=moment,
            next_check_at=moment if values.get("enabled") else None,
            sales_started_at=moment if values.get("kinds", {}).get("item_sold") else None,
        ))
        db.commit()


def _device(factory, token=TOKEN):
    with factory() as db:
        register_device(db, token=token)


def _send(factory, moments, sender):
    for moment in moments:
        asyncio.run(worker.check_owner(OWNER, sender, moment))
    with factory() as db:
        deliveries = db.scalars(select(SellerPushDelivery).order_by(SellerPushDelivery.created_at)).all()
    return sender.calls, deliveries


def _sale(sale_id, at, **overrides):
    fields = {
        "id": sale_id, "user_id": OWNER, "marketplace": "ebay", "order_id": f"buyer-private-{sale_id}",
        "line_id": sale_id, "source": "marketplace", "received_at": at, "sold_at": at,
        "conversation_id": "sold-item", "quantity": 1, "order_status": "paid",
    }
    return MarketplaceSale(**(fields | overrides))


def test_sale_push_waits_for_sync_or_timeout_and_respects_opt_in(push_db):
    _device(push_db)
    _set_preferences(push_db, enabled=False, kinds={"item_sold": True})
    with push_db() as db:
        db.add(Conversation(id="sold-item", user_id=OWNER, title="Vintage jacket"))
        db.add_all([
            _sale("old", NOW - timedelta(days=3)),
            _sale("ready", NOW - timedelta(minutes=1)),
            _sale("waiting", NOW - timedelta(minutes=1)),
            _sale("cancelled", NOW, order_status="cancelled"),
            _sale("other-seller", NOW - timedelta(minutes=10),
                  user_id="22222222-2222-4222-8222-222222222222"),
        ])
        db.add(SaleSyncEvent(
            user_id=OWNER, sale_id="ready", sold_marketplace="ebay", target_marketplace="poshmark",
            action="delist", status="succeeded",
        ))
        db.commit()
    sender = FakeSender()
    calls, deliveries = _send(push_db, [NOW], sender)
    assert calls == [] and deliveries == []

    _set_preferences(push_db, enabled=True, kinds={"item_sold": True})
    calls, deliveries = _send(push_db, [NOW, NOW + timedelta(minutes=3)], sender)
    assert len(calls) == 1
    assert [row.dedup_key for row in deliveries] == ["ready"]
    message = calls[0].message
    assert message.title == "Sold on eBay"
    assert "Vintage jacket" in message.body and "Poshmark delisted" in message.body
    assert "buyer-private" not in str(message.payload())
    assert message.target == {"view": "listings", "conversation_id": "sold-item"}
    assert calls[0].device_token == TOKEN
    assert deliveries[0].status == "sent" and deliveries[0].error_class is None

    calls, deliveries = _send(push_db, [NOW + timedelta(minutes=6), NOW + timedelta(minutes=9)], sender)
    assert len(calls) == 2
    assert [row.dedup_key for row in deliveries] == ["ready", "waiting"]


def test_attention_push_deduplicates_clears_and_keeps_buyer_data_out_of_payloads(push_db, monkeypatch):
    _device(push_db)
    _set_preferences(push_db, enabled=True, kinds={
        "still_listed": True, "expired_session": True, "relist_gap": True,
        "failed_job": True, "pending_approval": True, "return_review": True,
    })
    rows = [
        {
            "kind": "still_listed", "key": "still-listed:item-1:sale-1", "title": "Coat",
            "detail": "buyer-private-message", "target": {"view": "listings", "conversation_id": "item-1"},
        },
        {
            "kind": "expired_session", "key": "session:mercari", "title": "Mercari",
            "detail": "private provider diagnostic", "target": {"view": "settings", "settings_section": "connections"},
        },
        {
            "kind": "relist_gap", "key": "auto-relist:item-2:depop", "title": "Dress",
            "detail": "seller-private-note", "target": {"view": "listings", "conversation_id": "item-2"},
        },
        {
            "kind": "failed_job", "key": "failed-job:item-3:job-1", "title": "Boots",
            "detail": "Buyer Jane Doe said her address is 123 Main St", "target": {"view": "listings", "conversation_id": "item-3"},
        },
        {
            "kind": "pending_approval", "key": "approval:approval-1", "title": "Price drop",
            "detail": "buyer-private", "target": {"view": "automations", "conversation_id": "item-4"},
        },
        {
            "kind": "return_review", "key": "return-review:sale-2", "title": "Scarf",
            "detail": "buyer-private", "target": {"view": "listings", "conversation_id": "item-5"},
        },
    ]
    active = list(rows)
    monkeypatch.setattr(worker.home_dashboard, "attention_inbox", lambda *_args, **_kw: {
        "needs_attention": active,
    })
    sender = FakeSender()
    calls, deliveries = _send(push_db, [NOW, NOW + timedelta(minutes=3)], sender)
    assert len(calls) == 6
    assert sorted(row.kind for row in deliveries) == sorted(
        ["still_listed", "expired_session", "relist_gap", "failed_job", "pending_approval", "return_review"]
    )
    payloads = " ".join(str(call.message.payload()) for call in calls)
    assert "buyer-private" not in payloads
    assert "Jane Doe" not in payloads and "123 Main St" not in payloads
    assert "private provider diagnostic" not in payloads and "seller-private-note" not in payloads
    by_kind = {call.message.kind: call.message for call in calls}
    assert by_kind["expired_session"].target == {"view": "settings", "settings_section": "connections"}
    assert by_kind["pending_approval"].target == {
        "view": "automations", "conversation_id": "item-4", "approval_id": "approval-1",
    }
    assert by_kind["failed_job"].title == "Listing job failed"
    assert by_kind["return_review"].title == "Return needs restock"

    active.clear()
    calls, _ = _send(push_db, [NOW + timedelta(minutes=6)], sender)
    assert len(calls) == 6  # nothing new; resolved deliveries were cleared
    with push_db() as db:
        assert all(row.cleared_at is not None for row in db.scalars(select(SellerPushDelivery)))
    active.extend(rows[:1])
    calls, deliveries = _send(push_db, [NOW + timedelta(minutes=9)], sender)
    assert len(calls) == 7
    assert deliveries[-1].kind == "still_listed" and deliveries[-1].cleared_at is None


def test_disabled_push_kinds_are_not_sent(push_db, monkeypatch):
    _device(push_db)
    _set_preferences(push_db, enabled=True, kinds={"expired_session": True})
    rows = [
        {"kind": "expired_session", "key": "session:mercari", "title": "Mercari", "detail": "x",
         "target": {"view": "settings", "settings_section": "connections"}},
        {"kind": "pending_approval", "key": "approval:1", "title": "Change", "detail": "x",
         "target": {"view": "automations"}},
    ]
    monkeypatch.setattr(worker.home_dashboard, "attention_inbox", lambda *_args, **_kw: {
        "needs_attention": rows,
    })
    calls, deliveries = _send(push_db, [NOW], FakeSender())
    assert [call.message.kind for call in calls] == ["expired_session"]
    assert [row.kind for row in deliveries] == ["expired_session"]
    assert calls[0].message.title == "Marketplace needs to reconnect"


def test_price_floor_hit_alerts_once_and_clears_when_price_rises(push_db):
    _device(push_db)
    _set_preferences(push_db, enabled=True, kinds={"price_floor_hit": True})
    with push_db() as db:
        db.add(Conversation(id="floor-item", user_id=OWNER, title="Floor coat", status="active"))
        db.flush()
        listing_persistence.save_revision(db, "floor-item", {
            "title": "Floor coat", "price": 80, "quantity": 1,
        }, "test", commit=False)
        db.add(MarketplaceListing(
            user_id=OWNER, conversation_id="floor-item", marketplace="ebay",
            state="published", listing_id="listing-1",
        ))
        db.add(MarketplaceOfferFloor(
            user_id=OWNER, marketplace="ebay", listing_id="listing-1",
            conversation_id="floor-item", floor_cents=8000, updated_at=NOW,
        ))
        db.commit()
    sender = FakeSender()
    calls, deliveries = _send(push_db, [NOW, NOW + timedelta(minutes=3)], sender)
    assert len(calls) == 1
    assert calls[0].message.kind == "price_floor_hit"
    assert calls[0].message.title == "Listing at offer floor"
    assert "Floor coat" in calls[0].message.body
    assert calls[0].message.target == {"view": "listings", "conversation_id": "floor-item"}
    assert deliveries[0].dedup_key == "price-floor:floor-item"

    with push_db() as db:
        listing_persistence.save_revision(db, "floor-item", {
            "title": "Floor coat", "price": 120, "quantity": 1,
        }, "test", commit=True)
    _send(push_db, [NOW + timedelta(minutes=6)], sender)
    with push_db() as db:
        assert db.scalar(select(SellerPushDelivery.cleared_at)) is not None
    with push_db() as db:
        listing_persistence.save_revision(db, "floor-item", {
            "title": "Floor coat", "price": 75, "quantity": 1,
        }, "test", commit=True)
    calls, _ = _send(push_db, [NOW + timedelta(minutes=9)], sender)
    assert len(calls) == 2


def test_price_floor_matches_the_current_marketplace_listing_and_price(push_db):
    _device(push_db)
    _set_preferences(push_db, enabled=True, kinds={"price_floor_hit": True})
    with push_db() as db:
        db.add(Conversation(id="floor-item", user_id=OWNER, title="Floor coat", status="active"))
        db.flush()
        listing_persistence.save_revision(db, "floor-item", {
            "title": "Floor coat", "price": 100, "quantity": 1,
            "poshmark_specifics": {"poshmarkPrice": 40},
            "seller_fields": ["poshmark_specifics.poshmarkPrice"],
        }, "test", commit=False)
        db.add(MarketplaceListing(
            id="ml-poshmark", user_id=OWNER, conversation_id="floor-item", marketplace="poshmark",
            state="published", listing_id="a" * 24, listed_price=40,
        ))
        # A saved floor for a listing that is no longer live on eBay must not alert
        # just because the shared revision price is at or below it.
        db.add(MarketplaceOfferFloor(
            user_id=OWNER, marketplace="ebay", listing_id="123456789012",
            conversation_id="floor-item", floor_cents=12000, updated_at=NOW,
        ))
        db.add(MarketplaceOfferFloor(
            user_id=OWNER, marketplace="poshmark", listing_id="a" * 24,
            conversation_id="floor-item", floor_cents=4500, updated_at=NOW,
        ))
        db.commit()
    sender = FakeSender()
    calls, deliveries = _send(push_db, [NOW], sender)
    # The Poshmark price is $40, so the $45 floor is hit even though the shared
    # revision price is $100; the delisted eBay $120 floor is ignored.
    assert len(calls) == 1
    assert calls[0].message.kind == "price_floor_hit"
    assert [row.dedup_key for row in deliveries] == ["price-floor:floor-item"]

    with push_db() as db:
        listing = db.get(MarketplaceListing, "ml-poshmark")
        assert listing is not None
        listing.listed_price = 50
        db.commit()
    _send(push_db, [NOW + timedelta(minutes=3)], sender)
    with push_db() as db:
        assert db.scalar(select(SellerPushDelivery.cleared_at)) is not None


def test_buyer_offer_and_message_alerts_keep_buyer_pii_out_of_push(push_db):
    _device(push_db)
    _set_preferences(push_db, enabled=True, kinds={"buyer_offer": True, "buyer_message": True})
    with push_db() as db:
        db.add(Conversation(id="inbox-item", user_id=OWNER, title="Wool coat", status="active"))
        db.flush()
        db.add(BuyerInboxThread(
            id="thread-1", user_id=OWNER, marketplace="poshmark", external_thread_id="external-1",
            conversation_id="inbox-item", listing_title="Wool coat", buyer_name="Private Buyer",
            unread_count=4, last_activity_at=NOW,
        ))
        db.flush()
        db.add_all([
            BuyerInboxMessage(
                id="msg-offer", user_id=OWNER, thread_id="thread-1", external_message_id="ext-offer",
                direction="buyer", kind="offer", body="secret offer note", offer_amount_cents=2000,
                currency="USD", unread=True, created_at=NOW - timedelta(minutes=5),
            ),
            BuyerInboxMessage(
                id="msg-question", user_id=OWNER, thread_id="thread-1", external_message_id="ext-question",
                direction="buyer", kind="message", body="private buyer question", unread=True,
                created_at=NOW - timedelta(minutes=4),
            ),
            BuyerInboxMessage(
                id="msg-read", user_id=OWNER, thread_id="thread-1", external_message_id="ext-read",
                direction="buyer", kind="message", body="already read", unread=False,
                created_at=NOW - timedelta(minutes=3),
            ),
            BuyerInboxMessage(
                id="msg-seller", user_id=OWNER, thread_id="thread-1", external_message_id="ext-seller",
                direction="seller", kind="message", body="our reply", unread=True,
                created_at=NOW - timedelta(minutes=2),
            ),
            BuyerInboxMessage(
                id="msg-old", user_id=OWNER, thread_id="thread-1", external_message_id="ext-old",
                direction="buyer", kind="message", body="old question", unread=True,
                created_at=NOW - timedelta(days=3),
            ),
        ])
        db.commit()
    sender = FakeSender()
    calls, deliveries = _send(push_db, [NOW, NOW + timedelta(minutes=3)], sender)
    assert sorted(call.message.kind for call in calls) == ["buyer_message", "buyer_offer"]
    assert sorted(row.dedup_key for row in deliveries) == ["msg-offer", "msg-question"]
    for call in calls:
        message = call.message
        assert message.title in ("New buyer offer", "New buyer message")
        assert "Wool coat" in message.body
        serialized = f"{message.title} {message.body} {message.payload()}"
        for secret in ("Private Buyer", "secret offer note", "private buyer question", "2000"):
            assert secret not in serialized
        assert message.target == {
            "view": "inbox", "conversation_id": "inbox-item", "thread_id": "thread-1",
        }


def test_invalid_tokens_are_removed_once_and_failed_delivery_is_not_retried(push_db, monkeypatch):
    _device(push_db, TOKEN)
    _device(push_db, TOKEN_TWO)
    _set_preferences(push_db, enabled=True, kinds={"expired_session": True})
    rows = [{
        "kind": "expired_session", "key": "session:mercari", "title": "Mercari", "detail": "x",
        "target": {"view": "settings", "settings_section": "connections"},
    }]
    monkeypatch.setattr(worker.home_dashboard, "attention_inbox", lambda *_args, **_kw: {
        "needs_attention": rows,
    })
    sender = FakeSender(lambda token: (
        PushSendResult(False, "invalid_token", invalid_token=True)
        if token == TOKEN_TWO else PushSendResult(True)
    ))
    calls, deliveries = _send(push_db, [NOW, NOW + timedelta(minutes=3)], sender)
    assert len(calls) == 2
    assert deliveries[0].status == "sent"
    with push_db() as db:
        assert list(db.scalars(select(SellerPushDevice.token))) == [TOKEN]

    # The failed alert is not retried automatically; a new alert may still use the remaining device.
    assert len(calls) == 2
    with push_db() as db:
        db.execute(update(SellerPushPreference).where(SellerPushPreference.user_id == OWNER).values(
            next_check_at=NOW + timedelta(minutes=4),
        ))
        db.commit()
    calls, _ = _send(push_db, [NOW + timedelta(minutes=4)], sender)
    assert len(calls) == 2


def test_all_invalid_tokens_clean_up_and_record_a_single_failed_delivery(push_db, monkeypatch):
    _device(push_db, TOKEN)
    _set_preferences(push_db, enabled=True, kinds={"expired_session": True})
    monkeypatch.setattr(worker.home_dashboard, "attention_inbox", lambda *_args, **_kw: {
        "needs_attention": [{
            "kind": "expired_session", "key": "session:mercari", "title": "Mercari", "detail": "x",
            "target": {"view": "settings", "settings_section": "connections"},
        }],
    })
    sender = FakeSender(lambda _token: PushSendResult(False, "invalid_token", invalid_token=True))
    calls, deliveries = _send(push_db, [NOW, NOW + timedelta(minutes=3)], sender)
    assert len(calls) == 1
    assert deliveries[0].status == "failed" and deliveries[0].error_class == "invalid_token"
    with push_db() as db:
        assert db.query(SellerPushDevice).count() == 0
