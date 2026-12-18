"""Scoped, hashed tokens that let Anteroom Bridge's background worker poll the hosted relay.

The signed-in page mints one for its own seller/browser account after the
extension's remembered approval exists. Only the SHA-256 of the secret part is
stored; the raw token lives in the extension's trusted storage and only reaches
the relay next/heartbeat/replies and approved job-photo routes. It is not a
Supabase session and cannot call any other API route.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import hashlib
import re
import secrets
from uuid import UUID

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.orm import Session

from anteroom.models.browser_relay import BrowserRelayToken
from anteroom.models.conversation import utcnow
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.services.service_context import current

TOKEN_TTL_S = 30 * 24 * 60 * 60
_SECRET_MIN = 20
_SECRET_MAX = 200
_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class BrowserRelayTokenError(ValueError):
    """Invalid browser relay token input or execution context."""


@dataclass(frozen=True)
class RelayTokenIdentity:
    seller_id: str
    account_id: str


def _seller_id() -> str:
    ctx = current()
    if ctx is None or not ctx.seller_id or ctx.seller_id == LOCAL_USER_ID:
        raise BrowserRelayTokenError("Browser relay tokens require a hosted seller account.")
    return ctx.seller_id


def _parse(raw_token: str | None) -> tuple[str, str] | None:
    owner_part, dot, secret_part = str(raw_token or "").strip().partition(".")
    if (not dot or not (_SECRET_MIN <= len(secret_part) <= _SECRET_MAX)
            or not _SECRET_RE.fullmatch(secret_part)):
        return None
    try:
        owner = str(UUID(owner_part))
    except ValueError:
        return None
    if owner == LOCAL_USER_ID:
        return None
    return owner, secret_part


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def mint_token(db: Session, account_id: str) -> dict[str, str]:
    """Mint one token for the signed-in seller's own browser account."""
    seller = _seller_id()
    ctx = current()
    try:
        account = str(UUID(str(account_id)))
    except ValueError:
        raise BrowserRelayTokenError("Invalid browser account.") from None
    if account != seller or (ctx is not None and ctx.acting_user_id != seller):
        raise BrowserRelayTokenError("The browser account does not match the signed-in seller.")
    now = utcnow()
    db.execute(delete(BrowserRelayToken).where(
        BrowserRelayToken.user_id == seller,
        or_(BrowserRelayToken.expires_at <= now, BrowserRelayToken.revoked_at.is_not(None)),
    ))
    live_tokens = db.scalars(select(BrowserRelayToken).where(
        BrowserRelayToken.user_id == seller,
        BrowserRelayToken.expires_at > now,
        BrowserRelayToken.revoked_at.is_(None),
    ).order_by(BrowserRelayToken.created_at.asc())).all()
    for stale in live_tokens[:max(0, len(live_tokens) - 19)]:
        db.delete(stale)
    secret = secrets.token_urlsafe(32)
    expires_at = now + timedelta(seconds=TOKEN_TTL_S)
    db.add(BrowserRelayToken(
        user_id=seller, token_hash=_hash(secret), created_at=now, expires_at=expires_at,
    ))
    db.commit()
    return {"token": f"{seller}.{secret}", "expires_at": expires_at.isoformat()}


def authenticate(engine, raw_token: str | None) -> RelayTokenIdentity | None:
    """Resolve an active token to its seller/account without needing a session."""
    parsed = _parse(raw_token)
    if parsed is None:
        return None
    owner, secret = parsed
    expected_hash = _hash(secret)
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            ok = bool(conn.scalar(
                text("SELECT anteroom_private.resolve_browser_relay_token(:owner, :hash)"),
                {"owner": owner, "hash": expected_hash},
            ))
        else:
            now = utcnow()
            ok = conn.scalar(select(BrowserRelayToken.id).where(
                BrowserRelayToken.user_id == owner,
                BrowserRelayToken.token_hash == expected_hash,
                BrowserRelayToken.revoked_at.is_(None),
                BrowserRelayToken.expires_at > now,
            ).limit(1)) is not None
    return RelayTokenIdentity(owner, owner) if ok else None


def revoke(engine, raw_token: str | None) -> bool:
    """Revoke one presented token so it can no longer poll the relay."""
    parsed = _parse(raw_token)
    if parsed is None:
        return False
    owner, secret = parsed
    expected_hash = _hash(secret)
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            return bool(conn.scalar(
                text("SELECT anteroom_private.revoke_browser_relay_token(:owner, :hash)"),
                {"owner": owner, "hash": expected_hash},
            ))
        result = conn.execute(update(BrowserRelayToken).where(
            BrowserRelayToken.user_id == owner,
            BrowserRelayToken.token_hash == expected_hash,
            BrowserRelayToken.revoked_at.is_(None),
        ).values(revoked_at=utcnow()))
        return (result.rowcount or 0) == 1
