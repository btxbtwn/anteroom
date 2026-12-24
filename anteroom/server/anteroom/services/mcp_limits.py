"""Per-seller rate limits and in-flight concurrency caps for ``POST /api/mcp`` (#2665).

Limits are scoped strictly per seller so one runaway AI client cannot exhaust
shared worker threads, DB connections, or Storage egress without ever throttling
other sellers.
"""
from __future__ import annotations

import math
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable
from typing import Any

from fastapi import Request

from anteroom.services.hosted_limits import MAX_TRACKED_SELLERS

# General per-seller RPC limit: smooth for interactive + parallel tool bursts,
# throttles runaway agent loops.
MCP_RPC_BURST = 120
MCP_RPC_PER_SECOND = 2.0

# Matches mcp_http.MAX_RPC_BATCH_SIZE so a single batch cannot multiply the general limit.
_MAX_BATCH_CHARGE = 20

# Per-seller concurrent in-flight MCP calls cap.
MCP_MAX_IN_FLIGHT_PER_SELLER = 8

# Tighter per-seller sub-limits for expensive or high-impact tool groups.
# Every burst is >= _MAX_BATCH_CHARGE so any valid JSON-RPC batch can fit.
TOOL_GROUP_LIMITS: dict[str, tuple[int, float]] = {
    "photos": (30, 0.5),
    "draft_create": (30, 0.5),
    "vision": (20, 0.25),
    "marketplace": (20, 0.33),
}

TOOL_TO_GROUP: dict[str, str] = {
    # Storage egress + Pillow downscaling
    "get_listing_photos": "photos",
    "add_listing_photos": "photos",
    "crop_listing_photos": "photos",
    "get_sourcing_lot_photos": "photos",
    # Draft creation spam
    "create_draft_listing": "draft_create",
    # Vision / photo model calls
    "read_listing_details": "vision",
    "review_draft_photos": "vision",
    # Live marketplace actions
    "save_marketplace_draft": "marketplace",
    "publish_listing": "marketplace",
    "send_unsent_edits": "marketplace",
    "delist_listing": "marketplace",
    "check_marketplace_status": "marketplace",
    "reload_marketplace_form": "marketplace",
}


def extract_tool_names(payload: Any) -> list[str]:
    """Return every ``tools/call`` tool name in a single or batched JSON-RPC payload."""
    items = payload if isinstance(payload, list) else [payload]
    names: list[str] = []
    for item in items:
        if not isinstance(item, dict) or item.get("method") != "tools/call":
            continue
        params = item.get("params")
        if isinstance(params, dict):
            name = params.get("name")
            if isinstance(name, str) and name:
                names.append(name)
    return names


def _rpc_item_count(payload: Any) -> int:
    """Number of RPC calls to charge against the general bucket (1 for single, bounded batch size for lists)."""
    if isinstance(payload, list):
        return max(1, min(len(payload), _MAX_BATCH_CHARGE))
    return 1


def seller_key_for(request: Request, *, is_hosted: bool) -> str:
    """Return the per-seller isolation key for MCP rate limiting."""
    if is_hosted:
        seller = getattr(request.state, "seller", None)
        user_id = getattr(seller, "user_id", None) if seller is not None else None
        if isinstance(user_id, str) and user_id:
            return f"seller:{user_id}"
    return "local"


class _TokenBucket:
    """LRU-bounded per-seller token bucket supporting atomic multi-token check-then-deduct."""

    def __init__(self, burst: int, per_second: float) -> None:
        self._burst = float(burst)
        self._rate = float(per_second)
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def available(self, key: str, now: float) -> float:
        entry = self._buckets.get(key)
        if entry is None:
            return self._burst
        tokens, then = entry
        return min(self._burst, tokens + max(0.0, now - then) * self._rate)

    def wait_seconds(self, key: str, cost: int, now: float) -> int:
        tokens = self.available(key, now)
        if tokens >= cost:
            return 0
        return max(1, math.ceil((cost - tokens) / self._rate))

    def consume(self, key: str, cost: int, now: float) -> None:
        tokens = self.available(key, now) - cost
        self._buckets.pop(key, None)
        self._buckets[key] = (max(0.0, tokens), now)
        while len(self._buckets) > MAX_TRACKED_SELLERS:
            self._buckets.popitem(last=False)

    def clear(self) -> None:
        self._buckets.clear()


