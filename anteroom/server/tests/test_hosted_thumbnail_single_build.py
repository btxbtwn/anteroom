"""Requests for the same hosted thumbnail at the same moment make it once (#2426)."""
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from PIL import Image

from anteroom.services import hosted_photos

REQUESTS = 8


def _jpeg(color: str = 'navy') -> bytes:
    output = io.BytesIO()
    Image.new('RGB', (1200, 900), color).save(output, 'JPEG', quality=60)
    return output.getvalue()


class _Storage:
    """Stands in for Supabase Storage: no kept thumbnails, slow full photos."""

    def __init__(self, *, fail_full_reads: int = 0):
        self.calls: list[tuple[str, str]] = []
        self.stored: dict[str, bytes] = {}
        self._fail_full_reads = fail_full_reads
        self._lock = threading.Lock()

    def count(self, method: str, key: str) -> int:
        return self.calls.count((method, key))

    def __call__(self, method, key, token, data=None, *, owner=None, timeout=20):
        with self._lock:
            self.calls.append((method, key))
            fail = method == 'GET' and '.t' not in key and self._fail_full_reads > 0
            if fail:
                self._fail_full_reads -= 1
        if method == 'POST':
            self.stored[key] = data
            return b''
        if key in self.stored:
            return self.stored[key]
        if '.t' in key:
            raise HTTPException(404, 'Photo not found')
        # Long enough that every simultaneous request arrives while this one is still reading.
        time.sleep(0.3)
        if fail:
            raise HTTPException(503, 'Photo storage is temporarily unavailable')
        return _jpeg('maroon' if 'other' in key else 'navy')


@pytest.fixture
def storage(monkeypatch):
    fake = _Storage()
    monkeypatch.setattr(hosted_photos, 'storage_call', fake)
    monkeypatch.setattr(hosted_photos, '_thumbs', type(hosted_photos._thumbs)())
    monkeypatch.setattr(hosted_photos, '_thumbs_bytes', 0)
    monkeypatch.setattr(hosted_photos, '_building', {}, raising=False)
    return fake


def _ask_together(keys: list[str], size: int = 96) -> list:
    start = threading.Barrier(len(keys))

    def ask(key: str):
        start.wait(timeout=5)
        try:
            return hosted_photos.thumbnail(key, 'v1', size, 'token', owner='seller')
        except HTTPException as refused:
            return refused

    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        return list(pool.map(ask, keys))


def test_simultaneous_requests_for_one_thumbnail_make_it_once(storage):
    key = 'seller/draft/photo.jpg'

    answers = _ask_together([key] * REQUESTS)

    assert storage.count('GET', key) == 1, 'the full photo was read once'
    assert storage.count('POST', hosted_photos.rendition_key(key, 96)) == 1, 'and stored once'
    assert len(set(answers)) == 1 and isinstance(answers[0], bytes)
    with Image.open(io.BytesIO(answers[0])) as made:
        assert max(made.size) == 96
    assert hosted_photos._building == {}


def test_different_photos_are_made_side_by_side(storage):
    keys = ['seller/draft/photo.jpg', 'seller/draft/other.jpg']

    started = time.monotonic()
    first, second = _ask_together(keys)
    elapsed = time.monotonic() - started

    assert first != second
    assert all(storage.count('GET', key) == 1 for key in keys)
    # One after the other would take two full-photo reads (0.6 s).
    assert elapsed < 0.55


def test_different_sizes_of_one_photo_are_separate_builds(storage):
    key = 'seller/draft/photo.jpg'

    small = hosted_photos.thumbnail(key, 'v1', 96, 'token', owner='seller')
    large = hosted_photos.thumbnail(key, 'v1', 192, 'token', owner='seller')

    with Image.open(io.BytesIO(small)) as a, Image.open(io.BytesIO(large)) as b:
        assert (max(a.size), max(b.size)) == (96, 192)


def test_a_failed_build_fails_its_waiters_and_the_next_request_tries_again(storage):
    storage._fail_full_reads = 1
    key = 'seller/draft/photo.jpg'

    answers = _ask_together([key] * REQUESTS)

    assert all(isinstance(answer, HTTPException) and answer.status_code == 503 for answer in answers)
    assert storage.count('GET', key) == 1, 'waiters did not each repeat the failed read'
    assert hosted_photos._building == {}

    again = hosted_photos.thumbnail(key, 'v1', 96, 'token', owner='seller')

    assert isinstance(again, bytes) and storage.count('GET', key) == 2
