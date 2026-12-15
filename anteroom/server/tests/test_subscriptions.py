"""Hosted subscription tiers, Smart Credit enforcement, operator routes, and Postgres RLS."""

from __future__ import annotations

import asyncio
from io import BytesIO
import os
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from PIL import Image
import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import sessionmaker

from anteroom.models.conversation import Conversation, Photo
from anteroom.models.subscription import PlanUsageEvent, SellerPlan
from anteroom.routes import subscriptions as subscription_routes
from anteroom.services import (
    background_tasks,
    photo_studio,
    photoroom,
    service_context,
    subscriptions,
)
from anteroom.services.photoroom import PhotoroomError, StudioOptions, VirtualModel
from anteroom.services.seller_sessions import SellerIdentity
from test_seller_ownership import migration_engine  # noqa: F401

SELLER_A = "11111111-1111-1111-1111-111111111111"
SELLER_B = "22222222-2222-2222-2222-222222222222"
OPERATOR_ID = "99999999-9999-9999-9999-999999999999"


@pytest.fixture
def db(migrated_engine, monkeypatch):
    if os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
        assert migrated_engine.dialect.name == "postgresql"
    sessions = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", sessions)
    monkeypatch.delenv(subscriptions.UNLIMITED_EMAILS_ENV, raising=False)
    monkeypatch.delenv("ANTEROOM_OPERATOR_USER_ID", raising=False)
    session = sessions()
    yield session
    session.close()


def _ctx(seller: str, sessions, *, email: str | None = "seller@example.com"):
    return service_context.ServiceContext(
        seller_id=seller,
        session_factory=sessions,
        settings=SimpleNamespace(),
        secrets=SimpleNamespace(),
        photos=SimpleNamespace(),
        seller_email=email,
    )


def _jpeg_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (32, 32), (80, 90, 100)).save(buf, "JPEG")
    return buf.getvalue()


def test_paid_tier_catalog_has_positive_worst_case_margins():
    # Worst-case COGS is 100% credit consumption at $0.02/credit (Photoroom Plus / heavy AI)
    # plus Stripe processing (2.9% + $0.30). Both monthly and annual worst-case gross margins
    # must remain healthy (>= 50% monthly, >= 45% annual) across every paid tier.
    for plan in subscriptions.PUBLIC_PLANS:
        assert plan.monthly_listed_items == (10 if plan.id == "free" else None)
        if plan.monthly_price_cents == 0:
            assert plan.id == "free"
            assert plan.monthly_credits == 25
            assert plan.credits_one_time is True
            assert not plan.has_feature("core_sync")
            assert not plan.has_feature("growth_automations")
            continue
        assert plan.credits_one_time is False
        assert plan.annual_price_cents == plan.monthly_price_cents * 10
        assert plan.monthly_credits is not None
        assert plan.has_feature("core_sync")
        is_pro_plus = plan.id in {"pro", "business"}
        assert plan.has_feature("growth_automations") is is_pro_plus
        assert plan.has_feature("plaid_expenses") is is_pro_plus
        assert plan.has_feature("mcp_access") is is_pro_plus

        monthly_rev = plan.monthly_price_cents / 100.0
        annual_monthly_rev = plan.annual_price_cents / 1200.0
        monthly_stripe = monthly_rev * 0.029 + 0.30
        annual_stripe = annual_monthly_rev * 0.029 + (0.30 / 12.0)
        worst_case_cogs = plan.monthly_credits * 0.02
        monthly_gm = (monthly_rev - monthly_stripe - worst_case_cogs) / monthly_rev
        annual_gm = (annual_monthly_rev - annual_stripe - worst_case_cogs) / annual_monthly_rev
        assert monthly_gm >= 0.55, f"{plan.id} monthly margin too low: {monthly_gm:.2%}"
        assert annual_gm >= 0.48, f"{plan.id} annual margin too low: {annual_gm:.2%}"


def test_photo_credit_weights_match_cutout_vs_studio():
    assert subscriptions.photo_credit_cost(StudioOptions(remove_background=True)) == (
        subscriptions.KIND_PHOTO_CUTOUT,
        1,
    )
    assert subscriptions.photo_credit_cost(StudioOptions(remove_background=True, background="#F5F5F5")) == (
        subscriptions.KIND_PHOTO_CUTOUT,
        1,
    )
    for advanced in (
        StudioOptions(remove_background=True, shadow=True),
        StudioOptions(ghost_mannequin=True),
        StudioOptions(flat_lay=True),
        StudioOptions(remove_background=True, keep="jacket"),
        StudioOptions(remove_background=True, exclude="hanger"),
        StudioOptions(virtual_model=VirtualModel()),
    ):
        assert subscriptions.photo_credit_cost(advanced) == (subscriptions.KIND_PHOTO_STUDIO, 5)


def test_default_limits_off_meters_past_free_ai_and_mcp_thresholds_without_blocking(db):
    from fastapi import HTTPException

    from anteroom.database import SessionLocal
    from anteroom.services import mcp_generation_tools

    assert subscriptions.PLAN_LIMITS_ENFORCED is False
    assert subscriptions.limits_enforced() is False

    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        # Non-owner Free seller exceeds the 50-credit threshold (11 AI listings = 55 credits).
        for idx in range(11):
            conv = Conversation(id=f"conv-free-{idx}", user_id=SELLER_A, title=f"Item {idx}")
            db.add(conv)
            db.commit()
            task = background_tasks.enqueue(db, conv.id, "generate", {"text": ""})
            assert task.kind == "generate"

        assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 55

        # Existing non-subscription protections stay enforced (active task -> 409; missing conv -> 404).
        with pytest.raises(HTTPException) as conflict_exc:
            background_tasks.enqueue(db, "conv-free-10", "generate", {"text": ""})
        assert conflict_exc.value.status_code == 409
        with pytest.raises(HTTPException) as missing_exc:
            background_tasks.enqueue(db, "conv-does-not-exist", "generate", {"text": ""})
        assert missing_exc.value.status_code == 404

        # MCP generate_listings entry point also succeeds past 50 credits and still meters 5 credits.
        mcp_conv = Conversation(id="conv-mcp-over", user_id=SELLER_A, title="MCP Item")
        mcp_photo = Photo(
            id="mcp-p1",
            user_id=SELLER_A,
            conversation_id=mcp_conv.id,
            original_filename="1.jpg",
            stored_filename="mcp-p1.jpg",
            mime_type="image/jpeg",
            size_bytes=100,
            display_order=0,
        )
        db.add_all([mcp_conv, mcp_photo])
        db.commit()
        mcp_generation_tools._queue(db, mcp_conv.id, None)
        assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 60


