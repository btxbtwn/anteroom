import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from anteroom import database, sandbox, sandbox_seed
from anteroom.routes import catalog, hosted_listing_videos as videos, hosted_tasks, settings
from anteroom.routes import updates as update_routes
from anteroom.services import (
    backups, catalog_index, claude_auth, cloud_sessions, device_routes, error_log,
    hosted_browser_relay, marketplace_connections, service_context, streaming, updates, user_settings,
)
from test_cloud_marketplace_sessions import _fake_jwt, _sample_cookies


def test_search_zero_clamps_to_one(monkeypatch):
    search = Mock(return_value=[])
    monkeypatch.setattr(catalog_index, "search_catalog", search)
    catalog.search("shoe", top_k=0, db=Mock())
    assert search.call_args.kwargs["top_k"] == 1


def test_video_rollback_preserves_insert_error(monkeypatch):
    monkeypatch.setattr(service_context, "current", lambda: SimpleNamespace(seller_id="seller"))
    monkeypatch.setattr(videos, "in_seller_session", AsyncMock(side_effect=[None, HTTPException(404), False]))
    monkeypatch.setattr(videos, "stream_upload_to_path", AsyncMock(return_value=1))
    monkeypatch.setattr(videos, "release_upload_slot", AsyncMock())
    monkeypatch.setattr(videos, "_measure", lambda path: ("digest", {"mime_type": "video/mp4"}))
    monkeypatch.setattr(videos.hosted_videos, "new_key", Mock(return_value="synthetic"))
    monkeypatch.setattr(videos.hosted_videos, "upload", Mock())
    monkeypatch.setattr(videos.hosted_videos, "delete", Mock(side_effect=HTTPException(503)))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(videos.upload("draft", Mock(), Mock(filename="demo.mp4")))
    assert exc.value.status_code == 404


def test_missing_task_ends_stream(monkeypatch):
    context = MagicMock()
    context.session_factory.return_value.__enter__.return_value.get.return_value = None
    monkeypatch.setattr(hosted_tasks, "current", lambda: context)

    async def consume():
        return [part async for part in hosted_tasks.task_stream("gone").body_iterator]

    frames = asyncio.run(consume())
    assert "Task not found" in frames[-2]
    assert frames[-1] == "data: [DONE]\n\n"


@pytest.mark.parametrize("pair", [{"marketplace": "ebay"}, {"enabled": False}, {"marketplace": "bad", "enabled": True}])
def test_invalid_sale_detection_never_writes(monkeypatch, pair):
    write = Mock()
    monkeypatch.setattr(user_settings, "set_autodelist", write)
    monkeypatch.setattr(user_settings, "set_auto_adjust_quantity", write)
    with pytest.raises(HTTPException) as exc:
        settings.put_sale_detection(settings.SaleDetectionConfig(autodelist=True, auto_adjust_quantity=True, **pair))
    assert exc.value.status_code == 400
    write.assert_not_called()


@pytest.mark.parametrize(("route", "operation"), [
    (update_routes.apply_update, "apply_update"),
    (update_routes.restart_with_update, "install_prepared_update"),
    (update_routes.reinstall_app, "reinstall_app"),
])
def test_blocked_updates_leave_jobs_running_off_loop(monkeypatch, route, operation):
    calls = []

    def blocked():
        calls.append(threading.get_ident())
        raise updates.UpdateBlocked("blocked")

    cancel = AsyncMock(return_value=[])
    monkeypatch.setattr(update_routes, "in_worker_session", cancel)
    monkeypatch.setattr(updates, "update_progress", lambda: {"status": "downloaded"})
    monkeypatch.setattr(updates, operation, blocked)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(route())
    assert exc.value.status_code == 409
    cancel.assert_not_awaited()
    assert calls and calls[0] != threading.get_ident()


def test_seed_live_requires_local_sandbox(monkeypatch):
    monkeypatch.setattr(sandbox, "enabled", lambda: False)
    monkeypatch.setattr(database, "engine", MagicMock())
    monkeypatch.setattr(sandbox_seed, "LIVE", {"item": [("ebay", "sample", 1)]})
    with pytest.raises(RuntimeError, match="sandbox"):
        sandbox_seed._seed_live(Mock(), "draft", "item")


