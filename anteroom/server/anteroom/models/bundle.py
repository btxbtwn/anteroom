"""Components linked to a bundle draft listing."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class BundleComponent(SellerOwned, Base):
    """One source item and its cost share inside a bundle listing."""

    __tablename__ = "bundle_components"
    __table_args__ = (
        UniqueConstraint("user_id", "bundle_conversation_id", "component_conversation_id",
                         name="uq_bundle_components_owner_bundle_item"),
        UniqueConstraint("user_id", "component_conversation_id",
                         name="uq_bundle_components_owner_component"),
        UniqueConstraint("user_id", "id", name="uq_bundle_components_seller_id"),
        ForeignKeyConstraint(["user_id", "bundle_conversation_id"], ["conversations.user_id", "conversations.id"],
                             name="fk_bundle_components_seller_bundle", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "component_conversation_id"], ["conversations.user_id", "conversations.id"],
                             name="fk_bundle_components_seller_component", deferrable=True, initially="DEFERRED"),
        Index("ix_bundle_components_bundle", "bundle_conversation_id"),
        Index("ix_bundle_components_component", "component_conversation_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    bundle_conversation_id: Mapped[str] = mapped_column(
        String, ForeignKey("conversations.id", ondelete="CASCADE", name="fk_bundle_components_bundle"), nullable=False,
    )
    component_conversation_id: Mapped[str] = mapped_column(
        String, ForeignKey("conversations.id", ondelete="CASCADE", name="fk_bundle_components_component"), nullable=False,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    cost_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
