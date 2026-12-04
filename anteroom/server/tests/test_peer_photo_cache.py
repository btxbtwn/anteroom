"""Peer 6PN photo-cache endpoint and worker fallback (#2712)."""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image

from anteroom.hosted import create_app, http_log
from anteroom.services import hosted_photo_cache, hosted_photos, hosted_storage, service_context
from test_service_context import runtime

ALICE = 'a7a5ee16-9850-49ba-b5bd-83b8be54df46'
BOB = '0b6f1d4e-77a1-4c55-9a51-1df3e2b0c9aa'


def _jpeg(color=(180, 50, 50)) -> bytes:
    out = io.BytesIO()
    Image.new('RGB', (64, 48), color).save(out, 'JPEG')
    return out.getvalue()


def _key(owner=ALICE, draft='draft_1', tag='a') -> str:
    return f'{owner}/{draft}/{hashlib.md5(f"{owner}:{draft}:{tag}".encode()).hexdigest()}.jpg'


def _get_internal(app, path: str, headers: dict[str, str]) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:8080') as client:
            return await client.get(path, headers=headers)

    return asyncio.run(run())


def test_peer_photo_cache_rejects_public_edge_requests(monkeypatch):
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    key = _key(ALICE)
    hosted_photo_cache.cache().keep(key, _jpeg())
    app = create_app()

    response = _get_internal(app, f'/internal/photo-cache/{key}', {
        'Authorization': 'Bearer process-token',
        'X-Anteroom-Seller-Id': ALICE,
        'Fly-Client-IP': '203.0.113.9',
    })
    assert response.status_code == 404


@pytest.mark.parametrize('configured,presented', [
    ('process-token', None),
    ('process-token', ''),
    ('process-token', 'Bearer wrong-token'),
    ('process-token', 'Basic process-token'),
    (None, 'Bearer process-token'),
])
def test_peer_photo_cache_requires_valid_process_token(monkeypatch, configured, presented):
    if configured is None:
        monkeypatch.delenv('ANTEROOM_PROCESS_TOKEN', raising=False)
    else:
        monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', configured)
    key = _key(ALICE)
    hosted_photo_cache.cache().keep(key, _jpeg())
    app = create_app()

    headers = {'X-Anteroom-Seller-Id': ALICE}
    if presented is not None:
        headers['Authorization'] = presented
    response = _get_internal(app, f'/internal/photo-cache/{key}', headers)
    assert response.status_code == 404


@pytest.mark.parametrize('seller_header,path_suffix', [
    (None, _key(ALICE)),
    ('', _key(ALICE)),
    ('not-a-uuid', _key(ALICE)),
    (BOB, _key(ALICE)),
    (ALICE, f'{ALICE}/../{"a" * 32}.jpg'),
    (ALICE, f'{ALICE}/draft_1/{"a" * 32}.png'),
    (ALICE, f'{ALICE}/draft_1/{"a" * 32}.jpg/extra'),
])
def test_peer_photo_cache_enforces_seller_ownership_and_key_format(monkeypatch, seller_header, path_suffix):
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    hosted_photo_cache.cache().keep(_key(ALICE), _jpeg())
    app = create_app()

    headers = {'Authorization': 'Bearer process-token'}
    if seller_header is not None:
        headers['X-Anteroom-Seller-Id'] = seller_header
    response = _get_internal(app, f'/internal/photo-cache/{path_suffix}', headers)
    assert response.status_code == 404


def test_peer_photo_cache_miss_returns_404_without_touching_supabase_or_warning(monkeypatch):
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    storage_request = Mock(side_effect=AssertionError('Peer photo cache must never call Supabase Storage'))
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)
    app = create_app()

    warnings: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                warnings.append(record.getMessage())

    handler = Capture()
    http_log.addHandler(handler)
    try:
        response = _get_internal(app, f'/internal/photo-cache/{_key(ALICE)}', {
            'Authorization': 'Bearer process-token',
            'X-Anteroom-Seller-Id': ALICE,
        })
    finally:
        http_log.removeHandler(handler)

    assert response.status_code == 404
    storage_request.assert_not_called()
    assert warnings == []


def test_peer_photo_cache_hit_serves_cached_bytes_without_touching_supabase(monkeypatch):
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    storage_request = Mock(side_effect=AssertionError('Peer photo cache must never call Supabase Storage'))
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)
    key = _key(ALICE)
    photo_bytes = _jpeg((10, 120, 220))
    hosted_photo_cache.cache().keep(key, photo_bytes)
    app = create_app()

    response = _get_internal(app, f'/internal/photo-cache/{key}', {
        'Authorization': 'Bearer process-token',
        'X-Anteroom-Seller-Id': ALICE,
    })
    assert response.status_code == 200
    assert response.content == photo_bytes
    assert response.headers['content-type'] == 'image/jpeg'
    assert response.headers['cache-control'] == 'no-store'
    storage_request.assert_not_called()


