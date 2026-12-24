"""Structured audit logging for MCP ``tools/call`` invocations (#2669).

Every record uses a strict allowlist of metadata fields and never logs raw
bearer tokens, upload secrets, photo bytes, buyer PII, or full listing payloads.
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping, Set as AbstractSet
from dataclasses import dataclass
from time import monotonic
from typing import Any

AUDIT_LOGGER_NAME = "anteroom.mcp.audit"
audit_log = logging.getLogger(AUDIT_LOGGER_NAME)

_MAX_TARGET_IDS = 50
_MAX_ID_LEN = 64


@dataclass(frozen=True, slots=True)
class AuditContext:
    """Caller identity attached to an MCP RPC request for audit logging."""

    hosted: bool
    seller_id: str
    auth_type: str  # "pat" | "oauth" | "session" | "loopback"
    caller_id: str | None = None
    caller_label: str | None = None


def build_context(
    *,
    hosted: bool,
    seller_id: str | None,
    token_id: str | None = None,
    oauth_client_id: str | None = None,
    caller_label: str | None = None,
) -> AuditContext:
    """Derive a normalized ``AuditContext`` from authenticated request metadata."""
    if oauth_client_id is not None:
        auth_type = "oauth"
        caller_id: str | None = oauth_client_id
    elif token_id is not None:
        auth_type = "pat"
        caller_id = token_id
    elif hosted:
        auth_type = "session"
        caller_id = None
    else:
        auth_type = "loopback"
        caller_id = None
    return AuditContext(
        hosted=hosted,
        seller_id=seller_id if hosted and seller_id else "local",
        auth_type=auth_type,
        caller_id=caller_id,
        caller_label=caller_label,
    )


def extract_target_ids(arguments: Any, result_data: Any = None) -> list[str]:
    """Extract only safe listing/conversation IDs from tool arguments (and created draft ID)."""
    ids: list[str] = []
    seen: set[str] = set()

    def _add(value: Any) -> None:
        if len(ids) >= _MAX_TARGET_IDS or not isinstance(value, str):
            return
        cleaned = value.strip()
        if not cleaned or len(cleaned) > _MAX_ID_LEN or cleaned in seen:
            return
        seen.add(cleaned)
        ids.append(cleaned)

    if isinstance(arguments, dict):
        for key in ("conversation_id", "first_id", "second_id"):
            _add(arguments.get(key))
        many = arguments.get("conversation_ids")
        if isinstance(many, list):
            for item in many:
                _add(item)
    if isinstance(result_data, dict):
        _add(result_data.get("conversation_id"))
    return ids


def log_tool_call(
    ctx: AuditContext,
    *,
    tool: str,
    target_ids: list[str],
    permission: str,
    outcome: str,
    duration_ms: int,
) -> dict[str, Any]:
    """Emit a single structured JSON audit log entry for an MCP ``tools/call``."""
    record: dict[str, Any] = {
        "event": "mcp.tool_call",
        "hosted": ctx.hosted,
        "seller_id": ctx.seller_id,
        "auth_type": ctx.auth_type,
        "caller_id": ctx.caller_id,
        "caller_label": ctx.caller_label,
        "tool": tool,
        "target_ids": list(target_ids[:_MAX_TARGET_IDS]),
        "permission": permission,
        "outcome": outcome,
        "duration_ms": max(0, int(duration_ms)),
    }
    audit_log.info(json.dumps(record, sort_keys=True, separators=(",", ":")), extra={"mcp_audit": record})
    return record


class AuditTracker:
    """Thread-safe per-request audit coordinator preventing duplicate or dropped records on timeout."""

    def __init__(self, initial_context: AuditContext) -> None:
        self._lock = threading.Lock()
        self._context = initial_context
        self._permissions: dict[str, str] | None = None
        self._permissions_resolved = False
        self._claimed: set[int] = set()
        self._deferred: dict[int, tuple[str, list[str], float, dict[str, Any] | None]] = {}

    def set_resolved(self, context: AuditContext, permissions: dict[str, str] | None) -> None:
        with self._lock:
            self._context = context
            self._permissions = permissions
            self._permissions_resolved = True

    def defer(
        self,
        index: int,
        *,
        tool: str,
        target_ids: list[str],
        started: float,
        response_obj: dict[str, Any] | None = None,
    ) -> None:
        """Hold audit emission for a tool whose post-session work finishes in ``routes/mcp.py``."""
        with self._lock:
            if index not in self._claimed:
                self._deferred[index] = (tool, list(target_ids), started, response_obj)

    def finalize_deferred(self, *, failed: bool = False) -> None:
        """Emit audit records for all deferred tools once post-session work completes or fails."""
        with self._lock:
            pending = list(self._deferred.items())
            self._deferred.clear()
        now = monotonic()
        for idx, (tool, target_ids, started, response_obj) in pending:
            outcome = "tool_error" if failed else "ok"
            if not failed and isinstance(response_obj, dict):
                result_obj = response_obj.get("result")
                if isinstance(result_obj, dict) and result_obj.get("isError"):
                    outcome = "tool_error"
                elif "error" in response_obj:
                    outcome = "tool_error"
            self.emit_once(
                idx,
                tool=tool,
                target_ids=target_ids,
                permission="allowed",
                outcome=outcome,
                duration_ms=int((now - started) * 1000),
            )

    def emit_once(
        self,
        index: int,
        *,
        tool: str,
        target_ids: list[str],
        permission: str,
        outcome: str,
        duration_ms: int,
    ) -> dict[str, Any] | None:
        with self._lock:
            if index in self._claimed:
                return None
            self._claimed.add(index)
            ctx = self._context
        return log_tool_call(
            ctx,
            tool=tool,
            target_ids=target_ids,
            permission=permission,
            outcome=outcome,
            duration_ms=duration_ms,
        )

    def emit_timeouts(
        self,
        payload: Any,
        *,
        duration_ms: int,
        tool_allowed_fn: Callable[[str, dict[str, str] | None], bool],
        known_tools: Mapping[str, Any] | AbstractSet[str],
    ) -> None:
        items = payload if isinstance(payload, list) else [payload]
        with self._lock:
            resolved = self._permissions_resolved
            perms = self._permissions
        for idx, item in enumerate(items):
            if not isinstance(item, dict) or item.get("jsonrpc") != "2.0":
                continue
            if "id" not in item or item.get("method") != "tools/call":
                continue
            params = item.get("params")
            if not isinstance(params, dict):
                continue
            name = params.get("name")
            if not isinstance(name, str) or not name:
                continue
            if not resolved:
                permission = "unknown"
            elif name not in known_tools or not tool_allowed_fn(name, perms):
                permission = "denied"
            else:
                permission = "allowed"
            self.emit_once(
                idx,
                tool=name,
                target_ids=extract_target_ids(params.get("arguments")),
                permission=permission,
                outcome="timeout",
                duration_ms=duration_ms,
            )
