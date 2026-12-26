"""Tests for Home Command Center: Today's Summary, Goals Tracker, and Needs Attention inbox."""
from __future__ import annotations

import json
import uuid
import asyncio
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from anteroom.database import SessionLocal, engine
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
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_evidence import ListingCorrection, SaleSnapshot
from anteroom.models.listing_promotion import ListingPromotion
from anteroom.models.marketplace_connection import MarketplaceConnection
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.marketplace_sale_check import MarketplaceSaleCheck
from anteroom.models.promotion_automation import PromotionAutomation
from anteroom.routes.api_contract import GoalChangeResult, HomeSummary
from anteroom.services import home_dashboard, marketplace_accounts, sales_ledger


def _add_listing(db, conv: Conversation, listing_json: dict, *, rev_id: str | None = None) -> str:
    rid = rev_id or f"rev-{uuid.uuid4().hex[:8]}"
    db.add(ListingRevision(id=rid, conversation_id=conv.id, listing_json=listing_json, source="test"))
    db.flush()
    db.add(Listing(conversation_id=conv.id, current_revision_id=rid))
    db.flush()
    return rid


@pytest.fixture(autouse=True)
def _clean_home_tables():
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
    yield


def test_period_window_calendar_bounds():
    today = date(2026, 5, 13)  # Wednesday
    assert home_dashboard.period_window("weekly", today) == (date(2026, 5, 11), date(2026, 5, 17))
    assert home_dashboard.period_window("monthly", today) == (date(2026, 5, 1), date(2026, 5, 31))
    assert home_dashboard.period_window("quarterly", today) == (date(2026, 4, 1), date(2026, 6, 30))
    assert home_dashboard.period_window("yearly", today) == (date(2026, 1, 1), date(2026, 12, 31))


def test_home_summary_today_kpis_and_goals_crud():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)

    with SessionLocal() as db:
        # 1) A listing published today
        c_listed = Conversation(id=f"c-{uuid.uuid4().hex[:8]}", title="Vintage Leather Jacket", status="active")
        db.add(c_listed)
        db.flush()
        rev_listed = _add_listing(db, c_listed, {"title": "Vintage Leather Jacket", "price": 120.0, "cost": 30.0})
        db.add(
            MarketplaceListing(
                conversation_id=c_listed.id,
                marketplace="ebay",
                state="published",
                listing_id="eb-1",
                revision_id=rev_listed,
                listed_price=120.0,
                listed_at=now,
            )
        )

        # 2) A listing sold today with known cost & fees
        c_sold = Conversation(id=f"c-{uuid.uuid4().hex[:8]}", title="Mid-Century Lamp", status="sold")
        db.add(c_sold)
        db.flush()
        rev_sold = _add_listing(db, c_sold, {"title": "Mid-Century Lamp", "price": 100.0, "cost": 25.0})
        db.add(
            MarketplaceListing(
                conversation_id=c_sold.id,
                marketplace="ebay",
                state="sold",
                listing_id="eb-2",
                revision_id=rev_sold,
                listed_price=100.0,
                listed_at=now - timedelta(days=2),
            )
        )
        sale = MarketplaceSale(
            conversation_id=c_sold.id,
            marketplace="ebay",
            order_id="ord-1",
            line_id="line-1",
            listing_id="eb-2",
            quantity=1,
            sold_at=now,
        )
        db.add(sale)
        db.flush()
        sale.financials = {
            "currency": "USD",
            "item_revenue": "100.00",
            "shipping_credit": "0.00",
            "refunds": "0.00",
            "fees": "13.00",
            "shipping_cost": "12.00",
            "item_cost": "25.00",
            "order_basis": sales_ledger.order_basis(sale),
            "source": "seller",
        }

        # 3) One manual share, one automated share, and one automated eBay offer
        db.add(
            ListingPromotion(
                batch_id="batch-1",
                conversation_id=c_listed.id,
                marketplace="poshmark",
                action="share",
                listing_id="pm-share-1",
                state="sent",
                sent_at=now,
                expires_at=now + timedelta(days=2),
            )
        )
        automation = PromotionAutomation(name="Auto share", marketplace="poshmark", action="share", enabled=True)
        db.add(automation)
        db.flush()
        db.add(ListingPromotion(
            batch_id="auto-batch", conversation_id=c_listed.id, marketplace="poshmark",
            action="share", listing_id="pm-share-1", state="sent", automation_id=automation.id,
            sent_at=now, expires_at=now + timedelta(days=2),
        ))
        rule = EbayOfferRule(
            account_id="acct-1",
            listing_id="eb-1",
            conversation_id=c_listed.id,
            discount_percent=10,
            minimum_price_cents=8000,
            enabled=True,
        )
        db.add(rule)
        db.flush()
        db.add(
            EbayOfferAttempt(
                rule_id=rule.id,
                current_price_cents=12000,
                offer_price_cents=10800,
                discount_percent=10,
                minimum_price_cents=8000,
                state="sent",
                sent_at=now,
                expires_at=now + timedelta(days=2),
            )
        )
        db.commit()

    res = client.get("/api/home?timezone=UTC")
    assert res.status_code == 200
    body = res.json()
    today = body["today"]
    assert today["units_listed"] >= 1
    assert today["units_sold"] == 1
    assert today["revenue"] == pytest.approx(100.0)
    # 100 - 25 cost - 13 fee - 12 shipping = 50
    assert today["profit"] == pytest.approx(50.0)
    assert today["shares_sent"] == 2
    assert today["offers_sent"] == 1
    assert today["automation_actions"] == 2

    # Create goals across all 4 metrics & periods
    for period, metric, target in (
        ("weekly", "listings", 10),
        ("monthly", "profit", 200),
        ("quarterly", "sales", 500),
        ("yearly", "sell_through_rate", 60),
    ):
        created = client.post(
            "/api/home/goals?timezone=UTC",
            json={"period": period, "metric": metric, "target": target},
        )
        assert created.status_code == 200, created.text
        assert created.json()["ok"] is True

    after_create = client.get("/api/home?timezone=UTC").json()
    # The web and the iPhone read Today through the shared contract.
    assert len(HomeSummary.model_validate(after_create).goals) == 4
    assert len(after_create["goals"]) == 4
    by_metric = {g["metric"]: g for g in after_create["goals"]}
    assert by_metric["profit"]["current"] == pytest.approx(50.0)
    assert by_metric["profit"]["remaining"] == pytest.approx(150.0)
    assert by_metric["profit"]["progress_percent"] == pytest.approx(25.0)
    assert by_metric["profit"]["unit"] == "currency"
    assert by_metric["sales"]["current"] == pytest.approx(100.0)
    assert by_metric["sales"]["unit"] == "currency"
    assert by_metric["listings"]["current"] >= 1
    assert by_metric["listings"]["unit"] == "count"
    assert by_metric["sell_through_rate"]["unit"] == "percent"

    # Update a goal
    goal_id = by_metric["profit"]["id"]
    updated = client.patch(
        f"/api/home/goals/{goal_id}?timezone=UTC",
        json={"target": 40, "label": "Stretch Profit"},
    )
    assert updated.status_code == 200
    assert GoalChangeResult.model_validate(updated.json()).goal_id == goal_id
    updated_profit = next(g for g in updated.json()["home"]["goals"] if g["id"] == goal_id)
    assert updated_profit["label"] == "Stretch Profit"
    assert updated_profit["pace"] == "achieved"
    assert updated_profit["remaining"] == 0.0

    # Delete a goal
    deleted = client.delete(f"/api/home/goals/{goal_id}?timezone=UTC")
    assert deleted.status_code == 200
    assert all(g["id"] != goal_id for g in deleted.json()["home"]["goals"])

    # Validation: sell-through rate > 100 rejected
    bad = client.post(
        "/api/home/goals?timezone=UTC",
        json={"period": "monthly", "metric": "sell_through_rate", "target": 150},
    )
    assert bad.status_code == 422


@pytest.mark.parametrize("connected_at", [datetime(2026, 5, 13, 18, 30, 0, 500000, tzinfo=UTC), None])
def test_home_sorts_marketplace_sign_in_alert_with_other_urgent_alerts(monkeypatch, connected_at):
    monkeypatch.setattr(marketplace_accounts, "get_marketplace_accounts", lambda: {
        "ebay": {
            "authError": "Reconnect eBay",
            "connectedAt": connected_at.timestamp() if connected_at else None,
        },
    })
    cloud_updated_at = datetime(2026, 5, 13, 19, tzinfo=UTC)
    with SessionLocal() as db:
        db.add(CloudMarketplaceSession(marketplace="poshmark", state="expired", updated_at=cloud_updated_at))
        db.add(CloudMarketplaceSession(marketplace="depop", state="expired", updated_at=cloud_updated_at))
        db.add(CloudMarketplaceSession(marketplace="mercari", state="expired", updated_at=cloud_updated_at))
        db.commit()

    response = TestClient(app).get("/api/home")

    assert response.status_code == 200
    alerts = response.json()["needs_attention"]
    assert [(alert["key"], alert["occurred_at"]) for alert in alerts] == [
        ("session:ebay", connected_at.isoformat() if connected_at else None),
        ("session:poshmark", cloud_updated_at.isoformat()),
    ]


