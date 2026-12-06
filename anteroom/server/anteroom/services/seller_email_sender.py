"""Send seller alerts through Resend, independently of operator email."""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field

import httpx

from anteroom import sandbox
from anteroom.services.seller_email_content import EmailMessage

SEND_DEADLINE = 15.0


@dataclass(frozen=True)
class EmailSendResult:
    accepted: bool
    error_class: str | None = None


@dataclass(frozen=True)
class ResendEmailSender:
    api_key: str = field(repr=False)
    from_address: str
    reply_to: str | None
    daily_limit: int

    async def send(
        self,
        *,
        recipient: str,
        message: EmailMessage,
        unsubscribe_url: str,
        delivery_id: str,
    ) -> EmailSendResult:
        if sandbox.enabled() or self.daily_limit <= 0:
            return EmailSendResult(False, "sending_disabled")
        if not unsubscribe_url.startswith("https://"):
            return EmailSendResult(False, "invalid_unsubscribe")

        payload: dict[str, object] = {
            "from": self.from_address,
            "to": [recipient],
            "subject": message.subject,
            "text": message.text,
            "headers": {
                "List-Unsubscribe": f"<{unsubscribe_url}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            },
        }
        if message.html is not None:
            payload["html"] = message.html
        if self.reply_to:
            payload["reply_to"] = self.reply_to

        try:
            async with asyncio.timeout(SEND_DEADLINE), httpx.AsyncClient(timeout=SEND_DEADLINE) as client:
                response = await client.post(
                    "https://api.resend.com/emails",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Idempotency-Key": f"seller-alert/{delivery_id}",
                    },
                    json=payload,
                )
        except (TimeoutError, httpx.RequestError):
            # A lost reply does not establish whether Resend accepted the email.
            return EmailSendResult(False, "unconfirmed")

        if response.is_success:
            try:
                receipt = response.json()
            except ValueError:
                return EmailSendResult(False, "unconfirmed")
            if isinstance(receipt, dict) and isinstance(receipt.get("id"), str) and receipt["id"]:
                return EmailSendResult(True)
            return EmailSendResult(False, "unconfirmed")
        if response.status_code == 429:
            return EmailSendResult(False, "provider_rate_limited")
        if response.status_code in (401, 403):
            return EmailSendResult(False, "provider_auth")
        if response.status_code == 409 or response.status_code >= 500:
            return EmailSendResult(False, "unconfirmed")
        return EmailSendResult(False, "provider_rejected")


def configured_sender() -> ResendEmailSender | None:
    if sandbox.enabled():
        return None
    try:
        limit = int(os.environ.get("ANTEROOM_SELLER_EMAIL_DAILY_LIMIT", "0"))
    except ValueError:
        return None
    key = os.environ.get("ANTEROOM_RESEND_API_KEY", "").strip()
    address = os.environ.get("ANTEROOM_SELLER_EMAIL_FROM", "").strip()
    reply_to = os.environ.get("ANTEROOM_SELLER_EMAIL_REPLY_TO", "").strip() or None
    if limit <= 0 or not key or not address:
        return None
    return ResendEmailSender(key, address, reply_to, limit)
