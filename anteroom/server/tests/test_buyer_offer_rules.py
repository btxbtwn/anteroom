"""Incoming offer rules: paused defaults, branches, decisions and approval execution."""
from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, load_models
from anteroom.models.buyer_inbox import (
    BuyerInboxMessage,
    BuyerInboxOfferAction,
    BuyerInboxThread,
    BuyerOfferApproval,
    BuyerOfferRuleDecision,
)
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_promotion import MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.routes.api_contract import BuyerOfferApprovalExecuteInput
from anteroom.routes.buyer_inbox import execute_offer_approval
from anteroom.services import buyer_inbox, ebay_buyer_inbox
from anteroom.services.marketplace_accounts import SignInRequired

pytestmark = pytest.mark.sqlite_only("offer rule tests use an isolated SQLite engine")


@pytest.fixture
def rule_db():
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        yield db, sessions
    engine.dispose()


def seed_offer(
    db: Session, *, marketplace: str = "ebay", offer_cents: int = 2000,
    item_floor: int | None = None, price: int = 50, cost: int = 10,
) -> str:
    listing_id = "123456789012" if marketplace == "ebay" else "a" * 24
    db.add(Conversation(id="item-rule", title="Wool coat", notes="Chest 20 inches."))
    db.flush()
    db.add(ListingRevision(
        id="rev-rule", conversation_id="item-rule",
        listing_json={"title": "Wool coat", "price": price, "cost": cost}, source="seller",
    ))
    db.flush()
    db.add(Listing(conversation_id="item-rule", current_revision_id="rev-rule"))
    db.flush()
    db.add(MarketplaceListing(
        id="ml-rule", conversation_id="item-rule", marketplace=marketplace,
        listing_id=listing_id, state="published",
    ))
    if item_floor is not None:
        db.add(MarketplaceOfferFloor(
            id="floor-rule", marketplace=marketplace, listing_id=listing_id,
            conversation_id="item-rule", floor_cents=item_floor,
        ))
    db.add(BuyerInboxThread(
        id="thread-rule", marketplace=marketplace, external_thread_id="thread-ext",
        conversation_id="item-rule", listing_id=listing_id, listing_title="Wool coat",
        buyer_name="Private Buyer", unread_count=1,
    ))
    db.flush()
    db.add(BuyerInboxMessage(
        id="offer-rule-msg", thread_id="thread-rule",
        external_message_id="offer:98765" if marketplace == "ebay" else "offer-98765",
        direction="buyer", kind="offer", offer_amount_cents=offer_cents, currency="USD",
        unread=True, created_at=datetime(2026, 12, 17, 11, 0),
    ))
    db.commit()
    return "thread-rule"


def enable_rule(
    db: Session, *, marketplace: str = "ebay", floor: int | None = 2500,
    band_min: int = 1500, band_max: int = 2400, below: str = "decline",
):
    return buyer_inbox.save_offer_rule(
        db, marketplace, floor_cents=floor, counter_band_min_cents=band_min,
        counter_band_max_cents=band_max, below_band_action=below,
        enabled=True, confirm=True,
    )


class FakeEbay:
    def __init__(self):
        self.calls: list[dict] = []

    async def request(self, method, path, **kwargs):
        self.calls.append({"method": method, "path": path, **kwargs})
        return {}


def ebay_capture(monkeypatch, fake):
    monkeypatch.setattr(
        ebay_buyer_inbox.EbayClient, "connect",
        classmethod(lambda cls, **kwargs: _async(fake)),
    )


async def _async(value):
    return value


