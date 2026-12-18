"""Buyer inbox capture, valuation, seller isolation and confirmed replies."""
from __future__ import annotations

import asyncio
import logging
import xml.etree.ElementTree as ET
from datetime import datetime

import pytest
import httpx
from fastapi import HTTPException, Response
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, load_models
from anteroom.models.buyer_inbox import BuyerInboxReply, BuyerInboxThread
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_promotion import MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.routes.api_contract import BuyerInboxReplyInput
from anteroom.routes.buyer_inbox import reply_to_thread
from anteroom.services import buyer_inbox, ebay_buyer_inbox
from anteroom.services.ebay_client import EbayFailure

pytestmark = pytest.mark.sqlite_only("service-level buyer inbox tests use an isolated SQLite engine")

OBSERVED = datetime(2026, 12, 17, 12, 0, 0)


@pytest.fixture
def inbox_db():
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        yield db, sessions
    engine.dispose()


def seed_item(db: Session, *, buyer: str = "buyer1", marketplace: str = "poshmark") -> None:
    db.add(Conversation(id="item-1", title="Wool coat", notes="Chest 20 inches. No flaws."))
    db.flush()
    db.add(ListingRevision(
        id="rev-1", conversation_id="item-1", listing_json={"title": "Wool coat", "price": 50, "cost": 10},
        source="seller",
    ))
    db.flush()
    db.add(Listing(conversation_id="item-1", current_revision_id="rev-1"))
    db.flush()
    db.add(MarketplaceListing(
        id="ml-1", conversation_id="item-1", marketplace=marketplace, listing_id="a" * 24,
        state="published",
    ))
    db.add(MarketplaceOfferFloor(
        id="floor-1", marketplace=marketplace, listing_id="a" * 24, conversation_id="item-1", floor_cents=2500,
    ))
    db.commit()


def capture_raw(*, text: str = "Is this still available?", offer: int | None = 2000) -> dict:
    messages = [{
        "id": "m-1", "from_buyer": True, "kind": "message", "body": text, "unread": True,
        "created_at": "2026-12-17T11:00:00Z",
    }]
    if offer is not None:
        messages.append({
            "id": "m-2", "from_buyer": True, "kind": "offer", "offer_amount_cents": offer,
            "currency": "USD", "unread": True, "created_at": "2026-12-17T11:05:00Z",
        })
    return {"ok": True, "threads": [{
        "id": "thread-1", "buyer": "buyer1", "listing_id": "a" * 24, "listing_title": "Wool coat",
        "messages": messages,
    }]}


def test_capture_links_item_values_offer_and_marks_read(inbox_db):
    db, sessions = inbox_db
    seed_item(db)
    threads = buyer_inbox.parse_capture(capture_raw())
    result = buyer_inbox.apply_capture(db, "poshmark", threads, OBSERVED)
    assert result["threads"] == 1 and result["messages"] == 2
    listing = buyer_inbox.inbox_list(db)
    assert listing["unread_total"] == 2
    thread = listing["threads"][0]
    assert thread["conversation_id"] == "item-1"
    assert thread["listing_title"] == "Wool coat"
    offer = thread["latest_offer"]
    assert offer["listing_price_cents"] == 5000
    assert offer["floor_cents"] == 2500
    assert offer["cost_cents"] == 1000
    assert offer["estimated_fees_cents"] == 400
    assert offer["estimated_net_cents"] == 1600
    assert offer["estimated_profit_cents"] == 600
    assert offer["below_floor"] is True
    assert listing["sources"][0]["state"] == "connected"

    detail = buyer_inbox.thread_detail(db, thread["id"], mark_read=True)
    assert detail["listing"]["notes"] == "Chest 20 inches. No flaws."
    assert [m["kind"] for m in detail["messages"]] == ["message", "offer"]
    assert all(not m["unread"] for m in detail["messages"])
    assert buyer_inbox.inbox_list(db)["unread_total"] == 0

    # A later capture updates state without duplicating messages or unread.
    buyer_inbox.apply_capture(db, "poshmark", threads, OBSERVED)
    assert buyer_inbox.inbox_list(db)["unread_total"] == 0
    assert len(buyer_inbox.thread_detail(db, thread["id"])["messages"]) == 2


