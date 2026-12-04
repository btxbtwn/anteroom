"""Authenticate opt-out links without placing an address in the URL."""
from __future__ import annotations

import hmac
import os
import re
from uuid import UUID

from anteroom.config import HOSTED_URL

_TOKEN = re.compile(r"([0-9a-f]{32})\.([0-9a-f]{64})")
UNSUBSCRIBE_PATH = "/api/email-alerts/unsubscribe/"


def _secret() -> bytes | None:
    value = os.environ.get("ANTEROOM_SELLER_EMAIL_UNSUBSCRIBE_SECRET", "").encode()
    return value if len(value) >= 32 else None


def unsubscribe_available() -> bool:
    return _secret() is not None


def _signature(secret: bytes, owner_hex: str) -> str:
    return hmac.digest(secret, f"seller-email-unsubscribe/v1/{owner_hex}".encode(), "sha256").hex()


def unsubscribe_link(owner: str) -> str | None:
    secret = _secret()
    if secret is None:
        return None
    owner_hex = UUID(owner).hex
    return f"{HOSTED_URL}{UNSUBSCRIBE_PATH}{owner_hex}.{_signature(secret, owner_hex)}"


def unsubscribe_owner(token: str) -> str | None:
    secret = _secret()
    match = _TOKEN.fullmatch(token)
    if secret is None or match is None:
        return None
    owner_hex, signature = match.groups()
    if not hmac.compare_digest(signature, _signature(secret, owner_hex)):
        return None
    return str(UUID(hex=owner_hex))