def test_rules_are_off_by_default_and_enabling_requires_confirmation(rule_db):
    db, _ = rule_db
    initial = buyer_inbox.offer_rules(db)["rules"]
    assert [(row["marketplace"], row["configured"], row["enabled"]) for row in initial] == [
        ("ebay", False, False), ("poshmark", False, False),
        ("mercari", False, False), ("depop", False, False),
    ]
    saved = buyer_inbox.save_offer_rule(
        db, "ebay", floor_cents=2500, counter_band_min_cents=1500,
        counter_band_max_cents=2400, below_band_action="decline",
        enabled=False, confirm=False,
    )
    assert saved["configured"] is True and saved["enabled"] is False
    assert saved["confirmed_at"] is None
    assert db.scalar(select(func.count(BuyerOfferRuleDecision.id))) == 0
    with pytest.raises(buyer_inbox.OfferRuleError, match="Confirm"):
        buyer_inbox.save_offer_rule(
            db, "ebay", floor_cents=2500, counter_band_min_cents=1500,
            counter_band_max_cents=2400, below_band_action="decline",
            enabled=True, confirm=False,
        )
    enabled = enable_rule(db)
    assert enabled["enabled"] is True and enabled["confirmed_at"] is not None
    assert db.scalar(select(func.count(BuyerOfferRuleDecision.id))) == 0
    seed_offer(db, offer_cents=3000)
    counts = buyer_inbox.evaluate_offer_rules(db, "00000000-0000-0000-0000-000000000000")
    assert counts == {"decisions": 1, "approvals": 1}
    # Evaluating again does not create duplicate cards.
    assert buyer_inbox.evaluate_offer_rules(db, "00000000-0000-0000-0000-000000000000") == {
        "decisions": 0, "approvals": 0,
    }
    with pytest.raises(buyer_inbox.OfferRuleError, match="eBay, Poshmark"):
        buyer_inbox.save_offer_rule(
            db, "etsy", floor_cents=2500, counter_band_min_cents=1500,
            counter_band_max_cents=2400, below_band_action="decline",
            enabled=False, confirm=False,
        )
    with pytest.raises(buyer_inbox.OfferRuleError, match="minimum"):
        buyer_inbox.save_offer_rule(
            db, "ebay", floor_cents=2500, counter_band_min_cents=3000,
            counter_band_max_cents=2000, below_band_action="decline",
            enabled=False, confirm=False,
        )


@pytest.mark.parametrize(("offer_cents", "item_floor", "rule_floor", "band_min", "band_max", "below", "recommendation", "counter", "reason"), [
    (3000, 2500, None, 1500, 2400, "decline", "accept", None, "at_or_above_floor"),
    (2000, None, 2500, 1500, 2400, "decline", "counter", 2500, "inside_counter_band"),
    (1000, 2500, None, 1500, 2400, "decline", "decline", None, "below_counter_band"),
    (1000, 2500, None, 1500, 2400, "leave_unanswered", "leave_unanswered", None, "below_counter_band"),
    (2450, 2500, None, 1500, 2400, "decline", "decline", None, "below_floor_outside_counter_band"),
    (2000, None, None, 1500, 2400, "decline", "none", None, "missing_floor"),
])
def test_rule_branches_record_decisions_and_only_create_approvals_for_actions(
    rule_db, offer_cents, item_floor, rule_floor, band_min, band_max, below,
    recommendation, counter, reason,
):
    db, _ = rule_db
    thread_id = seed_offer(db, offer_cents=offer_cents, item_floor=item_floor)
    enable_rule(db, floor=rule_floor, band_min=band_min, band_max=band_max, below=below)
    detail = buyer_inbox.thread_detail(db, thread_id)
    decision = detail["offer_decisions"][0]
    assert decision["recommendation"] == recommendation
    assert decision["counter_amount_cents"] == counter
    assert decision["reason"] == reason
    approvals = buyer_inbox.offer_approvals(db)["approvals"]
    if recommendation in ("accept", "counter", "decline"):
        assert len(approvals) == 1
        assert approvals[0]["action"] == recommendation
        assert approvals[0]["counter_amount_cents"] == counter
        assert approvals[0]["status"] == "pending"
        assert approvals[0]["title"] == "Wool coat"
    else:
        assert approvals == []
    # No marketplace write happens until the seller confirms an approval.
    assert db.scalar(select(func.count(BuyerInboxOfferAction.id))) == 0


def test_floor_above_listing_price_creates_no_counter_approval(rule_db):
    db, _ = rule_db
    thread_id = seed_offer(db, offer_cents=2000, price=50)
    enable_rule(db, floor=6000, band_min=1000, band_max=5500)
    decision = buyer_inbox.thread_detail(db, thread_id)["offer_decisions"][0]
    assert decision["recommendation"] == "none"
    assert decision["reason"] == "floor_above_listing_price"
    assert buyer_inbox.offer_approvals(db)["approvals"] == []


