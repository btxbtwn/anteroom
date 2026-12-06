"""Requests for the same hosted thumbnail at the same moment make it once (#2426).

Nothing here sleeps or measures time: a full-photo read stops at a gate until
the test has seen the other requests arrive, so a slow machine changes nothing.
"""
import io
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError

from anteroom.services import hosted_photos

REQUESTS = 8
KEY = 'seller/draft/photo.jpg'
WAIT = 10


def _jpeg(color: str = 'navy') -> bytes:
    output = io.BytesIO()
    Image.new('RGB', (1200, 900), color).save(output, 'JPEG', quality=60)
    return output.getvalue()


def _is_thumbnail(key: str) -> bool:
    return '.t' in key.rsplit('/', 1)[-1]


class _Storage:
    """Stands in for Supabase Storage. ``on_full_read`` runs inside each full-photo read."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.stored: dict[str, bytes] = {}
        self.full_photo: bytes | Exception = _jpeg()
        self.refuse_stores = False
        self.on_full_read = lambda: None
        self._lock = threading.Lock()

    def count(self, method: str, key: str) -> int:
        return self.calls.count((method, key))

    def __call__(self, method, key, token, data=None, *, owner=None, timeout=20):
        with self._lock:
            self.calls.append((method, key))
        if method == 'POST':
            if self.refuse_stores:
                raise HTTPException(503, 'Could not upload or load the photo. Please try again.')
            self.stored[key] = data
            return b''
        if key in self.stored:
            return self.stored[key]
        if _is_thumbnail(key):
            raise HTTPException(404, 'Photo not found')
        self.on_full_read()
        if isinstance(self.full_photo, Exception):
            raise self.full_photo
        return self.full_photo


@pytest.fixture
def storage(monkeypatch):
    fake = _Storage()
    monkeypatch.setattr(hosted_photos, 'storage_call', fake)
    monkeypatch.setattr(hosted_photos, '_thumbs', type(hosted_photos._thumbs)())
    monkeypatch.setattr(hosted_photos, '_thumbs_bytes', 0)
    monkeypatch.setattr(hosted_photos, '_building', {})
    return fake


def _ask(key: str = KEY, version: str = 'v1', size: int = 96):
    try:
        return hosted_photos.thumbnail(key, version, size, 'token', owner='seller')
    except Exception as failed:  # noqa: BLE001 - the tests compare what each request got
        return failed


def _one_build_with_waiters(storage: _Storage, size: int = 96) -> list:
    """Ask ``REQUESTS`` times so that all but the first are waiting while the first reads the photo."""
    reading, release = threading.Event(), threading.Event()

    def hold():
        reading.set()
        # A second full read means a request did not wait: let it through so the test fails on its counts.
        if storage.count('GET', KEY) > 1:
            release.set()
        assert release.wait(WAIT)

    storage.on_full_read = hold
    with ThreadPoolExecutor(max_workers=REQUESTS) as pool:
        try:
            first = pool.submit(_ask, size=size)
            assert reading.wait(WAIT), 'the first request reached the full-photo read'
            build = hosted_photos._building[(KEY, 'v1', size)]
            arrived = threading.Semaphore(0)
            wait = build.done.wait

            def counted_wait(timeout=None):
                arrived.release()
                return wait(timeout)

            build.done.wait = counted_wait
            others = [pool.submit(_ask, size=size) for _ in range(REQUESTS - 1)]
            for _ in others:
                assert arrived.acquire(timeout=WAIT), 'every other request is waiting on the first'
        finally:
            release.set()
        return [first.result(WAIT), *(other.result(WAIT) for other in others)]


def test_simultaneous_requests_for_one_thumbnail_make_it_once(storage):
    answers = _one_build_with_waiters(storage)

    kept = hosted_photos.rendition_key(KEY, 96)
    assert storage.count('GET', kept) == 1, 'Storage was asked once whether it has the thumbnail'
    assert storage.count('GET', KEY) == 1, 'the full photo was read once'
    assert storage.count('POST', kept) == 1, 'and the thumbnail stored once'
    assert len(set(answers)) == 1 and isinstance(answers[0], bytes)
    with Image.open(io.BytesIO(answers[0])) as made:
        assert max(made.size) == 96
    assert hosted_photos._building == {}

    calls = len(storage.calls)
    assert _ask() == answers[0]
    assert len(storage.calls) == calls, 'a later request is answered from memory'


def test_a_size_that_is_not_kept_in_storage_is_still_made_once(storage):
    answers = _one_build_with_waiters(storage, size=128)

    assert len(set(answers)) == 1 and isinstance(answers[0], bytes)
    assert storage.calls == [('GET', KEY)], 'one full read; no lookup or store for an unkept size'


def test_a_thumbnail_already_in_storage_is_fetched_without_the_full_photo(storage):
    kept = hosted_photos.rendition_key(KEY, 96)
    storage.stored[kept] = b'kept thumbnail'

    assert _ask() == b'kept thumbnail'
    assert storage.calls == [('GET', kept)]


def test_a_refused_store_still_answers_every_request(storage):
    storage.refuse_stores = True

    answers = _one_build_with_waiters(storage)

    assert len(set(answers)) == 1 and isinstance(answers[0], bytes)
    assert storage.count('GET', KEY) == 1


@pytest.mark.parametrize('failure', [
    HTTPException(503, 'Photo storage is temporarily unavailable'),
    b'not a photo',
])
def test_a_failed_build_fails_its_waiters_and_the_next_request_tries_again(storage, failure):
    storage.full_photo = failure

    answers = _one_build_with_waiters(storage)

    expected = HTTPException if isinstance(failure, Exception) else UnidentifiedImageError
    assert all(isinstance(answer, expected) for answer in answers), answers
    assert storage.count('GET', KEY) == 1, 'waiters did not each repeat the failed read'
    assert hosted_photos._building == {}

    storage.full_photo = _jpeg()
    storage.on_full_read = lambda: None
    assert isinstance(_ask(), bytes) and storage.count('GET', KEY) == 2


@pytest.mark.parametrize(('first', 'second'), [
    ((KEY, 'v1', 96), ('seller/draft/other.jpg', 'v1', 96)),
    ((KEY, 'v1', 96), (KEY, 'v1', 192)),
    ((KEY, 'v1', 96), (KEY, 'v2', 96)),
], ids=['another photo', 'another size', 'another version'])
def test_different_thumbnails_are_made_side_by_side(storage, first, second):
    # Both full reads must be in progress together to pass the barrier; one
    # waiting for the other to finish would break it.
    together = threading.Barrier(2, timeout=WAIT)
    storage.on_full_read = together.wait

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = [request.result(WAIT) for request in [pool.submit(_ask, *first), pool.submit(_ask, *second)]]

    assert all(isinstance(answer, bytes) for answer in answers), answers
    sizes = []
    for answer in answers:
        with Image.open(io.BytesIO(answer)) as made:
            sizes.append(max(made.size))
    assert sizes == [first[2], second[2]]
    full_reads = [key for method, key in storage.calls if method == 'GET' and not _is_thumbnail(key)]
    assert sorted(full_reads) == sorted([first[0], second[0]]), 'each made its own full read'


def test_waiting_requests_get_the_thumbnail_before_it_is_stored(monkeypatch, storage):
    storing, release = threading.Event(), threading.Event()
    store = hosted_photos._store_thumbnail

    def slow_store(name, data, token):
        storing.set()
        assert release.wait(WAIT)
        store(name, data, token)

    monkeypatch.setattr(hosted_photos, '_store_thumbnail', slow_store)
    with ThreadPoolExecutor(max_workers=2) as pool:
        builder = pool.submit(_ask)
        assert storing.wait(WAIT), 'the first request reached the store step'
        try:
            # Storage has not answered the store yet; a second request is not held up by it.
            answer = pool.submit(_ask).result(WAIT)
        finally:
            release.set()
        assert isinstance(answer, bytes) and answer == builder.result(WAIT)
    assert storage.count('GET', KEY) == 1


def test_a_waiting_request_gives_up_when_the_build_outlasts_its_deadline(monkeypatch, storage):
    monkeypatch.setattr(hosted_photos, 'THUMB_WAIT_SECONDS', 0.01)
    reading, release = threading.Event(), threading.Event()

    def hold():
        reading.set()
        assert release.wait(WAIT)

    storage.on_full_read = hold
    with ThreadPoolExecutor(max_workers=1) as pool:
        builder = pool.submit(_ask)
        assert reading.wait(WAIT)
        try:
            refused = _ask()
        finally:
            release.set()
        assert isinstance(refused, HTTPException) and refused.status_code == 503
        assert isinstance(builder.result(WAIT), bytes), 'the build itself still finishes'


def test_store_thumbnails_pregenerates_and_warms_all_kept_sizes(storage):
    hosted_photos.store_thumbnails(KEY, _jpeg(), 'token', version='v1')

    expected_keys = {hosted_photos.rendition_key(KEY, size) for size in hosted_photos.KEPT_THUMB_SIZES}
    assert set(storage.stored) == expected_keys
    for size in hosted_photos.KEPT_THUMB_SIZES:
        with Image.open(io.BytesIO(storage.stored[hosted_photos.rendition_key(KEY, size)])) as thumb:
            assert max(thumb.size) == size

    # Warm RAM cache answers immediately without any Storage GETs.
    calls_after_store = len(storage.calls)
    for size in hosted_photos.KEPT_THUMB_SIZES:
        assert _ask(size=size) == storage.stored[hosted_photos.rendition_key(KEY, size)]
    assert len(storage.calls) == calls_after_store

    # After a deploy clears RAM cache, thumbnails come straight from Storage without reading the full photo.
    hosted_photos._thumbs.clear()
    hosted_photos._thumbs_bytes = 0
    for size in hosted_photos.KEPT_THUMB_SIZES:
        assert _ask(size=size) == storage.stored[hosted_photos.rendition_key(KEY, size)]
    assert storage.count('GET', KEY) == 0


def test_store_thumbnails_swallows_storage_failures(storage):
    storage.refuse_stores = True
    # Must never raise or break a committed upload, while still warming RAM cache.
    hosted_photos.store_thumbnails(KEY, _jpeg(), 'token', version='v1')
    assert not storage.stored
    for size in hosted_photos.KEPT_THUMB_SIZES:
        got = _ask(size=size)
        assert isinstance(got, bytes) and len(got) > 0
    assert storage.count('GET', KEY) == 0
