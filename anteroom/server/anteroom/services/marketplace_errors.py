"""Report marketplace failures at transport boundaries without changing results or retries."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
import logging
from typing import Any, ParamSpec, TypeVar

from anteroom.services.depop_offer_eligibility import expected_preview_refusal
from anteroom.services.listing_result import scrub
from anteroom.services.mercari_offer_cooldown import preview_wait

log = logging.getLogger("anteroom.marketplaces")
P = ParamSpec("P")
T = TypeVar("T")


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
            or expected_preview_refusal(marketplace, operation, context.get("action"), result))
        report = log.info if expected_preview else log.error
        report("%s %s failed (%s): %s; %s", scrub(marketplace), scrub(operation),
                  scrub(result.get("error_code") or status or result.get("state") or "rejected"),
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

    # Disconnected or expired marketplace OAuth grants are expected seller auth
    # states, not transport crashes; callers handle SignInRequired directly.
    report = log.info if isinstance(exc, SignInRequired) else log.error
    report("%s %s failed: %s", scrub(marketplace), scrub(operation), scrub(str(exc)), exc_info=exc, extra={"marketplace_context": context or {}})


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
