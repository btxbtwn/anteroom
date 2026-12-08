"""Centralized, default-safe feature-flag registry with deterministic seller bucketing.

Precedence for ``is_enabled(name, seller_id=...)``:
1. Explicit env override ``ANTEROOM_FLAG_<NAME>`` (``1/true/yes/on`` vs ``0/false/no/off``).
2. Explicit denylist (``ANTEROOM_FLAG_<NAME>_DENY`` or ``flag.deny_sellers``) -> ``False``.
3. Explicit allowlist (``ANTEROOM_FLAG_<NAME>_ALLOW`` or ``flag.allow_sellers``) -> ``True``.
4. Percentage rollout (``ANTEROOM_FLAG_<NAME>_PERCENT`` or ``flag.rollout_percent``, 0..100)
   using deterministic SHA-256 bucketing on ``f"{name}:{seller_id}"``.
5. Registered ``flag.default``.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class FeatureFlag:
    name: str
    default: bool
    description: str
    safety_sensitive: bool = True
    rollout_percent: int = 0
    allow_sellers: frozenset[str] = frozenset()
    deny_sellers: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not 0 <= self.rollout_percent <= 100:
            raise ValueError(f"rollout_percent must be 0..100, got {self.rollout_percent}")


FLAGS: dict[str, FeatureFlag] = {
    "correlation_response_headers": FeatureFlag(
        name="correlation_response_headers",
        default=True,
        description="Echo X-Anteroom-Correlation-ID on HTTP responses for cross-component tracing.",
        safety_sensitive=False,
    ),
    "hosted_canary_features": FeatureFlag(
        name="hosted_canary_features",
        default=False,
        description="Gate progressive hosted feature rollouts to canary seller cohorts before general release.",
        safety_sensitive=True,
    ),
}


def _env_key(name: str, suffix: str = "") -> str:
    base = f"ANTEROOM_FLAG_{name.upper()}"
    return f"{base}_{suffix}" if suffix else base


def _parse_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if cleaned in _TRUTHY:
        return True
    if cleaned in _FALSY:
        return False
    return None


def _parse_seller_set(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def seller_bucket(flag_name: str, seller_id: str) -> int:
    """Return a deterministic integer bucket in [0, 99] for (flag_name, seller_id)."""
    digest = hashlib.sha256(f"{flag_name}:{seller_id}".encode()).hexdigest()
    return int(digest[:8], 16) % 100


def is_enabled(
    name: str,
    *,
    seller_id: str | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Evaluate a registered feature flag for an optional seller_id."""
    if name not in FLAGS:
        raise KeyError(f"Unknown feature flag: {name!r}")
    flag = FLAGS[name]
    source = os.environ if env is None else env

    override = _parse_bool(source.get(_env_key(name)))
    if override is not None:
        return override

    if seller_id:
        denied = flag.deny_sellers | _parse_seller_set(source.get(_env_key(name, "DENY")))
        if seller_id in denied:
            return False
        allowed = flag.allow_sellers | _parse_seller_set(source.get(_env_key(name, "ALLOW")))
        if seller_id in allowed:
            return True

    raw_pct = source.get(_env_key(name, "PERCENT"))
    pct = flag.rollout_percent
    if raw_pct is not None:
        try:
            parsed = int(raw_pct.strip())
        except ValueError:
            parsed = pct
        else:
            if 0 <= parsed <= 100:
                pct = parsed

    if pct >= 100:
        return True
    if pct > 0 and seller_id:
        return seller_bucket(name, seller_id) < pct

    return flag.default


def snapshot_flags(
    *,
    seller_id: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, bool]:
    """Evaluate every registered feature flag for diagnostics/testing."""
    return {name: is_enabled(name, seller_id=seller_id, env=env) for name in sorted(FLAGS)}