def test_needs_attention_reads_latest_job_status_without_listing_snapshots():
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        db.add_all([
            Conversation(id="still-failed", title="Still failed"),
            Conversation(id="recovered", title="Recovered"),
        ])
        db.flush()
        for identity in ("still-failed", "recovered"):
            db.add(Job(conversation_id=identity, approved_revision_id="rev", listing_snapshot={},
                       status="failed", last_error="Old error", created_at=now - timedelta(days=1)))
        db.add_all([
            Job(id="latest-failure", conversation_id="still-failed", approved_revision_id="rev", listing_snapshot={},
                status="failed", last_error="Current error", created_at=now, updated_at=now),
            Job(conversation_id="recovered", approved_revision_id="rev", listing_snapshot={},
                status="completed", created_at=now),
        ])
        db.commit()

    job_reads = []

    def record(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "from jobs" in statement.lower():
            job_reads.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        response = TestClient(app).get("/api/home?timezone=UTC")
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert response.status_code == 200
    failures = [item for item in response.json()["needs_attention"] if item["kind"] == "failed_job"]
    assert [(item["key"], item["detail"]) for item in failures] == [
        ("failed-job:still-failed:latest-failure", "Current error"),
    ]
    assert job_reads
    assert all("listing_snapshot" not in statement.lower() for statement in job_reads)


def test_publish_error_detail_includes_the_marketplaces_own_refusal():
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-market-refusal", title="Sweater", status="active")
        db.add(conv)
        db.flush()
        db.add(MarketplaceListing(
            conversation_id=conv.id, marketplace="mercari", state="draft",
            error="Mercari refused the listing.", error_code="rejected",
            marketplace_message="Smart Pricing floor price needs to be between $1 and $22.80.",
            updated_at=now,
        ))
        db.commit()

    response = TestClient(app).get("/api/home?timezone=UTC")

    assert response.status_code == 200
    item = next(
        i for i in response.json()["needs_attention"]
        if i["key"] == "publish-error:conv-market-refusal:mercari"
    )
    assert item["detail"] == (
        "Mercari: Mercari refused the listing. "
        "Smart Pricing floor price needs to be between $1 and $22.80."
    )


def test_needs_attention_failed_job_without_updated_at_uses_created_at():
    created = (datetime.now(UTC) - timedelta(hours=1)).replace(tzinfo=None, microsecond=0)
    with SessionLocal() as db:
        db.add(Conversation(id="no-updated-at", title="No updated at"))
        db.flush()
        db.add(Job(id="null-updated", conversation_id="no-updated-at", approved_revision_id="rev",
                   listing_snapshot={}, status="failed", last_error="Broke", created_at=created))
        db.commit()
        db.execute(text("UPDATE jobs SET updated_at = NULL WHERE id = 'null-updated'"))
        db.commit()

    response = TestClient(app).get("/api/home?timezone=UTC")

    assert response.status_code == 200
    failures = [item for item in response.json()["needs_attention"] if item["kind"] == "failed_job"]
    assert len(failures) == 1
    assert failures[0]["occurred_at"].startswith(created.isoformat())


def test_needs_attention_categories_dismiss_and_seven_day_expiry():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)

    with SessionLocal() as db:
        # 1) Sold elsewhere, still live on another marketplace
        c_still = Conversation(id="conv-still", title="Cashmere Cardigan", status="sold")
        db.add(c_still)
        db.flush()
        _add_listing(db, c_still, {"title": "Cashmere Cardigan", "price": 80.0, "quantity": 1})
        db.add_all([
            MarketplaceListing(
                conversation_id=c_still.id,
                marketplace="ebay",
                state="sold",
                listing_id="123456789012",
                listing_url="https://www.ebay.com/itm/123456789012",
                listed_at=now - timedelta(days=3),
            ),
            MarketplaceListing(
                conversation_id=c_still.id,
                marketplace="poshmark",
                state="published",
                listing_id="65a1b2c3d4e5f6a7b8c9d0e1",
                listing_url="https://poshmark.com/listing/Cashmere-Cardigan-65a1b2c3d4e5f6a7b8c9d0e1",
                listed_at=now - timedelta(days=3),
            ),
            MarketplaceSale(
                conversation_id=c_still.id,
                marketplace="ebay",
                order_id="ord-still",
                line_id="line-still",
                listing_id="123456789012",
                quantity=1,
                order_status="paid",
                source="marketplace",
                state="new",
                sold_at=now,
            ),
        ])

        # 2) Expired cloud marketplace session
        db.add(
            CloudMarketplaceSession(
                marketplace="poshmark",
                state="expired",
                last_error="Session cookie expired",
            )
        )

        # 3) Failed job / publish error
        c_fail = Conversation(id="conv-fail", title="Brass Candlesticks", status="draft")
        db.add(c_fail)
        db.flush()
        _add_listing(db, c_fail, {"title": "Brass Candlesticks", "price": 45.0})
        db.add(
            Job(
                conversation_id=c_fail.id,
                approved_revision_id="rev-1",
                listing_snapshot={"title": "Brass Candlesticks"},
                status="failed",
                last_error="Missing shipping profile",
            )
        )

        # 4) Listing with unsent local edits (revision_id differs from Listing.current_revision_id)
        c_unsent = Conversation(id="conv-unsent", title="Denim Trucker Jacket", status="active")
        db.add(c_unsent)
        db.flush()
        old_rev = "rev-old-sent"
        new_rev = "rev-new-unsent"
        db.add_all([
            ListingRevision(
                id=old_rev,
                conversation_id=c_unsent.id,
                listing_json={"title": "Old Jacket Title", "price": 65.0},
                source="test",
            ),
            ListingRevision(
                id=new_rev,
                conversation_id=c_unsent.id,
                listing_json={"title": "Denim Trucker Jacket", "price": 75.0},
                source="test",
            ),
        ])
        db.flush()
        db.add(Listing(conversation_id=c_unsent.id, current_revision_id=new_rev))
        db.add(
            MarketplaceListing(
                conversation_id=c_unsent.id,
                marketplace="ebay",
                state="published",
                listing_id="eb-unsent",
                revision_id=old_rev,
                listed_price=65.0,
                listed_at=now - timedelta(hours=2),
            )
        )

        # 5) Pending automation approval + 6) Relist gap
        auto = Automation(
            name="Weekend Delist/Relist",
            status="active",
            schedule={"kind": "interval"},
            filters={},
            actions=[{"kind": "relist"}],
            marketplaces=["poshmark"],
        )
        db.add(auto)
        db.flush()
        db.add(
            AutomationApproval(
                automation_id=auto.id,
                conversation_id=c_unsent.id,
                title="Denim Trucker Jacket",
                marketplaces=["poshmark"],
                status="pending",
                review_basis="Price drop candidate",
            )
        )
        db.add(
            AutomationRelistGap(
                automation_id=auto.id,
                conversation_id=c_unsent.id,
                title="Denim Trucker Jacket",
                marketplace="poshmark",
                state="down, needs relist",
                error="Browser disconnected after delist",
            )
        )

        # 7) Potential duplicate pair (same title & SKU)
        c_dup_a = Conversation(id="conv-dup-a", title="Patagonia Fleece Pullover", status="draft", notes='{"sku": "DUP-42"}')
        c_dup_b = Conversation(id="conv-dup-b", title="Patagonia Fleece Pullover", status="draft", notes='{"sku": "DUP-42"}')
        db.add_all([c_dup_a, c_dup_b])
        db.flush()
        _add_listing(db, c_dup_a, {"title": "Patagonia Fleece Pullover", "brand": "Patagonia", "sku": "DUP-42", "price": 55.0})
        _add_listing(db, c_dup_b, {"title": "Patagonia Fleece Pullover", "brand": "Patagonia", "sku": "DUP-42", "price": 55.0})
        db.commit()

    body = client.get("/api/home?timezone=UTC").json()
    kinds = {item["kind"] for item in body["needs_attention"]}
    assert "still_listed" in kinds
    assert "expired_session" in kinds
    assert "failed_job" in kinds
    assert "unsent_edits" in kinds
    assert "pending_approval" in kinds
    assert "relist_gap" in kinds
    assert "duplicate_listing" in kinds

    # Dismiss one item -> persists without rebuilding the full dashboard
    target_item = next(i for i in body["needs_attention"] if i["kind"] == "failed_job")
    dismissed_resp = client.post(
        "/api/home/attention/dismiss",
        json={"item_key": target_item["key"], "kind": target_item["kind"]},
    )
    assert dismissed_resp.status_code == 200
    dismissed_body = dismissed_resp.json()
    assert dismissed_body["ok"] is True
    assert dismissed_body["dismissal"]["item_key"] == target_item["key"]
    assert "home" not in dismissed_body
    after_dismiss = client.get("/api/home?timezone=UTC").json()
    assert all(i["key"] != target_item["key"] for i in after_dismiss["needs_attention"])
    assert any(i["key"] == target_item["key"] for i in after_dismiss["dismissed"])

    # Simulate 8 days passing -> expired dismissal reappears in needs_attention
    with SessionLocal() as db:
        row = db.query(AttentionDismissal).filter(AttentionDismissal.item_key == target_item["key"]).one()
        row.expires_at = now - timedelta(days=1)
        db.commit()

    reappeared = client.get("/api/home?timezone=UTC").json()
    assert any(i["key"] == target_item["key"] for i in reappeared["needs_attention"])
    assert all(i["key"] != target_item["key"] for i in reappeared["dismissed"])

    # Dismiss again, then explicitly restore
    client.post(
        "/api/home/attention/dismiss",
        json={"item_key": target_item["key"], "kind": target_item["kind"]},
    )
    restored = client.post(
        "/api/home/attention/restore",
        json={"item_key": target_item["key"]},
    )
    assert restored.status_code == 200
    restored_body = restored.json()
    assert restored_body == {"ok": True, "restored": True, "item_key": target_item["key"]}
    assert any(
        i["key"] == target_item["key"]
        for i in client.get("/api/home?timezone=UTC").json()["needs_attention"]
    )


def test_duplicate_limit_keeps_all_unresolved_dismissals():
    from anteroom.services import similar_items

    with SessionLocal() as db:
        # Two groups of six identical SKUs give 30 ranked pairs.
        for group in ("A", "B"):
            for index in range(6):
                conv = Conversation(
                    id=f"{group}-{index}", title=f"unique{group}{index}", status="draft",
                    notes=json.dumps({"sku": f"shared-{group}"}),
                )
                db.add(conv)
                db.flush()
                _add_listing(db, conv, {"title": conv.title, "sku": f"shared-{group}"})
        db.commit()
        pairs = similar_items.find_similar(db, compute_fingerprints=False)["pairs"]
        assert len(pairs) == 30
        keys = [f"duplicate:{pair['first']['id']}:{pair['second']['id']}" for pair in pairs]
        for key in [*keys[:25], keys[-1]]:
            home_dashboard.dismiss_attention_item(db, item_key=key, kind="duplicate_listing")
        summary = home_dashboard.home_summary(db)
    assert {i["key"] for i in summary["needs_attention"] if i["kind"] == "duplicate_listing"} == set(keys[25:-1])
    assert {i["key"] for i in summary["dismissed"]} == {*keys[:25], keys[-1]}


def test_optional_query_failure_leaves_home_transaction_usable(monkeypatch):
    from anteroom.services import sale_delist_followup

    def failed_read(db):
        db.execute(text("SELECT 1 FROM missing_optional_dashboard_table"))

    with SessionLocal() as db:
        db.add(CloudMarketplaceSession(marketplace="poshmark", state="expired"))
        db.commit()
        monkeypatch.setattr(sale_delist_followup, "still_listed", failed_read)
        result = home_dashboard.home_summary(db)
        assert any(i["key"] == "session:poshmark" for i in result["needs_attention"])


def test_stale_sale_check_alert_appears_and_clears_after_a_successful_check(monkeypatch):
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-mercari-stale", title="Denim Jacket", status="active")
        db.add(conv)
        db.flush()
        rev = _add_listing(db, conv, {"title": "Denim Jacket", "price": 45.0})
        db.add(MarketplaceListing(
            conversation_id=conv.id, marketplace="mercari", state="published",
            listing_id="m12345678901", revision_id=rev,
            listed_at=now - timedelta(days=1),
        ))
        db.add(MarketplaceSaleCheck(marketplace="mercari", last_success_at=now - timedelta(hours=2)))
        db.commit()

    body = client.get("/api/home?timezone=UTC").json()
    alert = next(i for i in body["needs_attention"] if i["key"] == "sale-check:mercari")
    assert alert["kind"] == "sale_check_stale"
    assert alert["title"] == "Mercari sales not checked since 2 hours ago"
    assert "1 live Mercari item at risk" in alert["detail"]
    assert "Reconnect Mercari in Settings → Connections" in alert["detail"]
    assert alert["target"]["view"] == "settings"
    assert alert["target"]["settings_section"] == "connections"
    assert alert["occurred_at"]

    from anteroom.services import browser_bridge, order_history

    monkeypatch.setattr(order_history, "bridge_can_read", lambda: True)
    monkeypatch.setattr(browser_bridge, "request", AsyncMock(return_value={"ok": True, "orders": []}))
    assert asyncio.run(order_history.sync("mercari"))["ok"] is True

    after = client.get("/api/home?timezone=UTC").json()
    assert not any(i["key"] == "sale-check:mercari" for i in after["needs_attention"])
    with SessionLocal() as db:
        row = db.query(MarketplaceSaleCheck).filter_by(marketplace="mercari").one()
        assert row.last_success_at is not None


def test_scheduled_chrome_wait_appears_after_five_minutes_and_clears_when_it_publishes():
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-scheduled-wait", title="Wool Coat", status="draft")
        db.add(conv)
        db.flush()
        rev = _add_listing(db, conv, {"title": "Wool Coat", "price": 80.0})
        listing = db.get(Listing, conv.id)
        listing.ready_to_list = True
        listing.scheduled_status = "scheduled"
        listing.scheduled_marketplaces = ["mercari"]
        listing.scheduled_confirmed_at = now - timedelta(minutes=10)
        listing.scheduled_publish_at = now - timedelta(minutes=6)
        listing.scheduled_revision_id = rev
        db.commit()

    with SessionLocal() as db:
        items = home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))["needs_attention"]
    alert = next(item for item in items if item["key"] == "scheduled-waiting:conv-scheduled-wait")
    assert alert["kind"] == "scheduled_waiting"
    assert alert["priority"] == "high"
    assert alert["title"] == "Wool Coat"
    assert "Mercari" in alert["detail"] and "Chrome" in alert["detail"]
    assert alert["target"] == {"view": "listings", "conversation_id": "conv-scheduled-wait"}

    # Just due is still inside the grace period; API-only schedules never wait on Chrome.
    with SessionLocal() as db:
        row = db.get(Listing, "conv-scheduled-wait")
        row.scheduled_publish_at = now - timedelta(minutes=4)
        db.commit()
        assert not any(item["kind"] == "scheduled_waiting"
                       for item in home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))["needs_attention"])
        row.scheduled_publish_at = now - timedelta(minutes=6)
        row.scheduled_marketplaces = ["ebay"]
        db.commit()
        assert not any(item["kind"] == "scheduled_waiting"
                       for item in home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))["needs_attention"])
        row.scheduled_marketplaces = ["mercari"]
        row.scheduled_status = "published"
        row.ready_to_list = False
        db.commit()
        assert not any(item["kind"] == "scheduled_waiting"
                       for item in home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))["needs_attention"])


def test_scheduled_waiting_queries_do_not_scale_with_due_drafts(monkeypatch):
    monkeypatch.setattr(
        "anteroom.services.extension_connection.chrome_unavailable_for",
        lambda *args, **kwargs: True,
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    prefix = uuid.uuid4().hex[:8]

    def seed(start: int, count: int) -> None:
        with SessionLocal() as db:
            for index in range(start, start + count):
                conv = Conversation(id=f"conv-wait-{prefix}-{index}", title=f"Waiting Coat {index}", status="draft")
                db.add(conv)
                db.flush()
                rev = _add_listing(db, conv, {"title": f"Waiting Coat {index}", "price": 80.0})
                listing = db.get(Listing, conv.id)
                listing.ready_to_list = True
                listing.scheduled_status = "scheduled"
                listing.scheduled_marketplaces = ["mercari"]
                listing.scheduled_confirmed_at = now - timedelta(minutes=10)
                listing.scheduled_publish_at = now - timedelta(minutes=6)
                listing.scheduled_revision_id = rev
            db.commit()

    def measure():
        with SessionLocal() as db:
            seen: list[str] = []

            def record(_conn, _cursor, statement, *_args):
                seen.append(statement)

            event.listen(engine, "before_cursor_execute", record)
            try:
                items = home_dashboard._scheduled_waiting_items(db, now)
            finally:
                event.remove(engine, "before_cursor_execute", record)
            return items, len(seen)

    seed(0, 1)
    one, queries_one = measure()
    assert len(one) == 1
    seed(1, 4)
    five, queries_five = measure()
    assert len(five) == 5
    assert queries_five == queries_one, (queries_one, queries_five)


def test_scheduled_chrome_wait_names_only_marketplaces_not_already_live():
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-scheduled-mixed", title="Mixed Coat", status="draft")
        db.add(conv)
        db.flush()
        rev = _add_listing(db, conv, {"title": "Mixed Coat", "price": 90.0})
        listing = db.get(Listing, conv.id)
        listing.ready_to_list = True
        listing.scheduled_status = "scheduled"
        listing.scheduled_marketplaces = ["poshmark", "mercari"]
        listing.scheduled_confirmed_at = now - timedelta(minutes=10)
        listing.scheduled_publish_at = now - timedelta(minutes=6)
        listing.scheduled_revision_id = rev
        db.add(MarketplaceListing(
            conversation_id=conv.id, marketplace="poshmark", state="published",
            listing_id="posh-live", revision_id=rev, listed_at=now - timedelta(hours=1),
        ))
        db.commit()
        items = home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))["needs_attention"]
    alert = next(item for item in items if item["key"] == "scheduled-waiting:conv-scheduled-mixed")
    assert "Mercari" in alert["detail"]
    assert "Poshmark" not in alert["detail"]


