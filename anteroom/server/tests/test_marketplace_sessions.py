from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from anteroom.main import app
from anteroom.services.extension_connection import _public_connect, _public_session
from anteroom.services.browser_bridge import BrowserBridgeError


def test_session_summary_drops_cookies_and_tokens():
    summary = _public_session({
        "state": "signed_in",
        "expires_at": 1_900_000_000,
        "label": "  ada  ",
        "expiring": False,
        "access_token": "secret-token",
        "headers": {"authorization": "Bearer secret"},
    })
    assert summary == {"state": "signed_in", "expires_at": 1900000000, "label": "ada", "expiring": False}
    assert "secret" not in str(summary)
    assert _public_session({"state": "signed_out", "label": "ada", "expires_at": 10, "access_token": "secret"}) == {
        "state": "signed_out", "expires_at": None, "label": None, "expiring": False,
    }
    assert _public_connect({"ok": True, "state": "expired", "signed_in": True, "access_token": "secret"})["signed_in"] is False


def test_session_status_asks_to_connect_chrome():
    with patch("anteroom.services.browser_bridge.request", new=AsyncMock(side_effect=BrowserBridgeError("Connect Chrome to use the Vendoo browser."))):
        response = TestClient(app).get("/api/marketplaces/sessions")
    assert response.status_code == 409


def test_status_preserves_chrome_sign_in_when_cloud_is_active():
    chrome = {"state": "signed_in", "expires_at": None, "label": "chrome-account", "expiring": False}
    cloud = {"state": "signed_in", "expires_at": None, "label": "cloud-account", "expiring": False, "cloud_connected": True}
    with (
        patch("anteroom.services.cloud_sessions.enabled_marketplaces", return_value={"depop"}),
        patch("anteroom.services.cloud_sessions.public_sessions", return_value={"depop": cloud}),
        patch("anteroom.services.extension_connection._web_chrome", new=AsyncMock(return_value={
            "sessions": {"depop": {**chrome, "access_token": "secret-token"}},
        })),
    ):
        response = TestClient(app).get("/api/marketplaces/sessions")
    assert response.status_code == 200
    assert response.json()["sessions"]["depop"]["label"] == "cloud-account"
    assert response.json()["chrome_sessions"]["depop"] == chrome
    assert "secret-token" not in response.text


def test_disconnected_chrome_keeps_unconnected_cloud_marketplaces_unknown_but_reports_expired_cloud():
    from fastapi import HTTPException

    from anteroom.services import cloud_sessions
    from anteroom.services.hosted_browser_relay import CHROME_DISCONNECTED

    never_connected = cloud_sessions.serialize_session_row("depop", None)
    expired_cloud = {
        "marketplace": "poshmark",
        "state": "expired",
        "mode": "cloud",
        "cloud_connected": False,
        "label": "ada_closet",
        "expires_at": 100,
        "expiring": False,
        "last_error": "Poshmark asked to sign in again.",
    }
    with (
        patch("anteroom.services.cloud_sessions.enabled_marketplaces", return_value=frozenset({"depop", "poshmark"})),
        patch("anteroom.services.cloud_sessions.public_sessions", return_value={
            "depop": never_connected,
            "poshmark": expired_cloud,
        }),
        patch("anteroom.services.extension_connection._web_chrome", new=AsyncMock(
            side_effect=HTTPException(409, CHROME_DISCONNECTED),
        )),
    ):
        response = TestClient(app).get("/api/marketplaces/sessions")
    assert response.status_code == 200
    body = response.json()
    assert body["chrome_connected"] is False
    assert body["chrome_sessions"]["depop"]["state"] == "unknown"
    assert body["sessions"]["depop"]["state"] == "unknown"
    assert body["sessions"]["depop"]["mode"] == "chrome"
    assert body["sessions"]["depop"]["cloud_available"] is True
    assert body["sessions"]["depop"]["cloud_connected"] is False
    assert body["sessions"]["poshmark"]["state"] == "expired"
    assert body["sessions"]["poshmark"]["mode"] == "cloud"
    assert body["sessions"]["mercari"]["state"] == "unknown"


def test_connect_response_cannot_carry_a_token():
    def request(job, message_type, payload=None, timeout=40):
        assert message_type == "marketplace.connect"
        assert payload["marketplace"] == "depop"
        return {"ok": True, "state": "signed_in", "signed_in": True, "label": "ada", "access_token": "secret-token", "page_read_status": 200}

    with patch("anteroom.services.browser_bridge.request", new=AsyncMock(side_effect=request)):
        response = TestClient(app).post("/api/marketplaces/depop/connect")
    assert response.status_code == 200
    assert response.json()["signed_in"] is True
    assert "secret" not in response.text
    assert "page_read_status" not in response.json()


def test_marketplace_request_recording_is_not_offered():
    # The recorder needed Chrome's debugger permission, which the Bridge no longer asks for.
    assert not [route for route in app.routes if getattr(route, "path", "").endswith("/record")]
    with patch("anteroom.services.browser_bridge.request", new=AsyncMock()) as request, TestClient(app) as client:
        # With the web app built, its catch-all answers a POST with 405 rather than 404.
        assert client.post("/api/marketplaces/mercari/record?goal=offers").status_code in {404, 405}
        assert client.get("/api/marketplaces/mercari/record?goal=offers").status_code == 404
    request.assert_not_awaited()


def test_unknown_marketplace_connect_is_rejected():
    with patch("anteroom.services.browser_bridge.request", new=AsyncMock()) as request:
        response = TestClient(app).post("/api/marketplaces/ebay/connect")
    assert response.status_code == 404
    request.assert_not_awaited()
