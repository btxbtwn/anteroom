"""Poshmark listing activity recording and the two Poshmark health alerts."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.automation import (
    Automation,
    AutomationApproval,
    AutomationRelistGap,
    AutomationRun,
    MarketplaceRelistLog,
)
from anteroom.models.cloud_session import CloudMarketplaceSession
from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.ebay_offer import EbayOfferAttempt, EbayOfferRule
from anteroom.models.home import AttentionDismissal, SellerGoal
from anteroom.models.job import Job, JobEvent, VendooDraftCache
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_evidence import ListingCorrection, SaleSnapshot
from anteroom.models.listing_promotion import ListingPromotion
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.marketplace_sale_check import MarketplaceSaleCheck
from anteroom.models.promotion_automation import PromotionAutomation
from anteroom.services import (
    home_dashboard,
    hosted_seller_email,
    listing_promotions,
    poshmark_health,
    promotion_automations,
)


def _clean_tables():
    with SessionLocal() as db:
        for model in (
            AttentionDismissal,
            SellerGoal,
            MarketplaceRelistLog,
            AutomationRun,
            AutomationRelistGap,
            AutomationApproval,
            Automation,
            CloudMarketplaceSession,
            EbayOfferAttempt,
            EbayOfferRule,
            ListingPromotion,
            PromotionAutomation,
            JobEvent,
            VendooDraftCache,
            Job,
            MarketplaceSale,
            MarketplaceSaleCheck,
            MarketplaceListing,
            ListingCorrection,
            SaleSnapshot,
            Message,
            Photo,
            Listing,
            ListingRevision,
            Conversation,
        ):
            db.query(model).delete()
        db.commit()


def _conversation(
    db: Session, identity: str, title: str, status: str = "active", notes: str | None = None,
) -> Conversation:
    conv = Conversation(id=identity, title=title, status=status, notes=notes)
    db.add(conv)
    db.flush()
    return conv


def _poshmark_listing(
    db: Session,
    conv: Conversation,
    *,
    listing_id: str | None = "posh-1",
    listing_url: str | None = None,
    state: str = "published",
    last_activity_at: datetime | None = None,
    last_shared_at: datetime | None = None,
    listed_at: datetime | None = None,
    listed_quantity: int | None = 1,
    observation: dict | None = None,
) -> MarketplaceListing:
    row = MarketplaceListing(
        conversation_id=conv.id,
        marketplace="poshmark",
        state=state,
        listing_id=listing_id,
        listing_url=listing_url,
        listed_at=listed_at,
        listed_price=45.0,
        listed_quantity=listed_quantity,
        last_activity_at=last_activity_at,
        last_shared_at=last_shared_at,
        inventory_observation=observation,
    )
    db.add(row)
    db.flush()
    return row


def _promotion(
    conv: Conversation,
    *,
    action: str = "share",
    state: str = "done",
    listing_id: str = "posh-1",
    sent_at: datetime | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        conversation_id=conv.id,
        marketplace="poshmark",
        action=action,
        state=state,
        listing_id=listing_id,
        sent_at=sent_at,
        finished_at=None,
    )


def _rule(
    db: Session,
    *,
    name: str = "Poshmark sharing",
    enabled: bool = False,
    paused_at: datetime | None = None,
    pause_code: str | None = None,
    share_modes: list[str] | None = None,
    paused_reason: str | None = "Paused: Poshmark asked for a check before sharing.",
) -> PromotionAutomation:
    row = PromotionAutomation(
        marketplace="poshmark",
        action="share",
        name=name,
        enabled=enabled,
        scope="all",
        conversation_ids=[],
        excluded_ids=[],
        min_days_listed=0,
        share_order="newest",
        speed="normal",
        daily_cap=10,
        times=["09:00"],
        timezone="UTC",
        share_modes=share_modes if share_modes is not None else ["self"],
        paused_reason=paused_reason,
        paused_at=paused_at,
        pause_code=pause_code,
    )
    db.add(row)
    db.flush()
    return row


def test_promotion_activity_only_records_confirmed_matching_poshmark_listings():
    now = datetime.now(UTC).replace(tzinfo=None)
    _clean_tables()
    try:
        with SessionLocal() as db:
            conv = _conversation(db, "conv-record", "Vintage Jacket")
            listing = _poshmark_listing(
                db, conv, last_activity_at=now - timedelta(days=10), last_shared_at=now - timedelta(days=20),
            )
            db.commit()

            share_at = now - timedelta(days=1)
            assert poshmark_health.record_promotion_activity(db, _promotion(conv, sent_at=share_at))
            db.commit()
            db.refresh(listing)
            assert listing.last_shared_at == share_at
            assert listing.last_activity_at == share_at

            offer_at = now
            assert poshmark_health.record_promotion_activity(
                db, _promotion(conv, action="offer", sent_at=offer_at),
            )
            db.commit()
            db.refresh(listing)
            assert listing.last_activity_at == offer_at
            assert listing.last_shared_at == share_at

            # An older result never moves either timestamp backwards.
            assert poshmark_health.record_promotion_activity(
                db, _promotion(conv, sent_at=now - timedelta(days=5)),
            )
            db.commit()
            db.refresh(listing)
            assert listing.last_activity_at == offer_at
            assert listing.last_shared_at == share_at

            for ignored in (
                _promotion(conv, action="follow", sent_at=now),
                _promotion(conv, state="skipped", sent_at=now),
                _promotion(conv, listing_id="__account__", sent_at=now),
                _promotion(conv, listing_id="old-listing", sent_at=now),
            ):
                assert not poshmark_health.record_promotion_activity(db, ignored)

            other_market = _promotion(conv, sent_at=now)
            other_market.marketplace = "mercari"
            assert not poshmark_health.record_promotion_activity(db, other_market)

            listing.state = "draft"
            db.commit()
            assert not poshmark_health.record_promotion_activity(db, _promotion(conv, sent_at=now))
    finally:
        _clean_tables()


def test_unknown_share_checked_done_records_actual_send_time():
    now = datetime.now(UTC).replace(tzinfo=None)
    sent = now - timedelta(hours=2)
    _clean_tables()
    try:
        with SessionLocal() as db:
            conv = _conversation(db, "conv-check", "Silk Scarf")
            listing = _poshmark_listing(db, conv, last_activity_at=now - timedelta(days=5))
            row = ListingPromotion(
                batch_id="batch-check",
                conversation_id=conv.id,
                marketplace="poshmark",
                action="share",
                listing_id="posh-1",
                state="unknown",
                sent_at=sent,
                expires_at=now + timedelta(minutes=15),
            )
            db.add(row)
            db.commit()

            result = listing_promotions._record_check(
                db, row.id, {"finished": True, "result": {"ok": True, "state": "done"}},
            )
            assert result["state"] == "done"
            db.refresh(listing)
            assert listing.last_activity_at == sent
            assert listing.last_shared_at == sent
    finally:
        _clean_tables()


def test_native_and_relist_results_update_or_reset_freshness():
    now = datetime.now(UTC).replace(tzinfo=None)
    values = {"state": "published", "listed_price": 40.0}
    poshmark_health.apply_confirmed_listing_result(
        "poshmark", "update", {"listed_price": 50.0}, values, {"ok": True}, now,
    )
    assert values["last_activity_at"] == now
    assert "last_shared_at" not in values

    title_only = {"state": "published", "listed_price": 50.0}
    poshmark_health.apply_confirmed_listing_result(
        "poshmark", "update", {"listed_price": 50.0}, title_only, {"ok": True}, now,
    )
    assert "last_activity_at" not in title_only

    published = {"state": "published", "listed_price": 50.0}
    poshmark_health.apply_confirmed_listing_result(
        "poshmark", "list", {}, published, {"ok": True}, now,
    )
    assert published["last_activity_at"] == now
    assert published["last_shared_at"] is None

    listed = {
        "state": "published", "listed_price": 50.0,
        "listing_url": "https://poshmark.com/listing/0123456789abcdef01234567",
    }
    poshmark_health.apply_confirmed_listing_result(
        "poshmark", "list", {}, listed, {"ok": True}, now,
    )
    assert listed["listing_id"] == "0123456789abcdef01234567"

    failed = {"state": "published", "listed_price": 40.0}
    poshmark_health.apply_confirmed_listing_result(
        "poshmark", "update", {"listed_price": 50.0}, failed, {"ok": False}, now,
    )
    assert "last_activity_at" not in failed

    relisted = SimpleNamespace(last_activity_at=now - timedelta(days=40), last_shared_at=now - timedelta(days=30))
    poshmark_health.reset_for_relist(relisted, now)  # type: ignore[arg-type]
    assert relisted.last_activity_at == now
    assert relisted.last_shared_at is None


def test_url_only_poshmark_listing_records_activity_and_alerts():
    now = datetime(2026, 12, 18, 12, 0)
    listing_url = "https://poshmark.com/listing/0123456789abcdef01234567"
    _clean_tables()
    try:
        with SessionLocal() as db:
            conv = _conversation(db, "conv-url-only", "Silk Dress")
            listing = _poshmark_listing(
                db, conv, listing_id=None, listing_url=listing_url,
                last_activity_at=now - timedelta(days=55),
            )
            db.commit()

            assert poshmark_health.record_promotion_activity(
                db, _promotion(conv, listing_id="0123456789abcdef01234567", sent_at=now - timedelta(days=1)),
            )
            db.commit()
            db.refresh(listing)
            assert listing.last_activity_at == now - timedelta(days=1)
            assert listing.last_shared_at == now - timedelta(days=1)

            listing.last_activity_at = now - timedelta(days=55)
            db.commit()
            items = poshmark_health.inactivity_attention_items(db, now_utc=now)
            assert len(items) == 1
            assert items[0]["priority"] == "high"
    finally:
        _clean_tables()


def test_inactivity_alert_excludes_marked_sold_and_recorded_sales_but_keeps_partial_quantity():
    now = datetime(2026, 12, 18, 12, 0)
    _clean_tables()
    try:
        with SessionLocal() as db:
            marked = _conversation(
                db, "conv-marked-sold", "Marked Sold",
                notes=json.dumps({"marketplaceMarks": {"poshmark": {"state": "sold"}}}),
            )
            sold = _conversation(db, "conv-recorded-sale", "Recorded Sale")
            partial = _conversation(db, "conv-partial-sale", "Partial Sale")
            _poshmark_listing(
                db, marked, listing_id="posh-marked",
                last_activity_at=now - timedelta(days=80),
            )
            _poshmark_listing(
                db, sold, listing_id="posh-sold",
                last_activity_at=now - timedelta(days=80),
            )
            _poshmark_listing(
                db, partial, listing_id="posh-partial", listed_quantity=2,
                last_activity_at=now - timedelta(days=80),
            )
            db.add(MarketplaceSale(
                conversation_id=sold.id, marketplace="poshmark", listing_id="posh-sold",
                order_id="sale-sold", line_id="line-sold", quantity=1, order_status="paid",
                source="marketplace", sold_at=now - timedelta(days=5),
                received_at=now - timedelta(days=5),
            ))
            db.add(MarketplaceSale(
                conversation_id=partial.id, marketplace="poshmark", listing_id="posh-partial",
                order_id="sale-partial", line_id="line-partial", quantity=1, order_status="paid",
                source="marketplace", sold_at=now - timedelta(days=5),
                received_at=now - timedelta(days=5),
            ))
            db.commit()

            items = poshmark_health.inactivity_attention_items(db, now_utc=now)
            assert len(items) == 1
            assert items[0]["target"] == {"view": "listings", "conversation_id": "conv-partial-sale"}
            assert "Partial Sale" in items[0]["detail"]
    finally:
        _clean_tables()


def test_inactivity_alert_groups_listings_and_respects_exclusions():
    now = datetime(2026, 12, 18, 12, 0)
    _clean_tables()
    try:
        with SessionLocal() as db:
            oldest = _conversation(db, "conv-oldest", "Older Dress")
            second = _conversation(db, "conv-second", "Old Coat")
            fresh = _conversation(db, "conv-fresh", "Fresh Boots")
            sold = _conversation(db, "conv-sold", "Sold Skirt", "sold")
            draft = _conversation(db, "conv-draft", "Draft Hat")
            zero = _conversation(db, "conv-zero", "Zero Stock")
            inactive = _conversation(db, "conv-inactive", "Hidden Dress")
            _poshmark_listing(db, oldest, last_activity_at=now - timedelta(days=56))
            _poshmark_listing(db, second, last_activity_at=now - timedelta(days=50))
            _poshmark_listing(db, fresh, last_activity_at=now - timedelta(days=49))
            _poshmark_listing(db, sold, last_activity_at=now - timedelta(days=70))
            _poshmark_listing(db, draft, state="draft", last_activity_at=now - timedelta(days=70))
            _poshmark_listing(db, zero, listed_quantity=0, last_activity_at=now - timedelta(days=70))
            _poshmark_listing(
                db, inactive, last_activity_at=now - timedelta(days=70),
                observation={"listing_id": "posh-1", "state": "not_for_sale"},
            )
            db.commit()

            items = poshmark_health.inactivity_attention_items(db, now_utc=now)
            assert len(items) == 1
            alert = items[0]
            assert alert["key"] == poshmark_health.INACTIVITY_KEY
            assert alert["kind"] == "poshmark_listing_inactive"
            assert alert["priority"] == "high"
            assert "2 Poshmark listings" in alert["title"]
            assert "Older Dress" in alert["detail"]
            assert alert["target"] == {"view": "listings", "conversation_id": "conv-oldest"}
            assert alert["occurred_at"] == (now - timedelta(days=56)).replace(tzinfo=UTC).isoformat()

            # The 50-day row is medium once the 56-day row gets recent activity.
            oldest_row = db.query(MarketplaceListing).filter_by(conversation_id="conv-oldest").one()
            oldest_row.last_activity_at = now
            db.commit()
            med = poshmark_health.inactivity_attention_items(db, now_utc=now)[0]
            assert med["priority"] == "medium"
            assert "1 Poshmark listing" in med["title"]
            assert med["fingerprint"] != alert["fingerprint"]
    finally:
        _clean_tables()


def test_inactivity_alert_snooze_resolve_and_automatic_clear():
    now = datetime(2026, 12, 18, 12, 0)
    _clean_tables()
    try:
        with SessionLocal() as db:
            conv = _conversation(db, "conv-lifecycle", "Linen Jacket")
            listing = _poshmark_listing(db, conv, last_activity_at=now - timedelta(days=51))
            db.commit()

            inbox = home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))
            alert = next(item for item in inbox["needs_attention"] if item["key"] == poshmark_health.INACTIVITY_KEY)

            home_dashboard.dismiss_attention_item(
                db, item_key=alert["key"], kind=alert["kind"], now=now.replace(tzinfo=UTC),
            )
            snoozed = home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))
            assert alert["key"] not in {item["key"] for item in snoozed["needs_attention"]}
            assert alert["key"] in {item["key"] for item in snoozed["dismissed"]}

            home_dashboard.restore_attention_item(db, item_key=alert["key"])
            home_dashboard.resolve_attention_item(
                db, item_key=alert["key"], kind=alert["kind"], fingerprint=alert["fingerprint"],
                now=now.replace(tzinfo=UTC),
            )
            resolved = home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))
            assert alert["key"] in {item["key"] for item in resolved["resolved"]}
            assert alert["key"] not in {item["key"] for item in resolved["needs_attention"]}

            listing.last_activity_at = now
            db.commit()
            cleared = home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))
            for bucket in ("needs_attention", "dismissed", "resolved"):
                assert alert["key"] not in {item["key"] for item in cleared[bucket]}
    finally:
        _clean_tables()


def test_paused_sharing_alert_thresholds_codes_and_grouping():
    now = datetime(2026, 12, 18, 12, 0)
    _clean_tables()
    try:
        with SessionLocal() as db:
            rule = _rule(
                db, name="Evening share", paused_at=now - timedelta(hours=23),
                pause_code="challenge",
            )
            db.commit()
            assert poshmark_health.paused_sharing_attention_items(db, now_utc=now) == []

            rule.paused_at = now - timedelta(hours=25)
            db.commit()
            items = poshmark_health.paused_sharing_attention_items(db, now_utc=now)
            assert len(items) == 1
            alert = items[0]
            assert alert["key"] == poshmark_health.SHARING_PAUSED_KEY
            assert alert["kind"] == "poshmark_sharing_paused"
            assert alert["priority"] == "high"
            assert "25 hours" in alert["title"]
            assert "verification check" in alert["detail"]
            assert alert["target"] == {"view": "automations"}

            rule.pause_code = "seller"
            db.commit()
            assert poshmark_health.paused_sharing_attention_items(db, now_utc=now) == []

            rule.pause_code = "challenge"
            rule.share_modes = ["party"]
            db.commit()
            assert poshmark_health.paused_sharing_attention_items(db, now_utc=now) == []

            rule.share_modes = ["self"]
            second = _rule(
                db, name="Morning share", paused_at=now - timedelta(hours=26),
                pause_code="signed_out", paused_reason="Paused: Poshmark session needs sign in.",
            )
            db.commit()
            grouped = poshmark_health.paused_sharing_attention_items(db, now_utc=now)
            assert len(grouped) == 1
            assert "2 Poshmark sharing rules are paused" in grouped[0]["detail"]
            assert grouped[0]["fingerprint"] != alert["fingerprint"]

            second.enabled = True
            poshmark_health.clear_pause(second)
            db.commit()
            after_resume = poshmark_health.paused_sharing_attention_items(db, now_utc=now)
            assert len(after_resume) == 1
            assert "25 hours" in after_resume[0]["title"]
    finally:
        _clean_tables()


def test_pause_state_records_codes_preserves_start_and_clears_on_resume():
    _clean_tables()
    try:
        with SessionLocal() as db:
            rule = _rule(db, enabled=True, paused_reason=None, paused_at=None, pause_code=None)
            db.commit()
            promotion_automations._pause(db, rule, "Poshmark asked for a check before sharing.", code="challenge")
            db.refresh(rule)
            assert not rule.enabled
            assert rule.pause_code == "challenge"
            first_paused = rule.paused_at
            assert first_paused is not None

            promotion_automations._pause(db, rule, "Poshmark is limiting shares.", code="rate_limited")
            db.refresh(rule)
            assert rule.paused_at == first_paused
            assert rule.pause_code == "rate_limited"

            promotion_automations.enable(db, rule.id)
            db.refresh(rule)
            assert rule.enabled and rule.paused_at is None and rule.pause_code is None

            promotion_automations.pause_for_cloud_disconnect(db, rule.user_id, "poshmark")
            db.refresh(rule)
            assert not rule.enabled
            assert rule.pause_code == "cloud_disconnected"
            assert rule.paused_at is not None

            assert promotion_automations.resume_after_cloud_reconnect(db, rule.user_id, "poshmark") == 1
            db.commit()
            db.refresh(rule)
            assert rule.enabled and rule.paused_at is None and rule.pause_code is None

            promotion_automations.pause(db, rule.id)
            db.refresh(rule)
            assert not rule.enabled
            assert rule.pause_code == "seller"
    finally:
        _clean_tables()


def test_daily_digest_renders_aggregate_health_alerts(monkeypatch):
    now = datetime(2026, 12, 18, 12, 0)
    items = [
        {
            "kind": "poshmark_listing_inactive",
            "title": "3 Poshmark listings need a share or update",
            "detail": "Oldest: “Coat” — 57 days.",
        },
        {
            "kind": "poshmark_sharing_paused",
            "title": "Poshmark sharing paused for 30 hours",
            "detail": "Evening share has been paused for 30 hours.",
        },
    ]
    monkeypatch.setattr(
        hosted_seller_email.home_dashboard, "attention_inbox",
        lambda *_args, **_kwargs: {"needs_attention": items},
    )
    with SessionLocal() as db:
        cards = hosted_seller_email._overview_cards(
            db, "owner", now, now - timedelta(days=1), now, include_prices=False,
        )
    assert [(card.title, card.detail) for card in cards] == [
        ("3 Poshmark listings need a share or update", "Oldest: “Coat” — 57 days."),
        ("Poshmark sharing paused for 30 hours", "Evening share has been paused for 30 hours."),
    ]


def test_home_api_exposes_both_poshmark_health_kinds():
    now = datetime.now(UTC).replace(tzinfo=None)
    _clean_tables()
    try:
        with SessionLocal() as db:
            conv = _conversation(db, "conv-api", "Vintage Coat")
            _poshmark_listing(db, conv, last_activity_at=now - timedelta(days=52))
            _rule(db, paused_at=now - timedelta(hours=25), pause_code="challenge")
            db.commit()

        response = TestClient(app).get("/api/home?timezone=UTC")
        assert response.status_code == 200
        items = {item["kind"]: item for item in response.json()["needs_attention"]}
        assert items["poshmark_listing_inactive"]["priority"] == "medium"
        assert items["poshmark_sharing_paused"]["priority"] == "high"
        assert items["poshmark_listing_inactive"]["target"]["view"] == "listings"
        assert items["poshmark_sharing_paused"]["target"]["view"] == "automations"
    finally:
        _clean_tables()
