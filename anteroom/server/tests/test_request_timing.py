import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from anteroom.services.request_timing import RequestTimingMiddleware


def test_slow_response_logs_only_route_template(caplog):
    async def route(scope, receive, send):
        scope["route"] = type("Route", (), {"path": "/api/conversations/{id}/price-drop"})()
        await send({"type": "http.response.start", "status": 200})

    async def send(message):
        pass

    scope = {"type": "http", "method": "POST", "path": "/api/conversations/private/price-drop",
             "query_string": b"token=secret"}
    with patch("anteroom.services.request_timing.time.perf_counter", side_effect=[0, 31]):
        asyncio.run(RequestTimingMiddleware(route)(scope, None, send))
    assert "POST /api/conversations/{id}/price-drop 200 31000ms" in caplog.text
    assert "private" not in caplog.text
    assert "secret" not in caplog.text


def test_fast_response_is_quiet(caplog):
    async def route(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})

    async def send(message):
        pass

    with patch("anteroom.services.request_timing.time.perf_counter", side_effect=[0, 1]):
        asyncio.run(RequestTimingMiddleware(route)({"type": "http", "method": "GET"}, None, send))
    assert not caplog.records


def test_slow_save_reaches_persistent_logs(tmp_path, monkeypatch):
    from anteroom.services import error_log, request_timing

    monkeypatch.setattr(error_log, "_disk_path", lambda: tmp_path / "app.jsonl")
    monkeypatch.setattr(request_timing, "SLOW_SECONDS", 0)
    error_log.install()
    app = FastAPI()
    app.add_middleware(RequestTimingMiddleware)

    @app.post("/api/conversations/{listing_id}/price-drop")
    def save(listing_id: str):
        return {"ok": True}

    with TestClient(app) as client:
        assert client.post("/api/conversations/private/price-drop?token=secret").json() == {"ok": True}
    entries = error_log.query_entries(grep="Slow response:")
    assert len(entries) == 1
    assert "/api/conversations/{listing_id}/price-drop 200" in entries[0]["message"]
    assert "private" not in entries[0]["message"]
    assert "secret" not in entries[0]["message"]


def test_relay_poll_allows_the_route_wait_but_not_excess_delay(caplog):
    from anteroom.services.hosted_browser_relay import WAIT_S

    async def send(message):
        pass

    for method, path, status, duration, warns in [
        ('GET', '/api/browser-relay/next', 204, WAIT_S + 0.079, False),
        ('GET', '/api/browser-relay/next', 204, WAIT_S + 4.999, False),
        ('GET', '/api/browser-relay/next', 204, WAIT_S + 5, True),
        ('GET', '/api/browser-relay/next', 204, WAIT_S + 6, True),
        ('GET', '/api/browser-relay/next', 503, 6, True),
        ('GET', '/api/browser-relay/next', 200, 12.223, False),
        ('GET', '/api/browser-relay/next', 200, WAIT_S + 4.999, False),
        ('GET', '/api/browser-relay/next', 200, WAIT_S + 5, True),
        ('GET', '/api/browser-relay/next', 200, WAIT_S + 6, True),
        ('GET', '/api/browser-relay/next', 401, 6, True),
        ('GET', '/api/browser-relay/next', 409, 6, True),
        ('POST', '/api/browser-relay/next', 200, 6, True),
        ('GET', '/api/other', 200, 6, True),
        ('POST', '/api/browser-relay/next', 204, 6, True),
        ('GET', '/api/other', 204, 6, True),
        ('GET', '/api/browser-relay/next/other', 204, 6, True),
    ]:
        caplog.clear()

        async def route(scope, receive, send, path=path, status=status):
            scope['route'] = type('Route', (), {'path': path})()
            await send({'type': 'http.response.start', 'status': status})

        with patch('anteroom.services.request_timing.time.perf_counter', side_effect=[0, duration]):
            asyncio.run(RequestTimingMiddleware(route)({'type': 'http', 'method': method}, None, send))
        assert bool(caplog.records) is warns, (method, path, status, duration)


