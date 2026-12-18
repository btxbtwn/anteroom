"""Record slow response starts without logging private URLs or stream lifetimes."""
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

from anteroom import request_phases
from anteroom.services import correlation, feature_flags
from anteroom.services.hosted_browser_relay import WAIT_S
from anteroom.services.mac_inference import INVOKE_DEADLINE_SEC, POLL_WAIT_S

log = logging.getLogger(__name__)
# Interactive routes answer from Anteroom's own data.
SLOW_SECONDS = 5
# One bounded check in the seller's Chrome, a cloud runner or an AI provider
# before the answer. Their own deadlines are mostly 20 to 45 seconds.
CHECK_SECONDS = 60
# Marketplace commands and imports, and AI model or photo work. A listing in
# Chrome gets 270 seconds, Photoroom 120 for each photo.
WORK_SECONDS = 300
# (method, route template) whose response waits on something outside Anteroom by
# design. Any route not named here keeps SLOW_SECONDS. A relayed command also
# gets its caller's own deadline, noted by the route as ``deadline_s``.
ROUTE_SECONDS: dict[tuple[str, str], float] = {
    **dict.fromkeys((
        ("POST", "/internal/browser-relay/request"),
        ("POST", "/internal/browser-relay/read"),
        ("POST", "/internal/cloud-marketplace/execute"),
        ("POST", "/internal/cloud-marketplace/verify-upload"),
        ("GET", "/api/marketplaces/sessions"),
        ("POST", "/api/marketplaces/{marketplace}/connect"),
        ("POST", "/api/cloud-sessions/{marketplace}/upload"),
        ("POST", "/api/cloud-sessions/{marketplace}/verify"),
        ("GET", "/api/conversations/{identity}/native-marketplaces/{marketplace}/form"),
        ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/form/refresh"),
        # These check the marketplace and copy the approved photos, then answer.
        ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/list"),
        ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/update"),
        ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/draft"),
        ("POST", "/api/settings/provider/test"),
        ("POST", "/api/settings/provider/mimo/test"),
        ("POST", "/api/settings/ai-keys/{provider_id}/test"),
    ), CHECK_SECONDS),
    **dict.fromkeys((
        ("POST", "/api/conversations/{conv_id}/photos/studio"),
        ("POST", "/api/measurements/read"),
        ("POST", "/api/size-tags/read"),
        ("POST", "/api/conversations/{conv_id}/measurements/read"),
        ("POST", "/api/conversations/{conv_id}/size-tags/read"),
        ("POST", "/api/listings/bulk-edit/marketplace-text/{conv_id}"),
        ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/check"),
        ("POST", "/api/conversations/{conv_id}/marketplace-listings/delist"),
        ("POST", "/api/conversations/{conv_id}/marketplace-listings/check-sales"),
        ("POST", "/api/marketplace-sales/tracker/{event_id}/retry"),
        ("POST", "/api/automations/{automation_id}/run"),
        ("POST", "/api/automations/auto-relist/run"),
        ("POST", "/api/promotions/preview"),
        ("POST", "/api/promotions/{promotion_id}/perform"),
        ("POST", "/api/promotions/{promotion_id}/check"),
        ("GET", "/api/chrome-import/{marketplace}/active"),
        ("POST", "/api/chrome-import/{marketplace}"),
        ("POST", "/api/ebay/import"),
        ("POST", "/api/etsy/import"),
        ("POST", "/api/ebay/actions/confirm"),
        ("POST", "/api/ebay-offers/send"),
    ), WORK_SECONDS),
    # The Mac's model has answered or failed by then.
    ("POST", "/internal/mac-inference/invoke"): INVOKE_DEADLINE_SEC + SLOW_SECONDS,
}
# Long polls wait this long for work before they answer 200 or 204.
POLL_SECONDS = {
    ("GET", "/api/browser-relay/next"): WAIT_S,
    ("GET", "/api/bridge-relay/next"): WAIT_S,
    ("POST", "/api/mac-ai/next"): POLL_WAIT_S,
}
# Fields a route adds to its own slow-response line. Alert grouping replaces
# digits, so callers keep a constant set of names with numeric values: no
# identifiers, content or free text, and no labels that would split a group.
_details: ContextVar[dict[str, int | str] | None] = ContextVar("request_timing_details", default=None)


def note(**fields: int | str) -> None:
    """Attach bounded timing fields to this request's slow-response line."""
    details = _details.get()
    if details is not None:
        details.update(fields)


@contextmanager
def reply_step(name: str):
    """Time one allowlisted await, including scheduling/network work, not SQL.

    Cancellation and exceptions propagate unchanged. Only fixed numeric fields
    join the existing slow-response line; no new I/O or per-request log.
    """
    if name not in ('lookup', 'persist'):
        yield
        return
    started = perf_counter()
    note(**{f'relay_{name}_calls': 1})
    try:
        yield
    finally:
        note(**{f'relay_{name}_ms': min(round(max(0.0, perf_counter() - started) * 1000), 600000)})


class RequestTimingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        details: dict[str, int | str] = {}
        inbound_cid = correlation.extract_from_asgi_headers(scope.get("headers") or ())

        phases = request_phases.Phases()
        failed = True

        with correlation.bind_correlation_id(inbound_cid) as cid:
            scope["anteroom_correlation_id"] = cid

            async def timed_send(message):
                nonlocal failed
                if message["type"] == "http.response.start":
                    if feature_flags.is_enabled("correlation_response_headers"):
                        raw_headers = message.get("headers")
                        headers: list[tuple[bytes, bytes]] = list(raw_headers) if raw_headers else []
                        if not any(k.lower() == correlation.CORRELATION_HEADER_BYTES for k, _ in headers):
                            headers.append((correlation.CORRELATION_HEADER_BYTES, cid.encode("ascii")))
                            message = {**message, "headers": headers}
                    failed = message["status"] >= 400
                    elapsed = time.perf_counter() - started
                    route = getattr(scope.get("route"), "path", "unmatched")
                    key = (scope["method"], route)
                    allowance = ROUTE_SECONDS.get(key, SLOW_SECONDS)
                    # A command arriving during the poll wait returns 200; an empty wait returns 204.
                    if message["status"] in (200, 204):
                        allowance += POLL_SECONDS.get(key, 0)
                    # Twenty minutes of sales history is not slow when its caller allowed it.
                    deadline = details.get("deadline_s")
                    if isinstance(deadline, int):
                        allowance = max(allowance, deadline + SLOW_SECONDS)
                    # A snapshot read that waited for its seller's next build is
                    # not slow for that wait (hosted_read_snapshots.REBUILD_SECONDS).
                    held = details.get("held_ms", 0)
                    allowance += held / 1000 if isinstance(held, int) else 0
                    if elapsed >= allowance:
                        details.update(phases.snapshot())
                        log.warning(
                            "Slow response: %s %s %s %dms%s",
                            scope["method"],
                            route,
                            message["status"],
                            round(elapsed * 1000),
                            "".join(f" {name}={value}" for name, value in details.items()),
                        )
                await send(message)

            token = _details.set(details)
            phase_token = request_phases.current.set(phases)
            try:
                await self.app(scope, receive, timed_send)
            except Exception:
                failed = True
                raise
            finally:
                phases.close()
                if failed:
                    scope["anteroom_request_phases"] = phases.snapshot()
                request_phases.current.reset(phase_token)
                _details.reset(token)