def test_disabled_rule_creates_no_decision_or_approval(rule_db):
    db, _ = rule_db
    seed_offer(db, offer_cents=3000)
    buyer_inbox.save_offer_rule(
        db, "ebay", floor_cents=2500, counter_band_min_cents=1500,
        counter_band_max_cents=2400, below_band_action="decline",
        enabled=False, confirm=False,
    )
    assert db.scalar(select(func.count(BuyerOfferRuleDecision.id))) == 0
    assert buyer_inbox.offer_approvals(db)["approvals"] == []


def test_approval_execution_sends_once_with_shared_rule_floor(rule_db, monkeypatch):
    db, _ = rule_db
    seed_offer(db, offer_cents=2000, item_floor=None)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    assert approval["action"] == "counter" and approval["counter_amount_cents"] == 2500
    fake = FakeEbay()
    ebay_capture(monkeypatch, fake)
    prepared = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-1")
    assert prepared["existing"] is False
    assert prepared["action"] == "counter" and prepared["counter_amount_cents"] == 2500
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "sent"
    settled = buyer_inbox.settle_offer_approval(
        db, approval["id"], prepared["action_id"], outcome.status,
        outcome.error_class, outcome.external_receipt_id,
    )
    assert settled["approval"]["status"] == "approved"
    assert settled["approval"]["linked_action"]["status"] == "sent"
    assert settled["sent"] is True
    xml = fake.calls[0]["xml"].split("?>", 1)[1]
    assert "Action>Counter<" in xml and 'currencyID="USD">25.00<' in xml
    assert db.scalar(select(func.count(BuyerInboxOfferAction.id))) == 1
    again = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-2")
    assert again["existing"] is True
    assert len(fake.calls) == 1
    with pytest.raises(buyer_inbox.OfferActionError, match="already approved"):
        buyer_inbox.dismiss_offer_approval(db, approval["id"])


def test_approval_accept_and_decline_execution(rule_db, monkeypatch):
    db, _ = rule_db
    seed_offer(db, offer_cents=3000, item_floor=2500)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    prepared = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-3")
    assert prepared["action"] == "accept"

    async def signed_out(*_args, **_kwargs):
        raise SignInRequired("Reconnect eBay.")

    original_respond = ebay_buyer_inbox.respond_to_offer
    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", signed_out)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "failed" and outcome.error_class == "signed_out"
    failed = buyer_inbox.settle_offer_approval(
        db, approval["id"], prepared["action_id"], outcome.status,
        outcome.error_class, outcome.external_receipt_id,
    )
    assert failed["approval"]["status"] == "pending"
    assert failed["approval"]["linked_action"]["error_class"] == "signed_out"

    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", original_respond)
    fake = FakeEbay()
    ebay_capture(monkeypatch, fake)
    retried = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-4")
    assert retried["existing"] is False
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(retried))
    assert outcome.status == "sent"
    settled = buyer_inbox.settle_offer_approval(
        db, approval["id"], retried["action_id"], outcome.status,
        outcome.error_class, outcome.external_receipt_id,
    )
    assert settled["approval"]["status"] == "approved"
    assert "Action>Accept<" in fake.calls[0]["xml"]

    db.add(BuyerInboxMessage(
        id="offer-decline", thread_id="thread-rule", external_message_id="offer:222",
        direction="buyer", kind="offer", offer_amount_cents=1000, currency="USD",
        unread=True, created_at=datetime(2026, 12, 17, 12, 0),
    ))
    db.commit()
    buyer_inbox.evaluate_offer_rules(db, "00000000-0000-0000-0000-000000000000")
    declined = [row for row in buyer_inbox.offer_approvals(db)["approvals"]
                if row["message_id"] == "offer-decline"][0]
    assert declined["action"] == "decline"
    prepared = buyer_inbox.prepare_approval_action(db, declined["id"], "approval-request-5")
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "sent"
    assert "Action>Decline<" in fake.calls[1]["xml"]