def test_worker_photo_call_hits_peer_over_6pn_caches_locally_and_skips_supabase(monkeypatch, tmp_path):
    monkeypatch.setenv('ANTEROOM_PROCESS_ROLE', 'worker')
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    monkeypatch.setenv('FLY_APP_NAME', 'peaceful-meadowstone-6944')
    monkeypatch.delenv('ANTEROOM_PEER_PHOTO_CACHE_URL', raising=False)
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')

    key = _key(ALICE)
    photo_bytes = _jpeg((30, 180, 90))
    web_cache = hosted_photo_cache.PhotoCache(tmp_path / 'web-cache', hosted_photo_cache.DEFAULT_MAX_BYTES)
    web_cache.keep(key, photo_bytes)
    worker_cache = hosted_photo_cache.configure(tmp_path / 'worker-cache')

    storage_request = Mock(side_effect=AssertionError('Supabase Storage must not be called on peer hit'))
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)

    peer_requests: list[tuple[str, dict[str, str], object]] = []
    app = create_app()

    def peer_handler(request: httpx.Request) -> httpx.Response:
        peer_requests.append((str(request.url), dict(request.headers), request.extensions.get('timeout')))
        # Serve the request from the web Machine's independent disk cache.
        monkeypatch.setattr(hosted_photo_cache, '_cache', web_cache)
        try:
            inner = _get_internal(app, request.url.path, dict(request.headers))
            return httpx.Response(inner.status_code, headers=inner.headers, content=inner.content)
        finally:
            monkeypatch.setattr(hosted_photo_cache, '_cache', worker_cache)

    monkeypatch.setattr(hosted_storage, '_peer_cache', httpx.Client(transport=httpx.MockTransport(peer_handler)))

    with service_context.use(runtime(ALICE)):
        first = hosted_storage.photo_call('GET', key)
        second = hosted_storage.photo_call('GET', key)

    assert first == photo_bytes
    assert second == photo_bytes
    assert len(peer_requests) == 1, 'Second read must hit worker local cache without another peer request'
    url, headers, timeout = peer_requests[0]
    assert url == f'http://app.process.peaceful-meadowstone-6944.internal:8080/internal/photo-cache/{key}'
    assert headers['authorization'] == 'Bearer process-token'
    assert headers['x-anteroom-seller-id'] == ALICE
    assert isinstance(timeout, dict) and timeout.get('read') == hosted_storage.PEER_CACHE_TIMEOUT_S
    assert worker_cache.has(key, ALICE)
    storage_request.assert_not_called()


@pytest.mark.parametrize('peer_outcome', [
    httpx.Response(404, json={'detail': 'Not found'}),
    httpx.Response(503, text='overloaded'),
    httpx.Response(302, headers={'Location': 'https://attacker.example.com/steal'}),
    httpx.Response(200, content=b''),
    httpx.ReadTimeout('peer timed out'),
    httpx.ConnectError('peer unreachable'),
])
def test_worker_photo_call_falls_back_to_supabase_on_peer_miss_or_error(monkeypatch, peer_outcome):
    monkeypatch.setenv('ANTEROOM_PROCESS_ROLE', 'worker')
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    monkeypatch.setenv('ANTEROOM_PEER_PHOTO_CACHE_URL', 'http://127.0.0.1:8080')
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')

    key = _key(ALICE)
    photo_bytes = _jpeg((90, 90, 210))
    peer_calls: list[str] = []

    def peer_handler(request: httpx.Request) -> httpx.Response:
        peer_calls.append(str(request.url))
        if isinstance(peer_outcome, Exception):
            raise peer_outcome
        return peer_outcome

    storage_request = Mock(return_value=httpx.Response(200, content=photo_bytes))
    monkeypatch.setattr(hosted_storage, '_peer_cache', httpx.Client(transport=httpx.MockTransport(peer_handler)))
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)

    with service_context.use(runtime(ALICE)):
        result = hosted_storage.photo_call('GET', key)

    assert result == photo_bytes
    assert peer_calls == [f'http://127.0.0.1:8080/internal/photo-cache/{key}']
    assert storage_request.call_count == 1
    assert hosted_photo_cache.cache().has(key, ALICE)


def _worker_with_peer(monkeypatch):
    monkeypatch.setenv('ANTEROOM_PROCESS_ROLE', 'worker')
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    monkeypatch.setenv('ANTEROOM_PEER_PHOTO_CACHE_URL', 'http://127.0.0.1:8080')
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    clock = [100.0]
    monkeypatch.setattr(hosted_storage, 'monotonic', lambda: clock[0])
    return clock


