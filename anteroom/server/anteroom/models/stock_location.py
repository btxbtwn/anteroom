from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class StockLocation(SellerOwned, Base):
    """A place the seller keeps stock: a name and the ZIP it ships from.

    Items point at it through ``Conversation.stock_location_id``. It holds no
    street address; label and return addresses stay in each marketplace account.
    """

    __tablename__ = "stock_locations"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_stock_locations_seller_id"),
        UniqueConstraint("user_id", "name", name="uq_stock_locations_seller_name"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    postal_code: Mapped[str] = mapped_column(String(5), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
