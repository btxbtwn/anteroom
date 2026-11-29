"""Verified marketplace account connections and retained ended listing history."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned

CONNECTION_STATUSES = ("active", "disconnected", "revoked")


class MarketplaceConnection(SellerOwned, Base):
    """One verified marketplace account bound to this seller.

    Tokens live in the Mac Keychain or hosted Vault, keyed by this row's ``id``.
    Disconnecting marks the row ``disconnected`` rather than deleting it so
    historical listings and sales keep their seller-of-record reference.
    """

    __tablename__ = "marketplace_connections"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_marketplace_connections_seller_id"),
        UniqueConstraint("user_id", "marketplace", "account_id", name="uq_marketplace_connections_account"),
        Index("ix_marketplace_connections_owner_market_status", "user_id", "marketplace", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    # The marketplace's immutable account identity (eBay userId, Etsy shop_id).
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # Secondary marketplace user identity when separate from account_id (Etsy userId).
    external_user_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", server_default="active")
    connected_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class MarketplaceListingHistory(SellerOwned, Base):
    """Ended or replaced direct marketplace listings retained for order/return attribution."""

    __tablename__ = "marketplace_listing_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "conversation_id"],
            ["conversations.user_id", "conversations.id"],
            name="fk_marketplace_listing_history_seller_conversation_id",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["user_id", "connection_id"],
            ["marketplace_connections.user_id", "marketplace_connections.id"],
            name="fk_marketplace_listing_history_seller_connection_id",
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("ix_marketplace_listing_history_item_market", "conversation_id", "marketplace"),
        Index("ix_marketplace_listing_history_market_listing", "marketplace", "listing_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    conversation_id: Mapped[str] = mapped_column(
        String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    connection_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("marketplace_connections.id", ondelete="SET NULL", name="fk_marketplace_listing_history_connection_id"),
        nullable=True,
        index=True,
    )
    listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    listing_url: Mapped[str | None] = mapped_column(String, nullable=True)
    ebay_sku: Mapped[str | None] = mapped_column(String, nullable=True)
    ebay_offer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    ebay_listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    etsy_shop_id: Mapped[str | None] = mapped_column(String, nullable=True)
    listed_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    listed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    end_reason: Mapped[str] = mapped_column(String(32), nullable=False, default="delisted", server_default="delisted")