def test_stale_sale_check_counts_live_items_and_waits_for_the_threshold():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        for index, age in enumerate((timedelta(hours=2), timedelta(minutes=1))):
            conv = Conversation(id=f"conv-mercari-{index}", title=f"Coat {index}", status="active")
            db.add(conv)
            db.flush()
            rev = _add_listing(db, conv, {"title": conv.title, "price": 30.0 + index})
            db.add(MarketplaceListing(
                conversation_id=conv.id, marketplace="mercari", state="published",
                listing_id=f"m1234567890{index}", revision_id=rev, listed_at=now - age,
            ))
        imported = Conversation(
            id="conv-mercari-imported", title="Imported Coat", status="active",
            notes=json.dumps({
                "vendooStatus": "active",
                "vendooMarketplaces": ["mercari"],
                "vendooDates": {"listed": (now - timedelta(hours=3)).isoformat()},
            }),
        )
        db.add(imported)
        db.commit()

    body = client.get("/api/home?timezone=UTC").json()
    alert = next(i for i in body["needs_attention"] if i["key"] == "sale-check:mercari")
    assert alert["title"] == "Mercari sales not checked since 3 hours ago"
    assert "No successful check on record." in alert["detail"]
    assert "3 live Mercari items at risk" in alert["detail"]

    with SessionLocal() as db:
        db.add(MarketplaceSaleCheck(marketplace="mercari", last_success_at=now - timedelta(minutes=30)))
        db.commit()
    fresh = client.get("/api/home?timezone=UTC").json()
    assert not any(i["key"] == "sale-check:mercari" for i in fresh["needs_attention"])


def test_stale_sale_check_ignores_sold_items_and_prefers_the_live_row():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        sold = Conversation(id="conv-mercari-sold", title="Sold Jacket", status="active")
        db.add(sold)
        db.flush()
        sold_rev = _add_listing(db, sold, {"title": "Sold Jacket", "price": 40.0})
        db.add(MarketplaceListing(
            conversation_id=sold.id, marketplace="mercari", state="published",
            listing_id="m-sold", revision_id=sold_rev, listed_at=now - timedelta(days=1),
        ))
        db.add(MarketplaceSale(
            conversation_id=sold.id, marketplace="mercari", order_id="ord-sold", line_id="line-sold",
            listing_id="m-sold", quantity=1, order_status="paid", source="marketplace",
            state="new", sold_at=now - timedelta(hours=3), received_at=now - timedelta(hours=3),
        ))
        live = Conversation(id="conv-mercari-live", title="Live Coat", status="active")
        db.add(live)
        db.flush()
        live_rev = _add_listing(db, live, {"title": "Live Coat", "price": 55.0})
        db.add(MarketplaceListing(
            conversation_id=live.id, marketplace="mercari", state="published", connection_id=None,
            listing_id="m-live", revision_id=live_rev, listed_at=now - timedelta(days=1),
        ))
        connection = MarketplaceConnection(marketplace="mercari", account_id="acct-old", status="active")
        db.add(connection)
        db.flush()
        db.add(MarketplaceListing(
            conversation_id=live.id, marketplace="mercari", state="failed", connection_id=connection.id,
            listing_id=None, revision_id=live_rev, listed_at=None,
        ))
        db.add(MarketplaceSaleCheck(marketplace="mercari", last_success_at=now - timedelta(hours=2)))
        db.commit()

    body = client.get("/api/home?timezone=UTC").json()
    alert = next(i for i in body["needs_attention"] if i["key"] == "sale-check:mercari")
    assert "1 live Mercari item at risk" in alert["detail"]


def test_saved_delete_succeeds_if_dashboard_refresh_fails(monkeypatch):
    client = TestClient(app)
    with SessionLocal() as db:
        goal_id = home_dashboard.upsert_goal(db, period="weekly", metric="sales", target=100)

    def failed_refresh(db, **_kwargs):
        db.execute(text("SELECT 1 FROM missing_dashboard_refresh_table"))

    monkeypatch.setattr(home_dashboard, "home_summary", failed_refresh)
    result = client.delete(f"/api/home/goals/{goal_id}")
    assert result.status_code == 200
    # No Today to send back: the contract's null home tells the client to reload.
    assert result.json() == {"ok": True, "goal_id": None, "home": None}
    with SessionLocal() as db:
        assert db.get(SellerGoal, goal_id) is None


def test_dismiss_and_restore_skip_home_summary_rebuild(monkeypatch):
    client = TestClient(app)
    calls = {"n": 0}

    def counting_summary(*_args, **_kwargs):
        calls["n"] += 1
        raise AssertionError("home_summary must not run on dismiss or restore")

    monkeypatch.setattr(home_dashboard, "home_summary", counting_summary)
    dismissed = client.post(
        "/api/home/attention/dismiss",
        json={"item_key": "publish-error:conv-1:ebay", "kind": "failed_job"},
    )
    assert dismissed.status_code == 200
    body = dismissed.json()
    assert body["ok"] is True
    assert body["dismissal"]["item_key"] == "publish-error:conv-1:ebay"
    assert body["dismissal"]["reappears_in_days"] == 7
    assert "home" not in body

    restored = client.post(
        "/api/home/attention/restore",
        json={"item_key": "publish-error:conv-1:ebay"},
    )
    assert restored.status_code == 200
    assert restored.json() == {
        "ok": True,
        "restored": True,
        "item_key": "publish-error:conv-1:ebay",
    }
    assert calls["n"] == 0


def test_repeated_goal_and_dismissal_saves_replace_existing_values():
    now = datetime.now(UTC)
    with SessionLocal() as db:
        goal_id = home_dashboard.upsert_goal(db, period="weekly", metric="sales", target=50)
        assert home_dashboard.upsert_goal(db, period="weekly", metric="sales", target=200) == goal_id
        with pytest.raises(ValueError, match="cannot exceed"):
            home_dashboard.update_goal(db, goal_id, metric="sell_through_rate")
        db.rollback()
        assert db.get(SellerGoal, goal_id).target == 200
        db.rollback()
        home_dashboard.dismiss_attention_item(db, item_key="refresh-me", kind="old", now=now)
        latest = home_dashboard.dismiss_attention_item(
            db, item_key="refresh-me", kind="new", now=now + timedelta(days=1),
        )
        row = db.query(AttentionDismissal).one()
        assert row.kind == "new"
        assert row.expires_at.replace(tzinfo=UTC).isoformat() == latest["expires_at"]


def test_failed_delist_alert_clears_once_every_marketplace_is_resolved():
    """A failed delist stays in Needs Attention only while a delist is still unresolved (#1824)."""
    client = TestClient(app)
    failed = {"state": "failed", "error": "The marketplace did not confirm the delete.", "listing_id": "1"}
    deleted = {"state": "deleted", "error": None, "listing_id": "2"}
    items = {
        # Anteroom deleted the listing on a later delist.
        "conv-delist-redone": {"marketplaceDelists": {"ebay": deleted, "poshmark": deleted}},
        # The seller marked the marketplace not listed, which clears its delist record.
        "conv-delist-marked": {"marketplaceDelists": {"etsy": deleted},
                               "marketplaceMarks": {"ebay": {"state": "not_listed", "listing_id": "1"}}},
        # The seller marked the marketplace that refused the delete as where it sold.
        "conv-delist-sold-there": {"marketplaceDelists": {"poshmark": failed},
                                   "marketplaceMarks": {"poshmark": {"state": "sold"}}},
        # Still failed on Mercari: the seller still has something to check.
        "conv-delist-open": {"marketplaceDelists": {"ebay": deleted, "mercari": failed}},
        # Left mid-delete: the delete may or may not have happened.
        "conv-delist-deleting": {"marketplaceDelists": {"depop": {"state": "deleting", "listing_id": "3"}}},
        # Stopped before recording any marketplace: nothing says it was resolved.
        "conv-delist-stopped": {},
    }
    with SessionLocal() as db:
        for conv_id, notes in items.items():
            db.add(Conversation(id=conv_id, title=conv_id, status="sold", notes=json.dumps(notes)))
            db.flush()
            error = "The delist stopped before it finished." if conv_id == "conv-delist-stopped" else "A delist did not finish."
            db.add(Job(conversation_id=conv_id, approved_revision_id="rev-1", listing_snapshot={},
                       status="failed", current_step="native_delist", last_error=error))
        db.commit()

    body = client.get("/api/home?timezone=UTC").json()
    alerted = {item["target"]["conversation_id"] for item in body["needs_attention"] if item["kind"] == "failed_job"}
    assert alerted == {"conv-delist-open", "conv-delist-deleting", "conv-delist-stopped"}


def _seed_sold_elsewhere(db, now: datetime) -> Conversation:
    conv = Conversation(id="conv-resolve-sold", title="Wool Peacoat", status="sold")
    db.add(conv)
    db.flush()
    _add_listing(db, conv, {"title": "Wool Peacoat", "price": 90.0, "quantity": 1})
    db.add_all([
        MarketplaceListing(conversation_id=conv.id, marketplace="ebay", state="sold",
                           listing_id="223344556677", listing_url="https://www.ebay.com/itm/223344556677",
                           listed_at=now - timedelta(days=3)),
        MarketplaceListing(conversation_id=conv.id, marketplace="poshmark", state="published",
                           listing_id="66aa11bb22cc33dd44ee55ff",
                           listing_url="https://poshmark.com/listing/Wool-Peacoat-66aa11bb22cc33dd44ee55ff",
                           listed_at=now - timedelta(days=3)),
        MarketplaceSale(conversation_id=conv.id, marketplace="ebay", order_id="ord-coat-1", line_id="line-coat-1",
                        listing_id="223344556677", quantity=1, order_status="paid", source="marketplace",
                        state="new", sold_at=now - timedelta(hours=2), received_at=now - timedelta(hours=2)),
    ])
    db.commit()
    return conv


def _attention(client: TestClient) -> dict:
    response = client.get("/api/home/attention")
    assert response.status_code == 200, response.text
    return response.json()


def test_resolved_sold_elsewhere_alert_returns_with_a_new_sale():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv_id = _seed_sold_elsewhere(db, now).id

    item = next(i for i in _attention(client)["needs_attention"] if i["kind"] == "still_listed")
    assert item["fingerprint"]
    resolved = client.post("/api/home/attention/resolve", json={
        "item_key": item["key"], "kind": item["kind"], "fingerprint": item["fingerprint"],
    })
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["resolution"]["item_key"] == item["key"]

    inbox = _attention(client)
    assert item["key"] not in {i["key"] for i in inbox["needs_attention"]}
    assert [i["key"] for i in inbox["resolved"]] == [item["key"]]
    assert inbox["resolved"][0]["resolved_at"]
    assert inbox["counts"]["resolved"] == 1
    # Resolve has no expiry: still hidden well past the 7-day snooze.
    with SessionLocal() as db:
        later = home_dashboard.attention_inbox(db, now=datetime.now(UTC) + timedelta(days=30))
    assert item["key"] not in {i["key"] for i in later["needs_attention"]}

    # The same listing sells again: a new sale must raise the alert again.
    with SessionLocal() as db:
        db.add(MarketplaceSale(
            conversation_id=conv_id, marketplace="ebay", order_id="ord-coat-2", line_id="line-coat-2",
            listing_id="223344556677", quantity=1, order_status="paid", source="marketplace",
            state="new", sold_at=now, received_at=now,
        ))
        db.commit()
    inbox = _attention(client)
    again = [i for i in inbox["needs_attention"] if i["kind"] == "still_listed"]
    assert len(again) == 1 and again[0]["key"] != item["key"]
    assert inbox["resolved"] == []


def test_resolved_alert_returns_when_its_state_changes_under_the_same_key():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv_id = _seed_sold_elsewhere(db, now).id
    item = next(i for i in _attention(client)["needs_attention"] if i["kind"] == "still_listed")
    client.post("/api/home/attention/resolve", json={
        "item_key": item["key"], "kind": item["kind"], "fingerprint": item["fingerprint"],
    })
    assert item["key"] not in {i["key"] for i in _attention(client)["needs_attention"]}

    # The sold item turns up live on another marketplace: same sale, new situation.
    with SessionLocal() as db:
        db.add(MarketplaceListing(conversation_id=conv_id, marketplace="mercari", state="published",
                                  listing_id="m12345678901", listing_url="https://www.mercari.com/us/item/m12345678901/",
                                  listed_at=now))
        db.commit()
    shown = next(i for i in _attention(client)["needs_attention"] if i["key"] == item["key"])
    assert shown["fingerprint"] != item["fingerprint"]


