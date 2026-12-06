"""Seller alert email sending stays gated and uses Resend's transactional API."""
from __future__ import annotations

import asyncio
import json

import httpx

from anteroom.services.seller_email_content import EmailMessage


def test_disabled_or_sandbox_sending_has_no_transport(monkeypatch):
    from anteroom.services.seller_email_sender import configured_sender

    monkeypatch.setenv("ANTEROOM_RESEND_API_KEY", "example-key")
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_FROM", "Anteroom <alerts@example.test>")
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_DAILY_LIMIT", "0")
    assert configured_sender() is None

    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_DAILY_LIMIT", "25")
    monkeypatch.setenv("ANTEROOM_SANDBOX", "1")
    assert configured_sender() is None


def test_resend_request_carries_unsubscribe_and_a_stable_delivery_key(monkeypatch):
    from anteroom.services import seller_email_sender

    monkeypatch.delenv("ANTEROOM_SANDBOX", raising=False)
    monkeypatch.setenv("ANTEROOM_RESEND_API_KEY", "example-key")
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_FROM", "Anteroom <alerts@example.test>")
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_DAILY_LIMIT", "25")
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_REPLY_TO", "help@example.test")
    client = httpx.AsyncClient
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "provider-message"})

    monkeypatch.setattr(seller_email_sender.httpx, "AsyncClient", lambda **kwargs: client(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    sender = seller_email_sender.configured_sender()
    assert sender is not None
    assert sender.daily_limit == 25
    unsubscribe = "https://myanteroom.com/api/email-alerts/unsubscribe/example-token"

    result = asyncio.run(sender.send(
        recipient="seller@example.test",
        message=EmailMessage("Item sold", "Vintage denim jacket", "<p>Vintage denim jacket</p>"),
        unsubscribe_url=unsubscribe,
        delivery_id="example-delivery-id",
    ))

    assert result.accepted
    assert result.error_class is None
    [request] = requests
    assert str(request.url) == "https://api.resend.com/emails"
    assert request.headers["Authorization"] == "Bearer example-key"
    assert request.headers["Idempotency-Key"] == "seller-alert/example-delivery-id"
    payload = json.loads(request.content)
    assert payload["to"] == ["seller@example.test"]
    assert payload["from"] == "Anteroom <alerts@example.test>"
    assert payload["reply_to"] == "help@example.test"
    assert payload["text"] == "Vintage denim jacket"
    assert payload["html"] == "<p>Vintage denim jacket</p>"
    assert payload["headers"] == {
        "List-Unsubscribe": f"<{unsubscribe}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