def test_ai_listing_generation_charges_and_enforces_free_tier_when_enabled(db, monkeypatch):
    from anteroom.database import SessionLocal

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        # Free tier gets 25 one-time starter credits = 5 AI listing generations (5 credits each).
        for idx in range(5):
            conv = Conversation(id=f"conv-{idx}", user_id=SELLER_A, title=f"Item {idx}")
            db.add(conv)
            db.commit()
            task = background_tasks.enqueue(db, conv.id, "generate", {"text": ""})
            assert task.kind == "generate"
            assert subscriptions.charge_ai_listing(db, conv.id, reference_id=task.id) == 0

        assert subscriptions.seller_subscription_summary(db, SELLER_A)["credits"]["used"] == 25

        # 6th AI listing generation is refused with HTTP 402 + plan_credit_limit.
        extra = Conversation(id="conv-extra", user_id=SELLER_A, title="Extra")
        db.add(extra)
        db.commit()
        with pytest.raises(subscriptions.PlanLimitError) as exc_info:
            background_tasks.enqueue(db, extra.id, "generate", {"text": ""})
        assert exc_info.value.status_code == 402
        assert exc_info.value.reason == subscriptions.REASON_CREDIT_LIMIT
        assert exc_info.value.headers == {"X-Anteroom-Reason": subscriptions.REASON_CREDIT_LIMIT}

        # Chat edits on an existing draft do not burn full listing-generation credits.
        chat_task = background_tasks.enqueue(db, extra.id, "chat", {"text": "shorten title"})
        assert chat_task.kind == "chat"


def test_ai_listing_credits_refund_when_a_generation_never_ran_or_failed(db):
    from datetime import UTC, datetime, timedelta

    from anteroom.database import SessionLocal
    from anteroom.models.background_task import BackgroundTask

    def draft(conv_id: str) -> str:
        db.add(Conversation(id=conv_id, user_id=SELLER_A, title=conv_id))
        db.commit()
        return conv_id

    def used() -> int:
        db.rollback()
        return subscriptions.credits_used(db, SELLER_A, subscriptions.current_period())

    engine = db.get_bind()
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        queued = background_tasks.enqueue(db, draft("refund-cancel-queued"), "generate", {"text": ""})
        assert used() == 5
        background_tasks.cancel(db, queued.id)
        assert used() == 0

        refunds = 1
        if engine.dialect.name == "postgresql":
            expired = background_tasks.enqueue(db, draft("refund-expire-queued"), "generate", {"text": ""})
            row = db.get(BackgroundTask, expired.id)
            row.created_at = datetime.now(UTC) - timedelta(seconds=background_tasks.UNCLAIMED_LIMIT_S + 10)
            db.commit()
            assert background_tasks.expire_unclaimed(db, expired.id)
            assert used() == 0
            refunds += 1

            failed = background_tasks.enqueue(db, draft("refund-worker-failed"), "generate", {"text": ""})
            claimed = background_tasks.claim(engine)
            assert claimed[:2] == (failed.id, SELLER_A)
            background_tasks.finish(
                failed.id, claimed[2], error="The draft task stopped. Review the saved draft and try again.",
            )
            assert used() == 0
            refunds += 1

        summary = subscriptions.seller_subscription_summary(db, SELLER_A)
        assert summary["credits"]["used"] == 0
        assert summary["credits"]["breakdown"]["ai_listing_refund"] == {"count": refunds, "credits": -5 * refunds}

        # Stopping a generation that was already running keeps its charge.
        if engine.dialect.name == "postgresql":
            running = background_tasks.enqueue(db, draft("refund-cancel-running"), "generate", {"text": ""})
            queued_row = db.get(BackgroundTask, running.id)
            assert queued_row.status == "queued"
            claimed = background_tasks.claim(engine)
            assert claimed[:2] == (running.id, SELLER_A)
            assert queued_row.status == "queued"  # the caller session loaded it before the claim
            background_tasks.cancel(db, running.id)
            assert used() == 5


def test_photo_studio_meters_and_refunds_past_free_threshold_when_limits_off(db, monkeypatch, tmp_path):
    from anteroom.database import SessionLocal

    conv = Conversation(id="conv-photo-off", user_id=SELLER_A, title="Coat")
    p1 = Photo(
        id="p1",
        user_id=SELLER_A,
        conversation_id=conv.id,
        original_filename="1.jpg",
        stored_filename="p1.jpg",
        mime_type="image/jpeg",
        size_bytes=100,
        display_order=0,
    )
    p2 = Photo(
        id="p2",
        user_id=SELLER_A,
        conversation_id=conv.id,
        original_filename="2.jpg",
        stored_filename="p2.jpg",
        mime_type="image/jpeg",
        size_bytes=100,
        display_order=1,
    )
    db.add_all([conv, p1, p2])
    # Seed Free starter usage past the threshold while enforcement is off.
    db.add(
        PlanUsageEvent(
            user_id=SELLER_A,
            period=subscriptions.current_period(),
            kind=subscriptions.KIND_AI_LISTING,
            credits=50,
            starter_credit=True,
            conversation_id=conv.id,
        )
    )
    db.commit()

    jpeg = _jpeg_bytes()
    (tmp_path / "p1.jpg").write_bytes(jpeg)
    (tmp_path / "p2.jpg").write_bytes(jpeg)

    class FakePhotos:
        def read(self, key: str) -> bytes:
            return (tmp_path / key).read_bytes()

        def local_path(self, key: str):
            path = tmp_path / key
            if not path.exists():
                raise FileNotFoundError(key)
            return path

        def edited_key(self, source: str) -> str:
            return f"edited-{source}"

        def put(self, key: str, data: bytes) -> None:
            (tmp_path / key).write_bytes(data)

        def delete(self, key: str) -> None:
            (tmp_path / key).unlink(missing_ok=True)

    ctx = service_context.ServiceContext(
        seller_id=SELLER_A,
        session_factory=SessionLocal,
        settings=SimpleNamespace(),
        secrets=SimpleNamespace(),
        photos=FakePhotos(),
        seller_email="seller@example.com",
    )

    monkeypatch.setattr(photoroom, "available", lambda: True)
    png_buf = BytesIO()
    Image.new("RGBA", (32, 32), (255, 255, 255, 255)).save(png_buf, "PNG")
    png_bytes = png_buf.getvalue()

    async def run_db(fn, *args):
        with SessionLocal() as session:
            return fn(session, *args)

    # First photo succeeds (5 credits), second photo fails on Photoroom and is refunded (-5 credits).
    call_count = 0

    async def fail_second(_data, _options):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise PhotoroomError("Photoroom timeout", 502)
        return png_bytes

    monkeypatch.setattr(photoroom, "edit", fail_second)
    with service_context.use(ctx):
        outcome = asyncio.run(
            photo_studio.run(run_db, conv.id, ["p1", "p2"], StudioOptions(ghost_mannequin=True))
        )
        # Other photo_studio protections remain active (e.g. duplicate photo ids still rejected).
        with pytest.raises(ValueError, match="Choose each photo once"):
            asyncio.run(photo_studio.run(run_db, conv.id, ["p1", "p1"], StudioOptions(remove_background=True)))

    assert len(outcome["photos"]) == 1
    assert len(outcome["errors"]) == 1
    assert outcome["provider_blocked"] is False
    # 50 prior + 5 succeeded + 5 failed - 5 refunded = 55 net credits metered.
    assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 55
    summary = subscriptions.seller_subscription_summary(db, SELLER_A, email="seller@example.com")
    assert summary["limits_enforced"] is False
    assert summary["credits"]["used"] == 55
    assert summary["credits"]["remaining"] == 0
    assert summary["credits"]["breakdown"]["photo_studio"] == {"count": 2, "credits": 10}
    assert summary["credits"]["breakdown"]["photo_refund"] == {"count": 1, "credits": -5}