def test_worker_photo_call_charges_peer_time_to_storage_deadline(monkeypatch):
    clock = _worker_with_peer(monkeypatch)
    photo_bytes = _jpeg((70, 20, 200))

    def slow_peer(request: httpx.Request) -> httpx.Response:
        clock[0] += 1.5
        return httpx.Response(404)

    storage_request = Mock(return_value=httpx.Response(200, content=photo_bytes))
    monkeypatch.setattr(hosted_storage, '_peer_cache', httpx.Client(transport=httpx.MockTransport(slow_peer)))
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)

    with service_context.use(runtime(ALICE)):
        assert hosted_storage.photo_call('GET', _key(ALICE), timeout=10) == photo_bytes

    assert storage_request.call_args.kwargs['timeout'] == pytest.approx(8.5)


def test_worker_photo_call_stops_when_peer_spent_the_whole_deadline(monkeypatch):
    clock = _worker_with_peer(monkeypatch)

    def stalled_peer(request: httpx.Request) -> httpx.Response:
        clock[0] += 3.0
        raise httpx.ReadTimeout('peer timed out')

    storage_request = Mock(side_effect=AssertionError('No budget left for Storage'))
    monkeypatch.setattr(hosted_storage, '_peer_cache', httpx.Client(transport=httpx.MockTransport(stalled_peer)))
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)

    with service_context.use(runtime(ALICE)), pytest.raises(HTTPException) as raised:
        hosted_storage.photo_call('GET', _key(ALICE), timeout=2)

    assert raised.value.status_code == 503
    storage_request.assert_not_called()


@pytest.mark.parametrize('role', ['web', 'all', ''])
def test_non_worker_roles_never_call_peer_photo_cache(monkeypatch, role):
    if role:
        monkeypatch.setenv('ANTEROOM_PROCESS_ROLE', role)
    else:
        monkeypatch.delenv('ANTEROOM_PROCESS_ROLE', raising=False)
    monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', 'process-token')
    monkeypatch.setenv('FLY_APP_NAME', 'peaceful-meadowstone-6944')
    monkeypatch.setenv('ANTEROOM_PEER_PHOTO_CACHE_URL', 'http://127.0.0.1:8080')
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')

    key = _key(ALICE)
    photo_bytes = _jpeg((150, 60, 150))
    peer_get = Mock(side_effect=AssertionError('Non-worker must never call peer photo cache'))
    storage_request = Mock(return_value=httpx.Response(200, content=photo_bytes))
    monkeypatch.setattr(hosted_storage._peer_cache, 'get', peer_get)
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)

    with service_context.use(runtime(ALICE)):
        assert hosted_storage.photo_call('GET', key) == photo_bytes

    peer_get.assert_not_called()
    assert storage_request.call_count == 1


@pytest.mark.parametrize('token,override,fly_app', [
    (None, 'http://127.0.0.1:8080', 'peaceful-meadowstone-6944'),
    ('process-token', None, None),
    ('process-token', 'https://attacker.example.com', None),
])
def test_peer_cache_skips_when_unconfigured_or_non_private_url(monkeypatch, token, override, fly_app):
    monkeypatch.setenv('ANTEROOM_PROCESS_ROLE', 'worker')
    if token is None:
        monkeypatch.delenv('ANTEROOM_PROCESS_TOKEN', raising=False)
    else:
        monkeypatch.setenv('ANTEROOM_PROCESS_TOKEN', token)
    if override is None:
        monkeypatch.delenv('ANTEROOM_PEER_PHOTO_CACHE_URL', raising=False)
    else:
        monkeypatch.setenv('ANTEROOM_PEER_PHOTO_CACHE_URL', override)
    if fly_app is None:
        monkeypatch.delenv('FLY_APP_NAME', raising=False)
    else:
        monkeypatch.setenv('FLY_APP_NAME', fly_app)
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')

    key = _key(ALICE)
    photo_bytes = _jpeg((40, 40, 40))
    peer_get = Mock(side_effect=AssertionError('Peer cache must not be called'))
    storage_request = Mock(return_value=httpx.Response(200, content=photo_bytes))
    monkeypatch.setattr(hosted_storage._peer_cache, 'get', peer_get)
    monkeypatch.setattr(hosted_photos._storage, 'request', storage_request)

    with service_context.use(runtime(ALICE)):
        assert hosted_storage.photo_call('GET', key) == photo_bytes

    peer_get.assert_not_called()
    assert storage_request.call_count == 1
