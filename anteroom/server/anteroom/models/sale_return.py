"""A return recorded against one sale: reason, restock, and return shipping."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class SaleReturn(SellerOwned, Base):
    """Seller-recorded return and restock state for a sales-ledger line.

    Buyer details are never stored. The refund total lives on the sale's
    financials; this row records the return reason, condition, restock
    location, and return shipping expense link.
    """

    __tablename__ = "sale_returns"
    __table_args__ = (
        UniqueConstraint("user_id", "sale_id", name="uq_sale_returns_owner_sale"),
        UniqueConstraint("user_id", "id", name="uq_sale_returns_seller_id"),
        Index("ix_sale_returns_sale_id", "sale_id"),
        Index("ix_sale_returns_conversation_id", "conversation_id"),
    )

    id: Mapped[str] = mapped_column(
        String, primary_key=True, default=new_id, nullable=False
    )
    sale_id: Mapped[str] = mapped_column(
        String, ForeignKey("marketplace_sales.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    returned_condition: Mapped[str | None] = mapped_column(String(128), nullable=True)
    refund_cents: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    return_shipping_cents: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    restock_location_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("stock_locations.id", ondelete="SET NULL"),
        nullable=True,
    )
    return_expense_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("business_expenses.id", ondelete="SET NULL"),
        nullable=True,
    )
    restocked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )
