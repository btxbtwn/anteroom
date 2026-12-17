"""Incoming buyer offer actions: confirmation, floors, journals and unknown outcomes."""
from __future__ import annotations

import asyncio
import threading
import xml.etree.ElementTree as ET
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, load_models
from anteroom.models.buyer_inbox import (
    BuyerInboxMessage,
    BuyerInboxOfferAction,
    BuyerInboxThread,
)
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_promotion import MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.routes.api_contract import BuyerInboxOfferActionInput
from anteroom.routes.buyer_inbox import act_on_offer
from anteroom.services import buyer_inbox, ebay_buyer_inbox
from anteroom.services.ebay_client import EbayFailure
from anteroom.services.marketplace_accounts import SignInRequired

pytestmark = pytest.mark.sqlite_only("offer action tests use an isolated SQLite engine")
OBSERVED = datetime(2026, 12, 17, 12, 0, 0)


@pytest.fixture
def offer_db():
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        yield db, sessions
    engine.dispose()


def seed_offer(db: Session, *, marketplace: str = "ebay", floor: int | None = 2500) -> str:
    listing_id = "123456789012" if marketplace == "ebay" else "a" * 24
    db.add(Conversation(id="item-1", title="Wool coat", notes="Chest 20 inches."))
    db.flush()
    db.add(ListingRevision(
        id="rev-1", conversation_id="item-1",
        listing_json={"title": "Wool coat", "price": 50, "cost": 10}, source="seller",
    ))
    db.flush()
    db.add(Listing(conversation_id="item-1", current_revision_id="rev-1"))
    db.flush()
    db.add(MarketplaceListing(
        id="ml-1", conversation_id="item-1", marketplace=marketplace, listing_id=listing_id,
        state="published",
    ))
    if floor is not None:
        db.add(MarketplaceOfferFloor(
            id="floor-1", marketplace=marketplace, listing_id=listing_id,
            conversation_id="item-1", floor_cents=floor,
        ))
    thread = BuyerInboxThread(
        id="thread-1", marketplace=marketplace, external_thread_id="thread-ext",
        conversation_id="item-1", listing_id=listing_id, listing_title="Wool coat",
        buyer_name="Private Buyer", unread_count=1,
    )
    db.add(thread)
    db.flush()
    db.add(BuyerInboxMessage(
        id="offer-msg", thread_id="thread-1",
        external_message_id="offer:98765" if marketplace == "ebay" else "offer-98765",
        direction="buyer", kind="offer", offer_amount_cents=2000, currency="USD", unread=True,
        created_at=datetime(2026, 12, 17, 11, 0),
    ))
    db.commit()
    return "thread-1"


class FakeEbay:
    def __init__(self):
        self.calls: list[dict] = []

    async def request(self, method, path, **kwargs):
        self.calls.append({"method": method, "path": path, **kwargs})
        return {"xml": ET.fromstring("<RespondToBestOfferResponse/>")}


def ebay_capture(monkeypatch, fake):
    monkeypatch.setattr(ebay_buyer_inbox.EbayClient, "connect", classmethod(lambda cls, **kwargs: _async(fake)))


async def _async(value):
    return value


def test_ebay_offer_actions_send_correct_xml_and_do_not_mark_item_sold(offer_db, monkeypatch):
    db, _ = offer_db
    thread_id = seed_offer(db)
    fake = FakeEbay()
    ebay_capture(monkeypatch, fake)

    prepared = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
        client_request_id="request-0001",
    )
    assert prepared["existing"] is False
    assert db.get(BuyerInboxOfferAction, prepared["action_id"]).status == "pending"
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "sent" and outcome.external_receipt_id == "98765"
    root = ET.fromstring(fake.calls[0]["xml"].split("?>", 1)[1])
    assert root.findtext("{urn:ebay:apis:eBLBaseComponents}ItemID") == "123456789012"
    assert root.findtext("{urn:ebay:apis:eBLBaseComponents}BestOfferID") == "98765"
    assert root.findtext("{urn:ebay:apis:eBLBaseComponents}Action") == "Accept"
    assert db.scalar(select(MarketplaceSale.id)) is None
    assert db.get(Conversation, "item-1").status != "sold"
    settled = buyer_inbox.settle_offer_action(
        db, prepared["action_id"], outcome.status, outcome.error_class, outcome.external_receipt_id,
    )
    assert settled["status"] == "sent"
    again = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
        client_request_id="request-0001",
    )
    assert again["existing"] is True and again["action"]["status"] == "sent"

    # A second decision for the same offer is refused while one is confirmed.
    with pytest.raises(buyer_inbox.OfferActionError):
        buyer_inbox.prepare_offer_action(
            db, thread_id, "offer-msg", action="decline", counter_amount_cents=None,
            client_request_id="request-0002",
        )
    detail = buyer_inbox.thread_detail(db, thread_id)
    assert detail["messages"][0]["offer"]["can_accept"] is True
    assert detail["offer_actions"][0]["action"] == "accept"