def test_resolved_failed_job_returns_on_a_new_failure_and_needs_a_fingerprint():
    client = TestClient(app)
    with SessionLocal() as db:
        conv = Conversation(id="conv-resolve-fail", title="Brass Lamp", status="draft")
        db.add(conv)
        db.flush()
        db.add(Job(conversation_id="conv-resolve-fail", approved_revision_id="rev-1", listing_snapshot={},
                   status="failed", last_error="Missing shipping profile"))
        db.commit()
    item = next(i for i in _attention(client)["needs_attention"] if i["kind"] == "failed_job")

    refused = client.post("/api/home/attention/resolve", json={"item_key": item["key"], "kind": item["kind"]})
    assert refused.status_code == 422
    # A fingerprint that is not the item's current one hides nothing.
    client.post("/api/home/attention/resolve", json={
        "item_key": item["key"], "kind": item["kind"], "fingerprint": "not-this-state",
    })
    assert item["key"] in {i["key"] for i in _attention(client)["needs_attention"]}

    client.post("/api/home/attention/resolve", json={
        "item_key": item["key"], "kind": item["kind"], "fingerprint": item["fingerprint"],
    })
    assert item["key"] not in {i["key"] for i in _attention(client)["needs_attention"]}

    # Snoozing a resolved item replaces the resolve with a 7-day snooze.
    client.post("/api/home/attention/dismiss", json={"item_key": item["key"], "kind": item["kind"]})
    inbox = _attention(client)
    assert [i["key"] for i in inbox["dismissed"]] == [item["key"]] and inbox["resolved"] == []
    client.post("/api/home/attention/resolve", json={
        "item_key": item["key"], "kind": item["kind"], "fingerprint": item["fingerprint"],
    })
    inbox = _attention(client)
    assert inbox["dismissed"] == [] and [i["key"] for i in inbox["resolved"]] == [item["key"]]

    with SessionLocal() as db:
        db.add(Job(conversation_id="conv-resolve-fail", approved_revision_id="rev-2", listing_snapshot={},
                   status="failed", last_error="Photo upload stalled",
                   created_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=5)))
        db.commit()
    shown = [i for i in _attention(client)["needs_attention"] if i["kind"] == "failed_job"]
    assert len(shown) == 1 and shown[0]["detail"] == "Photo upload stalled"

    restored = client.post("/api/home/attention/restore", json={"item_key": item["key"]})
    assert restored.json() == {"ok": True, "restored": True, "item_key": item["key"]}


def test_not_duplicates_stays_resolved_and_other_pairs_still_show():
    from anteroom.models.similar_item import SimilarItemReview
    from anteroom.services import similar_items

    client = TestClient(app)
    with SessionLocal() as db:
        for conv_id in ("dup-a", "dup-b", "dup-c"):
            conv = Conversation(id=conv_id, title="Graphic Band Tee", status="draft",
                                notes=json.dumps({"sku": "TEE-1"}))
            db.add(conv)
            db.flush()
            _add_listing(db, conv, {"title": "Graphic Band Tee", "sku": "TEE-1"})
        db.commit()
    pairs = {i["key"] for i in _attention(client)["needs_attention"] if i["kind"] == "duplicate_listing"}
    assert pairs == {"duplicate:dup-a:dup-b", "duplicate:dup-a:dup-c", "duplicate:dup-b:dup-c"}

    response = client.post("/api/home/attention/resolve", json={
        "item_key": "duplicate:dup-a:dup-b", "kind": "duplicate_listing",
    })
    assert response.status_code == 200, response.text

    # Past the snooze window, and read by a fresh session as after a restart.
    with SessionLocal() as db:
        later = home_dashboard.attention_inbox(db, now=datetime.now(UTC) + timedelta(days=30))
        assert {i["key"] for i in later["needs_attention"] if i["kind"] == "duplicate_listing"} == {
            "duplicate:dup-a:dup-c", "duplicate:dup-b:dup-c",
        }
        assert [i["key"] for i in later["resolved"]] == ["duplicate:dup-a:dup-b"]
        assert later["resolved"][0]["title"] == "Possible duplicate: Graphic Band Tee"
        # Settings → Similar items agrees: the pair is no longer suggested.
        suggested = {(p["first"]["id"], p["second"]["id"]) for p in similar_items.find_similar(db, compute_fingerprints=False)["pairs"]}
        assert ("dup-a", "dup-b") not in suggested

    restored = client.post("/api/home/attention/restore", json={"item_key": "duplicate:dup-a:dup-b"})
    assert restored.json()["restored"] is True
    assert "duplicate:dup-a:dup-b" in {i["key"] for i in _attention(client)["needs_attention"]}
    with SessionLocal() as db:
        assert db.query(SimilarItemReview).count() == 0

    gone = client.post("/api/home/attention/resolve", json={"item_key": "duplicate:dup-a:nope", "kind": "duplicate_listing"})
    assert gone.status_code == 404


def test_not_duplicates_from_a_stale_screen_keeps_a_merge():
    from anteroom.models.similar_item import SimilarItemReview

    client = TestClient(app)
    with SessionLocal() as db:
        for conv_id in ("merged-a", "merged-b"):
            db.add(Conversation(id=conv_id, title="Graphic Band Tee", status="draft"))
        db.add(SimilarItemReview(first_id="merged-a", second_id="merged-b", decision="merged", kept_id="merged-a"))
        db.commit()

    key = "duplicate:merged-a:merged-b"
    refused = client.post("/api/home/attention/resolve", json={"item_key": key, "kind": "duplicate_listing"})
    assert refused.status_code == 409, refused.text
    assert client.post("/api/similar-items/dismiss", json={
        "first_id": "merged-a", "second_id": "merged-b",
    }).status_code == 409
    assert client.post("/api/home/attention/restore", json={"item_key": key}).json()["restored"] is False
    with SessionLocal() as db:
        row = db.query(SimilarItemReview).filter_by(first_id="merged-a", second_id="merged-b").one()
        assert (row.decision, row.kept_id) == ("merged", "merged-a")


def test_resolved_duplicates_do_not_crowd_out_the_pair_limit():
    from anteroom.services import similar_items

    with SessionLocal() as db:
        # Three groups of six identical SKUs give 45 pairs, above the 25 shown.
        for group in ("A", "B", "C"):
            for index in range(6):
                conv = Conversation(id=f"crowd-{group}{index}", title=f"unique{group}{index}", status="draft",
                                    notes=json.dumps({"sku": f"shared-{group}"}))
                db.add(conv)
                db.flush()
                _add_listing(db, conv, {"title": conv.title, "sku": f"shared-{group}"})
        db.commit()
        pairs = similar_items.find_similar(db, compute_fingerprints=False, limit=100)["pairs"]
        keys = [f"duplicate:{p['first']['id']}:{p['second']['id']}" for p in pairs]
        assert len(keys) == 45
        for key in keys[:20]:
            home_dashboard.resolve_attention_item(db, item_key=key, kind="duplicate_listing", fingerprint="")
        inbox = home_dashboard.attention_inbox(db)
    # Every one of the 25 unresolved pairs shows: resolved ones take no slots.
    assert {i["key"] for i in inbox["needs_attention"] if i["kind"] == "duplicate_listing"} == set(keys[20:])
    assert len(inbox["resolved"]) == 20


def test_resolve_migration_keeps_snoozes_and_row_security(engine_at_revision):
    """Upgrade a database at the previous release's revision with a snooze in it."""
    import sqlalchemy as sa
    from alembic import command
    from test_seller_ownership import migration_config

    engine = engine_at_revision("d7e2a9c4b815")
    expires = datetime(2026, 12, 1, 12, 0)
    owner = str(uuid.uuid4())
    with engine.begin() as db:
        db.execute(sa.text("""
            INSERT INTO attention_dismissals (id, user_id, item_key, kind, dismissed_at, expires_at)
            VALUES ('kept', :owner, 'duplicate:a:b', 'duplicate_listing', :now, :expires)
        """), {"owner": owner, "now": datetime(2026, 11, 24, 12, 0), "expires": expires})
    command.upgrade(migration_config(engine), "head")
    with engine.begin() as db:
        kept = db.execute(sa.text(
            "SELECT item_key, expires_at, fingerprint FROM attention_dismissals WHERE id = 'kept'"
        )).one()
        db.execute(sa.text("""
            INSERT INTO attention_dismissals (id, user_id, item_key, kind, dismissed_at, expires_at, fingerprint)
            VALUES ('resolved', :owner, 'failed-job:c:j', 'failed_job', :now, NULL, 'fp')
        """), {"owner": owner, "now": datetime(2026, 11, 24, 12, 0)})
        # The same seller cannot hold two rows for one item.
        with pytest.raises(sa.exc.IntegrityError), db.begin_nested():
            db.execute(sa.text("""
                INSERT INTO attention_dismissals (id, user_id, item_key, kind, dismissed_at)
                VALUES ('again', :owner, 'failed-job:c:j', 'failed_job', :now)
            """), {"owner": owner, "now": datetime(2026, 11, 24, 12, 0)})
        if engine.dialect.name == "postgresql":
            assert db.execute(sa.text(
                "SELECT relrowsecurity FROM pg_class WHERE oid = 'attention_dismissals'::regclass"
            )).scalar_one()
    assert kept.item_key == "duplicate:a:b" and kept.fingerprint is None
    assert str(kept.expires_at).startswith("2026-12-01 12:00")


def _sales_goal_progress(sold: float, *, now_utc: datetime) -> dict:
    from types import SimpleNamespace

    goal = SellerGoal(id="g1", period="monthly", metric="sales", target=1000.0, label=None)
    rows = [SimpleNamespace(sold_at=datetime(2026, 11, 2, tzinfo=UTC), sold_price=sold, stock=0, status="sold", has_cost=False)]
    return home_dashboard.compute_goal_progress(None, goal, rows, now_utc=now_utc, tz=ZoneInfo("UTC"))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("sold", "pace"),
    [(500.0, "on"), (540.0, "on"), (460.0, "on"), (560.0, "ahead"), (440.0, "under"), (1000.0, "achieved")],
)
def test_goal_pace_is_judged_against_the_share_of_the_period_gone(sold, pace):
    # Halfway through November to the minute: the pace line sits at 50%, and
    # within 5 points of it is on pace, as on T3 Code's usage page.
    progress = _sales_goal_progress(sold, now_utc=datetime(2026, 11, 16, tzinfo=UTC))
    assert progress["expected_percent"] == pytest.approx(50.0)
    assert progress["pace"] == pace


def test_goal_pace_line_moves_within_the_day():
    morning = _sales_goal_progress(0.0, now_utc=datetime(2026, 11, 16, 0, 0, tzinfo=UTC))
    evening = _sales_goal_progress(0.0, now_utc=datetime(2026, 11, 16, 18, 0, tzinfo=UTC))
    assert evening["expected_percent"] == pytest.approx(52.5)
    assert evening["expected_percent"] > morning["expected_percent"]

def test_resolved_failed_listing_stays_resolved_after_a_background_save():
    """Resolve hides an alert until what it reports changes (#2030). A price or
    inventory read saved onto the same failed listing changes nothing it reports."""
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-resolve-failed", title="Denim Jacket", status="listed")
        db.add(conv)
        db.flush()
        _add_listing(db, conv, {"title": "Denim Jacket", "price": 40.0, "quantity": 1})
        db.add(MarketplaceListing(conversation_id=conv.id, marketplace="ebay", state="published",
                                  listing_id="998877665544", listing_url="https://www.ebay.com/itm/998877665544",
                                  listed_at=now - timedelta(days=2), error="eBay rejected the last update."))
        db.commit()
    item = next(i for i in _attention(client)["needs_attention"] if i["key"] == "publish-error:conv-resolve-failed:ebay")
    resolved = client.post("/api/home/attention/resolve", json={
        "item_key": item["key"], "kind": item["kind"], "fingerprint": item["fingerprint"],
    })
    assert resolved.status_code == 200, resolved.text
    assert item["key"] not in {i["key"] for i in _attention(client)["needs_attention"]}

    # The inventory check records the live price on that row, as it does on every pass.
    with SessionLocal() as db:
        conv = db.get(Conversation, "conv-resolve-failed")
        MarketplaceListingRepo(db).save(conv.id, "ebay", {"listed_price": 41.0})
        db.commit()

    assert item["key"] not in {i["key"] for i in _attention(client)["needs_attention"]}


def test_resolved_failed_listing_returns_when_a_new_attempt_fails_the_same_way():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-refail", title="Denim Jacket", status="listed")
        db.add(conv)
        db.flush()
        _add_listing(db, conv, {"title": "Denim Jacket", "price": 40.0, "quantity": 1})
        db.add(MarketplaceListing(conversation_id=conv.id, marketplace="ebay", state="failed", job_id="job-first",
                                  listed_at=now - timedelta(days=2), error="eBay rejected the listing."))
        db.commit()
    item = next(i for i in _attention(client)["needs_attention"] if i["key"] == "publish-error:conv-refail:ebay")
    client.post("/api/home/attention/resolve", json={
        "item_key": item["key"], "kind": item["kind"], "fingerprint": item["fingerprint"],
    })
    assert item["key"] not in {i["key"] for i in _attention(client)["needs_attention"]}

    # The seller tries again and it fails with the same message: a new failure.
    with SessionLocal() as db:
        row = db.query(MarketplaceListing).filter_by(conversation_id="conv-refail", marketplace="ebay").one()
        row.job_id = "job-second"
        db.commit()
    assert item["key"] in {i["key"] for i in _attention(client)["needs_attention"]}


