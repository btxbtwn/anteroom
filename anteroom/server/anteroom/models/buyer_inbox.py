"""Seller-scoped buyer messages, incoming offers, replies and sync state."""

# Legacy schema only: the Buyer Inbox feature is retired from the production app.
# These table definitions stay so the Alembic history and database metadata agree;
# no service, route or marketplace reader uses them.
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned

MARKETPLACES = ("ebay", "etsy", "poshmark", "mercari", "depop")


class BuyerInboxThread(SellerOwned, Base):
    __tablename__ = "buyer_inbox_threads"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_buyer_inbox_threads_seller_id"),
        UniqueConstraint("user_id", "marketplace", "external_thread_id",
                         name="uq_buyer_inbox_threads_external"),
        CheckConstraint("marketplace IN ('ebay', 'etsy', 'poshmark', 'mercari', 'depop')",
                        name="ck_buyer_inbox_thread_marketplace"),
        Index("ix_buyer_inbox_threads_activity", "user_id", "last_activity_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    marketplace: Mapped[str] = mapped_column(String(16), nullable=False)
    external_thread_id: Mapped[str] = mapped_column(String(256), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(String, index=True)
    listing_id: Mapped[str | None] = mapped_column(String(256))
    buyer_name: Mapped[str | None] = mapped_column(String(200))
    listing_title: Mapped[str | None] = mapped_column(String(500))
    unread_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class BuyerInboxMessage(SellerOwned, Base):
    __tablename__ = "buyer_inbox_messages"
    __table_args__ = (
        UniqueConstraint("user_id", "thread_id", "external_message_id",
                         name="uq_buyer_inbox_messages_external"),
        ForeignKeyConstraint(["user_id", "thread_id"], ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                             ondelete="CASCADE", name="fk_buyer_inbox_messages_seller_thread",
                             deferrable=True, initially="DEFERRED"),
        CheckConstraint("direction IN ('buyer', 'seller')", name="ck_buyer_inbox_message_direction"),
        CheckConstraint("kind IN ('message', 'offer')", name="ck_buyer_inbox_message_kind"),
        CheckConstraint("offer_amount_cents IS NULL OR offer_amount_cents > 0",
                        name="ck_buyer_inbox_message_offer_amount"),
        Index("ix_buyer_inbox_messages_thread_created", "user_id", "thread_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(String, nullable=False)
    external_message_id: Mapped[str] = mapped_column(String(256), nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False, default="buyer")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="message")
    body: Mapped[str | None] = mapped_column(Text)
    offer_amount_cents: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(String(3))
    unread: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class BuyerInboxReply(SellerOwned, Base):
    __tablename__ = "buyer_inbox_replies"
    __table_args__ = (
        UniqueConstraint("user_id", "client_request_id", name="uq_buyer_inbox_replies_request"),
        ForeignKeyConstraint(["user_id", "thread_id"], ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                             ondelete="CASCADE", name="fk_buyer_inbox_replies_seller_thread",
                             deferrable=True, initially="DEFERRED"),
        CheckConstraint("status IN ('pending', 'sent', 'failed', 'unconfirmed')",
                        name="ck_buyer_inbox_reply_status"),
        Index("ix_buyer_inbox_replies_thread", "user_id", "thread_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(String, nullable=False)
    client_request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", server_default="pending")
    error_class: Mapped[str | None] = mapped_column(String(32))
    external_message_id: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)


class BuyerInboxSource(SellerOwned, Base):
    __tablename__ = "buyer_inbox_sources"
    __table_args__ = (
        UniqueConstraint("user_id", "marketplace", name="uq_buyer_inbox_sources_marketplace"),
        CheckConstraint("marketplace IN ('ebay', 'etsy', 'poshmark', 'mercari', 'depop')",
                        name="ck_buyer_inbox_source_marketplace"),
        CheckConstraint("state IN ('connected', 'signed_out', 'error', 'unavailable')",
                        name="ck_buyer_inbox_source_state"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    marketplace: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="unavailable")
    error_code: Mapped[str | None] = mapped_column(String(32))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)


class BuyerInboxOfferAction(SellerOwned, Base):
    """One seller-confirmed accept, decline or counter of an incoming buyer offer."""

    __tablename__ = "buyer_inbox_offer_actions"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_buyer_inbox_offer_actions_seller_id"),
        UniqueConstraint("user_id", "client_request_id", name="uq_buyer_inbox_offer_actions_request"),
        ForeignKeyConstraint(["user_id", "thread_id"], ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                             ondelete="CASCADE", name="fk_buyer_inbox_offer_actions_seller_thread",
                             deferrable=True, initially="DEFERRED"),
        CheckConstraint("action IN ('accept', 'decline', 'counter')",
                        name="ck_buyer_inbox_offer_action_kind"),
        CheckConstraint("status IN ('pending', 'sent', 'failed', 'unconfirmed')",
                        name="ck_buyer_inbox_offer_action_status"),
        CheckConstraint("counter_amount_cents IS NULL OR counter_amount_cents > 0",
                        name="ck_buyer_inbox_offer_action_counter_amount"),
        Index("ix_buyer_inbox_offer_actions_thread", "user_id", "thread_id", "created_at"),
        Index("ix_buyer_inbox_offer_actions_message", "user_id", "message_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(String, nullable=False)
    message_id: Mapped[str] = mapped_column(String, nullable=False)
    marketplace: Mapped[str] = mapped_column(String(16), nullable=False)
    listing_id: Mapped[str | None] = mapped_column(String(256))
    action: Mapped[str] = mapped_column(String(8), nullable=False)
    offer_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    counter_amount_cents: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(String(3))
    floor_cents: Mapped[int | None] = mapped_column(Integer)
    listing_price_cents: Mapped[int | None] = mapped_column(Integer)
    client_request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", server_default="pending")
    error_class: Mapped[str | None] = mapped_column(String(32))
    external_receipt_id: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class BuyerOfferRule(SellerOwned, Base):
    """Opt-in per-marketplace recommendation rule for incoming buyer offers."""

    __tablename__ = "buyer_offer_rules"
    __table_args__ = (
        UniqueConstraint("user_id", "marketplace", name="uq_buyer_offer_rules_marketplace"),
        UniqueConstraint("user_id", "id", name="uq_buyer_offer_rules_seller_id"),
        CheckConstraint("marketplace IN ('ebay', 'poshmark', 'mercari', 'depop')",
                        name="ck_buyer_offer_rule_marketplace"),
        CheckConstraint("below_band_action IN ('decline', 'leave_unanswered')",
                        name="ck_buyer_offer_rule_below_action"),
        CheckConstraint("floor_cents IS NULL OR floor_cents > 0",
                        name="ck_buyer_offer_rule_floor"),
        CheckConstraint("counter_band_min_cents > 0",
                        name="ck_buyer_offer_rule_band_min"),
        CheckConstraint("counter_band_max_cents >= counter_band_min_cents",
                        name="ck_buyer_offer_rule_band_order"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    marketplace: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    floor_cents: Mapped[int | None] = mapped_column(Integer)
    counter_band_min_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    counter_band_max_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    below_band_action: Mapped[str] = mapped_column(
        String(16), nullable=False, default="decline", server_default="decline",
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class BuyerOfferRuleDecision(SellerOwned, Base):
    """One recorded rule evaluation for an incoming offer, including no-action reasons."""

    __tablename__ = "buyer_offer_rule_decisions"
    __table_args__ = (
        UniqueConstraint("user_id", "message_id", name="uq_buyer_offer_rule_decisions_message"),
        UniqueConstraint("user_id", "id", name="uq_buyer_offer_rule_decisions_seller_id"),
        ForeignKeyConstraint(["user_id", "rule_id"], ["buyer_offer_rules.user_id", "buyer_offer_rules.id"],
                             ondelete="CASCADE", name="fk_buyer_offer_rule_decisions_rule",
                             deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "thread_id"], ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                             ondelete="CASCADE", name="fk_buyer_offer_rule_decisions_thread",
                             deferrable=True, initially="DEFERRED"),
        CheckConstraint("recommendation IN ('accept', 'counter', 'decline', 'leave_unanswered', 'none')",
                        name="ck_buyer_offer_rule_decision_recommendation"),
        CheckConstraint("counter_amount_cents IS NULL OR counter_amount_cents > 0",
                        name="ck_buyer_offer_rule_decision_counter_amount"),
        Index("ix_buyer_offer_rule_decisions_thread", "user_id", "thread_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    rule_id: Mapped[str] = mapped_column(String, nullable=False)
    thread_id: Mapped[str] = mapped_column(String, nullable=False)
    message_id: Mapped[str] = mapped_column(String, nullable=False)
    marketplace: Mapped[str] = mapped_column(String(16), nullable=False)
    listing_id: Mapped[str | None] = mapped_column(String(256))
    offer_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    counter_amount_cents: Mapped[int | None] = mapped_column(Integer)
    floor_cents: Mapped[int | None] = mapped_column(Integer)
    listing_price_cents: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(String(3))
    recommendation: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str | None] = mapped_column(String(240))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class BuyerOfferApproval(SellerOwned, Base):
    """A rule recommendation waiting for the seller's one confirmation."""

    __tablename__ = "buyer_offer_approvals"
    __table_args__ = (
        UniqueConstraint("user_id", "message_id", name="uq_buyer_offer_approvals_message"),
        UniqueConstraint("user_id", "id", name="uq_buyer_offer_approvals_seller_id"),
        ForeignKeyConstraint(["user_id", "rule_id"], ["buyer_offer_rules.user_id", "buyer_offer_rules.id"],
                             ondelete="CASCADE", name="fk_buyer_offer_approvals_rule",
                             deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "decision_id"],
                             ["buyer_offer_rule_decisions.user_id", "buyer_offer_rule_decisions.id"],
                             ondelete="CASCADE", name="fk_buyer_offer_approvals_decision",
                             deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "thread_id"], ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                             ondelete="CASCADE", name="fk_buyer_offer_approvals_thread",
                             deferrable=True, initially="DEFERRED"),
        CheckConstraint("action IN ('accept', 'decline', 'counter')",
                        name="ck_buyer_offer_approval_action"),
        CheckConstraint("status IN ('pending', 'approved', 'dismissed')",
                        name="ck_buyer_offer_approval_status"),
        CheckConstraint("counter_amount_cents IS NULL OR counter_amount_cents > 0",
                        name="ck_buyer_offer_approval_counter_amount"),
        Index("ix_buyer_offer_approvals_status", "user_id", "status", "created_at"),
        Index("ix_buyer_offer_approvals_thread", "user_id", "thread_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    rule_id: Mapped[str] = mapped_column(String, nullable=False)
    decision_id: Mapped[str] = mapped_column(String, nullable=False)
    thread_id: Mapped[str] = mapped_column(String, nullable=False)
    message_id: Mapped[str] = mapped_column(String, nullable=False)
    marketplace: Mapped[str] = mapped_column(String(16), nullable=False)
    listing_id: Mapped[str | None] = mapped_column(String(256))
    conversation_id: Mapped[str | None] = mapped_column(String)
    title: Mapped[str | None] = mapped_column(String(500))
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    offer_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    counter_amount_cents: Mapped[int | None] = mapped_column(Integer)
    floor_cents: Mapped[int | None] = mapped_column(Integer)
    listing_price_cents: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD", server_default="USD")
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str | None] = mapped_column(String(240))
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", server_default="pending")
    action_id: Mapped[str | None] = mapped_column(String)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