def test_unknown_approval_result_is_not_resent_and_can_be_dismissed_only_once(rule_db, monkeypatch):
    db, _ = rule_db
    seed_offer(db, offer_cents=3000, item_floor=2500)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    prepared = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-6")

    async def lost(*_args, **_kwargs):
        raise TimeoutError()

    monkeypatch.setattr(ebay_buyer_inbox, "respond_to_offer", lost)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    assert outcome.status == "unconfirmed"
    settled = buyer_inbox.settle_offer_approval(
        db, approval["id"], prepared["action_id"], outcome.status,
        outcome.error_class, outcome.external_receipt_id,
    )
    assert settled["approval"]["status"] == "approved"
    assert settled["approval"]["linked_action"]["status"] == "unconfirmed"
    assert settled["sent"] is False
    again = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-7")
    assert again["existing"] is True
    assert again["action"]["status"] == "unconfirmed"
    assert db.scalar(select(func.count(BuyerInboxOfferAction.id))) == 1
    with pytest.raises(buyer_inbox.OfferActionError, match="already approved"):
        buyer_inbox.dismiss_offer_approval(db, approval["id"])


def test_dismiss_pending_approval_blocks_execution(rule_db):
    db, _ = rule_db
    seed_offer(db, offer_cents=3000, item_floor=2500)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    dismissed = buyer_inbox.dismiss_offer_approval(db, approval["id"])
    assert dismissed["status"] == "dismissed"
    assert buyer_inbox.offer_approvals(db)["approvals"] == []
    with pytest.raises(buyer_inbox.OfferActionError, match="dismissed"):
        buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-8")


def test_manual_action_resolves_pending_approval_and_records_reason(rule_db):
    db, _ = rule_db
    seed_offer(db, offer_cents=2000, item_floor=2500)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    buyer_inbox.prepare_offer_action(
        db, "thread-rule", "offer-rule-msg", action="decline",
        counter_amount_cents=None, client_request_id="manual-request-1",
    )
    assert buyer_inbox.offer_approvals(db)["approvals"] == []
    assert db.get(BuyerOfferApproval, approval["id"]).status == "approved"

    db.add(BuyerInboxMessage(
        id="offer-after-action", thread_id="thread-rule", external_message_id="offer:333",
        direction="buyer", kind="offer", offer_amount_cents=2100, currency="USD",
        unread=True, created_at=datetime(2026, 12, 17, 12, 30),
    ))
    db.commit()
    buyer_inbox.prepare_offer_action(
        db, "thread-rule", "offer-after-action", action="decline",
        counter_amount_cents=None, client_request_id="manual-request-2",
    )
    buyer_inbox.evaluate_offer_rules(db, "00000000-0000-0000-0000-000000000000")
    decision = db.scalar(select(BuyerOfferRuleDecision).where(
        BuyerOfferRuleDecision.message_id == "offer-after-action",
    ))
    assert decision is not None and decision.recommendation == "none"
    assert decision.reason == "action_already_recorded"


def test_approval_execution_requires_explicit_confirmation():
    body = BuyerOfferApprovalExecuteInput(client_request_id="approval-request-9", confirm=False)
    with pytest.raises(HTTPException) as error:
        asyncio.run(execute_offer_approval("approval-1", body, Response()))
    assert error.value.status_code == 409