def test_failed_marketplace_publishes_all_surface_in_needs_attention_without_job_duplicate():
    """Every failed or unconfirmed marketplace publish surfaces in Needs attention,
    even when a failed Job exists on the same item, without suppressing another
    marketplace's failure or duplicating the same job (#2442)."""
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.ebay_listing_promotion import UNCONFIRMED, WARNING_CODE

    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-multi-fail", title="Vintage Carhartt Jacket", status="active")
        warn_conv = Conversation(id="conv-ebay-warn", title="Wool Sweater", status="active")
        db.add_all([conv, warn_conv])
        db.flush()
        _add_listing(db, conv, {"title": "Vintage Carhartt Jacket", "price": 85.0})
        _add_listing(db, warn_conv, {"title": "Wool Sweater", "price": 45.0})
        # Live on eBay, failed on Mercari (with matching latest failed Job) and unconfirmed on Depop.
        db.add(Job(id="job-mercari-fail", conversation_id=conv.id, approved_revision_id="rev-1",
                   listing_snapshot={}, status="failed", last_error="Mercari rejected brand",
                   created_at=now, updated_at=now))
        db.add_all([
            MarketplaceListing(conversation_id=conv.id, marketplace="ebay", state="published",
                               listing_url="https://www.ebay.com/itm/123", listed_at=now - timedelta(days=1)),
            MarketplaceListing(conversation_id=conv.id, marketplace="mercari", state="not_saved",
                               job_id="job-mercari-fail", error="Mercari rejected brand"),
            MarketplaceListing(conversation_id=conv.id, marketplace="depop", state="unknown",
                               job_id="job-depop-unknown", error=None),
            # Live eBay listing with only a non-blocking promoted-listing warning: not a failure.
            MarketplaceListing(conversation_id=warn_conv.id, marketplace="ebay", state="published",
                               listing_url="https://www.ebay.com/itm/456", listed_at=now - timedelta(days=1),
                               error=UNCONFIRMED, error_code=WARNING_CODE),
        ])
        db.commit()
        summaries = MarketplaceListingRepo(db).summaries([conv.id, warn_conv.id])

    assert summaries[conv.id]["mercari"]["failed"] is True
    assert summaries[conv.id]["depop"]["state"] == "unknown"
    assert summaries[warn_conv.id]["ebay"]["failed"] is False

    items = [item for item in _attention(client)["needs_attention"] if item["kind"] == "failed_job"]
    keys = {item["key"] for item in items}
    assert f"publish-error:{conv.id}:mercari" in keys
    assert f"publish-error:{conv.id}:depop" in keys
    assert f"failed-job:{conv.id}:job-mercari-fail" not in keys
    assert f"publish-error:{warn_conv.id}:ebay" not in keys


def test_failed_promotion_jobs_do_not_surface_as_publish_errors():
    """Poshmark share/bundle jobs are promotions, not listing publishes (#3106)."""
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-promo-fail", title="Simply Irresistible M Y2K Denim", status="active")
        db.add(conv)
        db.flush()
        db.add(Job(conversation_id=conv.id, approved_revision_id="rev-1", listing_snapshot={},
                   status="failed", current_step="native_promote",
                   last_error="Poshmark refused creating the private bundle.",
                   created_at=now, updated_at=now))
        db.add_all([
            MarketplaceListing(conversation_id=conv.id, marketplace="ebay", state="published",
                               listing_id="eb-1", listing_url="https://www.ebay.com/itm/1", listed_at=now),
            MarketplaceListing(conversation_id=conv.id, marketplace="poshmark", state="published",
                               listing_id="65a1b2c3d4e5f6a7b8c9d0e1",
                               listing_url="https://poshmark.com/listing/Denim-65a1b2c3d4e5f6a7b8c9d0e1",
                               listed_at=now),
            MarketplaceListing(conversation_id=conv.id, marketplace="mercari", state="published",
                               listing_id="m12345678901", listing_url="https://www.mercari.com/us/item/m12345678901/",
                               listed_at=now),
            MarketplaceListing(conversation_id=conv.id, marketplace="depop", state="published",
                               listing_id="denim-1", listing_url="https://www.depop.com/products/denim-1/",
                               listed_at=now),
        ])
        db.commit()

    items = [item for item in _attention(client)["needs_attention"] if item["kind"] == "failed_job"]
    assert items == []


def test_failed_listing_job_clears_automatically_when_the_listing_is_live():
    """A corrected publish clears both the listing alert and its latest failed job (#3106)."""
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = Conversation(id="conv-publish-corrected", title="Wild Fable Y2K Baggy Jeans", status="active")
        db.add(conv)
        db.flush()
        job = Job(conversation_id=conv.id, approved_revision_id="rev-1", listing_snapshot={},
                  status="failed", current_step="native_poshmark_publish",
                  last_error="Poshmark did not confirm the listing.", created_at=now, updated_at=now)
        db.add(job)
        db.flush()
        db.add(MarketplaceListing(conversation_id=conv.id, marketplace="poshmark", state="failed",
                                  job_id=job.id, error="Poshmark did not confirm the listing."))
        db.commit()
        conv_id = conv.id
        job_id = job.id

    initial = {item["key"] for item in _attention(client)["needs_attention"] if item["kind"] == "failed_job"}
    assert f"publish-error:{conv_id}:poshmark" in initial

    with SessionLocal() as db:
        row = db.query(MarketplaceListing).filter_by(conversation_id=conv_id, marketplace="poshmark").one()
        row.state = "published"
        row.error = None
        row.error_code = None
        row.listing_id = "65a1b2c3d4e5f6a7b8c9d0e1"
        row.listing_url = "https://poshmark.com/listing/Jeans-65a1b2c3d4e5f6a7b8c9d0e1"
        db.commit()

    later = {item["key"] for item in _attention(client)["needs_attention"] if item["kind"] == "failed_job"}
    assert f"publish-error:{conv_id}:poshmark" not in later
    assert f"failed-job:{conv_id}:{job_id}" not in later


def test_today_summary_matches_analytics_and_does_not_inflate_profit_with_unoffset_shipping():
    # Exact Nov 29 CST scenario: two daytime sales with fees & shipping recorded plus one
    # evening Etsy sale (10:31 PM CST = Nov 30 04:31Z) with buyer shipping ($14.44) and no label/fees yet.
    now_utc = datetime(2026, 11, 30, 5, 46, tzinfo=UTC)
    with SessionLocal() as db:
        entries = [
            ("depop", "ord-depop", "line-depop", datetime(2026, 11, 29, 21, 25, 50),
             {"item_revenue": "11.00", "shipping_credit": "0.00", "refunds": "0.00", "fees": "2.24", "shipping_cost": "0.00", "item_cost": "1.72"}),
            ("poshmark", "ord-posh", "line-posh", datetime(2026, 11, 29, 23, 46, 11),
             {"item_revenue": "10.00", "shipping_credit": "0.00", "refunds": "0.00", "fees": "5.90", "shipping_cost": "0.00", "item_cost": "3.65"}),
            ("etsy", "ord-etsy", "line-etsy", datetime(2026, 11, 30, 4, 31, 55),
             {"item_revenue": "10.50", "shipping_credit": "14.44", "refunds": "0.00", "fees": None, "shipping_cost": None, "item_cost": "1.72"}),
        ]
        for market, order_id, line_id, sold_at, money in entries:
            conv = Conversation(id=f"c-{order_id}", title=f"Item {order_id}", status="sold")
            db.add(conv)
            db.flush()
            _add_listing(db, conv, {"title": conv.title, "price": float(money["item_revenue"]), "cost": float(money["item_cost"])})
            sale = MarketplaceSale(
                conversation_id=conv.id,
                marketplace=market,
                order_id=order_id,
                line_id=line_id,
                listing_id=f"lst-{order_id}",
                quantity=1,
                sold_at=sold_at,
            )
            db.add(sale)
            db.flush()
            sale.financials = {
                "currency": "USD",
                **money,
                "order_basis": sales_ledger.order_basis(sale),
                "source": "marketplace",
            }
        db.commit()

        summary = home_dashboard.home_summary(db, tz_name="America/Chicago", now=now_utc)
        today = summary["today"]
        assert today["date"] == "2026-11-29"
        assert today["units_sold"] == 3
        assert today["revenue"] == pytest.approx(31.50)
        # 7.04 + 0.45 + (10.50 - 1.72) = 16.27 — never 30.71 (+14.44 phantom shipping).
        assert today["profit"] == pytest.approx(16.27)
        assert today["profit_known"] == 3
        assert today["fees_known"] == 2
        assert today["shipping_known"] == 2

        from anteroom.services.inventory_analytics import load_rows
        from anteroom.services.sales_overview import sales_overview

        overview = sales_overview(
            load_rows(db),
            start=date(2026, 11, 29),
            end=date(2026, 11, 29),
            tz_name="America/Chicago",
        )["current"]
        assert overview["count"] == today["units_sold"]
        assert overview["revenue"] == pytest.approx(today["revenue"])
        assert overview["profit"] == pytest.approx(today["profit"])
        assert overview["fees_known"] == today["fees_known"]
        assert overview["shipping_known"] == today["shipping_known"]


def test_auto_relist_failures_surface_deduped_and_clear_on_resolution():
    """#2356: unresolved Auto-Relist failures surface in Needs Attention without duplicates or routine skips."""
    from anteroom.services.auto_relist import PENDING_STAGE_DELETING, UNCONFIRMED_DELETE

    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    t_old = now - timedelta(hours=8)
    t_latest = now - timedelta(hours=1)

    with SessionLocal() as db:
        # 1) Unsupported Depop package size repeated twice -> single alert with latest timestamp & reason.
        c_pkg = Conversation(id="conv-relist-pkg", title="Nike Vintage Windbreaker", status="active")
        # 2) Failed earlier, then succeeded -> cleared (history stays in MarketplaceRelistLog).
        c_ok = Conversation(id="conv-relist-ok", title="Patagonia Fleece Vest", status="active")
        # 3) Unconfirmed delete (Chrome didn't confirm) -> surfaces with clear uncertain phrasing.
        c_unconfirmed = Conversation(id="conv-relist-unconfirmed", title="Carhartt Work Jacket", status="active")
        # 4) Fresh routine in-flight pending run -> MUST NOT surface.
        c_pending = Conversation(id="conv-relist-pending", title="Levi's 501 Jeans", status="active")
        # 5) Routine skip -> MUST NOT surface.
        c_skip = Conversation(id="conv-relist-skip", title="Champion Hoodie", status="active")
        # 6) Down needs relist, NOT manually relisted -> surfaces high priority.
        c_down = Conversation(id="conv-relist-down", title="North Face Shell", status="active")
        # 7) Down needs relist, then manually relisted live with new listing_id -> cleared.
        c_manual = Conversation(id="conv-relist-manual", title="Arc'teryx Pullover", status="active")
        # 8) Down needs relist, then item sold -> cleared.
        c_sold = Conversation(id="conv-relist-sold", title="Vintage Sweatshirt", status="sold")
        db.add_all([c_pkg, c_ok, c_unconfirmed, c_pending, c_skip, c_down, c_manual, c_sold])
        db.flush()
        pkg_id, ok_id, unconfirmed_id = c_pkg.id, c_ok.id, c_unconfirmed.id
        pending_id, skip_id, down_id = c_pending.id, c_skip.id, c_down.id
        manual_id, sold_id = c_manual.id, c_sold.id

        db.add_all([
            MarketplaceListing(conversation_id=c_pkg.id, marketplace="depop", state="published", listing_id="dep-pkg-1", listed_at=now - timedelta(days=40)),
            MarketplaceListing(conversation_id=c_manual.id, marketplace="depop", state="published", listing_id="dep-manual-new", listed_at=now - timedelta(minutes=10)),
            # Repeated preflight failures for c_pkg:
            MarketplaceRelistLog(
                conversation_id=c_pkg.id, marketplace="depop", old_listing_id="dep-pkg-1",
                status="failed", reason="Shipping couldn't be checked because Chrome disconnected.",
                created_at=t_old,
            ),
            MarketplaceRelistLog(
                conversation_id=c_pkg.id, marketplace="depop", old_listing_id="dep-pkg-1",
                status="failed", reason="Depop does not offer the selected package size (Extra Small).",
                created_at=t_latest,
            ),
            MarketplaceRelistLog(
                conversation_id=c_pkg.id, marketplace="depop", old_listing_id="dep-pkg-1",
                status="skipped_rule_disabled", reason="Scheduled attempt skipped.",
                created_at=now - timedelta(minutes=30),
            ),
            # Earlier failure followed by successful relist:
            MarketplaceRelistLog(
                conversation_id=c_ok.id, marketplace="depop", old_listing_id="dep-ok-1",
                status="failed", reason="Depop does not offer the selected package size.",
                created_at=t_old,
            ),
            MarketplaceRelistLog(
                conversation_id=c_ok.id, marketplace="depop", old_listing_id="dep-ok-1", new_listing_id="dep-ok-2",
                status="completed", reason=None,
                created_at=t_latest,
            ),
            # Unconfirmed delist (uncertain marketplace outcome):
            MarketplaceRelistLog(
                conversation_id=c_unconfirmed.id, marketplace="depop", old_listing_id="dep-unc-1",
                status="relist_pending", reason=f"{PENDING_STAGE_DELETING} | {UNCONFIRMED_DELETE} Chrome closed before confirming.",
                created_at=t_latest,
            ),
            # Fresh routine pending run (just started):
            MarketplaceRelistLog(
                conversation_id=c_pending.id, marketplace="depop", old_listing_id="dep-pend-1",
                status="relist_pending", reason=f"{PENDING_STAGE_DELETING} | Delisting old listing before relist.",
                created_at=now - timedelta(seconds=30),
            ),
            # Routine skip:
            MarketplaceRelistLog(
                conversation_id=c_skip.id, marketplace="depop", old_listing_id="dep-skip-1",
                status="skipped_rule_disabled", reason="Skipped because auto-relist was turned off before delisting.",
                created_at=t_latest,
            ),
            # Down, needs relist (unresolved):
            MarketplaceRelistLog(
                conversation_id=c_down.id, marketplace="depop", old_listing_id="dep-down-1",
                status="down_needs_relist", reason="Old listing was delisted, but Depop rejected the replacement.",
                created_at=t_latest,
            ),
            # Down, needs relist (resolved by manual relist):
            MarketplaceRelistLog(
                conversation_id=c_manual.id, marketplace="depop", old_listing_id="dep-manual-old",
                status="down_needs_relist", reason="Old listing was delisted, but Depop rejected the replacement.",
                created_at=t_old,
            ),
            # Down, needs relist (resolved because item sold):
            MarketplaceRelistLog(
                conversation_id=c_sold.id, marketplace="depop", old_listing_id="dep-sold-1",
                status="down_needs_relist", reason="Old listing was delisted, but Depop rejected the replacement.",
                created_at=t_old,
            ),
        ])
        db.commit()

    inbox = _attention(client)
    by_key = {item["key"]: item for item in inbox["needs_attention"]}

    # 1) Unsupported package size surfaces once with latest reason & timestamp, linked to listing:
    pkg_items = [item for item in inbox["needs_attention"] if item["target"].get("conversation_id") == pkg_id]
    assert len(pkg_items) == 1
    pkg = pkg_items[0]
    assert pkg["kind"] == "relist_gap"
    assert pkg["title"] == "Nike Vintage Windbreaker"
    assert "Depop" in pkg["detail"]
    assert "Auto-Relist" in pkg["detail"]
    assert "package size" in pkg["detail"]
    assert pkg["occurred_at"] == t_latest.replace(tzinfo=UTC).isoformat()
    assert pkg["target"]["view"] == "listings"

    # 2) Later success clears alert (history stays intact):
    assert f"auto-relist:{ok_id}:depop" not in by_key

    # 3) Unconfirmed delete surfaces with clear uncertainty wording:
    unc = by_key.get(f"auto-relist:{unconfirmed_id}:depop")
    assert unc is not None
    assert unc["kind"] == "relist_gap"
    assert unc["priority"] == "high"
    assert "not confirmed" in unc["detail"].lower() or "did not confirm" in unc["detail"].lower()
    assert "Depop" in unc["detail"]

    # 4 & 5) Fresh pending run and routine skips do NOT surface:
    assert f"auto-relist:{pending_id}:depop" not in by_key
    assert f"auto-relist:{skip_id}:depop" not in by_key

    # 6) Unresolved down_needs_relist surfaces high priority:
    down = by_key.get(f"auto-relist:{down_id}:depop")
    assert down is not None
    assert down["kind"] == "relist_gap"
    assert down["priority"] == "high"
    assert "down" in down["detail"].lower()
    assert down["target"]["view"] == "listings"
    assert down["target"]["conversation_id"] == down_id

    # 7 & 8) Manual relist and sold items auto-clear:
    assert f"auto-relist:{manual_id}:depop" not in by_key
    assert f"auto-relist:{sold_id}:depop" not in by_key