def test_capture_keeps_different_seller_data_out_of_this_inbox(inbox_db):
    db, _ = inbox_db
    seed_item(db)
    other = BuyerInboxThread(
        user_id="another-seller", marketplace="poshmark", external_thread_id="other-thread",
        buyer_name="Secret buyer", listing_title="Other coat",
    )
    db.add(other)
    db.commit()
    listing = buyer_inbox.inbox_list(db)
    assert listing["threads"] == []
    assert buyer_inbox.thread_detail(db, other.id) is None
    assert buyer_inbox.prepare_reply(db, other.id, message="hi", client_request_id="request-0001") is None


def test_sync_marketplace_stores_capture_and_records_signed_out_without_losing_data(inbox_db, monkeypatch, caplog):
    db, sessions = inbox_db
    seed_item(db)

    async def good(_marketplace):
        return capture_raw(text="private buyer question")

    monkeypatch.setattr(buyer_inbox, "_capture_raw", good)
    with caplog.at_level(logging.INFO):
        result = asyncio.run(buyer_inbox.sync_marketplace("poshmark", session_factory=sessions))
    assert result["ok"] is True and result["messages"] == 2
    assert "private buyer question" not in caplog.text
    assert "buyer1" not in caplog.text
    assert buyer_inbox.inbox_list(db)["threads"][0]["id"]
    assert buyer_inbox.source_states(sessions) == {"poshmark": "connected"}

    async def signed_out(_marketplace):
        return {"ok": False, "error_code": "signed_out"}

    monkeypatch.setattr(buyer_inbox, "_capture_raw", signed_out)
    result = asyncio.run(buyer_inbox.sync_marketplace("poshmark", session_factory=sessions))
    assert result == {"marketplace": "poshmark", "ok": False, "state": "signed_out", "error_code": "signed_out"}
    listing = buyer_inbox.inbox_list(db)
    assert listing["sources"][0]["state"] == "signed_out"
    assert len(listing["threads"]) == 1
    assert buyer_inbox.source_states(sessions) == {"poshmark": "signed_out"}

    async def malformed(_marketplace):
        return {"ok": True, "threads": "bad"}

    monkeypatch.setattr(buyer_inbox, "_capture_raw", malformed)
    result = asyncio.run(buyer_inbox.sync_marketplace("poshmark", session_factory=sessions))
    assert result["error_code"] == "schema_drift"
    assert len(buyer_inbox.inbox_list(db)["threads"]) == 1


def test_sync_marketplace_bounds_slow_captures_and_records_network_errors(inbox_db, monkeypatch):
    db, sessions = inbox_db
    seed_item(db)

    async def slow(_marketplace):
        await asyncio.sleep(1)
        return capture_raw()

    monkeypatch.setattr(buyer_inbox, "_capture_raw", slow)
    monkeypatch.setattr(buyer_inbox, "READ_TIMEOUT_S", 0.01)
    result = asyncio.run(buyer_inbox.sync_marketplace("poshmark", session_factory=sessions))
    assert result["error_code"] == "timeout"
    assert buyer_inbox.inbox_list(db)["sources"][0]["state"] == "error"

    async def offline(_marketplace):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(buyer_inbox, "_capture_raw", offline)
    result = asyncio.run(buyer_inbox.sync_marketplace("poshmark", session_factory=sessions))
    assert result["error_code"] == "network"
    assert buyer_inbox.inbox_list(db)["sources"][0]["error_code"] == "network"


def test_sync_marketplace_keeps_expected_source_failures_out_of_error_alerts(inbox_db, monkeypatch, caplog):
    db, sessions = inbox_db
    seed_item(db)

    async def offline(_marketplace):
        from anteroom.services.marketplace_errors import report_result
        report_result("depop", "marketplace.buyer_inbox", {"ok": False, "error_code": "network"})
        return {"ok": False, "error_code": "network"}

    monkeypatch.setattr(buyer_inbox, "_capture_raw", offline)
    with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"):
        result = asyncio.run(buyer_inbox.sync_marketplace("depop", session_factory=sessions))
    assert result["error_code"] == "network"
    levels = [record.levelname for record in caplog.records if record.name == "anteroom.marketplaces"]
    assert levels == ["INFO"]


