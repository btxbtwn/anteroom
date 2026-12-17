"""Opt-in seller push preferences, device tokens and delivery records."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class SellerPushPreference(SellerOwned, Base):
    __tablename__ = "seller_push_preferences"
    __table_args__ = (
        Index(
            "ix_seller_push_preferences_due", "next_check_at",
            postgresql_where=text("enabled"), sqlite_where=text("enabled"),
        ),
    )

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    kinds: Mapped[dict[str, bool]] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    sales_started_at: Mapped[datetime | None] = mapped_column(DateTime)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class SellerPushDevice(SellerOwned, Base):
    """One signed-in iPhone's APNs token. The token is never returned to clients or logged."""

    __tablename__ = "seller_push_devices"
    __table_args__ = (
        UniqueConstraint("token", name="uq_seller_push_devices_token"),
        CheckConstraint("platform IN ('ios')", name="ck_seller_push_device_platform"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    token: Mapped[str] = mapped_column(String(256), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False, default="ios", server_default="ios")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class SellerPushDelivery(SellerOwned, Base):
    """Dedupe and delivery journal for seller push notifications."""

    __tablename__ = "seller_push_deliveries"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'sent', 'failed', 'skipped')", name="ck_seller_push_delivery_status"),
        Index("uq_seller_push_open_delivery", "user_id", "kind", "dedup_key", unique=True,
              postgresql_where=text("cleared_at IS NULL"), sqlite_where=text("cleared_at IS NULL")),
        Index("ix_seller_push_delivery_history", "created_at", "user_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending", server_default="pending")
    error_class: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime)

