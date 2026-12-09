"""Shared read-only catalog of active wholesale sourcing lots (e.g., PaperCrane).

Populated by the background sourcing catalog worker (``services/sourcing_catalog.py``)
and read by sellers over MCP (``services/mcp_sourcing_tools.py``). Contains only
public supplier listing metadata—no seller PII or secrets.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import utcnow


class SourcingLot(Base):
    __tablename__ = "sourcing_lots"
    __table_args__ = (
        UniqueConstraint("supplier", "external_id", name="uq_sourcing_lots_supplier_external_id"),
        Index("ix_sourcing_lots_supplier_status", "supplier", "status"),
        Index("ix_sourcing_lots_landed_per_pc", "supplier", "status", "est_landed_per_pc_cents"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True, nullable=False)
    supplier: Mapped[str] = mapped_column(String(40), nullable=False)
    external_id: Mapped[str] = mapped_column(String(80), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    department: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    grade: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    seller_handle: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    seller_state: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    size_range: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    weight_oz: Mapped[int | None] = mapped_column(Integer, nullable=True)
    box_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    est_shipping_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    est_landed_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    est_landed_per_pc_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    saves_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    posted_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    images_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    videos_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "supplier": self.supplier,
            "external_id": self.external_id,
            "title": self.title,
            "url": self.url,
            "status": self.status,
            "category": self.category,
            "department": self.department,
            "grade": self.grade.upper() if self.grade else "",
            "seller": self.seller_handle,
            "state": self.seller_state,
            "size_range": self.size_range,
            "price_usd": round(self.price_cents / 100.0, 2),
            "qty": self.qty,
            "base_per_pc_usd": round((self.price_cents / 100.0) / self.qty, 2) if self.qty > 0 else 0.0,
            "weight_lbs": round((self.weight_oz or 0) / 16.0, 1) if self.weight_oz is not None else None,
            "box_count": self.box_count,
            "est_shipping_usd": round(self.est_shipping_cents / 100.0, 2),
            "est_landed_usd": round(self.est_landed_cents / 100.0, 2),
            "est_landed_per_pc_usd": round(self.est_landed_per_pc_cents / 100.0, 2),
            "saves": self.saves_count,
            "photo_count": len(self.images_json or []),
            "video_count": len(self.videos_json or []),
            "posted_at": self.posted_at,
            "first_seen_at": self.first_seen_at.isoformat() if self.first_seen_at else None,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
        }
