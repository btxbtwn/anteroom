"""Each hosted process downloads a stored photo from Supabase Storage at most once (#2389).

Storage is faked at the HTTP client every Storage call shares, so these count
the real requests the seller-token path (``storage_call``) and the server-key
path (``photo_call``) send, through a fresh ``HostedPhotoStore`` for every
request or worker task, as production builds them.
"""
from __future__ import annotations

import dataclasses
import hashlib
import io
import threading
from collections import Counter
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image

from anteroom.services import approved_photos, hosted_photo_cache, hosted_photos, hosted_storage, service_context
from anteroom.services.hosted_context import HostedPhotoStore
from test_service_context import runtime

ALICE = 'a7a5ee16-9850-49ba-b5bd-83b8be54df46'
BOB = '0b6f1d4e-77a1-4c55-9a51-1df3e2b0c9aa'


def _jpeg(color=(200, 40, 40)) -> bytes:
    out = io.BytesIO()
    Image.new('RGB', (64, 48), color).save(out, 'JPEG')
    return out.getvalue()


class FakeStorage:
    """A bucket behind the shared Storage client, counting requests by method."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.calls: Counter = Counter()
        self.gets: Counter = Counter()
        self._lock = threading.Lock()

    def handle(self, request: httpx.Request) -> httpx.Response:
        prefix = '/storage/v1/object/anteroom-photos'
        with self._lock:
            self.calls[request.method] += 1
            if request.method == 'DELETE':
                import json
                for name in json.loads(request.content)['prefixes']:
                    self.objects.pop(name, None)
                return httpx.Response(200, json=[])
            key = request.url.path.removeprefix(prefix + '/')
            # Storage's row security: a seller token reads only its own folder.
            bearer = request.headers.get('authorization', '').removeprefix('Bearer ')
            if bearer and not key.startswith(bearer.removeprefix('token-') + '/'):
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
def storage(monkeypatch):
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    monkeypatch.setenv('SUPABASE_PUBLISHABLE_KEY', 'publishable')
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    fake = FakeStorage()
    monkeypatch.setattr(hosted_photos, '_storage', httpx.Client(transport=httpx.MockTransport(fake.handle)))
    return fake


def _request(owner, *, token=True):
    """A fresh execution, as each HTTP request (seller token) or worker task (server key) gets."""
    context = runtime(owner)
    return service_context.use(dataclasses.replace(
        context, photos=HostedPhotoStore(owner, f'token-{owner}' if token else None)))


def _stored(fake, owner=ALICE, draft='draft_1', color=(200, 40, 40)) -> str:
    key = f'{owner}/{draft}/{hashlib.md5(repr((owner, draft, color)).encode()).hexdigest()}.jpg'
    fake.objects[key] = _jpeg(color)
    return key


def test_ten_edit_previews_download_the_photo_once(storage):
    from anteroom.services.photo_edits import PhotoEdits, preview_jpeg
    key = _stored(storage)
    for step in range(10):
        with _request(ALICE):
            preview_jpeg(key, PhotoEdits(rotate=90 if step % 2 else 0), crop=True)
    assert storage.gets[key] == 1


def test_three_marketplace_publish_with_a_cloud_step_downloads_each_photo_once(storage):
    from anteroom.services.cloud_marketplace import _load_approved_photos
    keys = [_stored(storage, color=(index * 40, 10, 10)) for index in range(3)]
    photos = [SimpleNamespace(id=f'p{index}', stored_filename=key, mime_type='image/jpeg', checksum=None)
              for index, key in enumerate(keys)]
    snapshots = []
    for _marketplace in ('ebay', 'poshmark', 'depop'):
        # Each marketplace's approval copies the photos in its own request.
        with _request(ALICE):
            snapshots.append({approved_photos.KEY: approved_photos.capture(photos)})
    for snapshot in snapshots:
        # The worker task (server key) checks the copies exist and sends them to the cloud step.
        with _request(ALICE, token=False):
            loaded = approved_photos.load(snapshot)
            _load_approved_photos([vars(row) for row in loaded])
    assert {key: storage.gets[key] for key in keys} == {key: 1 for key in keys}
    assert sum(storage.gets.values()) == 3, 'The approved copies were written here; reading them is free'
    assert storage.calls['GET'] == 3


def test_two_generates_of_one_draft_download_each_photo_once(storage):
    keys = [_stored(storage, color=(10, index * 50, 10)) for index in range(4)]
    for _generate in range(2):
        with _request(ALICE):
            paths = service_context.current().photos.local_paths(keys)
            assert [path.read_bytes() for path in paths] == [storage.objects[key] for key in keys]
    # The worker reading the same photos for a measurement or size tag is free too.
    with _request(ALICE, token=False):
        service_context.current().photos.local_paths(keys)
    assert storage.calls['GET'] == 4


def test_existence_check_never_downloads_the_object(storage):
    key = _stored(storage)
    for token in (True, False):
        with _request(ALICE, token=token):
            assert service_context.current().photos.exists(key)
            assert not service_context.current().photos.exists(key.replace(key[-36:-4], 'c' * 32))
    assert storage.calls['GET'] == 0
    assert storage.calls['HEAD'] == 4


def test_a_cached_photo_is_never_served_to_another_seller(storage):
    key = _stored(storage)
    with _request(ALICE):
        assert service_context.current().photos.read(key) == storage.objects[key]
    assert hosted_photo_cache.cache().has(key, ALICE)
    with _request(BOB, token=False), pytest.raises(HTTPException) as error:
        hosted_storage.photo_call('GET', key)
    assert error.value.status_code == 404
    for token in (True, False):
        with _request(BOB, token=token):
            with pytest.raises(HTTPException) as error:
                service_context.current().photos.read(key)
            assert error.value.status_code == 404
            assert not service_context.current().photos.exists(key)
    with pytest.raises(HTTPException) as error:
        hosted_photos.storage_call('GET', key, f'token-{BOB}', owner=BOB)
    assert error.value.status_code == 404
    with pytest.raises(HTTPException) as error:
        hosted_photo_cache.cache().read(key, BOB)
    assert error.value.status_code == 404
    # Bob's own token, without the cache, meets Storage's row security.
    with pytest.raises(HTTPException):
        hosted_photos.storage_call('GET', key, f'token-{BOB}')
    assert storage.gets[key] == 1


def test_delete_drops_the_kept_copy(storage):
    key = _stored(storage)
    with _request(ALICE):
        service_context.current().photos.read(key)
        service_context.current().photos.delete(key)
    assert not hosted_photo_cache.cache().has(key, ALICE)
    with _request(ALICE, token=False), pytest.raises(HTTPException) as error:
        service_context.current().photos.read(key)
    assert error.value.status_code == 404
    # Account deletion's bulk delete drops kept copies too.
    storage.objects[key] = _jpeg()
    with _request(ALICE):
        service_context.current().photos.read(key)
    hosted_photos.remove_objects([key], f'token-{ALICE}')
    assert not hosted_photo_cache.cache().has(key, ALICE)


def test_cache_keeps_to_its_byte_limit_and_evicts_the_oldest(storage, tmp_path):
    keys = [_stored(storage, color=(index * 20, 0, 0)) for index in range(5)]
    size = max(len(storage.objects[key]) for key in keys)
    hosted_photo_cache.configure(tmp_path / 'small', max_bytes=size * 2)
    with _request(ALICE):
        for key in keys[:3]:
            service_context.current().photos.read(key)
    kept = hosted_photo_cache.cache()
    assert kept.size_bytes <= size * 2
    assert sum(path.stat().st_size for path in (tmp_path / 'small').iterdir()) <= size * 2
    assert not kept.has(keys[0], ALICE)
    assert kept.has(keys[2], ALICE)
    with _request(ALICE):
        service_context.current().photos.read(keys[0])
    assert storage.gets[keys[0]] == 2, 'An evicted photo downloads again'
    # A photo larger than the whole cache is served but never kept.
    big = f'{ALICE}/draft_1/{"e" * 32}.jpg'
    storage.objects[big] = b'x' * (size * 3)
    with _request(ALICE):
        assert service_context.current().photos.read(big) == storage.objects[big]
    assert not kept.has(big, ALICE)


def test_a_write_that_fills_the_disk_leaves_no_partial_file(tmp_path, monkeypatch):
    root = tmp_path / 'full'
    kept = hosted_photo_cache.configure(root, max_bytes=10)
    original = hosted_photo_cache.Path.write_bytes

    def short_write(self, data):
        original(self, data[:3])
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(hosted_photo_cache.Path, 'write_bytes', short_write)
    for index in range(5):
        kept.keep(f'{ALICE}/draft_1/{index:032d}.jpg', b'x' * 5)
    assert kept.size_bytes == 0
    assert list(root.iterdir()) == [], 'A failed write must not leave files eviction cannot reclaim'


def test_parallel_readers_share_one_cache_safely(storage):
    keys = [_stored(storage, color=(0, 0, index * 30)) for index in range(6)]
    errors = []

    def read_all():
        try:
            for _round in range(5):
                with _request(ALICE):
                    for key in keys:
                        assert service_context.current().photos.read(key) == storage.objects[key]
        except Exception as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=read_all) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    # Readers that started together may each download once; later rounds never do.
    assert all(storage.gets[key] <= len(threads) for key in keys)
    before = sum(storage.gets.values())
    with _request(ALICE):
        for key in keys:
            service_context.current().photos.read(key)
    assert sum(storage.gets.values()) == before


def test_stored_thumbnail_uses_disk_cache_after_memory_eviction(storage, monkeypatch):
    """Evicting the 64 MB RAM thumbnail LRU must fall back to the 1 GB disk cache, not Supabase Storage (#2710)."""
    monkeypatch.setattr(hosted_photos, '_thumbs', type(hosted_photos._thumbs)())
    monkeypatch.setattr(hosted_photos, '_thumbs_bytes', 0)
    monkeypatch.setattr(hosted_photos, '_building', {})
    key = _stored(storage)
    thumb_key = hosted_photos.rendition_key(key, 96)
    storage.objects[thumb_key] = _jpeg((10, 120, 200))

    first = hosted_photos.thumbnail(key, 'v1', 96, f'token-{ALICE}', owner=ALICE)
    assert storage.gets[thumb_key] == 1
    assert storage.gets[key] == 0

    # Simulate RAM LRU eviction: the 1 GB disk cache must still answer without a second Storage GET.
    hosted_photos._thumbs.clear()
    hosted_photos._thumbs_bytes = 0
    second = hosted_photos.thumbnail(key, 'v1', 96, f'token-{ALICE}', owner=ALICE)
    assert second == first
    assert storage.gets[thumb_key] == 1
    assert storage.gets[key] == 0

    # Another seller can never read Alice's disk-cached thumbnail.
    hosted_photos._thumbs.clear()
    hosted_photos._thumbs_bytes = 0
    with pytest.raises(HTTPException) as error:
        hosted_photos.thumbnail(key, 'v1', 96, f'token-{BOB}', owner=BOB)
    assert error.value.status_code == 404
    assert storage.gets[thumb_key] == 1


def test_a_kept_photo_expires_after_its_maximum_age(storage, tmp_path, monkeypatch):
    """A delete on another Machine never reaches this cache, so no copy outlives a day."""
    now = [1000.0]
    monkeypatch.setattr(hosted_photo_cache.time, 'monotonic', lambda: now[0])
    hosted_photo_cache.configure(tmp_path / 'aged')
    first, second = _stored(storage, color=(1, 2, 3)), _stored(storage, color=(4, 5, 6))
    with _request(ALICE):
        service_context.current().photos.read(first)
    now[0] += hosted_photo_cache.MAX_AGE_SECONDS - 1
    assert hosted_photo_cache.cache().has(first, ALICE)
    now[0] += 1
    assert not hosted_photo_cache.cache().has(first, ALICE)
    with _request(ALICE):
        service_context.current().photos.read(first)
    assert storage.gets[first] == 2, 'An expired photo downloads again'
    # Keeping another photo sweeps expired files from disk, even ones never asked for again.
    now[0] += hosted_photo_cache.MAX_AGE_SECONDS
    with _request(ALICE):
        service_context.current().photos.read(second)
    assert [path.name for path in (tmp_path / 'aged').iterdir()] == [hashlib.sha256(second.encode()).hexdigest()]
    assert hosted_photo_cache.cache().size_bytes == len(storage.objects[second])


def test_an_idle_process_sweeps_expired_photos_off_disk(storage, tmp_path, monkeypatch):
    """No later write is needed: the periodic sweep removes an expired file."""
    now = [5000.0]
    monkeypatch.setattr(hosted_photo_cache.time, 'monotonic', lambda: now[0])
    hosted_photo_cache.configure(tmp_path / 'idle')
    key = _stored(storage)
    with _request(ALICE):
        service_context.current().photos.read(key)
    assert hosted_photo_cache._sweeper is not None and hosted_photo_cache._sweeper.daemon
    now[0] += hosted_photo_cache.MAX_AGE_SECONDS
    hosted_photo_cache.cache().sweep()
    assert list((tmp_path / 'idle').iterdir()) == []
    assert hosted_photo_cache.cache().size_bytes == 0