@pytest.mark.parametrize("failure", ["resize", "spawn", "reader"])
def test_failed_terminal_releases_resources(monkeypatch, failure):
    closed = []
    process = Mock()
    monkeypatch.setattr(claude_auth, "claude_cli_path", lambda: "synthetic")
    monkeypatch.setattr(claude_auth, "pty", Mock(openpty=lambda: (101, 102)))
    monkeypatch.setattr(claude_auth, "os", Mock(close=closed.append, environ={}))
    monkeypatch.setattr(claude_auth.LoginTerminal, "resize", Mock(side_effect=OSError if failure == "resize" else None))
    monkeypatch.setattr(claude_auth, "subprocess", Mock(Popen=Mock(
        side_effect=OSError if failure == "spawn" else None, return_value=process)))
    loop = Mock(add_reader=Mock(side_effect=OSError))
    monkeypatch.setattr(claude_auth, "asyncio", Mock(get_running_loop=lambda: loop))
    with pytest.raises(OSError):
        claude_auth.LoginTerminal()
    assert sorted(closed) == [101, 102]
    if failure == "reader":
        process.wait.assert_called_once()


def test_encoded_cookie_checked_before_storage(monkeypatch):
    ctx = Mock(seller_id="synthetic")
    ctx.secrets.set.return_value = False
    monkeypatch.setattr(cloud_sessions, "current", lambda: ctx)
    monkeypatch.setattr(cloud_sessions, "is_cloud_enabled", lambda market: True)
    monkeypatch.setattr(cloud_sessions, "_row", Mock(return_value=None))
    monkeypatch.setattr(marketplace_connections, "active_connection", Mock(return_value=Mock(account_id="other")))
    with pytest.raises(cloud_sessions.CloudSessionError, match="different Poshmark account"):
        cloud_sessions.save_uploaded_session(Mock(), "poshmark", _sample_cookies(jwt_value=_fake_jwt().replace(".", "%2E")))
    ctx.secrets.set.assert_not_called()


def test_journal_collision_preserves_other_market(monkeypatch, migrated_engine):
    monkeypatch.setattr(cloud_sessions, "_seller_id", lambda: "seller")
    with Session(migrated_engine) as db:
        cloud_sessions.upsert_journals(db, "poshmark", {"shared": 1})
        cloud_sessions.upsert_journals(db, "ebay", {"shared": 2, "new": 3})
        assert cloud_sessions.load_journals(db, "poshmark") == {"shared": 1}
        assert cloud_sessions.load_journals(db, "ebay") == {"new": 3}


def test_bad_device_json_is_unavailable(monkeypatch):
    monkeypatch.setenv("ANTEROOM_PROCESS_TOKEN", "synthetic")
    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(return_value=httpx.Response(200, text="invalid")))
    with pytest.raises(device_routes.RoutingUnavailable):
        asyncio.run(device_routes.post("http://127.0.0.1:1234", "/demo", {}, 1))


def test_log_reads_under_rotation_lock(monkeypatch):
    path = Mock()
    path.read_text.side_effect = lambda **kwargs: '{}' if error_log._disk_lock.locked() else ''
    monkeypatch.setattr(error_log, "_disk_path", lambda: path)
    assert error_log._read_disk() == [{}]


def test_local_relay_cleanup_holds_lock(monkeypatch):
    relay = hosted_browser_relay.BrowserRelay()

    class Queue:
        def __iter__(self):
            assert relay._reply_lock._is_owned()
            return iter(())

    monkeypatch.setattr(relay, "_outbox", Queue())
    monkeypatch.setattr(relay, "deliver_local", AsyncMock(return_value=False))
    with pytest.raises(hosted_browser_relay.ChromeReadError):
        asyncio.run(relay.request_local({"message_id": "id"}, 1))


