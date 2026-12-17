"""Record append-only per-item attribution events in the caller's transaction (#2551)."""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from anteroom.models.item_event import ItemEvent
from anteroom.models.ownership import LOCAL_USER_ID

VALID_SURFACES = frozenset({"web", "iphone", "mac", "mcp", "automation", "webhook", "unknown"})
VALID_ACTOR_TYPES = frozenset({"user", "system", "mcp", "automation", "webhook"})

# Strict allowlist of payload keys that may ever be persisted in item_events.payload_json.
ALLOWED_PAYLOAD_KEYS = frozenset({
    "revision_id",
    "previous_revision_id",
    "source",
    "changed_fields",
    "previous_price",
    "new_price",
    "previous_sku",
    "new_sku",
    "photo_id",
    "original_filename",
    "photo_count",
    "taken_at",
    "state",
    "previous_state",
    "listing_id",
    "end_reason",
    "order_id",
    "sale_price",
    "quantity",
    "currency",
    "approval_id",
    "decision",
    "marketplaces",
    "previous_stock_location_id",
    "new_stock_location_id",
})

_FORBIDDEN_KEY_RE = re.compile(
    r"(token|secret|password|passwd|session|cookie|buyer|email|address|phone|auth|bearer|credential)",
    re.IGNORECASE,
)

_request_surface: ContextVar[str] = ContextVar("anteroom_client_surface", default="unknown")
_request_actor_override: ContextVar[tuple[str, str] | None] = ContextVar("anteroom_actor_override", default=None)


def normalize_surface(raw: str | None) -> str:
    """Parse an explicit X-Anteroom-Client header value; never guess from User-Agent."""
    if not isinstance(raw, str):
        return "unknown"
    cleaned = raw.strip().lower()
    if cleaned in VALID_SURFACES:
        return cleaned
    return "unknown"


def current_surface() -> str:
    return _request_surface.get()


@contextmanager
def use_surface(surface: str | None):
    token = _request_surface.set(normalize_surface(surface))
    try:
        yield
    finally:
        _request_surface.reset(token)


@contextmanager
def use_actor_override(actor_type: str, actor_label: str):
    token = _request_actor_override.set((actor_type, actor_label))
    try:
        yield
    finally:
        _request_actor_override.reset(token)


def resolve_actor(
    *,
    actor_type: str | None = None,
    actor_label: str | None = None,
    surface: str | None = None,
) -> tuple[str | None, str, str, str]:
    """Return ``(actor_user_id, actor_type, actor_label, surface)`` for the current execution."""
    from anteroom.services.service_context import current

    resolved_surface = normalize_surface(surface) if surface is not None else current_surface()
    override = _request_actor_override.get()
    ctx = current()

    if ctx is not None and ctx.seller_id != LOCAL_USER_ID:
        actor_uid: str | None = ctx.acting_user_id
        default_label = ctx.seller_email or ctx.acting_user_id
    else:
        actor_uid = None
        default_label = "This Mac"

    resolved_type = actor_type or (override[0] if override else "user")
    if resolved_type not in VALID_ACTOR_TYPES:
        resolved_type = "user"
    resolved_label = (actor_label or (override[1] if override else default_label) or "")[:120]
    return actor_uid, resolved_type, resolved_label, resolved_surface


def _sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 3:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        return value[:200]
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        return {
            str(k)[:64]: _sanitize_value(v, depth=depth + 1)
            for k, v in value.items()
            if isinstance(k, str) and not _FORBIDDEN_KEY_RE.search(k)
        }
    return str(value)[:200]


def sanitize_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Keep only allowlisted, non-secret, non-PII keys in ``payload_json``."""
    if not isinstance(payload, dict):
        return {}
    clean: dict[str, Any] = {}
    for key, val in payload.items():
        if key not in ALLOWED_PAYLOAD_KEYS:
            continue
        if _FORBIDDEN_KEY_RE.search(key):
            continue
        if val is None:
            continue
        clean[key] = _sanitize_value(val)
    return clean


def record_event(
    db: Session,
    conversation_id: str,
    action: str,
    *,
    actor_type: str | None = None,
    actor_label: str | None = None,
    surface: str | None = None,
    connection_id: str | None = None,
    marketplace: str | None = None,
    job_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> ItemEvent:
    """Append one ``ItemEvent`` in the caller's open transaction (never commits)."""
    actor_uid, r_type, r_label, r_surface = resolve_actor(
        actor_type=actor_type,
        actor_label=actor_label,
        surface=surface,
    )
    event = ItemEvent(
        conversation_id=conversation_id,
        action=str(action)[:64],
        actor_user_id=actor_uid,
        actor_type=r_type,
        actor_label=r_label,
        surface=r_surface,
        connection_id=str(connection_id)[:64] if connection_id else None,
        marketplace=str(marketplace)[:32] if marketplace else None,
        job_id=str(job_id)[:64] if job_id else None,
        payload_json=sanitize_payload(payload),
    )
    db.add(event)
    return event


def record_revision_event(
    db: Session,
    conversation_id: str,
    *,
    before: dict[str, Any],
    after: dict[str, Any],
    previous_revision_id: str | None,
    revision_id: str,
    source: str,
    actor_type: str | None = None,
    surface: str | None = None,
) -> ItemEvent:
    """Append the draft/revision audit row for a saved listing revision in the caller's transaction."""
    changed_fields = sorted(
        str(key)
        for key in (set(before.keys()) | set(after.keys()))
        if not str(key).startswith("_") and before.get(key) != after.get(key)
    )
    payload: dict[str, Any] = {
        "revision_id": revision_id,
        "previous_revision_id": previous_revision_id,
        "source": source,
        "changed_fields": changed_fields,
    }
    if before.get("price") != after.get("price"):
        payload["previous_price"] = before.get("price")
        payload["new_price"] = after.get("price")
    if before.get("sku") != after.get("sku"):
        payload["previous_sku"] = before.get("sku")
        payload["new_sku"] = after.get("sku")
    automated = source in {"auto_relist", "automation", "scheduled_publish"}
    return record_event(
        db,
        conversation_id,
        "draft_created" if previous_revision_id is None else "revision_saved",
        actor_type=actor_type or ("mcp" if source == "mcp" else ("automation" if automated else None)),
        surface=surface or ("mcp" if source == "mcp" else ("automation" if automated else None)),
        payload=payload,
    )


class ClientSurfaceMiddleware:
    """ASGI middleware capturing the explicit ``X-Anteroom-Client`` header per request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        header_val: str | None = None
        for key, raw in scope.get("headers") or ():
            if key == b"x-anteroom-client":
                header_val = raw.decode("latin1", errors="ignore")
                break
        with use_surface(header_val):
            await self.app(scope, receive, send)