def test_reply_is_journaled_first_idempotent_and_unconfirmed_is_never_resent(inbox_db):
    db, _ = inbox_db
    seed_item(db)
    buyer_inbox.apply_capture(db, "poshmark", buyer_inbox.parse_capture(capture_raw()), OBSERVED)
    thread_id = buyer_inbox.inbox_list(db)["threads"][0]["id"]

    prepared = buyer_inbox.prepare_reply(db, thread_id, message="Yes, still available.", client_request_id="request-0001")
    assert prepared["existing"] is False
    pending = db.query(BuyerInboxReply).one()
    assert pending.status == "pending"
    again = buyer_inbox.prepare_reply(db, thread_id, message="Yes, still available.", client_request_id="request-0001")
    assert again["existing"] is True and again["reply_id"] == pending.id
    assert db.query(BuyerInboxReply).count() == 1

    settled = buyer_inbox.settle_reply(db, pending.id, "unconfirmed", "unconfirmed")
    assert settled["status"] == "unconfirmed"
    never = buyer_inbox.prepare_reply(db, thread_id, message="Yes, still available.", client_request_id="request-0001")
    assert never["existing"] is True and never["status"] == "unconfirmed"
    detail = buyer_inbox.thread_detail(db, thread_id)
    assert not any(m["direction"] == "seller" for m in detail["messages"])
    assert detail["replies"][0]["status"] == "unconfirmed"

    second = buyer_inbox.prepare_reply(db, thread_id, message="Yes.", client_request_id="request-0002")
    buyer_inbox.settle_reply(db, second["reply_id"], "sent", None, "sent-1")
    detail = buyer_inbox.thread_detail(db, thread_id)
    assert detail["messages"][-1]["direction"] == "seller"
    assert detail["messages"][-1]["body"] == "Yes."
    assert detail["replies"][-1]["status"] == "sent"


def test_reply_requires_explicit_confirmation_and_lost_ebay_reply_stays_unconfirmed(monkeypatch):
    body = BuyerInboxReplyInput(message="Hello", client_request_id="request-0001", confirm=False)
    with pytest.raises(HTTPException) as error:
        asyncio.run(reply_to_thread("thread", body, Response()))
    assert error.value.status_code == 409

    async def lost(*_args, **_kwargs):
        raise TimeoutError()

    monkeypatch.setattr(ebay_buyer_inbox, "send_reply", lost)
    outcome = asyncio.run(buyer_inbox.deliver_reply({
        "reply_id": "reply-1", "marketplace": "ebay", "external_thread_id": "conv-1",
        "body": "Hello", "listing_id": "123456789012",
    }))
    assert outcome.status == "unconfirmed" and outcome.error_class == "unconfirmed"

    async def refused(*_args, **_kwargs):
        raise EbayFailure("expired", 401, code="rejected")

    monkeypatch.setattr(ebay_buyer_inbox, "send_reply", refused)
    outcome = asyncio.run(buyer_inbox.deliver_reply({
        "reply_id": "reply-1", "marketplace": "ebay", "external_thread_id": "conv-1",
        "body": "Hello", "listing_id": "123456789012",
    }))
    assert outcome.status == "failed" and outcome.error_class == "signed_out"


def test_cloud_reply_outcomes_are_classified_without_retrying(monkeypatch):
    from anteroom.services import cloud_marketplace, cloud_sessions

    prepared = {
        "reply_id": "a" * 32, "marketplace": "poshmark", "external_thread_id": "thread@1",
        "body": "Hello", "listing_id": "b" * 24,
    }
    monkeypatch.setattr(cloud_sessions, "has_active_session", lambda _marketplace: True)

    async def sent(_marketplace, command, timeout=45):
        assert command["type"] == "marketplace.buyer_inbox.reply"
        assert command["payload"]["confirm"] is True
        return {"ok": True, "external_message_id": "pm-sent-1"}

    monkeypatch.setattr(cloud_marketplace, "execute", sent)
    outcome = asyncio.run(buyer_inbox.deliver_reply(prepared))
    assert outcome.status == "sent" and outcome.external_message_id == "pm-sent-1"

    async def refused(_marketplace, command, timeout=45):
        return {"ok": False, "error_code": "signed_out"}

    monkeypatch.setattr(cloud_marketplace, "execute", refused)
    outcome = asyncio.run(buyer_inbox.deliver_reply(prepared))
    assert outcome.status == "failed" and outcome.error_class == "signed_out"

    async def ambiguous(_marketplace, command, timeout=45):
        return {"ok": False, "error_code": "network"}

    monkeypatch.setattr(cloud_marketplace, "execute", ambiguous)
    outcome = asyncio.run(buyer_inbox.deliver_reply(prepared))
    assert outcome.status == "unconfirmed" and outcome.error_class == "unconfirmed"


