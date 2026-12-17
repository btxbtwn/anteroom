"""Register, list and clean up seller push device tokens."""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import cast

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from anteroom.models.conversation import utcnow
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.models.push_notification import SellerPushDevice

TOKEN_PATTERN = re.compile(r"^[0-9a-f]{16,256}$")


def normalize_device_token(token: str) -> str | None:
    value = token.strip().lower()
    return value if TOKEN_PATTERN.fullmatch(value) else None


def register_device(db: Session, *, token: str, platform: str = "ios") -> str:
    normalized = normalize_device_token(token)
    if normalized is None:
        raise ValueError("Enter a valid APNs device token.")
    if platform != "ios":
        raise ValueError("Only iPhone push devices are supported.")
    owner = getattr(db, "user_id", LOCAL_USER_ID)
    if db.get_bind().dialect.name == "postgresql":
        device_id = db.scalar(
            text("SELECT anteroom_private.claim_seller_push_device(:token, :platform)"),
            {"token": normalized, "platform": platform},
        )
        db.commit()
        if not isinstance(device_id, str) or not device_id:
            raise RuntimeError("Push device registration failed.")
        return device_id

    existing = db.scalar(select(SellerPushDevice).where(SellerPushDevice.token == normalized))
    now = utcnow()
    if existing is not None:
        if existing.user_id != owner:
            db.delete(existing)
            db.flush()
            existing = None
        else:
            existing.platform = platform
            existing.last_seen_at = now
            db.commit()
            return existing.id
    device = SellerPushDevice(user_id=owner, token=normalized, platform=platform,
                              created_at=now, last_seen_at=now)
    db.add(device)
    db.commit()
    return device.id


def unregister_device(db: Session, *, token: str) -> bool:
    normalized = normalize_device_token(token)
    if normalized is None:
        return False
    if db.get_bind().dialect.name == "postgresql":
        removed = db.scalar(
            text("SELECT anteroom_private.unregister_seller_push_device(:token)"),
            {"token": normalized},
        )
        db.commit()
        return bool(removed)
    owner = getattr(db, "user_id", LOCAL_USER_ID)
    result = db.execute(delete(SellerPushDevice).where(
        SellerPushDevice.token == normalized,
        or_(SellerPushDevice.user_id == owner, SellerPushDevice.user_id == LOCAL_USER_ID),
    ))
    db.commit()
    return bool(cast(CursorResult[tuple[()]], result).rowcount)


def device_count(db: Session) -> int:
    owner = getattr(db, "user_id", LOCAL_USER_ID)
    return int(db.scalar(select(func.count()).select_from(SellerPushDevice).where(
        SellerPushDevice.user_id == owner,
    )) or 0)


def device_tokens(db: Session, owner: str) -> list[str]:
    return list(db.scalars(select(SellerPushDevice.token).where(
        SellerPushDevice.user_id == owner,
    ).order_by(SellerPushDevice.created_at, SellerPushDevice.id)))


def remove_invalid_tokens(db: Session, owner: str, tokens: Iterable[str]) -> int:
    cleaned = [token for token in tokens if token]
    if not cleaned:
        return 0
    result = db.execute(delete(SellerPushDevice).where(
        SellerPushDevice.user_id == owner, SellerPushDevice.token.in_(cleaned),
    ))
    db.commit()
    return int(cast(CursorResult[tuple[()]], result).rowcount or 0)
