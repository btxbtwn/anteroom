"""Push settings, device registration and test push stay authenticated and opt-in."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from anteroom.models.push_notification import (
    SellerPushDelivery,
    SellerPushDevice,
    SellerPushPreference,
)
from anteroom.routes import seller_push_notifications
from anteroom.services import seller_push_devices
from anteroom.services.apns_sender import PushSendResult
from anteroom.services.hosted_database import SellerDatabaseSession, get_seller_db
from anteroom.services.push_preferences import SellerPushPreferences, save_preferences

from test_seller_sessions import USER_ID, client, jwks, session_token, signing_keys  # noqa: F401

TOKEN = "ab" * 32
OTHER_TOKEN = "cd" * 32


def _sqlite():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (SellerPushPreference, SellerPushDevice, SellerPushDelivery):
        model.__table__.create(engine)
    return engine


@pytest.mark.sqlite_only("route tests use a local SQLite fixture")
def test_push_settings_default_to_off_and_validate_kinds(client, signing_keys, monkeypatch):  # noqa: F811
    engine = _sqlite()
    path = "/api/settings/push-notifications"
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}

    def database():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(client.app.dependency_overrides, get_seller_db, database)
    try:
        assert client.get(path).status_code == 401
        response = client.get(path, headers=headers)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "preferences": {"enabled": False, "kinds": {}},
            "device_count": 0,
            "sending_available": False,
        }

        opted_in = {"enabled": True, "kinds": {
            "item_sold": True, "return_review": True, "buyer_offer": True, "buyer_message": True,
        }}
        response = client.put(path, headers=headers, json=opted_in)
        assert response.status_code == 200, response.text
        saved = client.get(path, headers=headers).json()["preferences"]
        assert saved == opted_in
        invalid = client.put(path, headers=headers, json={
            "enabled": True, "kinds": {"unsupported": True},
        })
        assert invalid.status_code == 422
        assert client.get(path, headers=headers).json()["preferences"] == opted_in
    finally:
        engine.dispose()


@pytest.mark.sqlite_only("route tests use a local SQLite fixture")
def test_device_registration_is_seller_scoped_and_never_returns_tokens(client, signing_keys, monkeypatch):  # noqa: F811
    engine = _sqlite()
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}

    class SellerSession(Session):
        user_id = USER_ID

    def database():
        with SellerSession(engine) as db:
            yield db

    monkeypatch.setitem(client.app.dependency_overrides, get_seller_db, database)
    path = "/api/settings/push-notifications/devices"
    try:
        assert client.post(path, json={"token": TOKEN}).status_code == 401
        assert client.post(path, headers=headers, json={"token": "short"}).status_code == 422
        response = client.post(path, headers=headers, json={"token": TOKEN.upper()})
        assert response.status_code == 200, response.text
        assert response.json() == {"registered": True, "device_count": 1, "removed": False}
        assert TOKEN not in response.text
        # Re-registering refreshes the same device rather than adding a second row.
        assert client.post(path, headers=headers, json={"token": TOKEN}).json()["device_count"] == 1
        assert client.post(path, headers=headers, json={"token": OTHER_TOKEN}).json()["device_count"] == 2
        with Session(engine) as db:
            assert set(db.scalars(select(SellerPushDevice.token))) == {TOKEN, OTHER_TOKEN}

        # Another seller claiming the same physical phone token takes it over.
        with Session(engine) as db:
            from datetime import UTC, datetime

            from anteroom.models.ownership import LOCAL_USER_ID

            db.add(SellerPushDevice(
                user_id=LOCAL_USER_ID, token="ef" * 32, platform="ios",
                created_at=datetime.now(UTC), last_seen_at=datetime.now(UTC),
            ))
            db.commit()
        other = "ef" * 32
        assert client.post(path, headers=headers, json={"token": other}).json()["device_count"] == 3
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(SellerPushDevice).where(
                SellerPushDevice.token == other,
            )) == 1
            assert db.scalar(select(SellerPushDevice.user_id).where(SellerPushDevice.token == other)) == USER_ID

        response = client.request("DELETE", path, headers=headers, json={"token": TOKEN})
        assert response.status_code == 200, response.text
        assert response.json() == {"registered": False, "device_count": 2, "removed": True}
        assert client.request("DELETE", path, headers=headers, json={"token": TOKEN}).json()["removed"] is False
        # A stale registration left by a signed-out seller is removed when the
        # next signed-in account on this phone cleans up the same device token.
        with Session(engine) as db:
            db.add(SellerPushDevice(
                user_id="00000000-0000-0000-0000-000000000000", token="aa" * 32, platform="ios",
                created_at=datetime.now(UTC), last_seen_at=datetime.now(UTC),
            ))
            db.commit()
        stale = client.request("DELETE", path, headers=headers, json={"token": "aa" * 32})
        assert stale.status_code == 200, stale.text
        assert stale.json()["removed"] is True
        with Session(engine) as db:
            db.add(SellerPushDevice(
                user_id="22222222-2222-4222-8222-222222222222", token="bb" * 32, platform="ios",
                created_at=datetime.now(UTC), last_seen_at=datetime.now(UTC),
            ))
            db.commit()
        other_seller = client.request("DELETE", path, headers=headers, json={"token": "bb" * 32})
        assert other_seller.status_code == 200, other_seller.text
        assert other_seller.json()["removed"] is False
        with Session(engine) as db:
            assert db.scalar(select(SellerPushDevice.user_id).where(
                SellerPushDevice.token == "bb" * 32)) == "22222222-2222-4222-8222-222222222222"
        claimed = client.post(path, headers=headers, json={"token": "bb" * 32})
        assert claimed.status_code == 200, claimed.text
        with Session(engine) as db:
            assert db.scalar(select(SellerPushDevice.user_id).where(
                SellerPushDevice.token == "bb" * 32)) == USER_ID
        with Session(engine) as db:
            assert TOKEN not in set(db.scalars(select(SellerPushDevice.token)))
    finally:
        engine.dispose()


@pytest.mark.sqlite_only("route tests use a local SQLite fixture")
def test_test_push_targets_only_registered_devices_and_is_rate_limited(client, signing_keys, monkeypatch):  # noqa: F811
    engine = _sqlite()
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}

    class SellerSession(Session):
        user_id = USER_ID

    async def in_session(_request, work, *args):
        def run():
            with SellerSession(engine) as db:
                return work(db, *args)

        return await asyncio.to_thread(run)

    sender = SimpleNamespace(send=AsyncMock(return_value=PushSendResult(True)))
    monkeypatch.setattr(seller_push_notifications, "configured_sender", lambda: sender)
    monkeypatch.setattr(seller_push_notifications, "in_seller_session", in_session)
    path = "/api/settings/push-notifications/test"
    try:
        assert client.post(path, headers=headers).status_code == 409
        with SellerSession(engine) as db:
            seller_push_devices.register_device(db, token=TOKEN)

        for _ in range(3):
            response = client.post(path, headers=headers)
            assert response.status_code == 200, response.text
            assert response.json() == {"accepted": True, "devices": 1}
        assert client.post(path, headers=headers).status_code == 429
        assert sender.send.await_count == 3
        for call in sender.send.await_args_list:
            assert call.kwargs["device_token"] == TOKEN
            assert call.kwargs["message"].title == "Test notification"
            assert call.kwargs["message"].target == {"view": "today"}
        with Session(engine) as db:
            records = db.scalars(select(SellerPushDelivery)).all()
            assert len(records) == 3
            assert all(row.status == "sent" and row.kind == "test" for row in records)
            assert all(TOKEN not in str(row.__dict__) for row in records)
    finally:
        engine.dispose()


@pytest.mark.sqlite_only("route tests use a local SQLite fixture")
def test_unavailable_push_sender_is_reported_and_refuses_test(client, signing_keys, monkeypatch):  # noqa: F811
    engine = _sqlite()
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}

    def database():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(client.app.dependency_overrides, get_seller_db, database)
    monkeypatch.setattr(seller_push_notifications, "configured_sender", lambda: None)
    try:
        assert client.get("/api/settings/push-notifications", headers=headers).json()["sending_available"] is False
        assert client.post("/api/settings/push-notifications/test", headers=headers).status_code == 503
    finally:
        engine.dispose()


def test_postgres_device_claim_is_seller_scoped_and_due_owners_is_private(migrated_engine):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted row security")
    alice = "11111111-1111-4111-8111-111111111111"
    bob = "22222222-2222-4222-8222-222222222222"
    token = "ab" * 32
    with SellerDatabaseSession(bind=migrated_engine, user_id=alice) as db:
        seller_push_devices.register_device(db, token=token)
        assert seller_push_devices.device_count(db) == 1
        save_preferences(db, SellerPushPreferences(enabled=True, kinds={"item_sold": True}))
    with SellerDatabaseSession(bind=migrated_engine, user_id=bob) as db:
        assert seller_push_devices.device_count(db) == 0
        seller_push_devices.register_device(db, token=token)
        assert seller_push_devices.device_count(db) == 1
    with SellerDatabaseSession(bind=migrated_engine, user_id=alice) as db:
        assert seller_push_devices.device_count(db) == 0
        with pytest.raises(DBAPIError):
            db.execute(text("SELECT * FROM anteroom_private.due_seller_push_owners(now())"))
    with migrated_engine.connect() as connection:
        owners = list(connection.scalars(
            text("SELECT * FROM anteroom_private.due_seller_push_owners(:now)"),
            {"now": datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)},
        ))
        assert owners == [alice]