def test_capture_creates_pending_approval_without_exposing_buyer_name(rule_db):
    db, _ = rule_db
    db.add(Conversation(id="item-capture", title="Wool coat"))
    db.flush()
    db.add(MarketplaceListing(
        id="ml-capture", conversation_id="item-capture", marketplace="poshmark",
        listing_id="b" * 24, state="published",
    ))
    db.add(MarketplaceOfferFloor(
        id="floor-capture", marketplace="poshmark", listing_id="b" * 24,
        conversation_id="item-capture", floor_cents=2500,
    ))
    db.commit()
    enable_rule(db, marketplace="poshmark", floor=None, band_min=1500, band_max=2400)
    assert buyer_inbox.offer_approvals(db)["approvals"] == []
    buyer_inbox.apply_capture(db, "poshmark", [buyer_inbox.CapturedThread(
        external_id="thread-capture", buyer="Secret Buyer", listing_id="b" * 24,
        listing_title="Wool coat",
        messages=(buyer_inbox.CapturedMessage(
            external_id="offer-capture", from_buyer=True, kind="offer", body=None,
            offer_amount_cents=2000, currency="USD", unread=True,
            created_at=datetime(2026, 12, 17, 12, 0),
        ),),
    )], datetime(2026, 12, 17, 12, 1))
    approvals = buyer_inbox.offer_approvals(db)["approvals"]
    assert len(approvals) == 1
    assert approvals[0]["action"] == "counter" and approvals[0]["counter_amount_cents"] == 2500
    assert "Secret Buyer" not in repr(approvals)
    assert "Secret Buyer" not in repr(buyer_inbox.thread_detail(db, approvals[0]["thread_id"])["offer_decisions"])


def test_offer_rules_and_approvals_are_seller_scoped(rule_db):
    db, _ = rule_db
    seed_offer(db, offer_cents=3000, item_floor=2500)
    enable_rule(db)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    db.user_id = "11111111-1111-4111-8111-111111111111"
    try:
        assert buyer_inbox.offer_rules(db)["rules"][0]["configured"] is False
        assert buyer_inbox.offer_approvals(db)["approvals"] == []
        assert buyer_inbox.thread_detail(db, "thread-rule") is None
        assert buyer_inbox.prepare_approval_action(db, approval["id"], "other-request-1") is None
        assert buyer_inbox.dismiss_offer_approval(db, approval["id"]) is None
    finally:
        del db.user_id


def test_stale_approval_cannot_counter_below_current_item_floor(rule_db):
    db, _ = rule_db
    seed_offer(db, offer_cents=2000, item_floor=None)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    assert approval["action"] == "counter" and approval["counter_amount_cents"] == 2500
    db.add(MarketplaceOfferFloor(
        id="floor-new", marketplace="ebay", listing_id="123456789012",
        conversation_id="item-rule", floor_cents=4000,
    ))
    db.commit()
    with pytest.raises(buyer_inbox.OfferActionError, match="floor is now \\$40.00"):
        buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-10")
    assert db.scalar(select(func.count(BuyerInboxOfferAction.id))) == 0
    dismissed = buyer_inbox.dismiss_offer_approval(db, approval["id"])
    assert dismissed["status"] == "dismissed"


def test_dismiss_cannot_race_an_in_flight_approval_and_settle_keeps_dismissed(rule_db, monkeypatch):
    db, _ = rule_db
    seed_offer(db, offer_cents=3000, item_floor=2500)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    prepared = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-11")
    assert prepared["approval"]["action_id"] == prepared["action_id"]
    with pytest.raises(buyer_inbox.OfferActionError, match="being sent"):
        buyer_inbox.dismiss_offer_approval(db, approval["id"])
    fake = FakeEbay()
    ebay_capture(monkeypatch, fake)
    outcome = asyncio.run(buyer_inbox.deliver_offer_action(prepared))
    settled = buyer_inbox.settle_offer_approval(
        db, approval["id"], prepared["action_id"], outcome.status,
        outcome.error_class, outcome.external_receipt_id,
    )
    assert settled["approval"]["status"] == "approved"
    with pytest.raises(buyer_inbox.OfferActionError, match="already approved"):
        buyer_inbox.dismiss_offer_approval(db, approval["id"])


def test_settle_does_not_resurrect_a_dismissed_approval(rule_db):
    db, _ = rule_db
    seed_offer(db, offer_cents=3000, item_floor=2500)
    enable_rule(db, floor=2500, band_min=1500, band_max=2400)
    approval = buyer_inbox.offer_approvals(db)["approvals"][0]
    prepared = buyer_inbox.prepare_approval_action(db, approval["id"], "approval-request-12")
    row = db.get(BuyerOfferApproval, approval["id"])
    row.status = "dismissed"
    db.commit()
    settled = buyer_inbox.settle_offer_approval(
        db, approval["id"], prepared["action_id"], "sent", None, "receipt-1",
    )
    assert settled["approval"]["status"] == "dismissed"
