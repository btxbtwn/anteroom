"""APNs push sending is gated, deadline-bound and maps Apple errors without retries."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from anteroom.services import apns_sender
from anteroom.services.apns_sender import APNsSender, PushMessage


def _pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def test_configured_sender_requires_complete_apns_configuration(monkeypatch):
    from anteroom.services.apns_sender import configured_sender

    for key in (
        "ANTEROOM_SANDBOX", "ANTEROOM_APNS_KEY_ID", "ANTEROOM_APNS_TEAM_ID",
        "ANTEROOM_APNS_KEY_P8", "ANTEROOM_APNS_BUNDLE_ID", "ANTEROOM_APNS_ENVIRONMENT",
    ):
        monkeypatch.delenv(key, raising=False)
    assert configured_sender() is None

    monkeypatch.setenv("ANTEROOM_APNS_KEY_ID", "KEYID12345")
    monkeypatch.setenv("ANTEROOM_APNS_TEAM_ID", "TEAMID1234")
    pem = _pem()
    monkeypatch.setenv("ANTEROOM_APNS_KEY_P8", pem.replace("\n", "\\n"))
    assert configured_sender() is None  # the environment must be explicit
    monkeypatch.setenv("ANTEROOM_APNS_ENVIRONMENT", "sandbox")
    sender = configured_sender()
    assert sender is not None
    assert sender.environment == "sandbox"
    assert sender.bundle_id == "com.btxbtwn.anteroom"
    assert "BEGIN PRIVATE KEY" not in repr(sender)

    monkeypatch.setenv("ANTEROOM_SANDBOX", "1")
    assert configured_sender() is None


def test_apns_request_carries_provider_token_alert_and_deep_link_target(monkeypatch):
    monkeypatch.delenv("ANTEROOM_SANDBOX", raising=False)
    pem = _pem()
    sender = APNsSender(pem, "KEYID12345", "TEAMID1234", "com.btxbtwn.anteroom", "production")
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(apns_sender.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    message = PushMessage(
        "Sold on eBay", "Vintage jacket sold on eBay", "item_sold",
        {"view": "listings", "conversation_id": "item-1"},
    )
    result = asyncio.run(sender.send(device_token="a" * 64, message=message, delivery_id="delivery-1"))
    assert result.accepted and not result.invalid_token and result.error_class is None
    [request] = requests
    assert str(request.url) == f"https://api.push.apple.com/3/device/{'a' * 64}"
    assert request.headers["apns-topic"] == "com.btxbtwn.anteroom"
    assert request.headers["apns-push-type"] == "alert"
    assert request.headers["apns-priority"] == "10"
    assert request.headers["authorization"].startswith("bearer ")
    payload = json.loads(request.content)
    assert payload == {
        "aps": {
            "alert": {"title": "Sold on eBay", "body": "Vintage jacket sold on eBay"},
            "sound": "default",
            "thread-id": "item_sold",
        },
        "kind": "item_sold",
        "view": "listings",
        "conversation_id": "item-1",
    }

    sender.environment = "sandbox"
    asyncio.run(sender.send(device_token="b" * 64, message=message, delivery_id="delivery-2"))
    assert str(requests[1].url) == f"https://api.sandbox.push.apple.com/3/device/{'b' * 64}"


@pytest.mark.parametrize(
    ("status", "body", "error", "invalid"),
    [
        (410, {"reason": "Unregistered"}, "invalid_token", True),
        (400, {"reason": "BadDeviceToken"}, "invalid_token", True),
        (400, {"reason": "DeviceTokenNotForTopic"}, "invalid_token", True),
        (400, {"reason": "BadTopic"}, "provider_rejected", False),
        (403, {"reason": "InvalidProviderToken"}, "provider_auth", False),
        (429, {"reason": "TooManyRequests"}, "provider_rate_limited", False),
        (503, {"reason": "ServiceUnavailable"}, "unconfirmed", False),
    ],
)
def test_apns_errors_map_to_invalid_token_or_failure_classes(monkeypatch, status, body, error, invalid):
    monkeypatch.delenv("ANTEROOM_SANDBOX", raising=False)
    sender = APNsSender(_pem(), "KEYID12345", "TEAMID1234", environment="production")
    real_client = httpx.AsyncClient
    monkeypatch.setattr(apns_sender.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(status, json=body)), **kwargs,
    ))
    result = asyncio.run(sender.send(
        device_token="c" * 64, message=PushMessage("Title", "Body", "item_sold"), delivery_id="delivery",
    ))
    assert not result.accepted
    assert result.error_class == error
    assert result.invalid_token is invalid


def test_apns_timeout_is_unconfirmed_and_never_retries(monkeypatch):
    monkeypatch.delenv("ANTEROOM_SANDBOX", raising=False)
    sender = APNsSender(_pem(), "KEYID12345", "TEAMID1234", environment="production")
    calls = 0
    real_client = httpx.AsyncClient

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(apns_sender.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(handler), **kwargs,
    ))
    result = asyncio.run(sender.send(
        device_token="d" * 64, message=PushMessage("Title", "Body", "item_sold"), delivery_id="delivery",
    ))
    assert result.error_class == "unconfirmed"
    assert calls == 1
