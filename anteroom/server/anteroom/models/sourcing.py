from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Float, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class SourceBox(SellerOwned, Base):
    """Retired wholesale box table (#2681).

    Data was migrated into label-linked ``business_expenses`` rows in revision
    ``c9d4e2a8f1b0``. Kept in SQLAlchemy metadata solely until the follow-up
    ``CONTRACT_AFTER`` release drops ``conversations.box_id`` and ``source_boxes``.
    """

    __tablename__ = "source_boxes"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_source_boxes_seller_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    store: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    url: Mapped[str | None] = mapped_column(String, nullable=True)
    price: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    shipping: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # The carrier's list rate the buy list estimated from when the box was
    # bought, so what the store actually charged can tune later estimates.
    list_shipping: Mapped[float | None] = mapped_column(Float, nullable=True)
    pieces: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Pieces that arrived not worth listing: stained, torn, wrong item. Their
    # cost lands on the pieces that can sell.
    unsellable: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What the buy list expected one piece to sell for when the box was bought,
    # so real sales can show how far off the estimates run.
    estimate_per_piece: Mapped[float | None] = mapped_column(Float, nullable=True)
    bought_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, nullable=True)