@pytest.mark.parametrize("has_command", [True, False])
def test_poll_response_after_wait_keeps_its_shape_without_warning(monkeypatch, caplog, has_command):
    from anteroom.routes import hosted_browser_relay as routes
    from anteroom.services import hosted_browser_relay, request_timing

    relay = hosted_browser_relay.BrowserRelay()
    clock = [0.0]
    command = {"type": "marketplace.sessions", "job_id": None, "message_id": "a" * 32, "payload": {}}
    waited = []

    async def wait_for_command():
        # Exercise next_message's empty-outbox wait without a wall-clock sleep.
        waited.append(True)
        clock[0] = 12.223 if has_command else hosted_browser_relay.WAIT_S
        if has_command:
            assert await relay.deliver_local(command)
        else:
            raise TimeoutError

    monkeypatch.setattr(relay._ready, "wait", wait_for_command)
    monkeypatch.setattr(routes, "_pinned", lambda **kwargs: None)
    monkeypatch.setattr(routes, "_relay", lambda: relay)
    monkeypatch.setattr(request_timing, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    app = FastAPI()
    app.add_middleware(RequestTimingMiddleware)
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.get("/api/browser-relay/next?capabilities=marketplace.sessions")
    assert waited == [True]
    if has_command:
        assert response.status_code == 200
        assert response.json() == command
    else:
        assert response.status_code == 204
        assert response.content == b""
    assert not [record for record in caplog.records if record.name == request_timing.__name__]


def test_route_timing_fields_join_only_their_own_slow_line(caplog):
    from anteroom.services import request_timing

    async def noted(scope, receive, send):
        scope["route"] = type("Route", (), {"path": "/api/conversations"})()
        request_timing.note(snapshot="inventory", builds=1, wait_ms=12)
        await send({"type": "http.response.start", "status": 200})

    async def plain(scope, receive, send):
        scope["route"] = type("Route", (), {"path": "/api/status"})()
        await send({"type": "http.response.start", "status": 200})

    async def send(message):
        pass

    async def run():
        await RequestTimingMiddleware(noted)({"type": "http", "method": "GET"}, None, send)
        await RequestTimingMiddleware(plain)({"type": "http", "method": "GET"}, None, send)

    with patch("anteroom.services.request_timing.time.perf_counter", side_effect=[0, 16.463, 0, 6]):
        asyncio.run(run())
    first, second = [record.getMessage() for record in caplog.records]
    assert first == "Slow response: GET /api/conversations 200 16463ms snapshot=inventory builds=1 wait_ms=12"
    assert second == "Slow response: GET /api/status 200 6000ms"
    # Outside a request there is nowhere to attach fields, and nothing fails.
    request_timing.note(builds=1)



def test_reply_step_elapsed_bounds_and_invalid_names(monkeypatch):
    import pytest
    from anteroom.services import request_timing

    details = {}
    token = request_timing._details.set(details)
    clock = iter((1.0, 1.125, 2.0, 10000.0))
    monkeypatch.setattr(request_timing, 'perf_counter', lambda: next(clock))
    try:
        with request_timing.reply_step('lookup'):
            pass
        with pytest.raises(RuntimeError):
            with request_timing.reply_step('persist'):
                raise RuntimeError('private error')
        with request_timing.reply_step('private dynamic label'):
            pass
        assert details == {'relay_lookup_calls': 1, 'relay_lookup_ms': 125,
                           'relay_persist_calls': 1, 'relay_persist_ms': 600000}
    finally:
        request_timing._details.reset(token)


def test_fast_failed_request_includes_db_and_encoding_phases(caplog):
    from sqlalchemy import create_engine
    from anteroom import request_phases
    from anteroom.database_pool import DiagnosticQueuePool

    engine = create_engine('sqlite://', poolclass=DiagnosticQueuePool)
    request_phases.observe_sql(engine)
    app = FastAPI()
    app.add_middleware(RequestTimingMiddleware)

    from anteroom.hosted import AccessLogMiddleware
    app.add_middleware(AccessLogMiddleware)

    @app.get('/item/{item_id}')
    def lookup(item_id: str):
        from fastapi.responses import JSONResponse
        with engine.connect() as db:
            db.exec_driver_sql('SELECT 1').all()
        with request_phases.measure('encode_ms'):
            return JSONResponse({}, status_code=503)

    try:
        with (caplog.at_level('INFO'), patch('anteroom.hosted.access_log.info') as access,
              TestClient(app) as client):
            assert client.get('/item/private-id').status_code == 503
        record, = [r for r in caplog.records if r.name == "anteroom.http"]
        line = record.getMessage()
        assert '/item/{item_id} answered 503' in line and 'private-id' not in line
        for phase in ('db_acquire_ms', 'db_pool_wait_ms', 'db_sql_ms', 'db_held_ms', 'encode_ms'):
            assert phase + '=' in access.call_args.args[-1]
    finally:
        engine.dispose()


def test_inherited_worker_cannot_record_after_request_or_leak_dynamic_keys():
    from anteroom import request_phases

    async def scenario():
        release = asyncio.Event()
        child = None

        async def app(_scope, _receive, send):
            async def deferred():
                with request_phases.measure("encode_ms"):
                    await release.wait()
                frozen = request_phases.current.get().snapshot()
                with request_phases.measure("db_sql_ms"), request_phases.measure("private request value"):
                    pass
                assert request_phases.current.get().snapshot() == frozen
                return frozen

            nonlocal child
            child = asyncio.create_task(deferred())
            await asyncio.sleep(0)
            await send({"type": "http.response.start", "status": 200})

        async def send(_message):
            pass

        await RequestTimingMiddleware(app)({"type": "http", "method": "GET"}, None, send)
        release.set()
        assert set(await child) == {"encode_ms"}
        assert request_phases.current.get() is None

    asyncio.run(scenario())


def _warns(caplog, method: str, route: str, duration: float, status: int = 200) -> bool:
    """Whether a response started after ``duration`` seconds logs a slow line."""
    caplog.clear()

    async def app(scope, receive, send):
        scope["route"] = type("Route", (), {"path": route})()
        await send({"type": "http.response.start", "status": status})

    async def send(message):
        pass

    with patch("anteroom.services.request_timing.time.perf_counter", side_effect=[0, duration]):
        asyncio.run(RequestTimingMiddleware(app)({"type": "http", "method": method}, None, send))
    return bool(caplog.records)


# One bounded Chrome, cloud runner or AI provider check before the answer.
CHECK_ROUTES = [
    ("POST", "/internal/browser-relay/request"),
    ("POST", "/internal/browser-relay/read"),
    ("POST", "/internal/cloud-marketplace/execute"),
    ("POST", "/internal/cloud-marketplace/verify-upload"),
    ("GET", "/api/marketplaces/sessions"),
    ("POST", "/api/marketplaces/{marketplace}/connect"),
    ("POST", "/api/cloud-sessions/{marketplace}/upload"),
    ("POST", "/api/cloud-sessions/{marketplace}/verify"),
    ("GET", "/api/conversations/{identity}/native-marketplaces/{marketplace}/form"),
    ("POST", "/api/conversations/{identity}/native-marketplaces/{marketplace}/form/refresh"),
    ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/list"),
    ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/update"),
    ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/draft"),
    ("POST", "/api/settings/provider/test"),
    ("POST", "/api/settings/provider/mimo/test"),
    ("POST", "/api/settings/ai-keys/{provider_id}/test"),
]
# Marketplace commands and imports, and AI model or photo work.
WORK_ROUTES = [
    ("POST", "/api/conversations/{conv_id}/photos/studio"),
    ("POST", "/api/measurements/read"),
    ("POST", "/api/size-tags/read"),
    ("POST", "/api/conversations/{conv_id}/measurements/read"),
    ("POST", "/api/conversations/{conv_id}/size-tags/read"),
    ("POST", "/api/listings/bulk-edit/marketplace-text/{conv_id}"),
    ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/check"),
    ("POST", "/api/conversations/{conv_id}/marketplace-listings/delist"),
    ("POST", "/api/conversations/{conv_id}/marketplace-listings/check-sales"),
    ("POST", "/api/marketplace-sales/tracker/{event_id}/retry"),
    ("POST", "/api/automations/{automation_id}/run"),
    ("POST", "/api/automations/auto-relist/run"),
    ("POST", "/api/promotions/preview"),
    ("POST", "/api/promotions/{promotion_id}/perform"),
    ("POST", "/api/promotions/{promotion_id}/check"),
    ("GET", "/api/chrome-import/{marketplace}/active"),
    ("POST", "/api/chrome-import/{marketplace}"),
    ("POST", "/api/ebay/import"),
    ("POST", "/api/etsy/import"),
    ("POST", "/api/ebay/actions/confirm"),
    ("POST", "/api/ebay-offers/send"),
]


@pytest.mark.parametrize("method,route,limit", [
    *((method, route, 60) for method, route in CHECK_ROUTES),
    *((method, route, 300) for method, route in WORK_ROUTES),
    # The Mac answers within INVOKE_DEADLINE_SEC (630 s) or the call has failed.
    ("POST", "/internal/mac-inference/invoke", 635),
])
def test_external_wait_routes_warn_only_past_their_own_limit(caplog, method, route, limit):
    for duration in (6, 15, limit - 0.001):
        assert not _warns(caplog, method, route, duration), duration
    assert _warns(caplog, method, route, limit)
    assert f"Slow response: {method} {route} 200 {limit * 1000}ms" in caplog.text
    # A failure that took that long is no less slow.
    assert _warns(caplog, method, route, limit + 1, status=502)


@pytest.mark.parametrize("method,route", [
    ("GET", "/api/conversations"),
    ("POST", "/api/conversations"),
    ("GET", "/api/home"),
    ("GET", "/api/drafts"),
    ("PATCH", "/api/drafts/{draft_id}"),
    ("GET", "/api/ebay/read/{section}"),
    ("GET", "/api/etsy/listings"),
    ("PUT", "/api/conversations/{conv_id}/photos/{photo_id}/edits"),
    ("POST", "/api/browser-relay/replies"),
    ("POST", "/internal/browser-relay/send"),
    ("POST", "/api/conversations/{conv_id}/native-marketplaces/{marketplace}/cancel"),
    # A limit belongs to one method of a route, not to everything under its path.
    ("GET", "/api/conversations/{conv_id}/photos/studio"),
    ("DELETE", "/api/marketplaces/{marketplace}/connect"),
    ("POST", "unmatched"),
])
def test_interactive_routes_keep_the_five_second_limit(caplog, method, route):
    assert not _warns(caplog, method, route, 4.999)
    assert _warns(caplog, method, route, 5)


def test_mac_poll_allows_its_own_wait_but_not_excess_delay(caplog):
    route = "/api/mac-ai/next"
    for status in (200, 204):
        assert not _warns(caplog, "POST", route, 20.079, status)
        assert not _warns(caplog, "POST", route, 24.999, status)
        assert _warns(caplog, "POST", route, 25, status)
    assert _warns(caplog, "POST", route, 6, 503)
    assert _warns(caplog, "GET", route, 6, 204)


def test_every_route_limit_names_a_hosted_route():
    """A renamed route would quietly fall back to the interactive limit."""
    from fastapi.routing import iter_route_contexts

    from anteroom.hosted import create_app
    from anteroom.services import request_timing

    registered = {(method, context.path) for context in iter_route_contexts(create_app().routes)
                  for method in context.methods or ()}
    assert set(request_timing.ROUTE_SECONDS) | set(request_timing.POLL_SECONDS) <= registered


@pytest.mark.parametrize("path,body,caller_deadline", [
    # A sales-history read pages through older orders for up to twenty minutes.
    ("/internal/browser-relay/read", {"command": "marketplace.sales_history", "payload": {}}, 1200),
    ("/internal/browser-relay/request", {"message": {}}, 270),
    ("/internal/cloud-marketplace/execute", {"marketplace": "poshmark", "command": {}}, 1200),
    ("/internal/cloud-marketplace/execute", {"marketplace": "depop", "command": {}}, 270),
])
@pytest.mark.parametrize("overrun,warns", [(-1, False), (6, True)])
def test_relayed_command_is_slow_only_past_its_callers_deadline(
    monkeypatch, caplog, path, body, caller_deadline, overrun, warns,
):
    from contextlib import nullcontext

    from anteroom.routes import internal_devices
    from anteroom.services import cloud_marketplace, hosted_context, request_timing, service_context

    clock = [0.0]

    async def answer(*_args, **_kwargs):
        clock[0] = caller_deadline + overrun
        return {"ok": True}

    relay = SimpleNamespace(read_local=answer, request_local=answer)
    monkeypatch.setattr(internal_devices, "token_matches", lambda token: True)
    monkeypatch.setattr(internal_devices, "chrome_for", lambda owner: relay)
    monkeypatch.setattr(cloud_marketplace, "execute_local", answer)
    monkeypatch.setattr(hosted_context, "for_seller", lambda owner: None)
    monkeypatch.setattr(service_context, "use", lambda context: nullcontext())
    monkeypatch.setattr(request_timing, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    app = FastAPI()
    app.add_middleware(RequestTimingMiddleware)
    app.include_router(internal_devices.router)
    with TestClient(app) as client:
        response = client.post(path, headers={"Authorization": "Bearer process-token"}, json={
            "user_id": "00000000-0000-0000-0000-000000000001", "timeout": caller_deadline, **body,
        })
    assert response.status_code == 200
    lines = [record.getMessage() for record in caplog.records if record.name == request_timing.__name__]
    assert bool(lines) is warns, lines
    if warns:
        assert f"deadline_s={caller_deadline}" in lines[0]