def test_close_keepalives_closes_source_immediately():
    closed = []

    async def source():
        try:
            yield "item"
        finally:
            closed.append(True)

    async def consume():
        iterator = streaming.iter_with_keepalives(source())
        assert await anext(iterator) == "item"
        await iterator.aclose()
        assert closed

    asyncio.run(consume())


def test_prepare_rejected_while_installing(monkeypatch):
    monkeypatch.setattr(updates, "_operation_state", {"status": "installing"})
    monkeypatch.setattr(updates, "_prepared_result", {"sha": "original"})
    monkeypatch.setattr(backups, "snapshot_quietly", Mock(side_effect=AssertionError("started download")))
    with pytest.raises(updates.UpdateBlocked):
        updates.prepare_update()
    assert updates._prepared_result == {"sha": "original"}


def test_favorite_error_includes_current_providers():
    with pytest.raises(ValueError) as exc:
        user_settings._clean_model_favorites([{}], strict=True)
    assert all(name in str(exc.value) for name in user_settings.LISTING_PROVIDER_CHOICES)


@pytest.mark.parametrize("prefs", [{"stale_listing_days": 60.0}, {"jev_field_review": "false"}])
def test_invalid_ui_pref_types_never_written(monkeypatch, prefs):
    write = Mock()
    monkeypatch.setattr(user_settings, "update_settings", write)
    monkeypatch.setattr(user_settings, "get_ui_prefs", Mock())
    with pytest.raises(ValueError):
        user_settings.set_ui_prefs(**prefs)
    write.assert_not_called()


@pytest.mark.parametrize("operation", [updates.apply_update, updates.reinstall_app])
def test_direct_update_does_not_race_install(monkeypatch, operation):
    from anteroom.services import packaged_updates

    monkeypatch.setattr(updates, "_operation_state", {"status": "installing"})
    monkeypatch.setattr(updates, "is_packaged", lambda: True)
    monkeypatch.setattr(backups, "snapshot_quietly", Mock())
    monkeypatch.setattr(packaged_updates, "apply_packaged_update", Mock(return_value={"updated": True}))
    monkeypatch.setattr(packaged_updates, "reinstall_packaged_app", Mock(return_value={"updated": True}))
    with pytest.raises(updates.UpdateBlocked):
        operation()


@pytest.mark.parametrize("updated", [True, False])
def test_apply_cancels_only_for_replacement(monkeypatch, updated):
    cancel = AsyncMock(return_value=["job"])
    monkeypatch.setattr(update_routes, "in_worker_session", cancel)
    monkeypatch.setattr(update_routes, "mark_extension_reload_pending", Mock())
    monkeypatch.setattr(updates, "schedule_restart", Mock())
    monkeypatch.setattr(updates, "apply_update", lambda: {"updated": updated, "packaged": True})
    result = asyncio.run(update_routes.apply_update())
    assert cancel.await_count == int(updated)
    assert result.get("cancelled_jobs", []) == (["job"] if updated else [])


def test_prepared_install_retry_keeps_original_result(monkeypatch):
    from anteroom.services import packaged_updates

    monkeypatch.setattr(updates, "_operation_state", {"status": "idle"})
    monkeypatch.setattr(updates, "_prepared_result", None)
    monkeypatch.setattr(updates, "is_packaged", lambda: True)
    monkeypatch.setattr(backups, "snapshot_quietly", Mock())
    result = {"updated": True, "sha": "release"}
    monkeypatch.setattr(packaged_updates, "prepare_packaged_update", Mock(return_value=result))
    install = Mock(side_effect=[packaged_updates.PackagedUpdateError("busy"), result])
    monkeypatch.setattr(packaged_updates, "install_prepared_packaged_update", install)
    assert updates.prepare_update() == result
    with pytest.raises(updates.UpdateBlocked, match="busy"):
        updates.install_prepared_update()
    assert updates.update_progress()["status"] == "downloaded"
    assert updates.install_prepared_update() == result
    assert updates.update_progress()["status"] == "installing"
    assert updates._prepared_result is None
