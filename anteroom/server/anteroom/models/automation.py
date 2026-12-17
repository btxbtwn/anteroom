"""Scheduled automations and the original asking price they drop from.

The task and each run live here. Per-item outcomes are written to the existing
``jobs`` table. Listing age comes from the first real listed date (a publish
job, a Vendoo date, then the marketplace row).

``item_price_baselines`` keeps the first asking price. A later drop is taken
from that original price. ``price_repeat`` on the task says whether each cycle
steps down again or the drop happens once.

Marketplace writes stay in ``automation_approvals`` until the seller approves
a specific item and action. A failed relist is recorded for manual recovery.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class Automation(SellerOwned, Base):
    __tablename__ = "automations"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_automations_seller_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # draft until the seller confirms; active runs; paused waits; completed is a one-off that finished.
    status: Mapped[str] = mapped_column(String, nullable=False, default="draft")
    timezone: Mapped[str] = mapped_column(String, nullable=False, default="UTC")
    schedule: Mapped[Any] = mapped_column(JSON, nullable=False)
    filters: Mapped[Any] = mapped_column(JSON, nullable=False)
    actions: Mapped[Any] = mapped_column(JSON, nullable=False)
    marketplaces: Mapped[Any] = mapped_column(JSON, nullable=False)
    # step walks the original price down each cycle. once drops a single time.
    # Empty means the price action's own repeat still applies.
    price_repeat: Mapped[str | None] = mapped_column(String, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class AutomationRun(SellerOwned, Base):
    """One firing of a task.

    ``scheduled_for`` is the slot that was due. A schedule slot is claimed once;
    a second insert for the same task and slot fails, which is what stops a
    restart from running it twice. Missed slots are not each given a row: the
    scheduler fires one catch-up run and moves ``next_run_at`` to the next
    future time.
    """

    __tablename__ = "automation_runs"
    __table_args__ = (
        UniqueConstraint("automation_id", "scheduled_for", name="uq_automation_runs_slot"),
        ForeignKeyConstraint(["user_id", "automation_id"], ["automations.user_id", "automations.id"],
            name="fk_automation_runs_seller_automation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    automation_id: Mapped[str] = mapped_column(String, ForeignKey("automations.id", ondelete="CASCADE"), nullable=False, index=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # schedule or manual. A manual run uses its own slot so it does not consume the next timer fire.
    origin: Mapped[str] = mapped_column(String, nullable=False, default="schedule")
    # running, waiting, completed, failed
    status: Mapped[str] = mapped_column(String, nullable=False, default="running")
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[Any] = mapped_column(JSON, nullable=True)


class AutomationApplication(SellerOwned, Base):
    """Last time an age rule acted on an item.

    The next pass waits until this is ``min_age_days`` old, so a daily check
    does not delist the same listing every morning. A new marketplace row
    (a new ``created_at``) still has to be old enough on its own.
    """

    __tablename__ = "automation_applications"
    __table_args__ = (
        UniqueConstraint("automation_id", "conversation_id", name="uq_automation_applications_item"),
        ForeignKeyConstraint(["user_id", "automation_id"], ["automations.user_id", "automations.id"],
            name="fk_automation_applications_seller_automation_id", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_automation_applications_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    automation_id: Mapped[str] = mapped_column(String, ForeignKey("automations.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    listed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class AutomationRelistGap(SellerOwned, Base):
    """A marketplace that stayed down after a relist retried it.

    ``state`` is the seller-facing words. An open row (``resolved_at`` empty)
    is what ``anteroom errors list`` and the Automations page show.
    """

    __tablename__ = "automation_relist_gaps"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "automation_id"], ["automations.user_id", "automations.id"],
            name="fk_automation_relist_gaps_seller_automation_id", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_automation_relist_gaps_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    automation_id: Mapped[str] = mapped_column(String, ForeignKey("automations.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    marketplace: Mapped[str] = mapped_column(String, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, default="down, needs relist")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AutomationApproval(SellerOwned, Base):
    """An item, action and marketplace set waiting for the seller's approval."""

    __tablename__ = "automation_approvals"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "automation_id"], ["automations.user_id", "automations.id"],
            name="fk_automation_approvals_seller_automation_id", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_automation_approvals_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    automation_id: Mapped[str] = mapped_column(String, ForeignKey("automations.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    action: Mapped[str] = mapped_column(String, nullable=False, server_default="publish")
    targets: Mapped[Any] = mapped_column(JSON, nullable=False, server_default="{}")
    review_basis: Mapped[str] = mapped_column(String, nullable=False, server_default="")
    marketplaces: Mapped[Any] = mapped_column(JSON, nullable=False)
    # pending, approved, dismissed
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class ItemPriceBaseline(SellerOwned, Base):
    """The asking price a drop is measured from. Set once, never replaced."""

    __tablename__ = "item_price_baselines"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_item_price_baselines_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True, nullable=False)
    original_price: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class ScheduledPublishLog(SellerOwned, Base):
    """Audit log for opt-in scheduled draft publishing attempts and outcomes."""

    __tablename__ = "scheduled_publish_logs"
    __table_args__ = (
        Index("ix_scheduled_publish_logs_owner_created", "user_id", "created_at"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_scheduled_publish_logs_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    marketplaces: Mapped[Any] = mapped_column(JSON, nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # scheduled, unscheduled, publishing, published, failed
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    results: Mapped[Any] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class MarketplaceRelistRule(SellerOwned, Base):
    """Per-marketplace unattended Auto-Relist / eBay Auto-Recreate settings (OFF by default)."""

    __tablename__ = "marketplace_relist_rules"
    __table_args__ = (
        UniqueConstraint("user_id", "marketplace", name="uq_marketplace_relist_rules_seller_market"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    # Minimum 30 days on Poshmark/Mercari/Depop; eBay recreate mode targets ~30m before monthly GTC renewal.
    min_age_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30, server_default="30")
    ebay_recreate_before_gtc_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    daily_cap: Mapped[int] = mapped_column(Integer, nullable=False, default=25, server_default="25")
    refresh_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    replace_locked_copy: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    max_refresh_cycles: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    max_regenerations_per_day: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # None, "percent", or "amount"
    price_adjust_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    price_adjust_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_floor: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Filters: min_likes, max_likes, conditions, min_price, max_price, keywords, labels
    filters: Mapped[Any] = mapped_column(JSON, nullable=False, default=dict)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class ListingRefresh(SellerOwned, Base):
    __tablename__ = "listing_refreshes"
    __table_args__ = (
        UniqueConstraint("user_id", "conversation_id", name="uq_listing_refreshes_item"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_listing_refreshes_seller_conversation_id", deferrable=True, initially="DEFERRED"),
        UniqueConstraint("user_id", "conversation_id", "id", name="uq_listing_refreshes_source"),
        CheckConstraint("attempts >= 0", name="ck_listing_refreshes_attempts"),
        Index("ix_listing_refreshes_owner_status", "user_id", "status", "next_attempt_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    source_revision_id: Mapped[str] = mapped_column(String)
    input_fingerprint: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    copy_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    copy_at: Mapped[datetime | None] = mapped_column(DateTime)
    midpoint: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)
    comps_at: Mapped[datetime | None] = mapped_column(DateTime)
    task_id: Mapped[str | None] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    reason: Mapped[str | None] = mapped_column(Text)
    published_revision_id: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class MarketplaceRefresh(SellerOwned, Base):
    __tablename__ = "marketplace_refreshes"
    __table_args__ = (
        UniqueConstraint("user_id", "conversation_id", "marketplace", name="uq_marketplace_refreshes_item"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_marketplace_refreshes_seller_conversation_id", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "conversation_id", "refresh_id"],
            ["listing_refreshes.user_id", "listing_refreshes.conversation_id", "listing_refreshes.id"],
            name="fk_marketplace_refreshes_source", ondelete="CASCADE"),
        CheckConstraint("cycles >= 0 AND extra_cycles >= 0", name="ck_marketplace_refreshes_cycles"),
        Index("ix_marketplace_refreshes_owner_status", "user_id", "marketplace", "status", "completed_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    marketplace: Mapped[str] = mapped_column(String(32))
    listing_id: Mapped[str] = mapped_column(String)
    refresh_id: Mapped[str] = mapped_column(String, index=True)
    source_revision_id: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    reason: Mapped[str | None] = mapped_column(Text)
    cycles: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    extra_cycles: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    attempt_id: Mapped[str | None] = mapped_column(String)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class MarketplaceRelistLog(SellerOwned, Base):
    """Audit log of unattended auto-relist / eBay recreate attempts, daily caps, and listing ID swaps."""

    __tablename__ = "marketplace_relist_logs"
    __table_args__ = (
        Index("ix_marketplace_relist_logs_owner_market_created", "user_id", "marketplace", "created_at"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_marketplace_relist_logs_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    native_job_id: Mapped[str | None] = mapped_column(String, nullable=True)
    old_listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    new_listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    old_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The price revision this attempt saved and the one it replaced, so an unsettled
    # attempt puts back only its own price.
    price_revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    original_revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Frozen General listing and native preflight binding for a staged replacement.
    candidate: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True, deferred=True)
    # completed, relist_pending, failed, down_needs_relist (older rows may say skipped_active_offer or skipped_offer_unverified)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class DraftScheduleCadence(SellerOwned, Base):
    """Per-seller daily publishing cadence for opt-in scheduled drafts."""

    __tablename__ = "draft_schedule_cadences"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_draft_schedule_cadences_seller"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    daily_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=5, server_default="5")
    window_start: Mapped[str] = mapped_column(String(5), nullable=False, default="09:00", server_default="09:00")
    window_end: Mapped[str] = mapped_column(String(5), nullable=False, default="17:00", server_default="17:00")
    # 0 = Monday .. 6 = Sunday (matches Python date.weekday() and AutomationsPage WEEKDAY_LABELS).
    weekdays: Mapped[Any] = mapped_column(JSON, nullable=False, default=lambda: [0, 1, 2, 3, 4, 5, 6])
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC", server_default="UTC")
    start_next_day: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class RelistScheduleCadence(SellerOwned, Base):
    """Per-seller daily cadence window for spreading unattended Auto-Relists throughout the day."""

    __tablename__ = "relist_schedule_cadences"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_relist_schedule_cadences_seller"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    preparation_daily_cap: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    window_start: Mapped[str] = mapped_column(String(5), nullable=False, default="09:00", server_default="09:00")
    window_end: Mapped[str] = mapped_column(String(5), nullable=False, default="17:00", server_default="17:00")
    # 0 = Monday .. 6 = Sunday (matches Python date.weekday() and AutomationsPage WEEKDAY_LABELS).
    weekdays: Mapped[Any] = mapped_column(JSON, nullable=False, default=lambda: [0, 1, 2, 3, 4, 5, 6])
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC", server_default="UTC")
    start_next_day: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class MarketplaceRelistSchedule(SellerOwned, Base):
    """Upcoming cadence-assigned relist slot for an eligible listing under an enabled Auto-Relist rule."""

    __tablename__ = "marketplace_relist_schedules"
    __table_args__ = (
        UniqueConstraint("user_id", "conversation_id", "marketplace", name="uq_marketplace_relist_schedules_item"),
        Index("ix_marketplace_relist_schedules_owner_due", "user_id", "status", "scheduled_for"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_marketplace_relist_schedules_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    queue_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # scheduled or skipped (skipped hides the item from cadence sync for 24 hours).
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduled", server_default="scheduled")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
