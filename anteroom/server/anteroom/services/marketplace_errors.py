"""Report marketplace failures at transport boundaries without changing results or retries."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import logging
import re
from typing import Any, ParamSpec, TypeVar

import httpx

from anteroom.services import offer_preview_refusals
from anteroom.services.depop_offer_eligibility import expected_preview_refusal
from anteroom.services.listing_result import scrub
from anteroom.services.mercari_offer_cooldown import preview_wait

log = logging.getLogger("anteroom.marketplaces")
P = ParamSpec("P")
T = TypeVar("T")

# Known internal Bridge/Cloud command names (e.g. marketplace.promotion_check,
# marketplace.sales_history) exceed 24 chars and would otherwise be masked by
# scrub()'s token pattern.
_MARKETPLACE_OPERATION = re.compile(r"^marketplace\.[a-z][a-z0-9_.]*$")
_BACKGROUND_OPERATION: ContextVar[str | None] = ContextVar(
    "anteroom_marketplace_background_operation", default=None,
)
_BUYER_INBOX_QUIET_CODES = frozenset({
    "signed_out", "challenge", "network", "unavailable", "chrome_disconnected",
    "bridge_update", "not_supported",
})
_BUYER_INBOX_WARNING_CODES = frozenset({"schema_drift", "rejected"})


@contextmanager
def background_operation(operation: str):
    """Mark a handled periodic background read so expected failures stay quiet."""
    token = _BACKGROUND_OPERATION.set(operation)
    try:
        yield
    finally:
        _BACKGROUND_OPERATION.reset(token)


def _buyer_inbox_result_level(operation: str, result: dict) -> str | None:
    if operation != "marketplace.buyer_inbox":
        return None
    if (result.get("ok") is not False or result.get("state") is not None
            or result.get("errors") or result.get("statusCode") is not None):
        return None
    code = result.get("error_code") or result.get("error")
    if not isinstance(code, str):
        return None
    if code in _BUYER_INBOX_QUIET_CODES:
        return "info"
    if code in _BUYER_INBOX_WARNING_CODES:
        return "warning"
    return None


def _buyer_inbox_exception_expected(exc: Exception) -> bool:
    from anteroom.services import browser_bridge, cloud_marketplace, cloud_sessions
    from anteroom.services.ebay_client import EbayFailure
    from anteroom.services.hosted_browser_relay import ChromeReadError

    if isinstance(exc, EbayFailure):
        return exc.http_status in (401, 403) or exc.status in (401, 403) or exc.code == "signed_out"
    return isinstance(exc, (
        ChromeReadError, browser_bridge.BrowserBridgeError,
        cloud_marketplace.CloudExecutionUnavailable, cloud_sessions.CloudSessionError,
        httpx.HTTPError, TimeoutError, OSError,
    ))


def _operation_label(operation: str) -> str:
    if isinstance(operation, str) and len(operation) <= 64 and _MARKETPLACE_OPERATION.fullmatch(operation):
        return operation
    return scrub(operation) or "-"


def _transient_background_feed_network(operation: str, result: dict) -> str | None:
    """Return 'info' or 'warning' for direct safe transient network blips on periodic read feeds."""
    if (result.get("ok") is not False
            or result.get("state") is not None
            or result.get("errors")
            or result.get("statusCode") is not None):
        return None
    if operation == "marketplace.like_events":
        if result.get("error_code") == "network" and result.get("safe_to_retry") is True:
            # promotion_automations.check_new_likes logs the single WARNING for this blip.
            return "info"
        return None
    if operation == "marketplace.sales_history":
        if result.get("safe_to_retry") is False:
            return None
        if result.get("error_code") == "network" or (result.get("error_code") is None and result.get("error") == "network"):
            return "warning"
    return None


def report_result(marketplace: str, operation: str, result: Any, *, depth: int = 0, context: dict | None = None) -> None:
    """Inspect result envelopes only; never traverse listing, order or photo data."""
    if not isinstance(result, dict) or depth > 3:
        return
    # Safety belongs to this envelope, not an outer batch or a sibling reply.
    context = dict(context or {})
    context.pop("safe_to_retry", None)
    if depth > 0:
        context.pop("preview_step", None)
        context.pop("read_price_cents", None)
    if type(result.get("safe_to_retry")) is bool:
        context["safe_to_retry"] = result["safe_to_retry"]
    errors = result.get("errors")
    status = result.get("statusCode")
    if (result.get("ok") is False or result.get("error") or errors
            or result.get("state") in ("failed", "unknown")
            or isinstance(status, int) and status >= 400):
        messages = [str(error.get("message") or error.get("longMessage") or "Marketplace error")
                    for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []
        # Only a direct reply can use the operation/action supplied by the
        # caller. Nested envelopes may represent another action or marketplace.
        expected_preview = depth == 0 and (
            preview_wait(marketplace, operation, context.get("action"), result) is not None
            or expected_preview_refusal(marketplace, operation, context.get("action"), result)
            or offer_preview_refusals.expected_preview(marketplace, operation, context.get("action"), result))
        transient_feed = _transient_background_feed_network(operation, result) if depth == 0 and not expected_preview else None
        buyer_inbox_level = _buyer_inbox_result_level(operation, result) if depth == 0 and not expected_preview else None
        if expected_preview or transient_feed == "info" or buyer_inbox_level == "info":
            report = log.info
        elif transient_feed == "warning" or buyer_inbox_level == "warning":
            report = log.warning
        else:
            report = log.error
        code = result.get("error_code") or status or result.get("state")
        if code is None and transient_feed is not None:
            code = "network"
        report("%s %s failed (%s): %s; %s", scrub(marketplace), _operation_label(operation),
                  scrub(code or "rejected"),
                  scrub(result.get("error") or "; ".join(messages) or "Unconfirmed or failed marketplace result"),
                  scrub(result.get("marketplace_message")) or "-", extra={"marketplace_context": context or {}})
    for key in ("result", "results", "responses"):
        children = result.get(key)
        if isinstance(children, list):
            for child in children:
                report_result(marketplace, operation, child, depth=depth + 1, context=context)
        elif isinstance(children, dict):
            report_result(marketplace, operation, children, depth=depth + 1, context=context)


def report_exception(marketplace: str, operation: str, exc: Exception, *, context: dict | None = None) -> None:
    from anteroom.services.marketplace_accounts import SignInRequired

    ctx = dict(context or {})
    http_status = getattr(exc, "http_status", None)
    has_http_status = type(http_status) is int and 100 <= http_status <= 599
    if has_http_status and "response_status" not in ctx:
        ctx["response_status"] = http_status
    # Disconnected or expired marketplace OAuth grants and seller account selling
    # limits are expected seller states, not transport crashes; callers handle them directly.
    expected = isinstance(exc, SignInRequired) or getattr(exc, "account_limit", False) is True
    if not expected and _BACKGROUND_OPERATION.get() == "marketplace.buyer_inbox":
        expected = _buyer_inbox_exception_expected(exc)
    report = log.info if expected else log.error
    if has_http_status:
        report("%s %s failed (HTTP %d): %s", scrub(marketplace), scrub(operation), http_status, scrub(str(exc)),
               exc_info=exc, extra={"marketplace_context": ctx})
    else:
        report("%s %s failed: %s", scrub(marketplace), scrub(operation), scrub(str(exc)),
               exc_info=exc, extra={"marketplace_context": ctx})


def marketplace_call(marketplace: str) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Log caught transport exceptions and failure replies; call the operation exactly once."""
    def decorate(call: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @wraps(call)
        async def checked(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                result = await call(*args, **kwargs)
            except Exception as exc:
                report_exception(marketplace, call.__qualname__, exc)
                raise
            report_result(marketplace, call.__qualname__, result)
            return result
        return checked
    return decorate
