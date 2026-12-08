"""Cross-component request and background-task correlation IDs.

Uses a short non-UUID token (``corr-<16 hex>``) so Fly.io's PII UUID scrubber
in ``hosted_logging.py`` preserves it verbatim while keeping seller identities
out of logs and error alerts.
"""

from __future__ import annotations

import contextvars
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

CORRELATION_HEADER = "X-Anteroom-Correlation-ID"
CORRELATION_HEADER_BYTES = b"x-anteroom-correlation-id"
_FALLBACK_HEADER_BYTES = b"x-request-id"

# Strict ASCII allowlist prevents header/log injection from untrusted clients.
_VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$")

_current_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "anteroom_correlation_id",
    default=None,
)


def mint_correlation_id() -> str:
    """Generate a new opaque non-PII correlation ID."""
    return f"corr-{secrets.token_hex(8)}"


def sanitize_correlation_id(raw: str | None) -> str | None:
    """Return a safe inbound correlation ID, or None if missing/malformed."""
    if not raw:
        return None
    cleaned = raw.strip()
    if not _VALID_ID.fullmatch(cleaned):
        return None
    return cleaned


def extract_from_asgi_headers(raw_headers: list[tuple[bytes, bytes]] | tuple[tuple[bytes, bytes], ...]) -> str | None:
    """Extract and sanitize a correlation ID from ASGI scope headers."""
    fallback: str | None = None
    for name, value in raw_headers:
        lower = name.lower()
        if lower == CORRELATION_HEADER_BYTES:
            try:
                candidate = sanitize_correlation_id(value.decode("ascii"))
            except UnicodeDecodeError:
                candidate = None
            if candidate is not None:
                return candidate
        elif lower == _FALLBACK_HEADER_BYTES and fallback is None:
            try:
                fallback = sanitize_correlation_id(value.decode("ascii"))
            except UnicodeDecodeError:
                fallback = None
    return fallback


def current_correlation_id() -> str | None:
    """Return the active correlation ID for the current task/request, if bound."""
    return _current_id.get()


def ensure_correlation_id(preferred: str | None = None) -> str:
    """Return the active correlation ID, or sanitize/mint one without mutating context."""
    active = _current_id.get()
    if active is not None:
        return active
    return sanitize_correlation_id(preferred) or mint_correlation_id()


@contextmanager
def bind_correlation_id(correlation_id: str | None = None) -> Iterator[str]:
    """Bind a sanitized or newly minted correlation ID for the enclosed scope."""
    cid = sanitize_correlation_id(correlation_id) or mint_correlation_id()
    token = _current_id.set(cid)
    try:
        yield cid
    finally:
        _current_id.reset(token)


def outbound_headers(correlation_id: str | None = None) -> dict[str, str]:
    """Return outbound HTTP headers carrying the active correlation ID, if any."""
    cid = sanitize_correlation_id(correlation_id) or _current_id.get()
    if cid is None:
        return {}
    return {CORRELATION_HEADER: cid}