def test_ebay_decline_and_counter_xml(offer_db, monkeypatch):
    db, _ = offer_db
    thread_id = seed_offer(db)
    fake = FakeEbay()
    ebay_capture(monkeypatch, fake)
    first = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="counter", counter_amount_cents=3500,
        client_request_id="request-0003",
    )
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(first))
    assert outcome.status == "sent"
    xml = fake.calls[0]["xml"].split("?>", 1)[1]
    assert "Action>Counter<" in xml and 'currencyID="USD">35.00<' in xml

    # A fresh offer message allows a decline with the correct action.
    db.add(BuyerInboxMessage(
        id="offer-msg-2", thread_id="thread-1", external_message_id="offer:222",
        direction="buyer", kind="offer", offer_amount_cents=1800, currency="USD", unread=True,
        created_at=datetime(2026, 12, 17, 11, 5),
    ))
    db.commit()
    second = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg-2", action="decline", counter_amount_cents=None,
        client_request_id="request-0004",
    )
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(second))
    assert outcome.status == "sent"
    assert "Action>Decline<" in fake.calls[1]["xml"]


@pytest.mark.parametrize(("action", "counter", "message"), [
    ("counter", 2499, "floor"),
    ("counter", 5001, "listing price"),
    ("counter", 2000, "more than the buyer"),
    ("counter", None, "valid counter"),
])
def test_counter_outside_floor_or_rules_is_refused_before_any_request(
    offer_db, monkeypatch, action, counter, message,
):
    db, _ = offer_db
    thread_id = seed_offer(db, floor=1500 if message == "more than the buyer" else 2500)

    async def should_not_send(*_args, **_kwargs):
        raise AssertionError("no marketplace request may be sent")

    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", should_not_send)
    with pytest.raises(buyer_inbox.OfferActionError, match=message):
        buyer_inbox.prepare_offer_action(
            db, thread_id, "offer-msg", action=action, counter_amount_cents=counter,
            client_request_id="request-0005",
        )
    assert db.scalar(select(BuyerInboxOfferAction.id)) is None


def test_counter_requires_saved_floor_and_etsy_has_no_offer_actions(offer_db):
    db, _ = offer_db
    thread_id = seed_offer(db, floor=None)
    with pytest.raises(buyer_inbox.OfferActionError, match="saved offer floor"):
        buyer_inbox.prepare_offer_action(
            db, thread_id, "offer-msg", action="counter", counter_amount_cents=3000,
            client_request_id="request-0006",
        )

    db.add(Conversation(id="item-etsy", title="Scarf"))
    db.flush()
    db.add(MarketplaceListing(
        id="ml-etsy", conversation_id="item-etsy", marketplace="etsy", listing_id="999",
        state="published",
    ))
    db.add(BuyerInboxThread(
        id="thread-etsy", marketplace="etsy", external_thread_id="etsy-thread",
        conversation_id="item-etsy", listing_id="999", listing_title="Scarf",
    ))
    db.flush()
    db.add(BuyerInboxMessage(
        id="offer-etsy", thread_id="thread-etsy", external_message_id="etsy-offer",
        direction="buyer", kind="offer", offer_amount_cents=1000, currency="USD", unread=True,
        created_at=datetime(2026, 12, 17, 11, 0),
    ))
    db.commit()
    with pytest.raises(buyer_inbox.OfferActionError, match="not available"):
        buyer_inbox.prepare_offer_action(
            db, "thread-etsy", "offer-etsy", action="accept", counter_amount_cents=None,
            client_request_id="request-0007",
        )


def test_unconfirmed_action_is_never_resent_and_signed_out_is_reported(offer_db, monkeypatch):
    db, _ = offer_db
    thread_id = seed_offer(db)
    prepared = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
        client_request_id="request-0008",
    )

    async def lost(*_args, **_kwargs):
        raise TimeoutError()

    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", lost)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "unconfirmed"
    settled = buyer_inbox.settle_offer_action(
        db, prepared["action_id"], outcome.status, outcome.error_class, outcome.external_receipt_id,
    )
    assert settled["status"] == "unconfirmed"
    again = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
        client_request_id="request-0008",
    )
    assert again["existing"] is True and again["action"]["status"] == "unconfirmed"
    with pytest.raises(buyer_inbox.OfferActionError, match="unconfirmed"):
        buyer_inbox.prepare_offer_action(
            db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
            client_request_id="request-0009",
        )

    db.add(BuyerInboxMessage(
        id="offer-msg-2", thread_id="thread-1", external_message_id="offer:333",
        direction="buyer", kind="offer", offer_amount_cents=2100, currency="USD", unread=True,
        created_at=datetime(2026, 12, 17, 11, 10),
    ))
    db.commit()
    second = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg-2", action="decline", counter_amount_cents=None,
        client_request_id="request-0010",
    )

    async def signed_out(*_args, **_kwargs):
        raise SignInRequired("Reconnect eBay.")

    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", signed_out)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(second))
    assert outcome.status == "failed" and outcome.error_class == "signed_out"

    db.add(BuyerInboxMessage(
        id="offer-msg-3", thread_id="thread-1", external_message_id="offer:444",
        direction="buyer", kind="offer", offer_amount_cents=2200, currency="USD", unread=True,
        created_at=datetime(2026, 12, 17, 11, 15),
    ))
    db.commit()
    third = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg-3", action="decline", counter_amount_cents=None,
        client_request_id="request-0011",
    )

    async def rate_limited(*_args, **_kwargs):
        raise EbayFailure("limited", 429, code="rate_limited")

    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", rate_limited)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(third))
    assert outcome.status == "failed" and outcome.error_class == "rate_limited"


