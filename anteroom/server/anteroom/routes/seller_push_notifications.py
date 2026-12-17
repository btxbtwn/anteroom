"""Hosted settings, device registration and test sends for seller push notifications."""
from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from anteroom.routes.api_contract import (
    SellerPushDeviceInput,
    SellerPushDeviceResult,
    SellerPushSettings,
    SellerPushTestResult,
)
from anteroom.services import push_preferences as preferences
from anteroom.services import seller_push_devices as devices
from anteroom.services.apns_sender import PushMessage, PushSendResult, configured_sender
from anteroom.services.hosted_database import SellerDatabaseSession, get_seller_db, in_seller_session
from anteroom.services.seller_push_deliveries import (
    PushDispatchOutcome,
    dispatch_to_devices,
    reserve_delivery,
    settle_delivery,
)

router = APIRouter(prefix="/api/settings/push-notifications", tags=["settings"])


def _settings(db: SellerDatabaseSession, values: preferences.SellerPushPreferences) -> SellerPushSettings:
    return SellerPushSettings(
        preferences=values,
        device_count=devices.device_count(db),
        sending_available=configured_sender() is not None,
    )


@router.get("", response_model=SellerPushSettings)
def push_settings(response: Response, db=Depends(get_seller_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return _settings(db, preferences.read_preferences(db))


@router.put("", response_model=SellerPushSettings)
def update_push_settings(
    values: preferences.SellerPushPreferences,
    response: Response,
    db=Depends(get_seller_db, scope="function"),
):
    response.headers["Cache-Control"] = "no-store"
    preferences.save_preferences(db, values)
    return _settings(db, preferences.read_preferences(db))


@router.post("/devices", response_model=SellerPushDeviceResult)
def register_push_device(
    body: SellerPushDeviceInput,
    response: Response,
    db=Depends(get_seller_db, scope="function"),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        devices.register_device(db, token=body.token, platform=body.platform)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return SellerPushDeviceResult(registered=True, device_count=devices.device_count(db))


@router.delete("/devices", response_model=SellerPushDeviceResult)
def unregister_push_device(
    body: SellerPushDeviceInput,
    response: Response,
    db=Depends(get_seller_db, scope="function"),
):
    response.headers["Cache-Control"] = "no-store"
    removed = devices.unregister_device(db, token=body.token)
    return SellerPushDeviceResult(registered=False, device_count=devices.device_count(db), removed=removed)


def _reserve_test(db: SellerDatabaseSession) -> tuple[list[str], str]:
    owner = db.user_id
    tokens = devices.device_tokens(db, owner)
    if not tokens:
        raise HTTPException(409, "Register an iPhone before sending a test notification.")
    delivery_id = reserve_delivery(db, owner, "test", uuid4().hex, datetime.now(UTC))
    if delivery_id is None:
        raise HTTPException(429, "The test notification limit has been reached. Try again later.")
    return tokens, delivery_id


def _settle_test(db: SellerDatabaseSession, delivery_id: str, outcome: PushDispatchOutcome) -> None:
    owner = db.user_id
    settle_delivery(db, owner, delivery_id, PushSendResult(outcome.accepted, outcome.error_class))
    if outcome.invalid_tokens:
        devices.remove_invalid_tokens(db, owner, outcome.invalid_tokens)


@router.post("/test", response_model=SellerPushTestResult)
async def send_test_push(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    sender = configured_sender()
    if sender is None:
        raise HTTPException(503, "Seller push sending is unavailable.")
    tokens, delivery_id = await in_seller_session(request, _reserve_test)
    message = PushMessage(
        "Test notification",
        "Anteroom push notifications are working.",
        "test",
        {"view": "today"},
    )
    outcome = PushDispatchOutcome(False, "unconfirmed")
    try:
        outcome = await dispatch_to_devices(sender, tokens, message, delivery_id)
    finally:
        await in_seller_session(request, _settle_test, delivery_id, outcome)
    if not outcome.accepted:
        raise HTTPException(503, "The push provider did not accept the test notification. Try again later.")
    return SellerPushTestResult(accepted=True, devices=len(tokens))
