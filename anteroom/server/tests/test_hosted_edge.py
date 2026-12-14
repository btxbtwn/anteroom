import asyncio
import logging
import re
import uuid

import httpx

from test_seller_sessions import PROJECT_URL, jwks, session_token, signing_keys  # noqa: F401
from anteroom.hosted import access_log, create_app, http_log
from anteroom.services.mac_inference import relay_for
from anteroom.services.seller_sessions import SessionVerifier

# Explicit, shrink-reviewed allowlist of hosted routes intentionally accessible
# without a Supabase session JWT. Every other non-/internal/ route must return 401.
FROZEN_PUBLIC_HOSTED_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/.well-known/google-connected-apps"),
    ("GET", "/.well-known/oauth-protected-resource"),
    ("GET", "/.well-known/oauth-protected-resource/api/mcp"),
    ("GET", "/api/auth-config"),
    ("GET", "/api/bridge-config"),
    ("GET", "/api/email-alerts/unsubscribe/{token}"),
    ("POST", "/api/email-alerts/unsubscribe/{token}"),
    ("GET", "/api/health"),
    ("GET", "/api/ready"),
    ("POST", "/api/cloud-sessions/{marketplace}/upload"),
})


def _flatten_routes(routes, prefix: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for route in routes:
        if hasattr(route, "original_router"):
            include_ctx = getattr(route, "include_context", None)
            sub_prefix = prefix + (getattr(include_ctx, "prefix", "") or "")
            found.extend(_flatten_routes(route.original_router.routes, sub_prefix))
        elif hasattr(route, "path"):
            methods = sorted((getattr(route, "methods", set()) or set()) - {"HEAD", "OPTIONS"})
            for method in methods:
                found.append((method, prefix + route.path))
    return found


def _sample_path(template: str) -> str:
    return re.sub(r"\{[^}]+\}", "sample-id", template)


def _post_invoke(app, owner, extra_headers):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://internal') as client:
            return await client.post('/internal/mac-inference/invoke', headers={
                'Authorization': 'Bearer process-token', **extra_headers,
            }, json={'user_id': owner, 'provider': 'chatgpt', 'operation': 'quick_chat', 'args': [1], 'kwargs': {}})
    return asyncio.run(run())


def test_internal_routes_refuse_requests_from_the_public_edge(monkeypatch):
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    owner = str(uuid.uuid4())
    relay = relay_for(owner)
    relay.poll('a' * 32, {'chatgpt': {'vision_model': 'v', 'listing_model': 'l'}}, timeout=0)
    # Fly's proxy adds Fly-Client-IP; even the right token does not get through.
    refused = _post_invoke(create_app(), owner, {'Fly-Client-IP': '203.0.113.9'})
    assert refused.status_code == 404
    assert relay.poll('a' * 32, {'chatgpt': {'vision_model': 'v', 'listing_model': 'l'}}, timeout=0) is None


def test_internal_routes_still_answer_on_the_private_network(monkeypatch):
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    owner = str(uuid.uuid4())
    # No Mac is polling, so the call reaches the route and reports it unavailable.
    monkeypatch.setattr('anteroom.services.mac_inference.MacInference.call',
                        lambda *args, **kwargs: asyncio.sleep(0, ({'answer': 7}, 'mac-listing')))
    allowed = _post_invoke(create_app(), owner, {})
    assert allowed.status_code == 200
    assert allowed.json() == {'ok': True, 'result': {'answer': 7}, 'model': 'mac-listing'}


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def test_access_log_names_the_route_but_never_the_url_query_or_headers(jwks, signing_keys, request):  # noqa: F811
    # As in a fresh process: a handler attached before the first request must
    # still receive the INFO lines, whichever tests ran earlier.
    request.addfinalizer(lambda level=access_log.level: access_log.setLevel(level))
    access_log.setLevel(logging.NOTSET)
    app = create_app()
    app.state.session_verifier = SessionVerifier(PROJECT_URL)
    lines = Lines()
    access_log.addHandler(lines)
    draft = str(uuid.uuid4())
    token = session_token(signing_keys)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://hosted') as client:
            await client.get('/api/health?code=one-time-secret')
            await client.get(f'/api/conversations/{draft}/screen?code=one-time-secret',
                             headers={'Authorization': 'Bearer ' + token})
            await client.get('/api/drafts?code=one-time-secret')
    try:
        asyncio.run(run())
    finally:
        access_log.removeHandler(lines)
    assert lines.lines[0].startswith('GET /api/health 200 ')
    assert lines.lines[0].endswith('ms')
    assert lines.lines[1].startswith('GET /api/conversations/{identity}/screen ')
    assert lines.lines[2].startswith('GET - 401 ')
    logged = '\n'.join(lines.lines)
    for private in ('one-time-secret', 'code=', draft, token, 'Bearer'):
        assert private not in logged


def test_every_hosted_route_requires_auth_unless_frozen_public():
    """Exhaustive sweep over hosted.create_app().routes: every route returns 401 without auth
    unless explicitly listed in FROZEN_PUBLIC_HOSTED_ROUTES (or /internal/* which is blocked on edge)."""
    app = create_app()
    app.state.session_verifier = SessionVerifier(PROJECT_URL)
    routes = _flatten_routes(app.routes)
    assert len(routes) > 200, f"Expected full hosted route table, only saw {len(routes)}"

    async def sweep():
        unexpected_public: list[tuple[str, str, int]] = []
        edge_internal_leaks: list[tuple[str, str, int]] = []
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hosted") as client:
            for method, template in routes:
                target = _sample_path(template)
                if template.startswith("/internal/"):
                    edge_resp = await client.request(method, target, headers={"Fly-Client-IP": "203.0.113.9"})
                    if edge_resp.status_code != 404:
                        edge_internal_leaks.append((method, template, edge_resp.status_code))
                    continue
                if (method, template) in FROZEN_PUBLIC_HOSTED_ROUTES:
                    continue
                resp = await client.request(method, target)
                if resp.status_code != 401:
                    unexpected_public.append((method, template, resp.status_code))
        return unexpected_public, edge_internal_leaks

    unexpected_public, edge_internal_leaks = asyncio.run(sweep())
    assert not unexpected_public, (
        "Hosted routes answered without authentication outside FROZEN_PUBLIC_HOSTED_ROUTES: "
        f"{unexpected_public}"
    )
    assert not edge_internal_leaks, (
        "Internal routes were reachable from the public edge (Fly-Client-IP): "
        f"{edge_internal_leaks}"
    )


def test_unsubscribe_token_is_scrubbed_from_access_log_and_stderr(capsys, request):
    """GET and POST /api/email-alerts/unsubscribe/<token> must never log the raw token."""
    request.addfinalizer(lambda level=access_log.level: access_log.setLevel(level))
    access_log.setLevel(logging.NOTSET)
    app = create_app()
    app.state.session_verifier = SessionVerifier(PROJECT_URL)
    access_lines = Lines()
    http_lines = Lines()
    access_log.addHandler(access_lines)
    http_log.addHandler(http_lines)
    sentinel = "unsub-sentinel-secret-9f4e2a1c"

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://hosted") as client:
            get_resp = await client.get(f"/api/email-alerts/unsubscribe/{sentinel}")
            post_resp = await client.post(f"/api/email-alerts/unsubscribe/{sentinel}")
            return get_resp.status_code, post_resp.status_code

    try:
        get_status, post_status = asyncio.run(run())
    finally:
        access_log.removeHandler(access_lines)
        http_log.removeHandler(http_lines)

    assert get_status in {200, 400, 404}
    assert post_status in {200, 400, 404}
    captured = capsys.readouterr()
    combined = "\n".join(access_lines.lines + http_lines.lines + [captured.out, captured.err])
    assert sentinel not in combined, f"Unsubscribe sentinel leaked into logs/stderr: {combined!r}"
    assert any("GET /api/email-alerts/unsubscribe/{token} " in line for line in access_lines.lines)
    assert any("POST /api/email-alerts/unsubscribe/{token} " in line for line in access_lines.lines)


def test_google_connected_apps_verification_route(monkeypatch):
    """/.well-known/google-connected-apps serves the configured JSON challenge without auth."""
    app = create_app()
    app.state.session_verifier = SessionVerifier(PROJECT_URL)

    async def get_challenge():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://hosted") as client:
            return await client.get("/.well-known/google-connected-apps")

    monkeypatch.delenv("ANTEROOM_GOOGLE_CONNECTED_APPS_VERIFICATION", raising=False)
    assert asyncio.run(get_challenge()).status_code == 404

    monkeypatch.setenv("ANTEROOM_GOOGLE_CONNECTED_APPS_VERIFICATION", "not-json")
    assert asyncio.run(get_challenge()).status_code == 404

    monkeypatch.setenv("ANTEROOM_GOOGLE_CONNECTED_APPS_VERIFICATION", '["not-an-object"]')
    assert asyncio.run(get_challenge()).status_code == 404

    challenge = '{"verification_token": "google-site-challenge-123"}'
    monkeypatch.setenv("ANTEROOM_GOOGLE_CONNECTED_APPS_VERIFICATION", challenge)
    resp = asyncio.run(get_challenge())
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"verification_token": "google-site-challenge-123"}
