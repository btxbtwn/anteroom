"""Hosted settings expose an authenticated preview and persist explicit opt-in."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from anteroom.models.seller_email import SellerEmailDelivery, SellerEmailPreference
from anteroom.routes import seller_email_alerts
from anteroom.services import seller_email_preferences
from anteroom.services.hosted_database import get_seller_db
from anteroom.services.seller_email_sender import EmailSendResult
from anteroom.services.seller_email_unsubscribe import unsubscribe_link

from test_seller_sessions import USER_ID, client, jwks, session_token, signing_keys  # noqa: F401


def test_email_settings_default_to_off_and_persist_per_category_modes(client, signing_keys, monkeypatch):  # noqa: F811
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    SellerEmailPreference.__table__.create(engine)
    path = "/api/settings/email-alerts"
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
        state = response.json()
        assert state["preferences"]["enabled"] is False
        assert state["preferences"]["kinds"] == {}

        opted_in = {"enabled": True, "kinds": {"item_sold": "instant", "relist_gap": "daily"},
                    "format": "plain", "include_sku": True, "digest_hour": 9}
        response = client.put(path, headers=headers, json=opted_in)
        assert response.status_code == 200, response.text
        saved = client.get(path, headers=headers).json()["preferences"]
        assert all(saved[key] == value for key, value in opted_in.items())
        with Session(engine) as db:
            assert db.scalar(select(SellerEmailPreference.next_check_at)) is not None

        invalid = client.put(path, headers=headers, json={**opted_in, "kinds": {"daily_digest": "instant"}})
        assert invalid.status_code == 422
        assert client.get(path, headers=headers).json()["preferences"] == saved
        assert client.put(path, headers=headers, json={**opted_in, "enabled": False}).status_code == 200
        with Session(engine) as db:
            assert db.scalar(select(SellerEmailPreference.next_check_at)) is None
    finally:
        engine.dispose()


def test_email_preview_uses_unsaved_appearance(client, signing_keys):  # noqa: F811
    path = "/api/settings/email-alerts/preview"
    body = {"preferences": {"format": "plain", "include_prices": True}, "example": "daily_digest"}
    assert client.post(path, json=body).status_code == 401
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}
    response = client.post(path, headers=headers, json=body)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["html"] is None
    assert "$126.50" in preview["text"]
    assert "3 sales yesterday" in preview["text"]


def test_scheduled_waiting_email_kind_can_be_chosen_and_previewed(client, signing_keys):  # noqa: F811
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}
    path = "/api/settings/email-alerts/preview"
    response = client.post(path, headers=headers, json={
        "preferences": {"format": "plain"}, "example": "scheduled_waiting",
    })
    assert response.status_code == 200, response.text
    assert "Waiting for Chrome" in response.json()["text"]
    assert "Mercari" in response.json()["text"]
    assert seller_email_preferences.SellerEmailPreferences.model_validate(
        {"enabled": True, "kinds": {"scheduled_waiting": "instant"}},
    ).kinds == {"scheduled_waiting": "instant"}


def test_weekly_review_preview_respects_price_content_setting(client, signing_keys):  # noqa: F811
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}
    path = "/api/settings/email-alerts/preview"
    with_prices = client.post(path, headers=headers, json={
        "preferences": {"format": "plain", "include_prices": True}, "example": "weekly_review",
    })
    assert with_prices.status_code == 200, with_prices.text
    assert "$126.50" in with_prices.json()["text"]
    without = client.post(path, headers=headers, json={
        "preferences": {"format": "plain", "include_prices": False}, "example": "weekly_review",
    })
    assert without.status_code == 200, without.text
    assert "$126.50" not in without.json()["text"]


def test_weekly_review_day_is_preserved_when_an_older_client_omits_it(client, signing_keys, monkeypatch):  # noqa: F811
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    SellerEmailPreference.__table__.create(engine)
    path = "/api/settings/email-alerts"
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}

    def database():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(client.app.dependency_overrides, get_seller_db, database)
    try:
        saved = {
            "enabled": True, "kinds": {"weekly_review": "weekly"}, "weekly_review_day": 3,
            "digest_hour": 9, "timezone": "UTC",
        }
        response = client.put(path, headers=headers, json=saved)
        assert response.status_code == 200, response.text
        assert response.json()["preferences"]["weekly_review_day"] == 3
        # An older build omits the new field when editing another preference.
        older = {key: value for key, value in saved.items() if key != "weekly_review_day"}
        response = client.put(path, headers=headers, json={**older, "format": "plain"})
        assert response.status_code == 200, response.text
        assert response.json()["preferences"]["weekly_review_day"] == 3
        with Session(engine) as db:
            assert db.scalar(select(SellerEmailPreference.weekly_review_day)) == 3
        invalid = client.put(path, headers=headers, json={**saved, "kinds": {"weekly_review": "daily"}})
        assert invalid.status_code == 422
    finally:
        engine.dispose()


def test_signed_browser_get_cannot_opt_out_but_one_click_posts_can(client, monkeypatch):  # noqa: F811
    owner = "11111111-1111-4111-8111-111111111111"
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_UNSUBSCRIBE_SECRET", "example-secret-for-tests-only-123")
    changed: list[str] = []
    monkeypatch.setattr(seller_email_preferences, "unsubscribe", changed.append)
    link = unsubscribe_link(owner)
    assert link is not None
    path = urlsplit(link).path
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "Unsubscribe" in response.text
    assert changed == []

    tampered = path[:-1] + ("0" if path[-1] != "0" else "1")
    assert client.post(tampered, data={"List-Unsubscribe": "One-Click"}).status_code == 404
    assert client.post(path, data={"List-Unsubscribe": "Other"}).status_code == 400
    assert changed == []

    assert client.post(path, data={"List-Unsubscribe": "One-Click"}).status_code == 200
    assert client.post(path, files={"List-Unsubscribe": (None, "One-Click")}).status_code == 200
    assert changed == [owner, owner]


def test_send_test_targets_only_the_verified_account_and_limits_three_sends(client, signing_keys, monkeypatch):  # noqa: F811
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    SellerEmailDelivery.__table__.create(engine)
    sender = SimpleNamespace(daily_limit=100, send=AsyncMock(return_value=EmailSendResult(True)))
    monkeypatch.setattr(seller_email_alerts, "configured_sender", lambda: sender)
    monkeypatch.setattr(seller_email_preferences, "verified_address", lambda _db: "verified@example.test")
    monkeypatch.setenv("ANTEROOM_SELLER_EMAIL_UNSUBSCRIBE_SECRET", "example-secret-for-tests-only-123")

    class SellerTestSession(Session):
        user_id = USER_ID

    async def in_session(_request, work, *args):
        def run():
            with SellerTestSession(engine) as db:
                return work(db, *args)

        return await asyncio.to_thread(run)

    monkeypatch.setattr(seller_email_alerts, "in_seller_session", in_session)
    path = "/api/settings/email-alerts/test"
    headers = {"Authorization": f"Bearer {session_token(signing_keys)}"}
    body = {"preferences": {"format": "plain"}, "example": "still_listed"}
    try:
        assert client.post(path, json=body).status_code == 401
        for _ in range(3):
            response = client.post(path, headers=headers, json=body)
            assert response.status_code == 200, response.text
            assert response.json() == {"accepted": True}
        assert client.post(path, headers=headers, json=body).status_code == 429

        assert sender.send.await_count == 3
        for call in sender.send.await_args_list:
            assert call.kwargs["recipient"] == "verified@example.test"
            assert call.kwargs["message"].subject.startswith("Test email")
            assert call.kwargs["message"].html is None
        with Session(engine) as db:
            records = db.scalars(select(SellerEmailDelivery)).all()
            assert len(records) == 3
            assert all(row.status == "sent" and row.sent_at is not None and row.user_id == USER_ID for row in records)
    finally:
        engine.dispose()