def test_ai_draft_is_grounded_in_listing_facts_notes_and_buyer_message(inbox_db):
    db, _ = inbox_db
    seed_item(db)
    buyer_inbox.apply_capture(db, "poshmark", buyer_inbox.parse_capture(capture_raw(text="Does it run small?")), OBSERVED)
    thread_id = buyer_inbox.inbox_list(db)["threads"][0]["id"]
    messages = buyer_inbox.draft_messages(db, thread_id, "friendly")
    assert messages[0]["role"] == "system"
    prompt = messages[1]["content"]
    assert "Wool coat" in prompt
    assert "Chest 20 inches. No flaws." in prompt
    assert "Does it run small?" in prompt
    assert "Never invent" in messages[0]["content"] or "never invent" in messages[0]["content"]


def test_hosted_pollers_cover_cloud_sessions_and_ready_chrome_sellers(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from anteroom.services import cloud_sessions, hosted_browser_relay, hosted_buyer_inbox, service_context

    calls: list[tuple[str, str]] = []
    current_owner = {"value": ""}

    async def fake_sync(marketplace, *, session_factory=None):
        calls.append((current_owner["value"], marketplace))
        return {"ok": True, "marketplace": marketplace}

    def fake_for_seller(owner):
        current_owner["value"] = owner
        return SimpleNamespace(seller_id=owner)

    monkeypatch.setattr(buyer_inbox, "sync_marketplace", fake_sync)
    monkeypatch.setattr(cloud_sessions, "active_owners",
                        lambda _engine, marketplace: ["cloud-seller"] if marketplace == "poshmark" else [])
    monkeypatch.setattr(hosted_browser_relay, "ready_sellers", lambda _capability: ["chrome-seller"])
    monkeypatch.setattr("anteroom.services.hosted_context.for_seller", fake_for_seller)
    monkeypatch.setattr(service_context, "use", lambda _context: nullcontext())

    asyncio.run(hosted_buyer_inbox.check_cloud_sellers(object()))
    assert calls == [("cloud-seller", "poshmark")]
    calls.clear()
    asyncio.run(hosted_buyer_inbox.check_ready_sellers())
    assert calls == [("chrome-seller", name) for name in buyer_inbox.MARKETPLACES]


def test_hosted_poller_backs_off_failing_seller_marketplace(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from anteroom.routes.buyer_inbox import sync_inbox
    from anteroom.services import hosted_browser_relay, hosted_buyer_inbox, service_context

    hosted_buyer_inbox._retry_state.clear()
    now = [1000.0]
    monkeypatch.setattr(hosted_buyer_inbox, "_now", lambda: now[0])
    calls: list[tuple[str, str]] = []
    current_owner = {"value": ""}

    async def fake_sync(marketplace, *, session_factory=None):
        calls.append((current_owner["value"], marketplace))
        return {"marketplace": marketplace, "ok": False, "state": "error", "error_code": "network"}

    def fake_for_seller(owner):
        current_owner["value"] = owner
        return SimpleNamespace(seller_id=owner)

    monkeypatch.setattr(buyer_inbox, "sync_marketplace", fake_sync)
    recovered: set[str] = set()
    monkeypatch.setattr(buyer_inbox, "source_states", lambda: {
        name: "connected" if name in recovered else "error" for name in buyer_inbox.MARKETPLACES
    })
    monkeypatch.setattr(hosted_browser_relay, "ready_sellers", lambda _capability: ["backoff-seller"])
    monkeypatch.setattr("anteroom.services.hosted_context.for_seller", fake_for_seller)
    monkeypatch.setattr(service_context, "use", lambda _context: nullcontext())
    expected = [("backoff-seller", name) for name in buyer_inbox.MARKETPLACES]
    try:
        asyncio.run(hosted_buyer_inbox.check_ready_sellers())
        assert calls == expected
        calls.clear()
        now[0] += 60
        asyncio.run(hosted_buyer_inbox.check_ready_sellers())
        assert calls == []
        # Manual Refresh does not wait for the background retry window.
        result = asyncio.run(sync_inbox("poshmark"))
        assert result == [{"marketplace": "poshmark", "ok": False, "state": "error", "error_code": "network"}]
        assert calls == [("backoff-seller", "poshmark")]
        calls.clear()
        # A successful manual/other-process sync clears this process's backoff.
        recovered.add("poshmark")
        asyncio.run(hosted_buyer_inbox.check_ready_sellers())
        assert calls == [("backoff-seller", "poshmark")]
        calls.clear()
        recovered.clear()
        now[0] += hosted_buyer_inbox.RETRY_BASE_SECONDS - 60
        asyncio.run(hosted_buyer_inbox.check_ready_sellers())
        assert calls == [("backoff-seller", name) for name in buyer_inbox.MARKETPLACES if name != "poshmark"]
        calls.clear()
        now[0] += 60
        asyncio.run(hosted_buyer_inbox.check_ready_sellers())
        assert calls == [("backoff-seller", "poshmark")]
    finally:
        hosted_buyer_inbox._retry_state.clear()


class FakeEbay:
    def __init__(self):
        self.sent = []
        self.detail_params = []

    async def request(self, method, path, **kwargs):
        if method == "GET" and path == "/commerce/message/v1/conversation":
            return {"conversations": [{
                "conversationId": "conv-1", "otherPartyUsername": "buyer1", "conversationTitle": "Wool coat",
                "unreadCount": 1, "listingId": "123456789012", "listingTitle": "Wool coat",
            }]}
        if method == "GET" and path == "/commerce/message/v1/conversation/conv-1":
            self.detail_params.append(kwargs.get("params"))
            return {"messages": [
                {"messageId": "msg-1", "senderUsername": "buyer1", "messageBody": "Is this available?",
                 "createdDate": "2026-12-17T10:00:00.000Z"},
                {"messageId": "msg-2", "senderUsername": "seller1", "messageBody": "Yes!",
                 "createdDate": "2026-12-17T10:05:00.000Z"},
            ]}
        if method == "POST" and path == "/commerce/message/v1/send_message":
            self.sent.append(kwargs)
            return {"messageId": "sent-msg-1"}
        raise AssertionError((method, path))

    async def trading(self, call, fields):
        assert call == "GetBestOffers"
        xml = ET.fromstring(
            '<GetBestOffersResponse xmlns="urn:ebay:apis:eBLBaseComponents"><BestOfferArray>'
            '<BestOffer><BestOfferID>offer-1</BestOfferID><ItemID>123456789012</ItemID>'
            '<ItemTitle>Wool coat</ItemTitle><Buyer><UserID>buyer1</UserID></Buyer>'
            '<Price currencyID="USD">18.50</Price><Status>Active</Status>'
            '<TimeCreated>2026-12-17T10:10:00.000Z</TimeCreated></BestOffer>'
            '</BestOfferArray></GetBestOffersResponse>'
        )
        return {"xml": xml}


def test_ebay_capture_uses_official_message_and_best_offer_apis_and_sends_once():
    fake = FakeEbay()
    raw = asyncio.run(ebay_buyer_inbox.capture(client=fake))
    threads = buyer_inbox.parse_capture(raw)
    assert len(threads) == 1
    assert [m.kind for m in threads[0].messages] == ["message", "message", "offer"]
    assert threads[0].messages[0].unread is True
    assert threads[0].messages[2].offer_amount_cents == 1850
    receipt = asyncio.run(ebay_buyer_inbox.send_reply("conv-1", "Still available", client=fake))
    assert receipt == "sent-msg-1"
    assert fake.sent[0]["body"] == {"conversationId": "conv-1", "messageText": "Still available"}
    assert all(params["limit"] <= 50 for params in fake.detail_params)


def test_ebay_capture_pages_conversation_messages_within_the_api_limit():
    class LongConversationEbay(FakeEbay):
        async def request(self, method, path, **kwargs):
            if method == "GET" and path == "/commerce/message/v1/conversation":
                return {"conversations": [{
                    "conversationId": "conv-1", "otherPartyUsername": "buyer1",
                    "conversationTitle": "Wool coat", "unreadCount": 0,
                    "listingId": "123456789012", "listingTitle": "Wool coat",
                }]}
            if method == "GET" and path == "/commerce/message/v1/conversation/conv-1":
                params = kwargs["params"]
                self.detail_params.append(params)
                start = params["offset"]
                all_messages = [
                    {"messageId": f"msg-{index}", "senderUsername": "buyer1",
                     "messageBody": f"Message {index}", "createdDate": "2026-12-17T10:00:00.000Z"}
                    for index in range(75)
                ]
                return {"messages": all_messages[start:start + params["limit"]]}
            return await super().request(method, path, **kwargs)

    fake = LongConversationEbay()
    raw = asyncio.run(ebay_buyer_inbox.capture(client=fake))
    messages = buyer_inbox.parse_capture(raw)[0].messages
    assert len([message for message in messages if message.kind == "message"]) == 75
    assert len([message for message in messages if message.kind == "offer"]) == 1
    assert [params["limit"] for params in fake.detail_params] == [50, 50]
    assert [params["offset"] for params in fake.detail_params] == [0, 50]
    assert all(params["limit"] <= 50 for params in fake.detail_params)