def test_photo_studio_charges_cutouts_and_refunds_on_failure_when_enabled(db, monkeypatch, tmp_path):
    from anteroom.database import SessionLocal

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    conv = Conversation(id="conv-photo", user_id=SELLER_A, title="Jacket")
    p1 = Photo(
        id="p1",
        user_id=SELLER_A,
        conversation_id=conv.id,
        original_filename="1.jpg",
        stored_filename="p1.jpg",
        mime_type="image/jpeg",
        size_bytes=100,
        display_order=0,
    )
    p2 = Photo(
        id="p2",
        user_id=SELLER_A,
        conversation_id=conv.id,
        original_filename="2.jpg",
        stored_filename="p2.jpg",
        mime_type="image/jpeg",
        size_bytes=100,
        display_order=1,
    )
    db.add_all([conv, p1, p2])
    db.commit()

    jpeg = _jpeg_bytes()
    (tmp_path / "p1.jpg").write_bytes(jpeg)
    (tmp_path / "p2.jpg").write_bytes(jpeg)

    class FakePhotos:
        def read(self, key: str) -> bytes:
            return (tmp_path / key).read_bytes()

        def local_path(self, key: str):
            path = tmp_path / key
            if not path.exists():
                raise FileNotFoundError(key)
            return path

        def edited_key(self, source: str) -> str:
            return f"edited-{source}"

        def put(self, key: str, data: bytes) -> None:
            (tmp_path / key).write_bytes(data)

        def delete(self, key: str) -> None:
            (tmp_path / key).unlink(missing_ok=True)

    ctx = service_context.ServiceContext(
        seller_id=SELLER_A,
        session_factory=SessionLocal,
        settings=SimpleNamespace(),
        secrets=SimpleNamespace(),
        photos=FakePhotos(),
        seller_email="seller@example.com",
    )

    monkeypatch.setattr(photoroom, "available", lambda: True)

    png_buf = BytesIO()
    Image.new("RGBA", (32, 32), (255, 255, 255, 255)).save(png_buf, "PNG")
    png_bytes = png_buf.getvalue()

    async def run_db(fn, *args):
        with SessionLocal() as session:
            return fn(session, *args)

    # 1. Plain background removal costs 1 credit per photo; failure auto-refunds.
    call_count = 0

    async def fail_second(_data, _options):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise PhotoroomError("Photoroom timeout", 502)
        return png_bytes

    monkeypatch.setattr(photoroom, "edit", fail_second)
    with service_context.use(ctx):
        outcome = asyncio.run(
            photo_studio.run(run_db, conv.id, ["p1", "p2"], StudioOptions(remove_background=True))
        )
    assert len(outcome["photos"]) == 1
    assert len(outcome["errors"]) == 1
    # 2 reserved (1 + 1), 1 refunded = 1 net credit spent.
    assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 1

    # 2. Pre-flight rejects a batch that exceeds remaining credits before calling Photoroom.
    called_after_exhaust = False

    async def should_not_call(_data, _options):
        nonlocal called_after_exhaust
        called_after_exhaust = True
        return png_bytes

    monkeypatch.setattr(photoroom, "edit", should_not_call)
    # Spend 21 more credits (total 22/25); an advanced studio edit needs 5 credits -> rejected pre-flight!
    db.add(
        PlanUsageEvent(
            user_id=SELLER_A,
            period=subscriptions.current_period(),
            kind=subscriptions.KIND_AI_LISTING,
            credits=21,
            starter_credit=True,
            conversation_id=conv.id,
        )
    )
    db.commit()
    with service_context.use(ctx):
        with pytest.raises(subscriptions.PlanLimitError) as exc_info:
            asyncio.run(photo_studio.run(run_db, conv.id, ["p1"], StudioOptions(ghost_mannequin=True)))
    assert exc_info.value.status_code == 402
    assert exc_info.value.reason == subscriptions.REASON_CREDIT_LIMIT
    assert not called_after_exhaust


def test_default_limits_off_meters_past_free_listed_item_threshold(db):
    from anteroom.database import SessionLocal

    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        for idx in range(12):
            subscriptions.check_listed_item_allowance(db, f"item-{idx}")
            subscriptions.require_and_record_listed_item(db, f"item-{idx}", marketplace="ebay")
        db.commit()
        assert subscriptions.listed_items_used(db, SELLER_A, subscriptions.current_period()) == 12

        # Cross-listing an already-counted item still deduplicates to 12 distinct items.
        subscriptions.require_and_record_listed_item(db, "item-0", marketplace="poshmark")
        subscriptions.require_and_record_listed_item(db, "item-11", marketplace="mercari")
        db.commit()
        assert subscriptions.listed_items_used(db, SELLER_A, subscriptions.current_period()) == 12
        assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 0


def test_free_tier_monthly_listed_item_cap_allows_cross_listing_and_lister_is_unlimited_when_enabled(db, monkeypatch):
    from anteroom.database import SessionLocal

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        # List 10 distinct items on eBay; cross-list item 0 to Poshmark & Mercari (counts once!).
        for idx in range(10):
            subscriptions.require_and_record_listed_item(db, f"item-{idx}", marketplace="ebay")
        db.commit()
        assert subscriptions.listed_items_used(db, SELLER_A, subscriptions.current_period()) == 10

        # Cross-listing an already-counted item to Poshmark and Mercari stays allowed.
        subscriptions.require_and_record_listed_item(db, "item-0", marketplace="poshmark")
        subscriptions.require_and_record_listed_item(db, "item-0", marketplace="mercari")
        db.commit()
        assert subscriptions.listed_items_used(db, SELLER_A, subscriptions.current_period()) == 10

        # 11th distinct item is refused on Free with 402 plan_listing_limit.
        with pytest.raises(subscriptions.PlanLimitError) as exc_info:
            subscriptions.require_and_record_listed_item(db, "item-10", marketplace="ebay")
        assert exc_info.value.status_code == 402
        assert exc_info.value.reason == subscriptions.REASON_LISTING_LIMIT
        assert "Paid plans include unlimited listings." in exc_info.value.detail

        # Upgrading to Lister unlocks unlimited distinct items at 0 credits.
        subscriptions.set_seller_plan(SELLER_A, "lister", db=db)
        subscriptions.require_and_record_listed_item(db, "item-10", marketplace="ebay")
        db.commit()
        assert subscriptions.listed_items_used(db, SELLER_A, subscriptions.current_period()) == 11
        assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 0