@pytest.mark.parametrize("marketplace", ["poshmark", "mercari", "depop"])
def test_bridge_marketplace_offer_actions_send_once_with_confirmation(offer_db, monkeypatch, marketplace):
    db, _ = offer_db
    thread_id = seed_offer(db, marketplace=marketplace)
    prepared = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="counter", counter_amount_cents=3200,
        client_request_id="request-0012",
    )
    calls = []

    async def cloud_execute(market, command, timeout=45):
        calls.append((market, command, timeout))
        return {"ok": True, "external_receipt_id": "receipt-1"}

    monkeypatch.setattr("anteroom.services.cloud_sessions.has_active_session", lambda _market: True)
    monkeypatch.setattr("anteroom.services.cloud_marketplace.execute", cloud_execute)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "sent" and outcome.external_receipt_id == "receipt-1"
    assert calls[0][0] == marketplace
    command = calls[0][1]
    assert command["type"] == "marketplace.buyer_offer_action"
    payload = command["payload"]
    assert payload["decision"] == "counter" and payload["counter_amount_cents"] == 3200
    assert payload["confirm"] is True and payload["offer_id"] == "98765"
    assert payload["client_request_id"] == prepared["action_id"]


def test_signed_out_chrome_and_unknown_bridge_outcomes(offer_db, monkeypatch):
    db, _ = offer_db
    thread_id = seed_offer(db, marketplace="poshmark")
    prepared = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
        client_request_id="request-0013",
    )
    monkeypatch.setattr("anteroom.services.cloud_sessions.has_active_session", lambda _market: False)
    monkeypatch.setattr("anteroom.services.service_context.current", lambda: None)
    monkeypatch.setattr(
        "anteroom.services.extension_connection.current_extension",
        lambda: SimpleNamespace(connected=True, capabilities=frozenset({"marketplace.buyer_inbox"})),
    )
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "failed" and outcome.error_class == "bridge_update"

    monkeypatch.setattr(
        "anteroom.services.extension_connection.current_extension",
        lambda: SimpleNamespace(connected=True, capabilities=frozenset({buyer_inbox.OFFER_ACTION_CAPABILITY})),
    )

    async def signed_out(*_args, **_kwargs):
        return {"ok": False, "error_code": "signed_out"}

    monkeypatch.setattr("anteroom.services.browser_bridge.request", signed_out)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "failed" and outcome.error_class == "signed_out"

    async def unknown(*_args, **_kwargs):
        return {"ok": False, "error_code": "network"}

    monkeypatch.setattr("anteroom.services.browser_bridge.request", unknown)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "unconfirmed" and outcome.error_class == "unconfirmed"


def test_offer_action_requires_explicit_confirmation_before_any_db_read():
    body = BuyerInboxOfferActionInput(
        action="accept", client_request_id="request-0014", confirm=False,
    )
    with pytest.raises(HTTPException) as error:
        asyncio.run(act_on_offer("thread-1", "offer-msg", body, Response()))
    assert error.value.status_code == 409


def test_ebay_definite_refusal_is_failed_not_unconfirmed(offer_db, monkeypatch):
    db, _ = offer_db
    thread_id = seed_offer(db)
    prepared = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
        client_request_id="request-0015",
    )

    async def refused(*_args, **_kwargs):
        raise EbayFailure("Offer has expired.", 502, code="rejected")

    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", refused)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "failed" and outcome.error_class == "rejected"
    buyer_inbox.settle_offer_action(
        db, prepared["action_id"], outcome.status, outcome.error_class, outcome.external_receipt_id,
    )
    retried = buyer_inbox.prepare_offer_action(
        db, thread_id, "offer-msg", action="accept", counter_amount_cents=None,
        client_request_id="request-0016",
    )
    assert retried["existing"] is False


def test_two_concurrent_offer_actions_cannot_both_be_prepared(tmp_path):
    load_models()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'offer-race.db'}", connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        seed_offer(db)
    barrier = threading.Barrier(2)
    results: list[tuple[str, str]] = []

    def worker(request_id: str) -> None:
        with sessions() as db:
            barrier.wait()
            try:
                prepared = buyer_inbox.prepare_offer_action(
                    db, "thread-1", "offer-msg", action="accept", counter_amount_cents=None,
                    client_request_id=request_id,
                )
                results.append(("prepared", prepared["action_id"]))
            except buyer_inbox.OfferActionError:
                results.append(("refused", request_id))

    threads = [
        threading.Thread(target=worker, args=(f"race-request-{index}",)) for index in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    engine.dispose()
    assert sorted(status for status, _ in results) == ["prepared", "refused"]
