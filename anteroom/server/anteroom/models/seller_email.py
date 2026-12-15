"""Opt-in seller email preferences and delivery records."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, Index, Integer, String, false, text
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class SellerEmailPreference(SellerOwned, Base):
    __tablename__ = "seller_email_preferences"
    __table_args__ = (
        CheckConstraint("format IN ('html', 'plain')", name="ck_seller_email_format"),
        CheckConstraint("digest_hour BETWEEN 0 AND 23", name="ck_seller_email_digest_hour"),
        Index("ix_seller_email_preferences_due", "next_check_at",
              postgresql_where=text("enabled"), sqlite_where=text("enabled")),
    )

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    kinds: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    format: Mapped[str] = mapped_column(String(8), nullable=False, default="html", server_default="html")
    include_sku: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    include_prices: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    include_marketplace_status: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(),
    )
    digest_hour: Mapped[int] = mapped_column(Integer, nullable=False, default=8, server_default="8")
    weekly_review_day: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    timezone: Mapped[str | None] = mapped_column(String(64))
    sales_started_at: Mapped[datetime | None] = mapped_column(DateTime)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_digest_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class SellerEmailDelivery(SellerOwned, Base):
    """References and send results only. Message contents and recipients are ephemeral."""

    __tablename__ = "seller_email_deliveries"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'sent', 'failed', 'skipped')", name="ck_seller_email_delivery_status"),
        # Keep delivery history for the send limits and allow another delivery
        # when an issue clears and then returns.
        Index("uq_seller_email_open_delivery", "user_id", "kind", "dedup_key", unique=True,
              postgresql_where=text("cleared_at IS NULL"), sqlite_where=text("cleared_at IS NULL")),
        Index("ix_seller_email_delivery_history", "created_at", "user_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", server_default="pending")
    error_class: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime)