def test_only_approved_unlimited_emails_bypass_limits_and_env_overrides(db, monkeypatch):
    from anteroom.database import SessionLocal

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    for owner_email in ("cristianarielcanizares@gmail.com", "XYZCANIZAREZ@GMAIL.COM"):
        with service_context.use(_ctx(SELLER_A, SessionLocal, email=owner_email)):
            plan, _ = subscriptions.resolve_plan(db, SELLER_A)
            assert plan.id == "unlimited"
            assert plan.monthly_credits is None
            assert plan.monthly_listed_items is None
            # Even after burning 100 credits and 15 items, unlimited accounts are never blocked.
            for idx in range(12):
                subscriptions.require_and_record_listed_item(db, f"owner-item-{owner_email}-{idx}", marketplace="ebay")
            db.commit()

    # Non-listed emails default to Free.
    with service_context.use(_ctx(SELLER_B, SessionLocal, email="other@gmail.com")):
        plan, _ = subscriptions.resolve_plan(db, SELLER_B)
        assert plan.id == "free"

    # Explicit ANTEROOM_UNLIMITED_EMAILS overrides the default list.
    monkeypatch.setenv(subscriptions.UNLIMITED_EMAILS_ENV, "vip@shop.test")
    with service_context.use(_ctx(SELLER_A, SessionLocal, email="cristianarielcanizares@gmail.com")):
        assert subscriptions.resolve_plan(db, SELLER_A)[0].id == "free"
    with service_context.use(_ctx(SELLER_B, SessionLocal, email="vip@shop.test")):
        assert subscriptions.resolve_plan(db, SELLER_B)[0].id == "unlimited"

    # Assigned unlimited row in seller_plans keeps MCP-token/background contexts (email=None) unlimited.
    subscriptions.set_seller_plan(SELLER_A, "unlimited", db=db)
    with service_context.use(_ctx(SELLER_A, SessionLocal, email=None)):
        assert subscriptions.resolve_plan(db, SELLER_A)[0].id == "unlimited"


def test_desktop_execution_without_service_context_is_never_limited(db):
    # Outside service_context.use(...), current() is None (desktop app).
    assert subscriptions.charge_ai_listing(db, "desktop-conv") == 0
    subscriptions.require_and_record_listed_item(db, "desktop-conv", marketplace="ebay")
    assert db.scalars(select(PlanUsageEvent)).all() == []


def test_plan_terms_are_plain_and_honest_before_any_checkout(db):
    free = subscriptions.seller_subscription_summary(db, SELLER_A, email="seller@example.com")
    assert free["limits_enforced"] is False
    free_terms = free["billing_terms"]
    assert free_terms["billing_enabled"] is False
    assert free_terms["price_summary"] == "Free — $0"
    assert free_terms["trial_days"] == 0
    assert free_terms["next_renewal_at"] is None
    assert "free for as long as you use it" in free_terms["trial_summary"]
    assert "doesn't renew" in free_terms["renewal_summary"]
    assert "nothing to refund" in free_terms["refund_summary"]
    assert "Failed AI and photo calls return their Smart Credits automatically." in free_terms["refund_summary"]
    assert "nothing to cancel" in free_terms["cancellation_summary"]
    assert free_terms["cancellation_self_serve"] is False

    subscriptions.set_seller_plan(SELLER_A, "lister", billing_interval="monthly", db=db)
    paid = subscriptions.seller_subscription_summary(db, SELLER_A)
    paid_terms = paid["billing_terms"]
    assert paid_terms["billing_enabled"] is False
    assert paid_terms["price_summary"] == "$14.99 per month"
    assert paid_terms["trial_days"] == 0
    assert "Paid plans have no free trial." in paid_terms["trial_summary"]
    assert paid_terms["next_renewal_at"] is None
    assert "no payment method on file" in paid_terms["renewal_summary"]
    assert "nothing to refund" in paid_terms["refund_summary"]
    assert "Cancel in one step" in paid_terms["cancellation_summary"]
    assert paid_terms["cancellation_support_email"] == "support@myanteroom.com"
    assert paid_terms["cancellation_self_serve"] is False

    subscriptions.set_seller_plan(SELLER_A, "lister", billing_interval="annual", db=db)
    annual = subscriptions.seller_subscription_summary(db, SELLER_A)
    assert annual["billing_terms"]["price_summary"] == "$149.90 per year ($12.49 per month)"

    subscriptions.set_seller_plan(SELLER_A, "business", billing_interval="annual", db=db)
    business = subscriptions.seller_subscription_summary(db, SELLER_A)
    assert business["billing_terms"]["price_summary"] == "$999.90 per year ($83.33 per month)"

    subscriptions.set_seller_plan(SELLER_A, "unlimited", db=db)
    unlimited = subscriptions.seller_subscription_summary(db, SELLER_A)
    assert unlimited["billing_terms"]["price_summary"] == "Unmetered — not billed"
    assert "nothing to cancel" in unlimited["billing_terms"]["cancellation_summary"]


