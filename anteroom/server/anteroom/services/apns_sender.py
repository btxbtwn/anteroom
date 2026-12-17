"""Send seller push notifications through Apple Push Notification service."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from anteroom import sandbox

log = logging.getLogger(__name__)
SEND_DEADLINE = 10.0
TOKEN_REFRESH_SECONDS = 50 * 60
BUNDLE_ID = "com.btxbtwn.anteroom"
PRODUCTION_HOST = "api.push.apple.com"
SANDBOX_HOST = "api.sandbox.push.apple.com"
_INVALID_TOKEN_REASONS = frozenset((
    "BadDeviceToken",
    "Unregistered",
    "DeviceTokenNotForTopic",
))


@dataclass(frozen=True)
class PushMessage:
    title: str
    body: str
    kind: str
    target: dict[str, str] = field(default_factory=dict)

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "aps": {
                "alert": {"title": self.title, "body": self.body},
                "sound": "default",
                "thread-id": self.kind,
            },
            "kind": self.kind,
        }
        for key, value in self.target.items():
            if value:
                payload[key] = value
        return payload


@dataclass(frozen=True)
class PushSendResult:
    accepted: bool
    error_class: str | None = None
    invalid_token: bool = False


@dataclass
class APNsSender:
    key_pem: str = field(repr=False)
    key_id: str
    team_id: str
    bundle_id: str = BUNDLE_ID
    environment: str = "production"
    _provider_token: tuple[str, float] | None = field(default=None, init=False, repr=False)

    def _token(self) -> str:
        now = time.monotonic()
        cached = self._provider_token
        if cached is not None and now - cached[1] < TOKEN_REFRESH_SECONDS:
            return cached[0]
        token = jwt.encode(
            {"iss": self.team_id, "iat": int(time.time())},
            self.key_pem,
            algorithm="ES256",
            headers={"kid": self.key_id},
        )
        if isinstance(token, bytes):
            token = token.decode()
        self._provider_token = (token, now)
        return token

    def _host(self) -> str:
        return SANDBOX_HOST if self.environment == "sandbox" else PRODUCTION_HOST

    async def send(
        self,
        *,
        device_token: str,
        message: PushMessage,
        delivery_id: str,
    ) -> PushSendResult:
        if sandbox.enabled():
            return PushSendResult(False, "sending_disabled")
        try:
            provider_token = self._token()
        except Exception as exc:  # invalid key configuration; never log its value
            log.warning("APNs provider token could not be signed (%s)", type(exc).__name__)
            return PushSendResult(False, "provider_auth")
        headers = {
            "authorization": f"bearer {provider_token}",
            "apns-topic": self.bundle_id,
            "apns-push-type": "alert",
            "apns-priority": "10",
        }
        url = f"https://{self._host()}/3/device/{device_token}"
        try:
            async with asyncio.timeout(SEND_DEADLINE), httpx.AsyncClient(
                http2=True, timeout=SEND_DEADLINE,
            ) as client:
                response = await client.post(url, headers=headers, content=json.dumps(
                    message.payload(), separators=(",", ":"),
                ).encode())
        except (TimeoutError, httpx.RequestError):
            # A lost reply cannot prove Apple did not accept it.
            return PushSendResult(False, "unconfirmed")

        if response.is_success:
            return PushSendResult(True)
        reason = ""
        try:
            body = response.json()
            if isinstance(body, dict) and isinstance(body.get("reason"), str):
                reason = body["reason"]
        except ValueError:
            reason = ""
        if response.status_code == 410 or reason in _INVALID_TOKEN_REASONS:
            return PushSendResult(False, "invalid_token", invalid_token=True)
        if response.status_code == 403:
            return PushSendResult(False, "provider_auth")
        if response.status_code == 429:
            return PushSendResult(False, "provider_rate_limited")
        if response.status_code == 400:
            return PushSendResult(False, "provider_rejected")
        if response.status_code >= 500:
            return PushSendResult(False, "unconfirmed")
        return PushSendResult(False, "provider_rejected")


def _valid_private_key(pem: str) -> bool:
    try:
        key = load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError):
        return False
    return isinstance(key, ec.EllipticCurvePrivateKey) and key.curve.name == "secp256r1"


def configured_sender() -> APNsSender | None:
    if sandbox.enabled():
        return None
    key_id = os.environ.get("ANTEROOM_APNS_KEY_ID", "").strip()
    team_id = os.environ.get("ANTEROOM_APNS_TEAM_ID", "").strip()
    key_pem = os.environ.get("ANTEROOM_APNS_KEY_P8", "").strip().replace("\\n", "\n")
    bundle_id = os.environ.get("ANTEROOM_APNS_BUNDLE_ID", BUNDLE_ID).strip() or BUNDLE_ID
    environment = os.environ.get("ANTEROOM_APNS_ENVIRONMENT", "").strip().lower()
    if not key_id or not team_id or not key_pem or environment not in ("sandbox", "production"):
        return None
    if not key_pem.startswith("-----BEGIN PRIVATE KEY-----") or not _valid_private_key(key_pem):
        return None
    return APNsSender(key_pem, key_id, team_id, bundle_id, environment)