def test_failed_automation_run_surfaces_and_clears_after_later_success():
    """#2356: terminal AutomationRun failures surface in Needs Attention and clear once a later run succeeds."""
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)

    with SessionLocal() as db:
        auto_failed = Automation(
            id="auto-run-fail", name="Weekend Depop price drop", status="active",
            timezone="UTC", schedule={"kind": "daily", "time": "09:00"},
            filters={}, actions=[{"type": "drop_price", "percent": 10}], marketplaces=["depop"],
        )
        auto_recovered = Automation(
            id="auto-run-ok", name="Poshmark stale refresh", status="active",
            timezone="UTC", schedule={"kind": "daily", "time": "09:00"},
            filters={}, actions=[{"type": "relist"}], marketplaces=["poshmark"],
        )
        auto_waiting = Automation(
            id="auto-run-wait", name="eBay markdown", status="active",
            timezone="UTC", schedule={"kind": "daily", "time": "09:00"},
            filters={}, actions=[{"type": "drop_price", "percent": 5}], marketplaces=["ebay"],
        )
        db.add_all([auto_failed, auto_recovered, auto_waiting])
        db.flush()
        failed_id, recovered_id, waiting_id = auto_failed.id, auto_recovered.id, auto_waiting.id
        db.add_all([
            AutomationRun(
                automation_id=auto_failed.id, scheduled_for=now - timedelta(hours=2),
                origin="schedule", status="failed", dry_run=False, attempt_count=3,
                next_attempt_at=now - timedelta(hours=1, minutes=5),
                finished_at=now - timedelta(hours=1),
                error="Depop automation stopped: Chrome was disconnected for all retries.",
            ),
            AutomationRun(
                automation_id=auto_recovered.id, scheduled_for=now - timedelta(days=1),
                origin="schedule", status="failed", dry_run=False, attempt_count=3,
                finished_at=now - timedelta(days=1), error="Temporary timeout",
            ),
            AutomationRun(
                automation_id=auto_recovered.id, scheduled_for=now - timedelta(hours=2),
                origin="schedule", status="completed", dry_run=False, attempt_count=1,
                finished_at=now - timedelta(hours=2),
            ),
            AutomationRun(
                automation_id=auto_waiting.id, scheduled_for=now - timedelta(minutes=10),
                origin="schedule", status="waiting", dry_run=False, attempt_count=1,
                next_attempt_at=now + timedelta(minutes=10),
                error="Another marketplace job is running.",
            ),
        ])
        db.commit()

    by_key = {item["key"]: item for item in _attention(client)["needs_attention"]}
    failed = by_key.get(f"automation-run:{failed_id}")
    assert failed is not None
    assert failed["title"] == "Weekend Depop price drop"
    assert "Depop" in failed["detail"]
    assert "Chrome was disconnected" in failed["detail"]
    assert failed["target"]["view"] == "automations"
    assert f"automation-run:{recovered_id}" not in by_key
    assert f"automation-run:{waiting_id}" not in by_key


def _seed_unsent_edit(db, conv_id, sent_id, current_id, listing_id, url):
    sent = ListingRevision(
        id=sent_id, conversation_id=conv_id,
        listing_json={"title": "Wool Sweater", "price": 30.0}, source="user_form",
    )
    current = ListingRevision(
        id=current_id, conversation_id=conv_id,
        listing_json={"title": "Merino Wool Sweater", "price": 30.0}, source="user_form",
    )
    db.add_all([sent, current])
    db.flush()
    db.add(Listing(conversation_id=conv_id, current_revision_id=current.id))
    db.add(MarketplaceListing(
        conversation_id=conv_id, marketplace="ebay", state="published",
        listing_id=listing_id, listing_url=url, revision_id=sent.id,
    ))


def test_needs_attention_ignores_non_marketplace_and_other_marketplace_edits():
    """Needs Attention only flags unsent_edits when a live marketplace actually has changed fields."""
    client = TestClient(app)
    with SessionLocal() as db:
        # 1) Live on eBay + Poshmark, then later published to Depop with Depop specifics,
        #    private bookkeeping (labels/cost), and seller_fields changes.
        c_noop = Conversation(id="conv-noop-unsent", title="Camp Shirt", status="active")
        # 2) Live on eBay, with a real title change that has not been sent to eBay.
        c_real = Conversation(id="conv-real-unsent", title="Wool Sweater", status="active")
        db.add_all([c_noop, c_real])
        db.flush()

        base = {
            "title": "Camp Shirt",
            "price": 24.0,
            "ebay_specifics": {"Material": "Cotton"},
            "poshmark_specifics": {"colors": ["Gray"]},
        }
        rev_sent = ListingRevision(id="rev-noop-1", conversation_id=c_noop.id, listing_json=base, source="user_form")
        rev_later = ListingRevision(
            id="rev-noop-2",
            conversation_id=c_noop.id,
            listing_json={
                **base,
                "labels": ["A17"],
                "cost": 4.5,
                "seller_fields": ["depop_specifics.age", "mercari_specifics.shippingPayerId"],
                "depop_specifics": {"age": ["Modern"], "source": ["Preloved"]},
                "direct_category_ids": {"depop": "menswear_shirts"},
            },
            source="user_form",
        )
        db.add_all([rev_sent, rev_later])
        db.flush()
        db.add(Listing(conversation_id=c_noop.id, current_revision_id=rev_later.id))
        db.add_all([
            MarketplaceListing(
                conversation_id=c_noop.id, marketplace="ebay", state="published",
                listing_id="ebay-noop", listing_url="https://www.ebay.com/itm/111", revision_id=rev_sent.id,
            ),
            MarketplaceListing(
                conversation_id=c_noop.id, marketplace="poshmark", state="published",
                listing_id="posh-noop", listing_url="https://poshmark.com/listing/111", revision_id=rev_sent.id,
            ),
            MarketplaceListing(
                conversation_id=c_noop.id, marketplace="depop", state="published",
                listing_id="depop-noop", listing_url="https://www.depop.com/products/111/", revision_id=rev_later.id,
            ),
        ])

        _seed_unsent_edit(db, c_real.id, "rev-real-1", "rev-real-2", "ebay-real", "https://www.ebay.com/itm/222")
        db.commit()

    by_key = {item["key"]: item for item in _attention(client)["needs_attention"]}
    assert "unsent:conv-noop-unsent" not in by_key
    assert "unsent:conv-real-unsent" in by_key


def test_attention_hidden_kinds_filters_inbox_and_restores_when_reenabled():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        c_unsent = Conversation(id="conv-pref-unsent", title="Wool Sweater", status="listed")
        c_failed = Conversation(id="conv-pref-failed", title="Denim Jacket", status="listed")
        db.add_all([c_unsent, c_failed])
        db.flush()

        _seed_unsent_edit(db, c_unsent.id, "rev-pref-1", "rev-pref-2", "ebay-pref-1", "https://www.ebay.com/itm/333")

        _add_listing(db, c_failed, {"title": "Denim Jacket", "price": 45.0, "quantity": 1})
        db.add(MarketplaceListing(
            conversation_id=c_failed.id, marketplace="ebay", state="failed",
            listed_at=now - timedelta(days=1), error="eBay rejected the listing.",
        ))
        db.commit()

    initial = _attention(client)
    assert initial["hidden_kinds"] == []
    assert {item["kind"] for item in initial["needs_attention"]} >= {"unsent_edits", "failed_job"}

    updated = client.put("/api/home/attention/preferences", json={"hidden_kinds": ["unsent_edits"]})
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["hidden_kinds"] == ["unsent_edits"]
    assert body["inbox"]["hidden_kinds"] == ["unsent_edits"]
    assert "unsent_edits" not in {item["kind"] for item in body["inbox"]["needs_attention"]}
    assert "failed_job" in {item["kind"] for item in body["inbox"]["needs_attention"]}
    assert "unsent_edits" not in body["inbox"]["counts"]["by_kind"]

    # Persists on both /api/home and /api/home/attention.
    home_data = client.get("/api/home?timezone=UTC").json()
    assert home_data["hidden_kinds"] == ["unsent_edits"]
    assert "unsent_edits" not in {item["kind"] for item in home_data["needs_attention"]}
    assert _attention(client)["hidden_kinds"] == ["unsent_edits"]

    # Snoozed items of a hidden kind are also hidden, and come back intact when re-enabled.
    failed_item = next(i for i in body["inbox"]["needs_attention"] if i["kind"] == "failed_job")
    assert client.post("/api/home/attention/dismiss", json={
        "item_key": failed_item["key"], "kind": failed_item["kind"],
    }).status_code == 200
    hide_both = client.put("/api/home/attention/preferences", json={"hidden_kinds": ["unsent_edits", "failed_job"]})
    assert hide_both.status_code == 200, hide_both.text
    assert hide_both.json()["inbox"]["dismissed"] == []

    restored = client.put("/api/home/attention/preferences", json={"hidden_kinds": []})
    assert restored.status_code == 200, restored.text
    inbox = restored.json()["inbox"]
    assert inbox["hidden_kinds"] == []
    assert "unsent_edits" in {item["kind"] for item in inbox["needs_attention"]}
    assert failed_item["key"] in {item["key"] for item in inbox["dismissed"]}


def test_attention_hidden_kinds_rejects_unknown_kind():
    client = TestClient(app)
    res = client.put("/api/home/attention/preferences", json={"hidden_kinds": ["not_a_kind"]})
    assert res.status_code == 422


def _capture_sql(fn):
    """Run ``fn()`` and return ``(result, sql_statements)``."""
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return result, statements


def test_home_summary_and_attention_inbox_avoid_redundant_table_scans():
    """home_summary and attention_inbox reuse preloaded scans instead of rescanning core tables."""
    from anteroom.models.similar_item import SimilarItemReview

    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        c1 = Conversation(id="conv-rt-1", title="Denim Jacket", status="active")
        c2 = Conversation(id="conv-rt-2", title="Wool Coat", status="active")
        db.add_all([c1, c2])
        db.flush()
        rev1 = _add_listing(db, c1, {"title": "Denim Jacket", "price": 60.0, "cost": 15.0})
        rev2 = _add_listing(db, c2, {"title": "Wool Coat", "price": 95.0, "cost": 25.0})
        db.add_all([
            MarketplaceListing(
                conversation_id=c1.id, marketplace="ebay", state="published",
                listing_id="eb-rt-1", revision_id=rev1, listed_price=60.0, listed_at=now,
            ),
            MarketplaceListing(
                conversation_id=c2.id, marketplace="poshmark", state="published",
                listing_id="pm-rt-2", revision_id=rev2, listed_price=95.0, listed_at=now - timedelta(days=5),
            ),
            CloudMarketplaceSession(
                marketplace="poshmark", state="connected", expires_at=now + timedelta(hours=6),
            ),
            SimilarItemReview(first_id=c1.id, second_id=c2.id, decision="dismissed"),
            SellerGoal(period="monthly", metric="listings", target=20),
        ])
        db.commit()

    try:
        with SessionLocal() as db:
            summary, home_sql = _capture_sql(
                lambda: home_dashboard.home_summary(db, tz_name="UTC", now=now.replace(tzinfo=UTC))
            )
            inbox, attention_sql = _capture_sql(
                lambda: home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))
            )

        assert summary["today"]["units_listed"] >= 1
        assert len(inbox["resolved"]) == 1

        home_lower = [s.lower() for s in home_sql]
        attn_lower = [s.lower() for s in attention_sql]

        # home_summary avoids rescanning conversations (1 in analytics_inputs + 1 in still_listed),
        # avoids the separate drafts-created count query, and reuses marketplace_listings & cloud sessions.
        assert sum("from conversations" in s for s in home_lower) == 2
        assert not any("count(conversations.id)" in s for s in home_lower)
        assert sum("from marketplace_listings" in s for s in home_lower) <= 2
        assert sum("from cloud_marketplace_sessions" in s for s in home_lower) == 1
        assert len(home_sql) <= 32, f"Expected <= 32 SQL statements for home_summary, got {len(home_sql)}"

        # attention_inbox scans conversations once (reused for _resolved_duplicates and failed_latest_jobs),
        # reuses marketplace_listings for sale-check statuses, and reuses cloud_marketplace_sessions.
        assert sum("from conversations" in s for s in attn_lower) == 1
        assert sum("from marketplace_listings" in s for s in attn_lower) <= 2
        assert sum("from cloud_marketplace_sessions" in s for s in attn_lower) == 1
        assert len(attention_sql) <= 29, f"Expected <= 29 SQL statements for attention_inbox, got {len(attention_sql)}"
    finally:
        with SessionLocal() as db:
            db.query(SimilarItemReview).delete()
            db.commit()