def test_seller_and_operator_http_routes(db, monkeypatch):
    from anteroom.database import SessionLocal

    app = FastAPI()
    active_seller: dict[str, SellerIdentity] = {
        "seller": SellerIdentity(user_id=SELLER_A, email="seller@example.com"),
    }

    @app.middleware("http")
    async def attach_seller(request: Request, call_next):
        request.state.seller = active_seller["seller"]
        return await call_next(request)

    def fake_seller_db():
        with SessionLocal() as session:
            session.user_id = active_seller["seller"].user_id  # type: ignore[attr-defined]
            yield session

    app.dependency_overrides[subscription_routes.get_seller_db] = fake_seller_db
    monkeypatch.setattr(subscription_routes, "_operator_db", lambda: db)
    app.include_router(subscription_routes.router)
    app.include_router(subscription_routes.operator_router)

    client = TestClient(app)

    # 1. Seller sees Free tier summary with limits_enforced=False by default.
    resp = client.get("/api/settings/subscription")
    assert resp.status_code == 200
    body = resp.json()
    assert body["plan"]["id"] == "free"
    assert body["limits_enforced"] is False
    assert body["credits"]["limit"] == 25
    assert body["credits"]["one_time"] is True
    assert body["listed_items"]["limit"] == 10
    assert [p["id"] for p in body["plans"]] == ["free", "lister", "starter", "pro", "business"]
    assert body["billing_terms"]["billing_enabled"] is False
    assert body["billing_terms"]["trial_days"] == 0
    assert body["billing_terms"]["next_renewal_at"] is None
    assert body["billing_terms"]["cancellation_support_email"] == "support@myanteroom.com"

    # 2. Non-operator cannot access operator plan endpoints.
    monkeypatch.setenv("ANTEROOM_OPERATOR_USER_ID", OPERATOR_ID)
    assert client.get("/api/operator/plans").status_code == 403
    assert client.put(f"/api/operator/plans/{SELLER_A}", json={"plan_id": "pro"}).status_code == 403

    # 3. Operator assigns Seller A to Pro (annual) and sees them in GET /api/operator/plans.
    active_seller["seller"] = SellerIdentity(user_id=OPERATOR_ID, email="ops@example.com")
    invalid = client.put(f"/api/operator/plans/{SELLER_A}", json={"plan_id": "unknown"})
    assert invalid.status_code == 422

    assigned = client.put(
        f"/api/operator/plans/{SELLER_A}",
        json={"plan_id": "pro", "billing_interval": "annual", "note": "Paid beta"},
    )
    assert assigned.status_code == 200
    assert assigned.json()["plan_id"] == "pro"
    assert assigned.json()["billing_interval"] == "annual"

    listed = client.get("/api/operator/plans")
    assert listed.status_code == 200
    assert listed.json()["limits_enforced"] is False
    rows = listed.json()["sellers"]
    assert len(rows) == 1
    assert rows[0]["user_id"] == SELLER_A
    assert rows[0]["plan_id"] == "pro"

    # 4. Seller A now sees Pro (annual) on /api/settings/subscription.
    active_seller["seller"] = SellerIdentity(user_id=SELLER_A, email="seller@example.com")
    updated = client.get("/api/settings/subscription")
    assert updated.status_code == 200
    assert updated.json()["plan"]["id"] == "pro"
    assert updated.json()["plan"]["billing_interval"] == "annual"
    assert updated.json()["credits"]["limit"] == 900
    assert updated.json()["credits"]["one_time"] is False
    assert updated.json()["listed_items"]["limit"] is None
    assert updated.json()["plan"]["features"]["growth_automations"] is True

    # 5. Approved owner email sees Unlimited / Unmetered summary on /api/settings/subscription.
    active_seller["seller"] = SellerIdentity(user_id=SELLER_B, email="cristianarielcanizares@gmail.com")
    owner_resp = client.get("/api/settings/subscription")
    assert owner_resp.status_code == 200
    assert owner_resp.json()["plan"]["id"] == "unlimited"
    assert owner_resp.json()["plan"]["unlimited"] is True
    assert owner_resp.json()["limits_enforced"] is False


def test_postgres_rls_isolates_seller_plans_and_blocks_self_upgrade(migrated_engine, monkeypatch):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("Postgres RLS isolation test requires PostgreSQL")

    from anteroom.services.hosted_database import SellerDatabaseSession

    monkeypatch.setattr("anteroom.database.engine", migrated_engine)

    # Operator assigns Seller A to Pro via anteroom_private.set_seller_plan.
    assigned = subscriptions.set_seller_plan(SELLER_A, "pro", billing_interval="monthly", note="Verified")
    assert assigned["plan_id"] == "pro"

    # Seller A reads their own plan, inserts usage, and CANNOT self-upgrade seller_plans.
    with SellerDatabaseSession(user_id=SELLER_A, bind=migrated_engine) as db_a:
        plan_a, _ = subscriptions.resolve_plan(db_a, SELLER_A, email="a@example.com")
        assert plan_a.id == "pro"
        db_a.add(
            PlanUsageEvent(
                user_id=SELLER_A,
                period="2026-11",
                kind=subscriptions.KIND_AI_LISTING,
                credits=5,
                conversation_id="conv-a",
            )
        )
        db_a.add(PlanUsageEvent(
            user_id=SELLER_A,
            period="2026-10",
            kind=subscriptions.KIND_AI_LISTING,
            credits=10,
            starter_credit=True,
            conversation_id="conv-starter",
        ))
        db_a.commit()

        # Attempt to self-upgrade to unlimited must fail under Postgres grants (no UPDATE/INSERT on seller_plans).
        with pytest.raises(ProgrammingError):
            db_a.execute(
                sa.text("UPDATE public.seller_plans SET plan_id = 'unlimited' WHERE user_id = :uid"),
                {"uid": SELLER_A},
            )
        db_a.rollback()

    # Seller B cannot see Seller A's plan or usage events.
    with SellerDatabaseSession(user_id=SELLER_B, bind=migrated_engine) as db_b:
        assert db_b.scalars(select(SellerPlan)).all() == []
        assert db_b.scalars(select(PlanUsageEvent)).all() == []
        plan_b, _ = subscriptions.resolve_plan(db_b, SELLER_B, email="b@example.com")
        assert plan_b.id == "free"

    # Operator listing function returns Seller A's plan + usage across RLS.
    report = subscriptions.list_seller_plans(period="2026-11")
    assert report["limits_enforced"] is False
    seller_a_row = next(row for row in report["sellers"] if row["user_id"] == SELLER_A)
    assert seller_a_row["plan_id"] == "pro"
    assert seller_a_row["credits_used"] == 5

    subscriptions.set_seller_plan(SELLER_A, "free")
    report = subscriptions.list_seller_plans(period="2026-11")
    seller_a_row = next(row for row in report["sellers"] if row["user_id"] == SELLER_A)
    assert seller_a_row["plan_id"] == "free"
    assert seller_a_row["credits_used"] == 10


def test_account_import_rejects_subscription_and_credit_tables(db):
    from fastapi import HTTPException

    from anteroom.services import account_import

    exposed = {table.name for table in account_import.imported_tables()}
    assert "seller_plans" not in exposed
    assert "plan_usage_events" not in exposed

    for forbidden_table in ("seller_plans", "plan_usage_events"):
        with pytest.raises(HTTPException) as exc_info:
            account_import.import_rows(db, forbidden_table, [])
        assert exc_info.value.status_code == 422


def test_photo_refund_stays_in_reserved_period_across_month_boundary(db):
    from datetime import UTC, datetime

    from anteroom.database import SessionLocal

    nov_end = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC)
    dec_start = datetime(2026, 12, 1, 0, 0, 5, tzinfo=UTC)
    subscriptions.set_seller_plan(SELLER_A, "lister", db=db)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        charge = subscriptions.reserve_photo_credit(
            db, "conv-boundary", "photo-1", StudioOptions(ghost_mannequin=True), now=nov_end,
        )
        assert charge is not None
        assert charge.credits == 5
        assert charge.period == "2026-11"
        assert subscriptions.credits_used(db, SELLER_A, "2026-11") == 5

        subscriptions.set_seller_plan(SELLER_A, "free", db=db)
        subscriptions.charge_ai_listing(db, "free-listing", now=dec_start)
        db.commit()
        subscriptions.refund_photo_credit(
            db, "conv-boundary", "photo-1", charge, now=dec_start,
        )
        assert subscriptions.credits_used(db, SELLER_A, "2026-11") == 0
        assert subscriptions.seller_subscription_summary(db, SELLER_A, now=dec_start)["credits"]["used"] == 5
        subscriptions.set_seller_plan(SELLER_A, "lister", db=db)
        # December's monthly balance must exclude the refund and the starter debit.
        dec_summary = subscriptions.seller_subscription_summary(db, SELLER_A, now=dec_start)
        assert dec_summary["credits"]["used"] == 0
        assert dec_summary["credits"]["breakdown"]["photo_refund"]["count"] == 0