class McpRateLimiter:
    """Per-seller token buckets (general + expensive tool groups) and in-flight cap."""

    def __init__(
        self,
        *,
        rpc_burst: int = MCP_RPC_BURST,
        rpc_per_second: float = MCP_RPC_PER_SECOND,
        max_in_flight: int = MCP_MAX_IN_FLIGHT_PER_SELLER,
        tool_group_limits: dict[str, tuple[int, float]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._max_in_flight = max(1, int(max_in_flight))
        specs = dict(tool_group_limits if tool_group_limits is not None else TOOL_GROUP_LIMITS)
        self._lock = threading.Lock()
        self._in_flight: dict[str, int] = {}
        self._general = _TokenBucket(rpc_burst, rpc_per_second)
        self._groups: dict[str, _TokenBucket] = {
            group: _TokenBucket(burst, rate) for group, (burst, rate) in specs.items()
        }

    def check_rate_limits(self, seller_key: str, payload: Any) -> int | None:
        """Atomically verify and consume general + tool-group tokens; return ``Retry-After`` seconds if refused."""
        general_cost = _rpc_item_count(payload)
        group_costs: Counter[str] = Counter()
        for tool_name in extract_tool_names(payload):
            group = TOOL_TO_GROUP.get(tool_name)
            if group is not None and group in self._groups:
                group_costs[group] += 1

        now = self._clock()
        with self._lock:
            max_wait = self._general.wait_seconds(seller_key, general_cost, now)
            for group, cost in group_costs.items():
                wait = self._groups[group].wait_seconds(seller_key, cost, now)
                if wait > max_wait:
                    max_wait = wait
            if max_wait > 0:
                return max_wait
            self._general.consume(seller_key, general_cost, now)
            for group, cost in group_costs.items():
                self._groups[group].consume(seller_key, cost, now)
        return None

    def acquire_in_flight(self, seller_key: str) -> bool:
        """Reserve one in-flight slot for ``seller_key``, returning False if already at cap."""
        with self._lock:
            current = self._in_flight.get(seller_key, 0)
            if current >= self._max_in_flight:
                return False
            self._in_flight[seller_key] = current + 1
            return True

    def release_in_flight(self, seller_key: str) -> None:
        """Release one in-flight slot for ``seller_key``."""
        with self._lock:
            remaining = self._in_flight.get(seller_key, 0) - 1
            if remaining <= 0:
                self._in_flight.pop(seller_key, None)
            else:
                self._in_flight[seller_key] = remaining

    def in_flight_count(self, seller_key: str) -> int:
        with self._lock:
            return self._in_flight.get(seller_key, 0)

    def reset(self) -> None:
        """Clear all token buckets and in-flight counts (for tests)."""
        with self._lock:
            self._in_flight.clear()
            self._general.clear()
            for bucket in self._groups.values():
                bucket.clear()


def limiter_for(request: Request) -> McpRateLimiter:
    """Return the ``McpRateLimiter`` attached to ``request.app.state``, creating one lazily."""
    state = request.app.state
    limiter = getattr(state, "mcp_limiter", None)
    if limiter is None:
        limiter = McpRateLimiter()
        state.mcp_limiter = limiter
    return limiter


def reset_app_limiter(app: Any) -> None:
    """Clear any ``McpRateLimiter`` attached to ``app.state`` so tests start with default limits."""
    state = getattr(app, "state", None)
    if state is None:
        return
    limiter = getattr(state, "mcp_limiter", None)
    if limiter is not None:
        limiter.reset()
        state.mcp_limiter = None
