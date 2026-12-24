"""Direct order-line ledger and seller-reviewed sale alerts. No buyer details."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned

SALE_STATES = ("new", "dismissed")
ORDER_STATUSES = ("paid", "partially_refunded", "cancelled", "refunded", "cancellation_pending")
PAID_STATUSES = ("paid", "partially_refunded")
# Who reported the sale: a marketplace (webhook, order read, Chrome), the
# seller through Mark as sold, or Vendoo's imported history, kept once (see
# vendoo_sales_archive). "other" is a sale off every marketplace.
SALE_SOURCES = ("marketplace", "seller", "vendoo")
OTHER_MARKETPLACE = "other"


class MarketplaceSale(SellerOwned, Base):
    __tablename__ = "marketplace_sales"
    __table_args__ = (
        UniqueConstraint("user_id", "marketplace", "order_id", "line_id", name="uq_marketplace_sales_order_line"),
        Index("ix_marketplace_sales_state", "state"),
        Index("ix_marketplace_sales_owner_market_listing", "user_id", "marketplace", "listing_id"),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_marketplace_sales_seller_conversation_id", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "connection_id"], ["marketplace_connections.user_id", "marketplace_connections.id"],
            name="fk_marketplace_sales_seller_connection_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    marketplace: Mapped[str] = mapped_column(String, nullable=False)
    connection_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("marketplace_connections.id", ondelete="SET NULL", name="fk_marketplace_sales_connection_id"),
        nullable=True,
        index=True,
    )
    # eBay order ID / Etsy receipt ID, and the line within it.
    order_id: Mapped[str] = mapped_column(String, nullable=False)
    line_id: Mapped[str] = mapped_column(String, nullable=False)
    # The marketplace's own listing ID (eBay item ID, Etsy listing_id).
    listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_status: Mapped[str] = mapped_column(String, nullable=False, default="paid", server_default="paid")
    order_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    order_observed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    financials: Mapped[Any] = mapped_column(JSON, nullable=True)
    financial_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # The local item matched by its validated marketplace listing identity.
    conversation_id: Mapped[str | None] = mapped_column(String, ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True)
    state: Mapped[str] = mapped_column(String, nullable=False, default="new")
    sold_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source: Mapped[str] = mapped_column(String, nullable=False, default="marketplace", server_default="marketplace")

    @property
    def is_order_backed(self) -> bool:
        """True for a real order, not a listing a check found marked sold.

        A check that reads a listing as sold has no order of its own: it names
        the listing as both order and line. A marketplace order, a webhook and
        the seller's Mark as sold all carry their own order or line identity,
        or recorded amounts.
        """
        return bool(self.financials or (self.order_id and self.order_id != self.line_id))


class SaleSyncEvent(SellerOwned, Base):
    """Unified 60-day sale detection tracker: per-marketplace auto-delist and auto-adjust quantity outcomes."""

    __tablename__ = "sale_sync_events"
    __table_args__ = (
        Index("ix_sale_sync_events_owner_created", "user_id", "created_at"),
        Index("ix_sale_sync_events_sale_target", "user_id", "sale_id", "target_marketplace"),
        Index("uq_sale_sync_events_seller_sale_target_action", "user_id", "sale_id", "target_marketplace", "action",
              unique=True),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_sale_sync_events_seller_conversation_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    sale_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    conversation_id: Mapped[str | None] = mapped_column(String, ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True)
    sku: Mapped[str | None] = mapped_column(String, nullable=True)
    sold_marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    target_marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    # delist, adjust_quantity, mercari_relist
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    target_listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    new_listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    previous_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # pending, succeeded, failed, skipped, retrying
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    native_job_id: Mapped[str | None] = mapped_column(String, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