def test_hosted_enforcement_fails_closed_without_service_context(db, monkeypatch):
    monkeypatch.setenv("ANTEROOM_HOSTED", "1")
    with pytest.raises(RuntimeError):
        subscriptions.charge_ai_listing(db, "conv-no-ctx")
    with pytest.raises(RuntimeError):
        subscriptions.charge_comps_refresh(db, "conv-no-ctx")
    with pytest.raises(RuntimeError):
        subscriptions.reserve_measurement_credit(db, "conv-no-ctx")
    with pytest.raises(RuntimeError):
        subscriptions.check_photo_batch(db, 1, StudioOptions(remove_background=True))
    with pytest.raises(RuntimeError):
        subscriptions.reserve_photo_credit(db, "conv-no-ctx", "p1", StudioOptions(remove_background=True))
    with pytest.raises(RuntimeError):
        subscriptions.check_listed_item_allowance(db, "conv-no-ctx")
    with pytest.raises(RuntimeError):
        subscriptions.require_and_record_listed_item(db, "conv-no-ctx", marketplace="ebay")
    with pytest.raises(RuntimeError):
        subscriptions.require_feature(db, "growth_automations")


def test_native_marketplace_check_start_preserves_confirm_and_allows_past_free_threshold(db, monkeypatch):
    from anteroom.database import SessionLocal
    from anteroom.services import native_marketplaces

    conv = Conversation(id="conv-11th", user_id=SELLER_A, title="11th item")
    db.add(conv)
    for idx in range(10):
        db.add(
            PlanUsageEvent(
                user_id=SELLER_A,
                period=subscriptions.current_period(),
                kind=subscriptions.KIND_LISTED_ITEM,
                credits=0,
                conversation_id=f"item-{idx}",
                reference_id="ebay",
            )
        )
    db.commit()

    preflight_called = False

    def fake_preflight(_db, _conv_id, _marketplace, _body):
        nonlocal preflight_called
        preflight_called = True
        return {"title": "11th item"}, []

    monkeypatch.setattr(native_marketplaces, "_preflight", fake_preflight)

    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        # Explicit seller confirm protection is never bypassed even while plan caps are off.
        with pytest.raises(native_marketplaces.NativeMarketplaceError) as unconfirmed:
            native_marketplaces._check_start(
                db, conv.id, "ebay", native_marketplaces.ListRequest(revision_id="rev-1", confirm=False), "list", True,
            )
        assert unconfirmed.value.status_code == 400
        assert not preflight_called

        # With confirm=True and enforcement off by default, the 11th distinct item proceeds past the cap check.
        snapshot, _photos, _deleted = native_marketplaces._check_start(
            db, conv.id, "ebay", native_marketplaces.ListRequest(revision_id="rev-1", confirm=True), "list", True,
        )
        assert preflight_called
        assert snapshot["title"] == "11th item"

        # With enforcement enabled, the same 11th distinct item raises 402 plan_listing_limit.
        monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
        with pytest.raises(native_marketplaces.NativeMarketplaceError) as capped:
            native_marketplaces._check_start(
                db, conv.id, "ebay", native_marketplaces.ListRequest(revision_id="rev-1", confirm=True), "list", True,
            )
        assert capped.value.status_code == 402
        assert capped.value.reason == subscriptions.REASON_LISTING_LIMIT


def test_photo_studio_http_route_meters_past_threshold_while_limits_off(db, monkeypatch, tmp_path):
    from anteroom.database import SessionLocal
    from anteroom.routes import photos as photo_routes

    conv = Conversation(id="conv-http-studio", user_id=SELLER_A, title="Sneakers")
    photo = Photo(
        id="http-p1",
        user_id=SELLER_A,
        conversation_id=conv.id,
        original_filename="1.jpg",
        stored_filename="http-p1.jpg",
        mime_type="image/jpeg",
        size_bytes=100,
        display_order=0,
    )
    db.add_all([conv, photo])
    db.add(
        PlanUsageEvent(
            user_id=SELLER_A,
            period=subscriptions.current_period(),
            kind=subscriptions.KIND_AI_LISTING,
            credits=50,
            starter_credit=True,
            conversation_id=conv.id,
        )
    )
    db.commit()
    (tmp_path / "http-p1.jpg").write_bytes(_jpeg_bytes())

    class FakePhotos:
        def read(self, key: str) -> bytes:
            return (tmp_path / key).read_bytes()

        def local_path(self, key: str):
            path = tmp_path / key
            if not path.exists():
                raise FileNotFoundError(key)
            return path

        def edited_key(self, source: str) -> str:
            return f"edited-{source}"

        def put(self, key: str, data: bytes) -> None:
            (tmp_path / key).write_bytes(data)

        def delete(self, key: str) -> None:
            (tmp_path / key).unlink(missing_ok=True)

    ctx = service_context.ServiceContext(
        seller_id=SELLER_A,
        session_factory=SessionLocal,
        settings=SimpleNamespace(),
        secrets=SimpleNamespace(),
        photos=FakePhotos(),
        seller_email="seller@example.com",
    )

    monkeypatch.setattr(photoroom, "available", lambda: True)
    png_buf = BytesIO()
    Image.new("RGBA", (32, 32), (255, 255, 255, 255)).save(png_buf, "PNG")
    png_bytes = png_buf.getvalue()

    async def fake_edit(_data, _options):
        return png_bytes

    monkeypatch.setattr(photoroom, "edit", fake_edit)

    async def fake_in_session(_request, work, *args):
        with SessionLocal() as session:
            return work(session, *args)

    monkeypatch.setattr(photo_routes, "_in_session", fake_in_session)

    app = FastAPI()

    @app.middleware("http")
    async def attach_context(request: Request, call_next):
        with service_context.use(ctx):
            return await call_next(request)

    app.include_router(photo_routes.edit_router)
    client = TestClient(app)

    resp = client.post(
        f"/api/conversations/{conv.id}/photos/studio",
        json={"photo_ids": [photo.id], "options": {"remove_background": True}},
    )
    assert resp.status_code == 200
    assert len(resp.json()["photos"]) == 1
    assert resp.json()["errors"] == []
    assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 51
    assert subscriptions.seller_subscription_summary(db, SELLER_A)["credits"]["used"] == 51


