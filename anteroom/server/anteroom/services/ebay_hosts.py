"""Centralized eBay environment and host configuration (#2563).

Driven by ``ANTEROOM_EBAY_ENV`` (``production`` | ``sandbox``). Unknown or empty
values fail closed rather than silently falling back to production.
"""
from __future__ import annotations

import logging
import os

from anteroom.config import RELAY_URL
from anteroom.services.shared_http import http_client

log = logging.getLogger("anteroom.ebay_hosts")

VALID_ENVS = ("production", "sandbox")

HOSTS: dict[str, dict[str, str]] = {
    "production": {
        "api": "https://api.ebay.com",
        "apiz": "https://apiz.ebay.com",
        "apim": "https://apim.ebay.com",
        "web": "https://www.ebay.com",
    },
    "sandbox": {
        "api": "https://api.sandbox.ebay.com",
        "apiz": "https://apiz.sandbox.ebay.com",
        "apim": "https://apim.sandbox.ebay.com",
        "web": "https://www.sandbox.ebay.com",
    },
}


def ebay_env() -> str:
    """Return the active eBay environment ('production' or 'sandbox'), failing closed on unknown values."""
    raw = os.environ.get("ANTEROOM_EBAY_ENV")
    if raw is None:
        return "production"
    normalized = raw.strip().lower()
    if normalized not in HOSTS:
        raise ValueError(
            f"Invalid ANTEROOM_EBAY_ENV={raw!r}. Expected 'production' or 'sandbox'."
        )
    return normalized


def is_sandbox() -> bool:
    return ebay_env() == "sandbox"


def api_url() -> str:
    return HOSTS[ebay_env()]["api"]


def apiz_url() -> str:
    return HOSTS[ebay_env()]["apiz"]


def apim_url() -> str:
    return HOSTS[ebay_env()]["apim"]


def web_url() -> str:
    return HOSTS[ebay_env()]["web"]


def item_url(listing_id: str) -> str:
    return f"{web_url()}/itm/{listing_id}"


async def verify_relay_environment(*, relay_url: str | None = None, timeout: float = 5.0) -> str | None:
    """Check the relay's ``/health`` endpoint and refuse startup on an eBay environment mismatch.

    Returns the verified relay ``ebayEnv`` when reachable, or ``None`` if the relay
    is unreachable (e.g. offline local startup) and ``ANTEROOM_EBAY_ENV`` is production.
    Always validates ``ANTEROOM_EBAY_ENV`` first.
    """
    expected = ebay_env()
    base = (relay_url if relay_url is not None else os.environ.get("ANTEROOM_RELAY_URL", RELAY_URL)).rstrip("/")
    if not base:
        if expected == "sandbox":
            raise RuntimeError("ANTEROOM_RELAY_URL is empty; refusing to start in sandbox mode.")
        return None
    try:
        async with http_client() as client:
            resp = await client.get(f"{base}/health", timeout=timeout, follow_redirects=False)
    except Exception as exc:
        # Network errors are tolerated during offline desktop/CI startup in production mode.
        if expected == "sandbox":
            raise RuntimeError(
                f"Cannot verify sandbox relay environment at {base}/health: {exc}"
            ) from exc
        log.debug("relay health check skipped during startup (%s): %s", base, exc)
        return None
    if resp.status_code != 200:
        if expected == "sandbox":
            raise RuntimeError(
                f"Sandbox relay at {base}/health answered HTTP {resp.status_code}; refusing to start."
            )
        return None
    try:
        payload = resp.json()
    except ValueError as exc:
        if expected == "sandbox":
            raise RuntimeError(f"Sandbox relay at {base}/health returned invalid JSON.") from exc
        return None
    relay_env = payload.get("ebayEnv") if isinstance(payload, dict) else None
    if relay_env is None:
        if expected == "sandbox":
            raise RuntimeError(
                f"Relay at {base}/health did not report ebayEnv; refusing to start in sandbox mode."
            )
        return None
    normalized_relay = str(relay_env).strip().lower()
    if normalized_relay != expected:
        raise RuntimeError(
            f"eBay environment mismatch: backend ANTEROOM_EBAY_ENV={expected!r} "
            f"does not match relay ebayEnv={relay_env!r} at {base}."
        )
    return normalized_relay
