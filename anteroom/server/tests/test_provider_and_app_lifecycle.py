import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest

from anteroom.providers import chat_completions, cursor_agent, xiaomi_mimo
from anteroom.services import api_usage
from anteroom.services.ai_key_catalog import KEY_PROVIDERS


async def collect(stream):
    return [part async for part in stream]


def test_openrouter_empty_stream_usage(monkeypatch):
    payload = {"id": "gen-test", "choices": [], "usage": {"cost": 0.003, "completion_tokens": 8}}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n"))
    monkeypatch.setattr(chat_completions, "http_client", lambda: httpx.AsyncClient(transport=transport))
    note = Mock()
    monkeypatch.setattr(api_usage, "note_openrouter_call", note)
    provider = chat_completions.ChatCompletionsProvider(KEY_PROVIDERS["openrouter"], "fake", "vision", "chat")
    with pytest.raises(chat_completions.EmptyCompletionError):
        asyncio.run(collect(provider._stream([], "chat")))
    note.assert_called_once()
    assert note.call_args.args[0]["cost_usd"] == pytest.approx(0.003)
    assert note.call_args.args[0]["output_tokens"] == 8
    assert note.call_args.kwargs["provider_request_id"] == "gen-test"


def test_abort_during_acquisition_closes_late_bridge_once(monkeypatch):
    close = Mock()
    monkeypatch.setattr(cursor_agent, "_close_bridge", close)
    monkeypatch.setattr(cursor_agent, "_idle_bridges", [])
    handles = {}
    cursor_agent._abort_bridge(handles)
    client = handles["client"] = object()
    cursor_agent._settle_bridge(client, handles)
    cursor_agent._abort_bridge(handles)
    close.assert_called_once_with(client)
    assert cursor_agent._idle_bridges == []


@pytest.mark.parametrize("path", ["vision", "stream", "complete"])
def test_mimo_uses_selected_model(path, monkeypatch):
    provider = xiaomi_mimo.MiMoProvider("fake")
    provider.vision_model = "custom-vision"
    provider.listing_model = "custom-chat"
    models = []

    def respond(request):
        models.append(json.loads(request.content)["model"])
        if path == "stream":
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(xiaomi_mimo.httpx, "AsyncClient", lambda **_: client)
    monkeypatch.setattr(xiaomi_mimo, "encode_images", AsyncMock(return_value=[]))
    if path == "vision":
        asyncio.run(provider.analyze_photos([]))
    else:
        asyncio.run(collect(provider.chat([], stream=path == "stream")))
    assert models == ["custom-vision" if path == "vision" else "custom-chat"]


@pytest.mark.parametrize("interrupt", [False, True])
def test_desktop_lifespan(monkeypatch, caplog, interrupt):
    from anteroom import main

    monkeypatch.setattr(main, "SessionLocal", MagicMock())
    monkeypatch.setattr(main, "init_db", Mock())
    monkeypatch.setattr("anteroom.sandbox.enabled", lambda: True)
    monkeypatch.setattr("anteroom.sandbox.install", Mock())
    monkeypatch.setattr("threading.Thread.start", Mock())
    for name in (
        "services.background_loop.give_threads", "services.error_log.install",
        "services.category_tree_seed.ensure_seeded_category_trees", "services.chrome_bridge.install_bundled_extension",
        "services.backups.start_snapshot_timer", "services.job_watchdog.start_job_watchdog",
        "services.ebay_actions.recover", "services.listing_promotions.mark_interrupted",
        "providers.claude_sessions.keep_warm_on_this_loop", "services.shared_http.keep_connection_on_this_loop",
        "services.relay_client.stop_stream", "services.backups.stop_snapshot_timer",
        "services.job_watchdog.stop_job_watchdog", "services.automation_scheduler.stop_automation_scheduler",
        "services.chrome_sales.stop_chrome_sales", "services.maintenance.vacuum_database",
    ):
        monkeypatch.setattr(f"anteroom.{name}", Mock())
    monkeypatch.setattr("anteroom.services.keychain.warm_keychain", Mock(side_effect=RuntimeError("unavailable")))
    stops = []
    for name in ("services.ebay_offers.stop", "services.promotion_automations.stop",
                 "providers.claude_sessions.close_warm_processes", "services.shared_http.close_connection"):
        stops.append(AsyncMock())
        monkeypatch.setattr(f"anteroom.{name}", stops[-1])

    async def use_app():
        async with main.lifespan(main.app):
            if interrupt:
                raise RuntimeError("interrupted")

    if interrupt:
        with pytest.raises(RuntimeError, match="interrupted"):
            asyncio.run(use_app())
    else:
        asyncio.run(use_app())
    for stop in stops:
        stop.assert_awaited_once()
    assert "keychain" in caplog.text.lower()