def test_saved_starter_assignment_resolves_to_growth(db):
    db.add(SellerPlan(user_id=SELLER_A, plan_id="starter", billing_interval="annual"))
    db.commit()

    summary = subscriptions.seller_subscription_summary(db, SELLER_A)
    assert summary["plan"]["name"] == "Growth"
    assert summary["plan"]["billing_interval"] == "annual"
    assert summary["listed_items"]["limit"] is None
    operator = subscriptions.list_seller_plans(db=db)
    assert operator["sellers"][0]["plan_name"] == "Growth"


def test_legacy_monthly_usage_does_not_spend_new_starter_balance(migration_engine):  # noqa: F811
    from alembic import command
    from sqlalchemy.orm import Session

    from anteroom.services import schema_migrations

    config = schema_migrations.alembic_config(migration_engine.url.render_as_string(hide_password=False))
    command.upgrade(config, "8d7fd4bc4427")
    with migration_engine.begin() as connection:
        connection.execute(
            sa.text("""
                INSERT INTO plan_usage_events (id, user_id, period, kind, credits, created_at)
                VALUES ('legacy-debit', :owner, '2026-11', 'ai_listing', 25, CURRENT_TIMESTAMP)
            """),
            {"owner": SELLER_A},
        )
    schema_migrations.ensure_schema(migration_engine)

    with Session(migration_engine) as migrated:
        legacy = migrated.get(PlanUsageEvent, "legacy-debit")
        assert legacy is not None
        assert legacy.credits == 25
        assert not legacy.starter_credit
        assert subscriptions.seller_subscription_summary(migrated, SELLER_A)["credits"]["remaining"] == 25


def test_free_balance_survives_assignment_edits_and_paid_cycles(db, monkeypatch):
    from datetime import UTC, datetime

    from anteroom.database import SessionLocal

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    nov = datetime(2026, 11, 15, tzinfo=UTC)
    dec = datetime(2026, 12, 2, tzinfo=UTC)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        subscriptions.charge_ai_listing(db, "free-listing", now=nov)
        db.commit()
        subscriptions.set_seller_plan(SELLER_A, "free", note="Beta seller", db=db)
        subscriptions.set_seller_plan(SELLER_A, "free", note="Updated note", db=db)
        assert subscriptions.seller_subscription_summary(db, SELLER_A, now=nov)["credits"]["remaining"] == 20

        subscriptions.set_seller_plan(SELLER_A, "lister", db=db)
        assert subscriptions.seller_subscription_summary(db, SELLER_A, now=nov)["credits"]["used"] == 0
        subscriptions.charge_ai_listing(db, "paid-listing", now=nov)
        db.commit()
        assert subscriptions.seller_subscription_summary(db, SELLER_A, now=nov)["credits"]["used"] == 5

        subscriptions.set_seller_plan(SELLER_A, "free", db=db)
        assert subscriptions.seller_subscription_summary(db, SELLER_A, now=dec)["credits"]["remaining"] == 20
        assert subscriptions.list_seller_plans(period="2026-12", db=db)["sellers"][0]["credits_used"] == 5


def test_free_starter_credits_are_one_time_and_do_not_reset_next_month(db, monkeypatch):
    from datetime import UTC, datetime

    from anteroom.database import SessionLocal

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    nov = datetime(2026, 11, 15, tzinfo=UTC)
    dec = datetime(2026, 12, 2, tzinfo=UTC)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        for idx in range(5):
            subscriptions.charge_ai_listing(db, f"conv-nov-{idx}", now=nov)
        db.commit()

        # Next month, Free still has 25/25 used and cannot spend more credits.
        dec_summary = subscriptions.seller_subscription_summary(db, SELLER_A, now=dec)
        assert dec_summary["credits"]["one_time"] is True
        assert dec_summary["credits"]["used"] == 25
        assert dec_summary["credits"]["remaining"] == 0
        with pytest.raises(subscriptions.PlanLimitError) as exc_info:
            subscriptions.charge_ai_listing(db, "conv-dec-0", now=dec)
        assert exc_info.value.reason == subscriptions.REASON_CREDIT_LIMIT

        # Upgrading to Lister switches to a fresh monthly allowance in December.
        subscriptions.set_seller_plan(SELLER_A, "lister", db=db)
        lister_summary = subscriptions.seller_subscription_summary(db, SELLER_A, now=dec)
        assert lister_summary["credits"]["one_time"] is False
        assert lister_summary["credits"]["used"] == 0
        assert lister_summary["credits"]["limit"] == 50
        assert subscriptions.charge_ai_listing(db, "conv-dec-0", now=dec) == 5
        db.commit()


@pytest.mark.parametrize(("plan_id", "previous_cap"), [("lister", 100), ("starter", 350)])
def test_paid_tiers_allow_new_items_past_previous_caps(db, monkeypatch, plan_id, previous_cap):
    from anteroom.database import SessionLocal

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    subscriptions.set_seller_plan(SELLER_A, plan_id, db=db)
    period = subscriptions.current_period()
    db.add_all([
        PlanUsageEvent(
            user_id=SELLER_A,
            period=period,
            kind=subscriptions.KIND_LISTED_ITEM,
            conversation_id=f"item-{idx}",
        )
        for idx in range(previous_cap)
    ])
    db.commit()
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        subscriptions.check_listed_item_allowance(db, "new-item")
        subscriptions.require_and_record_listed_item(db, "new-item", marketplace="ebay")
        db.commit()

        summary = subscriptions.seller_subscription_summary(db, SELLER_A)
        assert summary["listed_items"] == {"used": previous_cap + 1, "limit": None, "remaining": None}
        assert summary["credits"]["used"] == 0


def test_measure_read_meters_refunds_on_failure_and_skips_non_yardstick_photos(db, monkeypatch, tmp_path):
    from pathlib import Path

    from anteroom.database import SessionLocal
    from anteroom.services import measure_read

    fake_img = tmp_path / "item.jpg"
    fake_img.write_bytes(_jpeg_bytes())

    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    subscriptions.set_seller_plan(SELLER_A, "lister", db=db)

    # 1. No yardstick photo found -> 0 credits charged.
    monkeypatch.setattr(measure_read, "_search_photos", lambda _paths, _workdir: [])
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        empty = asyncio.run(measure_read.read_measurements(object(), [Path(fake_img)], "top", conversation_id="c1"))
    assert empty == {"photos_read": 0, "measurements": {}}
    assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 0

    # 2. Yardstick found + vision call fails -> reserved 4 credits are refunded automatically.
    fake_photos = [{"number": 1, "overview": str(fake_img), "sticks": []}]
    monkeypatch.setattr(measure_read, "_search_photos", lambda _paths, _workdir: fake_photos)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("vision timeout")

    monkeypatch.setattr(measure_read, "_read_once", boom)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        with pytest.raises(RuntimeError, match="vision timeout"):
            asyncio.run(measure_read.read_measurements(object(), [Path(fake_img)], "top", conversation_id="c1"))
    assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 0

    # 3. Yardstick found + vision succeeds -> 4 credits charged.
    async def ok_read(*_args, **_kwargs):
        return {"pit_to_pit": 20.5, "length": 27.0}

    monkeypatch.setattr(measure_read, "_read_once", ok_read)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        result = asyncio.run(measure_read.read_measurements(object(), [Path(fake_img)], "top", conversation_id="c1"))
    assert result["photos_read"] == 1
    assert subscriptions.credits_used(db, SELLER_A, subscriptions.current_period()) == 4


