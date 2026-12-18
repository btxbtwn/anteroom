"""Hashed tokens that let Anteroom Bridge poll the hosted browser relay itself.

A token binds one seller/browser account so the extension background worker can
receive approved marketplace commands while no Anteroom tab is open. Only its
SHA-256 hash is stored; the raw token lives in the extension's trusted storage.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned


class BrowserRelayToken(SellerOwned, Base):
    __tablename__ = "browser_relay_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_browser_relay_tokens_hash"),
        Index("ix_browser_relay_tokens_owner_expires", "user_id", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
