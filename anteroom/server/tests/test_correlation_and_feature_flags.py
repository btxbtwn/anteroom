"""Tests for cross-component correlation tracing and centralized feature flags."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from anteroom.main import app
from anteroom.services import correlation, error_alerts, feature_flags, subscriptions
from anteroom.services.hosted_logging import HostedFormatter


def test_correlation_id_sanitization_and_binding() -> None:
    assert correlation.current_correlation_id() is None
    assert correlation.outbound_headers() == {}

    # Valid IDs pass through; injection attempts or short strings are rejected.
    assert correlation.sanitize_correlation_id("corr-1234567890abcdef") == "corr-1234567890abcdef"
    assert correlation.sanitize_correlation_id("  trace_abc.123  ") == "trace_abc.123"
    assert correlation.sanitize_correlation_id("short") is None
    assert correlation.sanitize_correlation_id("bad\r\nX-Injected: 1") is None
    assert correlation.sanitize_correlation_id("has space inside") is None
    assert correlation.sanitize_correlation_id("a" * 80) is None

    with correlation.bind_correlation_id("corr-abcdef0123456789") as cid:
        assert cid == "corr-abcdef0123456789"
        assert correlation.current_correlation_id() == cid
        assert correlation.ensure_correlation_id("ignored-fallback") == cid
        assert correlation.outbound_headers() == {correlation.CORRELATION_HEADER: cid}

    assert correlation.current_correlation_id() is None
    minted = correlation.ensure_correlation_id("bad\nheader")
    assert minted.startswith("corr-")
    assert len(minted) == len("corr-") + 16


def test_extract_from_asgi_headers_prefers_anteroom_header_and_falls_back() -> None:
    headers = [
        (b"x-request-id", b"req-fallback-01"),
        (b"x-anteroom-correlation-id", b"corr-primary-99"),
    ]
    assert correlation.extract_from_asgi_headers(headers) == "corr-primary-99"
    assert correlation.extract_from_asgi_headers([(b"x-request-id", b"req-fallback-01")]) == "req-fallback-01"
    assert correlation.extract_from_asgi_headers([(b"x-anteroom-correlation-id", b"bad\r\nval")]) is None


def test_http_middleware_echoes_or_mints_correlation_header() -> None:
    client = TestClient(app, base_url="http://127.0.0.1:4318")
    resp_minted = client.get("/api/health")
    assert resp_minted.status_code == 200
    cid = resp_minted.headers.get(correlation.CORRELATION_HEADER)
    assert cid is not None and cid.startswith("corr-")

    resp_echo = client.get("/api/health", headers={correlation.CORRELATION_HEADER: "corr-clienttrace42"})
    assert resp_echo.status_code == 200
    assert resp_echo.headers.get(correlation.CORRELATION_HEADER) == "corr-clienttrace42"

    # Malformed inbound header is replaced with a freshly minted safe token.
    resp_sanitized = client.get("/api/health", headers={correlation.CORRELATION_HEADER: "bad value!"})
    assert resp_sanitized.status_code == 200
    safe = resp_sanitized.headers.get(correlation.CORRELATION_HEADER)
    assert safe is not None and safe.startswith("corr-") and safe != "bad value!"


def test_hosted_formatter_preserves_correlation_id_while_scrubbing_uuids() -> None:
    formatter = HostedFormatter("%(levelname)s %(message)s")
    seller_uuid = "12345678-1234-5678-1234-567812345678"
    record = logging.LogRecord(
        name="anteroom.test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=f"sync failed for {seller_uuid}",
        args=(),
        exc_info=None,
    )
    with correlation.bind_correlation_id("corr-deadbeef12345678") as cid:
        rendered = formatter.format(record)
    assert seller_uuid not in rendered
    assert "[id removed]" in rendered
    assert f"[cid={cid}]" in rendered

    # Inbound UUID or seller_id passed as a correlation ID must STILL be scrubbed.
    with correlation.bind_correlation_id(seller_uuid):
        scrubbed_cid = formatter.format(record)
    assert seller_uuid not in scrubbed_cid

    # Outer AccessLogMiddleware logs after RequestTimingMiddleware exits; scope fallback preserves cid.
    scope = {"method": "GET", "state": {}, "anteroom_correlation_id": "corr-outerscope0001"}
    token = error_alerts.request_context.set({"scope": scope, "request_id": "req-outer"})
    try:
        rendered_outer = formatter.format(record)
    finally:
        error_alerts.request_context.reset(token)
    assert "[cid=corr-outerscope0001]" in rendered_outer


def test_error_alerts_request_includes_correlation_id_from_context_or_scope() -> None:
    scope: dict[str, object] = {"method": "GET", "route": SimpleNamespace(path="/api/items/{id}"), "state": {}}
    token = error_alerts.request_context.set({"scope": scope, "request_id": "req-1"})
    try:
        without = error_alerts._request()
        assert without is not None
        assert "correlation_id" not in without
        with correlation.bind_correlation_id("corr-alerttrace0001") as cid:
            with_cid = error_alerts._request()
            assert with_cid is not None
            assert with_cid["correlation_id"] == cid

        # Scope fallback works after RequestTimingMiddleware exits (AccessLogMiddleware path).
        scope["anteroom_correlation_id"] = "corr-scopefallback2"
        from_scope = error_alerts._request()
        assert from_scope is not None
        assert from_scope["correlation_id"] == "corr-scopefallback2"
    finally:
        error_alerts.request_context.reset(token)


def test_feature_flags_default_safe_precedence_and_bucketing() -> None:
    # Safety-sensitive flags are explicitly marked and default OFF.
    assert feature_flags.FLAGS["hosted_canary_features"].safety_sensitive is True
    assert feature_flags.FeatureFlag(name="demo", default=False, description="demo").safety_sensitive is True
    for name, flag in feature_flags.FLAGS.items():
        if flag.safety_sensitive:
            assert flag.default is False, f"Safety-sensitive flag {name} must default False"
    assert feature_flags.is_enabled("hosted_canary_features", env={}) is False
    assert feature_flags.is_enabled("correlation_response_headers", env={}) is True

    # Unknown flags fail fast.
    with pytest.raises(KeyError):
        feature_flags.is_enabled("nonexistent_flag", env={})

    # Env override wins over everything (both truthy and falsy overrides).
    assert feature_flags.is_enabled(
        "hosted_canary_features",
        seller_id="seller-a",
        env={"ANTEROOM_FLAG_HOSTED_CANARY_FEATURES": "true", "ANTEROOM_FLAG_HOSTED_CANARY_FEATURES_DENY": "seller-a"},
    ) is True
    assert feature_flags.is_enabled(
        "correlation_response_headers",
        seller_id="seller-a",
        env={"ANTEROOM_FLAG_CORRELATION_RESPONSE_HEADERS": "false"},
    ) is False

    # Deny beats allow; allow beats default and percentage.
    env_lists = {
        "ANTEROOM_FLAG_HOSTED_CANARY_FEATURES_ALLOW": "seller-a,seller-b",
        "ANTEROOM_FLAG_HOSTED_CANARY_FEATURES_DENY": "seller-b",
    }
    assert feature_flags.is_enabled("hosted_canary_features", seller_id="seller-a", env=env_lists) is True
    assert feature_flags.is_enabled("hosted_canary_features", seller_id="seller-b", env=env_lists) is False
    assert feature_flags.is_enabled("hosted_canary_features", seller_id="seller-c", env=env_lists) is False

    # Deterministic bucketing is stable across calls and uses strict `< pct` boundary.
    buckets = [feature_flags.seller_bucket("hosted_canary_features", f"seller-{i}") for i in range(200)]
    assert buckets == [feature_flags.seller_bucket("hosted_canary_features", f"seller-{i}") for i in range(200)]
    assert all(0 <= b < 100 for b in buckets)
    exact_bucket = feature_flags.seller_bucket("hosted_canary_features", "seller-boundary")
    if exact_bucket > 0:
        assert feature_flags.is_enabled(
            "hosted_canary_features",
            seller_id="seller-boundary",
            env={"ANTEROOM_FLAG_HOSTED_CANARY_FEATURES_PERCENT": str(exact_bucket)},
        ) is False
    assert feature_flags.is_enabled(
        "hosted_canary_features",
        seller_id="seller-boundary",
        env={"ANTEROOM_FLAG_HOSTED_CANARY_FEATURES_PERCENT": str(exact_bucket + 1)},
    ) is True
    enabled_50 = sum(
        1
        for i in range(200)
        if feature_flags.is_enabled(
            "hosted_canary_features",
            seller_id=f"seller-{i}",
            env={"ANTEROOM_FLAG_HOSTED_CANARY_FEATURES_PERCENT": "50"},
        )
    )
    assert 60 <= enabled_50 <= 140
    assert feature_flags.is_enabled(
        "hosted_canary_features",
        seller_id="seller-1",
        env={"ANTEROOM_FLAG_HOSTED_CANARY_FEATURES_PERCENT": "100"},
    ) is True

    snap = feature_flags.snapshot_flags(env={})
    assert set(snap) == set(feature_flags.FLAGS)


def test_plan_limits_has_no_live_env_flag_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """deploy/fly/README.md forbids flipping PLAN_LIMITS_ENFORCED via an env flag."""
    assert "plan_limits_enforced" not in feature_flags.FLAGS
    monkeypatch.setenv("ANTEROOM_FLAG_PLAN_LIMITS_ENFORCED", "1")
    assert subscriptions.PLAN_LIMITS_ENFORCED is False
    assert subscriptions.limits_enforced() is False