def test_comps_refresh_and_feature_entitlements(db, monkeypatch):
    from anteroom.database import SessionLocal

    # While enforcement is off, feature gates do not block Lister/Growth/Free.
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        subscriptions.require_feature(db, "growth_automations")
        subscriptions.require_feature(db, "plaid_expenses")
        subscriptions.require_feature(db, "mcp_access")
        charge = subscriptions.charge_comps_refresh(db, "conv-comps")
        assert charge is not None
        assert charge.credits == 2
        assert subscriptions.seller_subscription_summary(db, SELLER_A)["credits"]["used"] == 2
        subscriptions.set_seller_plan(SELLER_A, "lister", db=db)
        subscriptions.refund_comps_refresh(db, "conv-comps", charge)
        subscriptions.set_seller_plan(SELLER_A, "free", db=db)
        assert subscriptions.seller_subscription_summary(db, SELLER_A)["credits"]["used"] == 0

    # When enforcement is active, Lister/Growth are blocked on Pro+ features; Pro & Unlimited pass.
    monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
    subscriptions.set_seller_plan(SELLER_A, "starter", db=db)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        subscriptions.require_feature(db, "core_sync")
        for gated in ("growth_automations", "plaid_expenses", "mcp_access"):
            with pytest.raises(subscriptions.PlanLimitError) as exc_info:
                subscriptions.require_feature(db, gated)
            assert exc_info.value.status_code == 402
            assert exc_info.value.reason == subscriptions.REASON_FEATURE_LOCKED

        subscriptions.set_seller_plan(SELLER_A, "pro", db=db)
        subscriptions.require_feature(db, "growth_automations")
        subscriptions.require_feature(db, "plaid_expenses")
        subscriptions.require_feature(db, "mcp_access")


def test_preparation_credit_replay_across_months_and_allowances(db, monkeypatch):
    from datetime import UTC, datetime

    from anteroom.database import SessionLocal

    nov = datetime(2026, 11, 30, tzinfo=UTC)
    dec = datetime(2026, 12, 1, tzinfo=UTC)
    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        assert subscriptions.charge_ai_listing(db, "draft", reference_id="prep", now=nov) == 5
        assert subscriptions.reserve_comps_refresh(db, "draft", reference_id="prep", now=nov) is not None
        db.rollback()
        assert subscriptions.credits_used(db, SELLER_A, "2026-11") == 0
        assert subscriptions.charge_ai_listing(db, "draft", reference_id="prep", now=nov) == 5
        charge = subscriptions.charge_comps_refresh(db, "draft", reference_id="prep", now=nov)
        assert charge is not None
        for _ in range(4):
            subscriptions.charge_ai_listing(db, "draft", now=nov)
        db.commit()
        monkeypatch.setattr(subscriptions, "PLAN_LIMITS_ENFORCED", True)
        assert subscriptions.charge_ai_listing(db, "draft", reference_id="prep", now=dec) == 0
        assert subscriptions.charge_comps_refresh(db, "draft", reference_id="prep", now=dec) == charge
        with pytest.raises(ValueError, match="conversation"):
            subscriptions.charge_ai_listing(db, "other", reference_id="prep", now=dec)
        subscriptions.refund_comps_refresh(db, "draft", charge, now=dec)
        subscriptions.refund_comps_refresh(db, "draft", charge, now=dec)
        assert subscriptions.credits_used(db, SELLER_A, "2026-11") == 25
        assert subscriptions.credits_used(db, SELLER_A, "2026-12") == 0
        plan, _ = subscriptions.resolve_plan(db, SELLER_A)
        assert subscriptions.credits_used_for_plan(db, SELLER_A, plan, "2026-12") == 25
        assert subscriptions.charge_comps_refresh(db, "draft", reference_id="prep", now=dec) == charge

    with service_context.use(_ctx(SELLER_B, SessionLocal)):
        with pytest.raises(ValueError, match="seller"):
            subscriptions.refund_comps_refresh(db, "draft", charge, now=dec)
        assert subscriptions.charge_ai_listing(db, "other", reference_id="prep", now=dec) == 5
        db.commit()


def test_manual_comps_searches_are_independent(db):
    from anteroom.database import SessionLocal

    with service_context.use(_ctx(SELLER_A, SessionLocal)):
        first = subscriptions.charge_comps_refresh(db, "draft")
        second = subscriptions.charge_comps_refresh(db, "draft")
        assert first is not None and second is not None and first != second
        subscriptions.refund_comps_refresh(db, "draft", first)
        subscriptions.refund_comps_refresh(db, "draft", first)
        assert subscriptions.credits_used(db, SELLER_A, first.period) == 2


def test_concurrent_comps_charge_and_refund(db):
    from concurrent.futures import ThreadPoolExecutor

    from anteroom.database import SessionLocal

    def reserve(_):
        with service_context.use(_ctx(SELLER_A, SessionLocal)), SessionLocal() as session:
            return subscriptions.charge_comps_refresh(session, "draft", reference_id="prep")

    def refund(charge):
        with service_context.use(_ctx(SELLER_A, SessionLocal)), SessionLocal() as session:
            subscriptions.refund_comps_refresh(session, "draft", charge)

    with ThreadPoolExecutor(max_workers=4) as pool:
        charges = list(pool.map(reserve, range(4)))
        assert charges[0] is not None and len(set(charges)) == 1
        list(pool.map(refund, charges))
    assert sorted(db.scalars(select(PlanUsageEvent.credits))) == [-2, 2]


def test_preparation_index_upgrades_existing_ledger(engine_at_revision):
    from anteroom.services import schema_migrations

    engine = engine_at_revision("a2f6c9d4e812")
    ledger = PlanUsageEvent.__table__
    with engine.begin() as connection:
        for kind in ("ai_listing", "comps_refresh", "comps_refund", "measurement_read", "photo_studio"):
            connection.execute(ledger.insert().values(
                user_id=SELLER_A, period="2026-11", kind=kind, reference_id="shared",
            ))
    schema_migrations.ensure_schema(engine)
    for kind in ("ai_listing", "comps_refresh", "comps_refund"):
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as connection:
            connection.execute(ledger.insert().values(
                user_id=SELLER_A, period="2026-12", kind=kind, reference_id="shared",
            ))
    with engine.begin() as connection:
        for kind in ("measurement_read", "photo_studio"):
            connection.execute(ledger.insert().values(
                user_id=SELLER_A, period="2026-11", kind=kind, reference_id="shared",
            ))
        assert connection.scalar(select(sa.func.count()).select_from(ledger)) == 7
