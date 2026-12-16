"""The last successful sale check for each marketplace, per seller.

Chrome-backed sales checks run only while a seller's Chrome is connected.
Recording the last success lets Today warn when checks stop while live listings
remain on that marketplace.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class MarketplaceSaleCheck(SellerOwned, Base):
    __tablename__ = "marketplace_sale_checks"
    __table_args__ = (
        UniqueConstraint("user_id", "marketplace", name="uq_marketplace_sale_checks_owner_market"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    last_success_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
