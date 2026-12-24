"""Sanitized warning/error output for Fly's stderr log collector."""
from __future__ import annotations

import logging
import re

from anteroom.services.error_alerts import LOGGERS, MAX_STACK, scrub
from anteroom.services.error_log import RedactingStreamHandler

_SELLER_PAIR = re.compile(
    r'''(["']?\b(?:seller_id|user_id)["']?\s*[:=]\s*["']?)[^"'\s,}]+''', re.IGNORECASE,
)
_UUID = re.compile(r'\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b', re.IGNORECASE)


class HostedFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        from anteroom.services.service_context import current
        from anteroom.services.error_alerts import request_context

        # Format a copy: Formatter caches exception text on the record, which
        # must remain untouched for the independent email alert handler.
        from copy import copy
        clean = copy(record)
        clean.exc_text = None
        text = scrub(super().format(clean), MAX_STACK)
        context = request_context.get()
        seller = ((context or {}).get('scope', {}).get('state') or {}).get('seller')
        seller_id = getattr(seller, 'user_id', None)
        try:
            service_seller_id = getattr(current(), "seller_id", None)
        except RuntimeError:
            service_seller_id = None
        from anteroom.services.correlation import current_correlation_id

        cid = current_correlation_id() or (context or {}).get('scope', {}).get('anteroom_correlation_id')
        if cid and f"cid={cid}" not in text:
            text = f"{text} [cid={cid}]"
        for identity in (seller_id, service_seller_id):
            if identity:
                text = text.replace(identity, '[seller removed]')
        return _UUID.sub('[id removed]', _SELLER_PAIR.sub(r'\1[removed]', text))


# Uvicorn's lifecycle lines (startup, shutdown, drain) are INFO on uvicorn.error;
# keep them in Fly logs while holding application and asyncio stderr at WARNING.
_LEVEL_BY_LOGGER = {'uvicorn.error': logging.INFO}


class _McpAuditFormatter(logging.Formatter):
    """Preserve structured MCP audit JSON fields while scrubbing accidental secret patterns."""

    def format(self, record: logging.LogRecord) -> str:
        from copy import copy

        clean = copy(record)
        clean.exc_text = None
        return scrub(super().format(clean), MAX_STACK)


def _install_mcp_audit_handler() -> None:
    """Ensure ``anteroom.mcp.audit`` INFO records reach hosted stderr with structured fields intact."""
    from anteroom.services.mcp_audit import AUDIT_LOGGER_NAME

    audit_logger = logging.getLogger(AUDIT_LOGGER_NAME)
    audit_logger.setLevel(logging.INFO)
    for handler in list(audit_logger.handlers):
        if isinstance(handler, RedactingStreamHandler) and isinstance(handler.formatter, _McpAuditFormatter):
            return
    handler = RedactingStreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(_McpAuditFormatter('%(asctime)s %(levelname)s %(name)s: %(message)s'))
    audit_logger.addHandler(handler)


def install() -> None:
    """Own each hosted output path once, even when email alerts are disabled."""
    for name in LOGGERS:
        logger = logging.getLogger(name)
        logger.propagate = False
        # Uvicorn configures an unsanitized console handler before startup.
        # Replace console handlers, preserving non-console alert/test handlers.
        installed = False
        for handler in list(logger.handlers):
            if isinstance(handler, RedactingStreamHandler) and isinstance(handler.formatter, HostedFormatter):
                installed = True
            elif isinstance(handler, logging.StreamHandler):
                logger.removeHandler(handler)
        if installed:
            continue
        handler = RedactingStreamHandler()
        handler.setLevel(_LEVEL_BY_LOGGER.get(name, logging.WARNING))
        handler.setFormatter(HostedFormatter('%(asctime)s %(levelname)s %(name)s: %(message)s'))
        logger.addHandler(handler)
    _install_mcp_audit_handler()
