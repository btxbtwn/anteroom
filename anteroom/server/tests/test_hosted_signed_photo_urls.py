"""Reused Supabase Smart CDN signed URLs for hosted photos and kept thumbnails (#2654)."""
from __future__ import annotations

import io
import json
import threading
from collections import Counter

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image

from anteroom.services import hosted_photos, hosted_storage, service_context
from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from test_service_context import runtime

ALICE = USER_ID
SIGNED_ACCEPT = f'{hosted_photos.SIGNED_URL_CONTENT_TYPE}, image/jpeg, image/*;q=0.8'


def _jpeg(width: int = 200, height: int = 100, color=(200, 40, 40)) -> bytes:
    out = io.BytesIO()
    Image.new('RGB', (width, height), color).save(out, 'JPEG')
    return out.getvalue()


class FakeSignStorage:
    """In-memory Supabase Storage stand-in supporting object CRUD + /object/sign."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: Counter[str] = Counter()
        self.gets: Counter[str] = Counter()
        self.signs: Counter[str] = Counter()
        self.sign_status: int | None = None
        self.sign_error_body: dict | None = None
        self.on_sign = None
        self._seq = 0
        self._lock = threading.Lock()

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        object_prefix = f'/storage/v1/object/{hosted_photos.BUCKET}'
        sign_prefix = f'/storage/v1/object/sign/{hosted_photos.BUCKET}/'
        with self._lock:
            self.calls[request.method] += 1
            bearer = request.headers.get('authorization', '').removeprefix('Bearer ')
            if path.startswith(sign_prefix):
                key = path.removeprefix(sign_prefix)
                callback = self.on_sign
                status_override = self.sign_status
                body_override = self.sign_error_body
            else:
                callback = None
                status_override = None
                body_override = None
        if callback is not None:
            callback(key)
        with self._lock:
            if path.startswith(sign_prefix):
                key = path.removeprefix(sign_prefix)
                self.signs[key] += 1
                if status_override is not None:
                    return httpx.Response(status_override, json=body_override or {'error': 'sign_failed'})
                if bearer and bearer.startswith('token-') and not key.startswith(bearer.removeprefix('token-') + '/'):
                    return httpx.Response(400, json={'statusCode': '404', 'error': 'not_found'})
                if key not in self.objects:
                    return httpx.Response(400, json={'statusCode': '404', 'error': 'not_found', 'message': 'Object not found'})
                self._seq += 1
                return httpx.Response(200, json={'signedURL': f'/object/sign/{hosted_photos.BUCKET}/{key}?token=tok-{self._seq}'})
            if request.method == 'DELETE' and path == object_prefix:
                for name in json.loads(request.content)['prefixes']:
                    self.objects.pop(name, None)
                return httpx.Response(200, json=[])
            key = path.removeprefix(object_prefix + '/')
            if bearer and bearer.startswith('token-') and not key.startswith(bearer.removeprefix('token-') + '/'):
                return httpx.Response(400, json={'error': 'not_found'})
            if request.method == 'POST':
                self.objects[key] = request.content
                return httpx.Response(200, json={'Key': key})
            if key not in self.objects:
                return httpx.Response(404, json={'error': 'not_found'})
            if request.method == 'HEAD':
                return httpx.Response(200)
            self.gets[key] += 1
            return httpx.Response(200, content=self.objects[key])


@pytest.fixture
def fake_storage(monkeypatch) -> FakeSignStorage:
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    monkeypatch.setenv('SUPABASE_PUBLISHABLE_KEY', 'publishable-key')
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'server-secret-key')
    storage = FakeSignStorage()
    monkeypatch.setattr(hosted_photos, '_storage', httpx.Client(transport=httpx.MockTransport(storage.handle)))
    return storage


def _key(owner: str = ALICE, draft: str = 'draft_1', hex_char: str = 'a') -> str:
    return f'{owner}/{draft}/{hex_char * 32}.jpg'


def test_signed_url_is_reused_within_window_and_refreshed_near_expiry(fake_storage, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(hosted_photos.time, 'monotonic', lambda: clock[0])
    hosted_photos.reset_signed_url_cache(ttl_seconds=3600, min_remaining_seconds=900)
    key = _key()
    fake_storage.objects[key] = _jpeg()

    first_url, first_ttl = hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    assert first_url.startswith(f'https://project.supabase.co/storage/v1/object/sign/anteroom-photos/{key}?token=')
    assert first_ttl == 3600
    assert fake_storage.signs[key] == 1

    # 44 minutes later (16 min remaining >= 15 min threshold): exact same URL reused.
    clock[0] += 44 * 60
    second_url, second_ttl = hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    assert second_url == first_url
    assert second_ttl == 16 * 60
    assert fake_storage.signs[key] == 1

    # 2 minutes later (14 min remaining < 15 min threshold): refreshed with a new token.
    clock[0] += 2 * 60
    refreshed_url, refreshed_ttl = hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    assert refreshed_url != first_url
    assert refreshed_ttl == 3600
    assert fake_storage.signs[key] == 2


def test_signed_url_cache_respects_owner_boundary_and_malformed_keys(fake_storage):
    key = _key(owner=ALICE)
    fake_storage.objects[key] = _jpeg()
    url, _ = hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    assert url

    # Bob cannot read Alice's cached URL or trigger a Storage call for Alice's key.
    with pytest.raises(HTTPException) as exc:
        hosted_photos.signed_url(key, f'token-{BOB}', owner=BOB)
    assert exc.value.status_code == 404
    assert fake_storage.signs[key] == 1

    for bad in (
        f'{ALICE}/../{"a" * 32}.jpg',
        f'{ALICE}/draft_1/not-hex.jpg',
        f'{ALICE}/draft_1/{"a" * 32}.t160.jpg',
        f'{ALICE}/draft_1/{"a" * 32}.video',
    ):
        with pytest.raises(HTTPException) as bad_exc:
            hosted_photos.signed_url(bad, f'token-{ALICE}', owner=ALICE)
        assert bad_exc.value.status_code == 404


def test_signed_url_cache_evicts_lru_entries_when_bounded(fake_storage):
    hosted_photos.reset_signed_url_cache(max_entries=2)
    keys = [_key(hex_char=ch) for ch in ('a', 'b', 'c')]
    for key in keys:
        fake_storage.objects[key] = _jpeg()

    hosted_photos.signed_url(keys[0], f'token-{ALICE}', owner=ALICE)
    hosted_photos.signed_url(keys[1], f'token-{ALICE}', owner=ALICE)
    # Touch keys[0] so keys[1] becomes the least recently used.
    hosted_photos.signed_url(keys[0], f'token-{ALICE}', owner=ALICE)
    hosted_photos.signed_url(keys[2], f'token-{ALICE}', owner=ALICE)

    cache = hosted_photos.signed_url_cache()
    assert cache.has(ALICE, keys[0])
    assert not cache.has(ALICE, keys[1])
    assert cache.has(ALICE, keys[2])


def test_concurrent_sign_requests_share_one_storage_call_and_url(fake_storage):
    key = _key()
    fake_storage.objects[key] = _jpeg()
    entered = threading.Event()
    release = threading.Event()

    def pause_on_sign(_signed_key: str) -> None:
        entered.set()
        release.wait(5)

    fake_storage.on_sign = pause_on_sign
    results: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            url, _ = hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
            results.append(url)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    assert entered.wait(5)
    release.set()
    for thread in threads:
        thread.join(5)

    assert not errors
    assert len(results) == 6
    assert len(set(results)) == 1
    assert fake_storage.signs[key] == 1


def test_delete_evicts_photo_and_rendition_signed_urls_including_inflight_race(fake_storage):
    key = _key()
    thumb = hosted_photos.rendition_key(key, 96)
    fake_storage.objects[key] = _jpeg()
    fake_storage.objects[thumb] = _jpeg(96, 48)

    hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    hosted_photos.signed_url(thumb, f'token-{ALICE}', owner=ALICE)
    assert hosted_photos.signed_url_cache().has(ALICE, key)
    assert hosted_photos.signed_url_cache().has(ALICE, thumb)

    # Foreground storage_call DELETE drops photo + kept renditions.
    hosted_photos.storage_call('DELETE', key, f'token-{ALICE}')
    assert not hosted_photos.signed_url_cache().has(ALICE, key)
    assert not hosted_photos.signed_url_cache().has(ALICE, thumb)

    # Background photo_call DELETE drops photo + kept renditions.
    fake_storage.objects[key] = _jpeg()
    fake_storage.objects[thumb] = _jpeg(96, 48)
    hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    hosted_photos.signed_url(thumb, f'token-{ALICE}', owner=ALICE)
    with service_context.use(runtime(ALICE)):
        hosted_storage.photo_call('DELETE', key)
    assert not hosted_photos.signed_url_cache().has(ALICE, key)
    assert not hosted_photos.signed_url_cache().has(ALICE, thumb)

    # Bulk remove_objects drops photo + kept renditions.
    fake_storage.objects[key] = _jpeg()
    fake_storage.objects[thumb] = _jpeg(96, 48)
    hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    hosted_photos.signed_url(thumb, f'token-{ALICE}', owner=ALICE)
    hosted_photos.remove_objects([key], f'token-{ALICE}')
    assert not hosted_photos.signed_url_cache().has(ALICE, key)
    assert not hosted_photos.signed_url_cache().has(ALICE, thumb)

    # Account deletion drop_seller clears Alice's entries without dropping Bob's.
    bob_key = _key(owner=BOB)
    fake_storage.objects[key] = _jpeg()
    fake_storage.objects[bob_key] = _jpeg()
    hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE)
    hosted_photos.signed_url(bob_key, f'token-{BOB}', owner=BOB)
    hosted_photos.signed_url_cache().drop_seller(ALICE)
    assert not hosted_photos.signed_url_cache().has(ALICE, key)
    assert hosted_photos.signed_url_cache().has(BOB, bob_key)

    # An in-flight sign that raced with a concurrent drop must not re-cache the deleted key.
    entered = threading.Event()
    release = threading.Event()

    def race_sign(_signed_key: str) -> None:
        entered.set()
        release.wait(5)

    fake_storage.on_sign = race_sign
    thread = threading.Thread(target=lambda: hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE))
    thread.start()
    assert entered.wait(5)
    hosted_photos.signed_url_cache().drop([key])
    release.set()
    thread.join(5)
    assert not hosted_photos.signed_url_cache().has(ALICE, key)

    # Same generation fence for concurrent account deletion (drop_seller).
    entered.clear()
    release.clear()
    thread = threading.Thread(target=lambda: hosted_photos.signed_url(key, f'token-{ALICE}', owner=ALICE))
    thread.start()
    assert entered.wait(5)
    hosted_photos.signed_url_cache().drop_seller(ALICE)
    release.set()
    thread.join(5)
    assert not hosted_photos.signed_url_cache().has(ALICE, key)
    fake_storage.on_sign = None


def test_hosted_photo_and_thumbnail_routes_issue_reused_signed_urls_and_fallback(
    cloud, signing_keys, fake_storage, monkeypatch,  # noqa: F811
):
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    alice_signed = {**alice, 'Accept': SIGNED_ACCEPT}
    bob_signed = {**bob, 'Accept': SIGNED_ACCEPT}

    identity = client.post('/api/conversations', headers=alice, json={'title': 'Signed CDN coat'}).json()['id']
    uploaded = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=_jpeg(400, 200))
    assert uploaded.status_code == 201, uploaded.text
    photo = uploaded.json()
    photo_id = photo['id']
    photo_url = photo['url']
    stored_key = next(iter(fake_storage.objects))

    # Full-size photo with signed-URL negotiation returns a reused signed URL without downloading bytes through Fly.
    first = client.get(photo_url, headers=alice_signed)
    assert first.status_code == 200, first.text
    assert first.headers['content-type'].startswith(hosted_photos.SIGNED_URL_CONTENT_TYPE)
    assert first.headers['cache-control'] == 'no-store'
    body = first.json()
    assert body['url'].startswith(f'https://project.supabase.co/storage/v1/object/sign/anteroom-photos/{stored_key}?token=')
    assert body['expires_in'] > 0
    assert fake_storage.gets[stored_key] == 0
    assert fake_storage.signs[stored_key] == 1

    # Second call (and /api/photos/{id}) reuses the exact same signed URL with zero additional Storage calls.
    second = client.get(photo_url, headers=alice_signed)
    by_id = client.get(f'/api/photos/{photo_id}', headers=alice_signed)
    assert second.json()['url'] == body['url']
    assert by_id.json()['url'] == body['url']
    assert fake_storage.signs[stored_key] == 1
    assert fake_storage.gets[stored_key] == 0

    # Bob is always denied (404), even with Alice's photo warmed in the cache.
    assert client.get(photo_url, headers=bob_signed).status_code == 404
    assert client.get(f'/api/photos/{photo_id}', headers=bob_signed).status_code == 404
    assert client.get(f'/api/photos/{photo_id}/thumb?size=96', headers=bob_signed).status_code == 404

    # Installed older clients (without Accept negotiation) still receive direct bytes and immutable private headers.
    legacy = client.get(photo_url, headers=alice)
    assert legacy.status_code == 200
    assert legacy.headers['content-type'] == 'image/jpeg'
    assert legacy.headers['cache-control'] == 'private, max-age=31536000, immutable'
    assert legacy.headers.get('vary') == 'Authorization'

    # Upload pre-generated the kept thumbnail (.t96.jpg, #2710), so the very first signed request hits immediately.
    thumb_key = hosted_photos.rendition_key(stored_key, 96)
    assert thumb_key in fake_storage.objects
    pregen_thumb = client.get(f'/api/photos/{photo_id}/thumb?size=96', headers=alice_signed)
    assert pregen_thumb.status_code == 200
    assert pregen_thumb.headers['content-type'].startswith(hosted_photos.SIGNED_URL_CONTENT_TYPE)
    assert pregen_thumb.json()['url'].startswith(
        f'https://project.supabase.co/storage/v1/object/sign/anteroom-photos/{thumb_key}?token='
    )
    assert fake_storage.gets[thumb_key] == 0

    # Legacy photo whose rendition (.t96.jpg) is not yet in Storage: first call generates + uploads it and returns JPEG bytes.
    fake_storage.objects.pop(thumb_key, None)
    hosted_photos._thumbs.clear()
    hosted_photos.reset_signed_url_cache()
    from anteroom.services import hosted_photo_cache
    hosted_photo_cache.cache().drop([thumb_key])
    first_thumb = client.get(f'/api/photos/{photo_id}/thumb?size=96', headers=alice_signed)
    assert first_thumb.status_code == 200
    assert first_thumb.headers['content-type'] == 'image/jpeg'
    assert first_thumb.headers['cache-control'] == 'no-store'
    assert thumb_key in fake_storage.objects

    # Subsequent call (even after a deploy empties _thumbs!) serves a reused signed URL without downloading bytes.
    hosted_photos._thumbs.clear()
    fake_storage.gets.clear()
    signed_thumb = client.get(f'/api/photos/{photo_id}/thumb?size=96', headers=alice_signed)
    assert signed_thumb.status_code == 200
    assert signed_thumb.headers['content-type'].startswith(hosted_photos.SIGNED_URL_CONTENT_TYPE)
    assert signed_thumb.json()['url'].startswith(
        f'https://project.supabase.co/storage/v1/object/sign/anteroom-photos/{thumb_key}?token='
    )
    assert fake_storage.gets[thumb_key] == 0
    signed_thumb_again = client.get(f'/api/photos/{photo_id}/thumb?size=96', headers=alice_signed)
    assert signed_thumb_again.json()['url'] == signed_thumb.json()['url']

    # Non-kept thumbnail size (160) skips signing and returns JPEG bytes directly.
    non_kept = client.get(f'/api/photos/{photo_id}/thumb?size=160', headers=alice_signed)
    assert non_kept.status_code == 200
    assert non_kept.headers['content-type'] == 'image/jpeg'

    # If Storage sign fails (503) on a cache miss, the route gracefully falls back to proxying bytes.
    hosted_photos.reset_signed_url_cache()
    fake_storage.sign_status = 503
    fallback = client.get(photo_url, headers=alice_signed)
    assert fallback.status_code == 200
    assert fallback.headers['content-type'] == 'image/jpeg'
    assert fallback.headers['cache-control'] == 'no-store'
    fake_storage.sign_status = None

    # Deleting the photo evicts both photo and thumbnail signed URLs, and rendition cleanup alone
    # (_delete_renditions, used when upload pre-generation races a replace) drops rendition signed URLs
    # without deleting the parent source object.
    assert client.get(photo_url, headers=alice_signed).status_code == 200
    assert client.get(f'/api/photos/{photo_id}/thumb?size=96', headers=alice_signed).status_code == 200
    assert hosted_photos.signed_url_cache().has(ALICE, stored_key)
    assert hosted_photos.signed_url_cache().has(ALICE, thumb_key)
    hosted_photos._delete_renditions(stored_key, alice['Authorization'].partition(' ')[2])
    assert stored_key in fake_storage.objects
    assert hosted_photos.signed_url_cache().has(ALICE, stored_key)
    assert not hosted_photos.signed_url_cache().has(ALICE, thumb_key)
    assert thumb_key not in fake_storage.objects
    # Re-warm thumb and verify full photo delete evicts both photo and rendition signed URLs.
    fake_storage.objects[thumb_key] = _jpeg(96, 48)
    assert client.get(f'/api/photos/{photo_id}/thumb?size=96', headers=alice_signed).status_code == 200
    assert hosted_photos.signed_url_cache().has(ALICE, thumb_key)
    assert client.delete(f'/api/conversations/{identity}/photos/{photo_id}', headers=alice).status_code == 200
    assert not hosted_photos.signed_url_cache().has(ALICE, stored_key)
    assert not hosted_photos.signed_url_cache().has(ALICE, thumb_key)


def test_signed_photo_routes_release_db_connection_before_signing(cloud, signing_keys, fake_storage):  # noqa: F811
    from sqlalchemy import event

    client, engine = cloud
    alice = headers(signing_keys)
    alice_signed = {**alice, 'Accept': SIGNED_ACCEPT}
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Pool check'}).json()['id']
    photo = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=_jpeg()).json()

    active_connections: set[int] = set()
    checked_during_sign: list[int] = []

    def on_checkout(dbapi_conn, *_args):
        active_connections.add(id(dbapi_conn))

    def on_checkin(dbapi_conn, *_args):
        active_connections.discard(id(dbapi_conn))

    fake_storage.on_sign = lambda _key: checked_during_sign.append(len(active_connections))
    event.listen(engine, 'checkout', on_checkout)
    event.listen(engine, 'checkin', on_checkin)
    try:
        res = client.get(photo['url'], headers=alice_signed)
    finally:
        event.remove(engine, 'checkout', on_checkout)
        event.remove(engine, 'checkin', on_checkin)
    assert res.status_code == 200
    assert checked_during_sign == [0], 'Database connection must be released before Storage sign I/O'


def test_local_sandbox_storage_signs_and_serves_photos_without_auth(monkeypatch):
    """Hosted sandbox LocalSupabase signs and serves photos end to end through hosted_photos.signed_url."""
    from fastapi.testclient import TestClient

    from anteroom.hosted_sandbox import ACCOUNTS, LocalSupabase

    local = LocalSupabase()
    token = local.session('alice@sandbox.test')['access_token']
    owner = ACCOUNTS['alice@sandbox.test']
    key = _key(owner=owner)
    jpeg = _jpeg(120, 80)
    local.objects[key] = jpeg
    local.types[key] = 'image/jpeg'

    test_client = TestClient(local.app)

    def dispatch(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix('/local')
        if request.url.query:
            path += '?' + request.url.query.decode()
        resp = test_client.request(request.method, path, headers=dict(request.headers), content=request.content)
        return httpx.Response(resp.status_code, content=resp.content, headers=dict(resp.headers))

    monkeypatch.setenv('SUPABASE_URL', 'http://127.0.0.1:4320/local')
    monkeypatch.setenv('SUPABASE_PUBLISHABLE_KEY', 'sandbox-public')
    monkeypatch.setattr(hosted_photos, '_storage', httpx.Client(transport=httpx.MockTransport(dispatch)))

    url, expires_in = hosted_photos.signed_url(key, token, owner=owner)
    assert url.startswith(f'http://127.0.0.1:4320/local/storage/v1/object/sign/anteroom-photos/{key}?token=')
    assert expires_in > 0

    # Reading the signed URL needs no Authorization header and carries CORS headers.
    signed_path = url.removeprefix('http://127.0.0.1:4320/local')
    fetched = test_client.get(signed_path)
    assert fetched.status_code == 200
    assert fetched.content == jpeg
    assert fetched.headers.get('access-control-allow-origin') == '*'