def test_hidden_kinds_preserves_covered_failed_jobs_and_skips_duplicates(monkeypatch):
    """Hiding failed_job still suppresses duplicate relist_gap alerts; hiding duplicate_listing skips duplicate scans."""
    from anteroom.models.similar_item import SimilarItemReview
    from anteroom.services import similar_items

    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)

    with SessionLocal() as db:
        c_covered = Conversation(id="conv-hid-covered", title="Covered Sweater", status="active")
        c_uncovered = Conversation(id="conv-hid-uncovered", title="Uncovered Jacket", status="active")
        db.add_all([c_covered, c_uncovered])
        db.flush()
        _add_listing(db, c_covered, {"title": "Covered Sweater", "price": 40.0})
        _add_listing(db, c_uncovered, {"title": "Uncovered Jacket", "price": 55.0})
        db.add_all([
            Job(
                id="job-hid-covered", conversation_id=c_covered.id, approved_revision_id="rev-1",
                listing_snapshot={}, status="failed", current_step="native_depop_list",
                last_error="Depop rejected replacement.", created_at=now - timedelta(minutes=5),
                updated_at=now - timedelta(minutes=5),
            ),
            MarketplaceListing(
                conversation_id=c_covered.id, marketplace="depop", state="failed",
                job_id="job-hid-covered", error="Depop rejected replacement.",
                updated_at=now - timedelta(minutes=5),
            ),
            MarketplaceRelistLog(
                conversation_id=c_covered.id, marketplace="depop", native_job_id="job-hid-covered",
                old_listing_id="dep-cov-1", status="failed",
                reason="Depop rejected replacement.", created_at=now - timedelta(minutes=5),
            ),
            MarketplaceListing(
                conversation_id=c_uncovered.id, marketplace="depop", state="published",
                listing_id="dep-uncov-1", listed_at=now - timedelta(days=35),
            ),
            MarketplaceRelistLog(
                conversation_id=c_uncovered.id, marketplace="depop", old_listing_id="dep-uncov-1",
                status="failed", reason="Depop requires package size.", created_at=now - timedelta(minutes=5),
            ),
            SimilarItemReview(first_id=c_covered.id, second_id=c_uncovered.id, decision="dismissed"),
        ])
        db.commit()

    try:
        # 1) Hide failed_job while keeping relist_gap visible: covered relist failure stays suppressed,
        #    uncovered relist failure still surfaces.
        res = client.put("/api/home/attention/preferences", json={"hidden_kinds": ["failed_job"]})
        assert res.status_code == 200, res.text
        inbox = res.json()["inbox"]
        keys = {item["key"] for item in inbox["needs_attention"]}
        assert "failed_job" not in {item["kind"] for item in inbox["needs_attention"]}
        assert "auto-relist:conv-hid-covered:depop" not in keys
        assert "auto-relist:conv-hid-uncovered:depop" in keys

        # 2) Hide duplicate_listing: skips both SimilarItemReview queries and similar_items.find_similar.
        res = client.put("/api/home/attention/preferences", json={"hidden_kinds": ["duplicate_listing"]})
        assert res.status_code == 200, res.text

        def _fail_if_called(*_args, **_kwargs):
            raise AssertionError("similar_items.find_similar should be skipped when duplicate_listing is hidden")

        monkeypatch.setattr(similar_items, "find_similar", _fail_if_called)
        with SessionLocal() as db:
            inbox_no_dups, sql_no_dups = _capture_sql(
                lambda: home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))
            )
        assert not any("similar_item_reviews" in s.lower() for s in sql_no_dups)
        assert "duplicate_listing" not in {item["kind"] for item in inbox_no_dups["needs_attention"]}
        assert inbox_no_dups["resolved"] == []
    finally:
        client.put("/api/home/attention/preferences", json={"hidden_kinds": []})
        with SessionLocal() as db:
            db.query(SimilarItemReview).delete()
            db.commit()


def test_cloud_session_reuse_and_failed_latest_jobs_note_reuse_parity(monkeypatch):
    """Sale-check connection status reuses CloudMarketplaceSession and failed_latest_jobs reuses preloaded notes."""
    from anteroom.services import cloud_sessions
    from anteroom.services.marketplace_delist import DELIST_INCOMPLETE

    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        # 1) Live Poshmark listing with an active cloud session and no recent sale check -> stale sale check
        c_live = Conversation(id="conv-cloud-live", title="Linen Shirt", status="active")
        # 2) Failed native_delist job resolved via marketplaceMarks.ebay.state == "sold"
        c_resolved = Conversation(
            id="conv-delist-res",
            title="Resolved Delist Item",
            status="sold",
            notes=json.dumps({
                "marketplaceDelists": {"ebay": {"state": "failed"}},
                "marketplaceMarks": {"ebay": {"state": "sold"}},
            }),
        )
        # 3) Failed native_delist job still unresolved
        c_unresolved = Conversation(
            id="conv-delist-open",
            title="Unresolved Delist Item",
            status="sold",
            notes=json.dumps({
                "marketplaceDelists": {"ebay": {"state": "failed"}},
            }),
        )
        db.add_all([c_live, c_resolved, c_unresolved])
        db.flush()
        rev_live = _add_listing(db, c_live, {"title": "Linen Shirt", "price": 38.0})
        db.add_all([
            MarketplaceListing(
                conversation_id=c_live.id, marketplace="poshmark", state="published",
                listing_id="pm-cloud-1", revision_id=rev_live,
                listed_at=now - timedelta(days=10), created_at=now - timedelta(days=10),
            ),
            CloudMarketplaceSession(
                marketplace="poshmark", state="connected", expires_at=now + timedelta(hours=6),
            ),
            Job(
                id="job-delist-res", conversation_id=c_resolved.id, approved_revision_id="rev-r",
                listing_snapshot={}, status="failed", current_step="native_delist",
                last_error=DELIST_INCOMPLETE, created_at=now - timedelta(minutes=10),
                updated_at=now - timedelta(minutes=10),
            ),
            Job(
                id="job-delist-open", conversation_id=c_unresolved.id, approved_revision_id="rev-o",
                listing_snapshot={}, status="failed", current_step="native_delist",
                last_error=DELIST_INCOMPLETE, created_at=now - timedelta(minutes=10),
                updated_at=now - timedelta(minutes=10),
            ),
        ])
        db.commit()

    monkeypatch.setattr(cloud_sessions, "is_cloud_enabled", lambda market: str(market).lower() == "poshmark")
    monkeypatch.setattr(
        cloud_sessions,
        "has_active_session",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should reuse active_cloud_markets")),
    )

    with SessionLocal() as db:
        inbox, statements = _capture_sql(
            lambda: home_dashboard.attention_inbox(db, now=now.replace(tzinfo=UTC))
        )

    by_key = {item["key"]: item for item in inbox["needs_attention"]}

    # Active cloud session was reused without calling has_active_session or requerying cloud_marketplace_sessions.
    stale = by_key.get("sale-check:poshmark")
    assert stale is not None
    assert "checks are failing" in stale["detail"]
    assert sum("from cloud_marketplace_sessions" in s.lower() for s in statements) == 1

    # failed_latest_jobs reused preloaded notes for _delist_resolved parity without joining conversations.
    assert "failed-job:conv-delist-res:job-delist-res" not in by_key
    assert "failed-job:conv-delist-open:job-delist-open" in by_key
    job_queries = [s.lower() for s in statements if "from jobs" in s.lower()]
    assert job_queries
    assert all("join conversations" not in s for s in job_queries)


def test_batch_attention_mutations_o1_queries_and_single_commit():
    """MCP dismiss/resolve/restore stay O(1) SQL queries and 1 commit across 5 vs 25 keys."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session as OrmSession

    from anteroom.database import engine
    from anteroom.models.similar_item import SimilarItemReview
    from anteroom.services import mcp_http

    def _run_batch(n_regular: int, n_dup: int) -> dict[str, tuple[int, int, int]]:
        with SessionLocal() as db:
            for model in (SimilarItemReview, AttentionDismissal, Job, Listing, ListingRevision, Conversation):
                db.query(model).delete()
            db.commit()

            now = datetime.now(UTC).replace(tzinfo=None)
            reg_keys: list[str] = []
            for i in range(n_regular):
                cid = f"batch-reg-{i}"
                conv = Conversation(id=cid, title=f"Item {i}", status="draft")
                db.add(conv)
                db.flush()
                rev_id = _add_listing(db, conv, {"title": f"Item {i}"})
                job = Job(
                    conversation_id=cid,
                    approved_revision_id=rev_id,
                    listing_snapshot={"title": f"Item {i}"},
                    status="failed",
                    created_at=now,
                )
                db.add(job)
                db.flush()
                reg_keys.append(f"failed-job:{cid}:{job.id}")

            dup_keys: list[str] = []
            for i in range(n_dup):
                a, b = f"batch-dup-{i:02d}-a", f"batch-dup-{i:02d}-b"
                title = f"Vintage Cashmere Sweater {i:02d} Blue Medium"
                for cid in (a, b):
                    conv = Conversation(id=cid, title=title, status="active")
                    db.add(conv)
                    db.flush()
                    _add_listing(db, conv, {
                        "title": title, "brand": f"Brand{i}", "category_path": "Tops", "size": "M", "price": 40.0,
                    })
                dup_keys.append(f"duplicate:{a}:{b}")
            db.commit()

            all_items = home_dashboard.attention_items(db)
            all_keys = [k for k in reg_keys + dup_keys if k in all_items]
            assert len(all_keys) == n_regular + n_dup

            def _measure(fn):
                sql_count = 0
                commit_count = 0

                def _on_sql(_conn, _cursor, _stmt, _params, _ctx, _execmany):
                    nonlocal sql_count
                    sql_count += 1

                def _on_commit(_session):
                    nonlocal commit_count
                    commit_count += 1

                event.listen(engine, "before_cursor_execute", _on_sql)
                event.listen(OrmSession, "after_commit", _on_commit)
                try:
                    result = fn()
                finally:
                    event.remove(engine, "before_cursor_execute", _on_sql)
                    event.remove(OrmSession, "after_commit", _on_commit)
                return result, sql_count, commit_count

            dismiss_res, dismiss_sql, dismiss_commits = _measure(
                lambda: mcp_http._tool_dismiss_attention_items(db, {"item_keys": all_keys})
            )
            assert len(dismiss_res["dismissed"]) == len(all_keys)
            assert dismiss_res["not_found"] == []

            restore1_res, restore1_sql, restore1_commits = _measure(
                lambda: mcp_http._tool_restore_attention_items(db, {"item_keys": all_keys})
            )
            assert len(restore1_res["restored"]) == len(all_keys)
            assert restore1_res["not_hidden"] == []

            resolve_res, resolve_sql, resolve_commits = _measure(
                lambda: mcp_http._tool_resolve_attention_items(db, {"item_keys": all_keys})
            )
            assert len(resolve_res["resolved"]) == len(all_keys)
            assert resolve_res["not_found"] == []

            restore2_res, restore2_sql, restore2_commits = _measure(
                lambda: mcp_http._tool_restore_attention_items(db, {"item_keys": all_keys})
            )
            assert len(restore2_res["restored"]) == len(all_keys)
            assert restore2_res["not_hidden"] == []

            # No-op restore must not commit.
            noop_res, _noop_sql, noop_commits = _measure(
                lambda: mcp_http._tool_restore_attention_items(db, {"item_keys": all_keys})
            )
            assert noop_res["restored"] == []
            assert len(noop_res["not_hidden"]) == len(all_keys)
            assert noop_commits == 0

            return {
                "dismiss": (len(all_keys), dismiss_sql, dismiss_commits),
                "restore_after_dismiss": (len(all_keys), restore1_sql, restore1_commits),
                "resolve": (len(all_keys), resolve_sql, resolve_commits),
                "restore_after_resolve": (len(all_keys), restore2_sql, restore2_commits),
            }

    small = _run_batch(3, 2)
    large = _run_batch(15, 10)
    for op in ("dismiss", "restore_after_dismiss", "resolve", "restore_after_resolve"):
        _, small_sql, small_commits = small[op]
        _, large_sql, large_commits = large[op]
        assert small_commits == 1, f"{op} small commits={small_commits}"
        assert large_commits == 1, f"{op} large commits={large_commits}"
        assert large_sql == small_sql, f"{op} SQL scaled with batch size: 5->{small_sql}, 25->{large_sql}"


def test_batch_attention_mutations_edge_cases():
    """Verify deduplication, statement.excluded kind updates, merged/missing dup routing, and reversed-pair restore."""
    from anteroom.models.similar_item import SimilarItemReview

    with SessionLocal() as db:
        for cid in ("edge-a", "edge-b", "edge-m1", "edge-m2"):
            db.add(Conversation(id=cid, title=cid, status="active"))
        db.flush()
        db.add(SimilarItemReview(first_id="edge-m1", second_id="edge-m2", decision="merged", kept_id="edge-m1"))
        db.commit()

        # 1. dismiss_attention_items deduplicates cleaned keys and preserves distinct kinds via excluded.
        first_dismiss = home_dashboard.dismiss_attention_items(db, [
            ("k-one", "failed_job"),
            (" k-one ", "unsent_edits"),
            ("k-two", "relist_gap"),
            ("duplicate:edge-a:edge-b", "duplicate_listing"),
        ])
        assert [row["item_key"] for row in first_dismiss] == ["k-one", "k-two", "duplicate:edge-a:edge-b"]
        stored = {row.item_key: row.kind for row in db.query(AttentionDismissal).all()}
        assert stored == {
            "k-one": "unsent_edits",
            "k-two": "relist_gap",
            "duplicate:edge-a:edge-b": "duplicate_listing",
        }
        # Upsert existing rows with different kinds in a single call.
        home_dashboard.dismiss_attention_items(db, [
            ("k-one", "still_listed"),
            ("k-two", "expired_session"),
        ])
        stored = {row.item_key: row.kind for row in db.query(AttentionDismissal).all()}
        assert stored["k-one"] == "still_listed"
        assert stored["k-two"] == "expired_session"

        # 2. resolve_attention_items handles mixed regular + valid/reversed/missing/merged duplicate pairs.
        resolved, not_found = home_dashboard.resolve_attention_items(db, [
            ("duplicate:edge-a:missing-conv", "duplicate_listing", ""),
            ("k-one", "failed_job", "fp-1"),
            ("duplicate:edge-m1:edge-m2", "duplicate_listing", ""),
            ("duplicate:edge-a:edge-b", "duplicate_listing", ""),
            ("duplicate:edge-b:edge-a", "duplicate_listing", ""),
            ("k-one", "unsent_edits", "fp-1-new"),
            ("k-two", "relist_gap", "fp-2"),
        ])
        assert [row["item_key"] for row in resolved] == [
            "k-one",
            "duplicate:edge-a:edge-b",
            "duplicate:edge-b:edge-a",
            "k-two",
        ]
        assert not_found == [
            "duplicate:edge-a:missing-conv",
            "duplicate:edge-m1:edge-m2",
        ]
        # Snooze on duplicate:edge-a:edge-b was cleared; regular rows updated with latest fingerprint/kind.
        dismissals = {row.item_key: row for row in db.query(AttentionDismissal).all()}
        assert "duplicate:edge-a:edge-b" not in dismissals
        assert dismissals["k-one"].fingerprint == "fp-1-new"
        assert dismissals["k-one"].kind == "unsent_edits"
        assert dismissals["k-two"].fingerprint == "fp-2"
        # Merged review was untouched; valid duplicate pair was saved once.
        reviews = {(r.first_id, r.second_id): (r.decision, r.kept_id) for r in db.query(SimilarItemReview).all()}
        assert reviews[("edge-m1", "edge-m2")] == ("merged", "edge-m1")
        assert reviews[("edge-a", "edge-b")] == ("dismissed", None)

        # Invalid fingerprint still raises ValueError.
        with pytest.raises(ValueError, match="fingerprint"):
            home_dashboard.resolve_attention_items(db, [("k-bad", "failed_job", "")])

        # 3. restore_attention_items consumes reversed duplicate pairs once (parity with sequential calls).
        restored, not_hidden = home_dashboard.restore_attention_items(db, [
            "duplicate:edge-a:edge-b",
            "duplicate:edge-b:edge-a",
            "duplicate:edge-m1:edge-m2",
            "k-one",
            "k-one",
        ])
        assert restored == ["duplicate:edge-a:edge-b", "k-one"]
        assert not_hidden == ["duplicate:edge-b:edge-a", "duplicate:edge-m1:edge-m2", "k-one"]
        # Merged review still intact after restore attempt.
        merged = db.query(SimilarItemReview).filter_by(first_id="edge-m1", second_id="edge-m2").one()
        assert (merged.decision, merged.kept_id) == ("merged", "edge-m1")


def test_attention_inbox_scoped_kinds_matches_unscoped_parity_and_skips_full_scans():
    """Scoped attention_inbox(kinds=...) matches unscoped output, respects hidden_kinds
    and dismissals, handles relist_gap/failed_job dedup, and skips full-table scans."""
    now = datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
    now_naive = now.replace(tzinfo=None)
    push_kinds = {
        "still_listed",
        "expired_session",
        "relist_gap",
        "failed_job",
        "pending_approval",
        "return_review",
    }

    with SessionLocal() as db:
        c_pub_err = Conversation(id="conv-pub-err", title="Publish Err Coat", status="active")
        c_job_fail = Conversation(id="conv-job-fail", title="Failed Job Boots", status="active")
        c_job_recovered = Conversation(id="conv-job-ok", title="Recovered Jeans", status="active")
        c_relist_covered = Conversation(id="conv-relist-cov", title="Relist Covered Dress", status="active")
        c_relist_open = Conversation(id="conv-relist-open", title="Relist Open Shirt", status="active")
        c_return = Conversation(id="conv-return", title="Returned Scarf", status="sold")
        c_unsent = Conversation(id="conv-unsent", title="Unsent Edits Hat", status="active")
        db.add_all([
            c_pub_err, c_job_fail, c_job_recovered, c_relist_covered,
            c_relist_open, c_return, c_unsent,
        ])
        db.flush()

        rev_old = _add_listing(db, c_unsent, {"title": "Unsent Edits Hat", "price": 30.0}, rev_id="rev-u-old")
        rev_new = "rev-u-new"
        db.add(ListingRevision(
            id=rev_new, conversation_id=c_unsent.id,
            listing_json={"title": "Unsent Edits Hat", "price": 25.0}, source="test",
        ))
        db.flush()
        db.query(Listing).filter(Listing.conversation_id == c_unsent.id).update({"current_revision_id": rev_new})

        db.add(Automation(
            id="auto-1", name="Test Auto", prompt="test", status="active",
            schedule={"kind": "interval"}, filters={}, actions=[{"kind": "relist"}], marketplaces=["ebay"],
        ))
        db.flush()
        db.add_all([
            CloudMarketplaceSession(
                marketplace="poshmark", state="expired",
                expires_at=now_naive - timedelta(hours=2), updated_at=now_naive - timedelta(hours=1),
            ),
            MarketplaceListing(
                conversation_id=c_pub_err.id, marketplace="ebay", state="failed",
                error="Missing size", job_id="job-pub-err", updated_at=now_naive - timedelta(minutes=20),
            ),
            Job(
                id="job-fail-1", conversation_id=c_job_fail.id, approved_revision_id="rev-jf",
                listing_snapshot={}, status="failed", current_step="native_poshmark_list",
                last_error="Poshmark timeout", created_at=now_naive - timedelta(minutes=15),
                updated_at=now_naive - timedelta(minutes=15),
            ),
            # Recovered job: latest job failed on ebay, but ebay listing is now live and healthy
            MarketplaceListing(
                conversation_id=c_job_recovered.id, marketplace="ebay", state="published",
                listing_id="eb-ok-1", updated_at=now_naive - timedelta(minutes=5),
            ),
            Job(
                id="job-recovered-1", conversation_id=c_job_recovered.id, approved_revision_id="rev-jr",
                listing_snapshot={}, status="failed", current_step="native_ebay_list",
                last_error="Transient error", created_at=now_naive - timedelta(minutes=10),
                updated_at=now_naive - timedelta(minutes=10),
            ),
            # Relist log whose native_job_id is covered by a failed latest job
            Job(
                id="job-relist-cov", conversation_id=c_relist_covered.id, approved_revision_id="rev-rc",
                listing_snapshot={}, status="failed", current_step="native_depop_list",
                last_error="Depop rejected", created_at=now_naive - timedelta(minutes=12),
                updated_at=now_naive - timedelta(minutes=12),
            ),
            MarketplaceRelistLog(
                conversation_id=c_relist_covered.id, marketplace="depop",
                native_job_id="job-relist-cov", status="down_needs_relist",
                reason="Listing down", created_at=now_naive - timedelta(minutes=11),
            ),
            # Relist log NOT covered by any failed job
            MarketplaceRelistLog(
                conversation_id=c_relist_open.id, marketplace="poshmark",
                native_job_id=None, status="down_needs_relist",
                reason="Delete succeeded, publish failed", created_at=now_naive - timedelta(minutes=9),
            ),
            AutomationApproval(
                id="appr-1", automation_id="auto-1", conversation_id=c_pub_err.id,
                action="relist", marketplaces=["ebay"], status="pending",
                title="Relist approval", created_at=now_naive - timedelta(minutes=8),
            ),
            MarketplaceSale(
                id="sale-ret-1", marketplace="ebay", order_id="ord-ret-1", line_id="line-ret-1",
                source="marketplace", conversation_id=c_return.id, order_status="refunded",
                received_at=now_naive - timedelta(minutes=7),
            ),
            # Unsent edit (non-push kind)
            MarketplaceListing(
                conversation_id=c_unsent.id, marketplace="ebay", state="published",
                listing_id="eb-unsent-1", revision_id=rev_old,
                updated_at=now_naive - timedelta(minutes=30),
            ),
        ])
        db.commit()

    with SessionLocal() as db:
        full_inbox = home_dashboard.attention_inbox(db, now=now)
        scoped_all, stmts_all = _capture_sql(
            lambda: home_dashboard.attention_inbox(db, now=now, kinds=push_kinds)
        )

    expected_all = [item for item in full_inbox["needs_attention"] if item["kind"] in push_kinds]
    assert scoped_all["needs_attention"] == expected_all
    assert any(item["key"] == "auto-relist:conv-relist-open:poshmark" for item in scoped_all["needs_attention"])
    assert not any(item["key"] == "auto-relist:conv-relist-cov:depop" for item in scoped_all["needs_attention"])
    # No full-table scans of conversations or marketplace_listings
    assert not any(
        "from conversations" in s.lower() and "where" not in s.lower().split("from conversations", 1)[1]
        for s in stmts_all
    )
    assert not any(
        "from marketplace_listings" in s.lower() and "where" not in s.lower().split("from marketplace_listings", 1)[1]
        for s in stmts_all
    )

    # relist_gap enabled while failed_job disabled: covered native_job_id must still be suppressed
    with SessionLocal() as db:
        relist_only = home_dashboard.attention_inbox(db, now=now, kinds={"relist_gap"})
    expected_relist = [item for item in full_inbox["needs_attention"] if item["kind"] == "relist_gap"]
    assert relist_only["needs_attention"] == expected_relist
    assert [item["key"] for item in relist_only["needs_attention"]] == ["auto-relist:conv-relist-open:poshmark"]

    # AttentionDismissal snooze & resolve parity
    target_item = next(item for item in expected_all if item["key"] == "approval:appr-1")
    snoozed_item = next(item for item in expected_all if item["key"] == "session:poshmark")
    with SessionLocal() as db:
        home_dashboard.resolve_attention_item(
            db, item_key=target_item["key"], kind=target_item["kind"],
            fingerprint=target_item["fingerprint"], now=now,
        )
        home_dashboard.dismiss_attention_item(
            db, item_key=snoozed_item["key"], kind=snoozed_item["kind"], now=now,
        )
        full_after_dismiss = home_dashboard.attention_inbox(db, now=now)
        scoped_after_dismiss = home_dashboard.attention_inbox(db, now=now, kinds=push_kinds)

    assert scoped_after_dismiss["needs_attention"] == [
        item for item in full_after_dismiss["needs_attention"] if item["kind"] in push_kinds
    ]
    assert not any(item["key"] in {"approval:appr-1", "session:poshmark"} for item in scoped_after_dismiss["needs_attention"])

    # hidden_kinds parity & short-circuit when all requested kinds are hidden
    with SessionLocal() as db:
        home_dashboard.set_hidden_attention_kinds(db, ["expired_session", "return_review"])
        full_after_hide = home_dashboard.attention_inbox(db, now=now)
        scoped_after_hide = home_dashboard.attention_inbox(db, now=now, kinds=push_kinds)
        short_circuit, stmts_short = _capture_sql(
            lambda: home_dashboard.attention_inbox(db, now=now, kinds={"expired_session", "return_review"})
        )

    assert scoped_after_hide["needs_attention"] == [
        item for item in full_after_hide["needs_attention"] if item["kind"] in push_kinds
    ]
    assert short_circuit["needs_attention"] == []
    assert short_circuit["hidden_kinds"] == ["expired_session", "return_review"]
    # Short-circuit only reads user_preferences (hidden_kinds), never attention_dismissals or collectors
    assert len(stmts_short) == 1
    assert "user_preferences" in stmts_short[0].lower()


def test_relist_gap_without_failed_job_skips_job_queries_when_relist_log_empty():
    """When relist_gap is requested without failed_job and there are no open relist logs,
    no Job or MarketplaceListing queries run."""
    now = datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
    with SessionLocal() as db:
        inbox, stmts = _capture_sql(
            lambda: home_dashboard.attention_inbox(db, now=now, kinds={"relist_gap"})
        )
    assert inbox["needs_attention"] == []
    lowered = [s.lower() for s in stmts]
    assert not any("from jobs" in s for s in lowered)
    assert not any("from marketplace_listings" in s for s in lowered)
    assert not any("from conversations" in s for s in lowered)
