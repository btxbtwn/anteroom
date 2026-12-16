from hashlib import sha256
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from anteroom.services import approved_photos
from anteroom.services.photo_store import LocalPhotoStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = LocalPhotoStore(tmp_path)
    monkeypatch.setattr("anteroom.services.photo_store._store", store)
    return store


def photo(name, contents):
    return SimpleNamespace(id=name, stored_filename=name, mime_type="image/jpeg", checksum=sha256(contents).hexdigest())


def test_copies_keep_their_order_and_bytes_after_the_sources_change(store):
    store.put("front.jpg", b"Front")
    store.put("back.jpg", b"Back")
    rows = approved_photos.capture([photo("back.jpg", b"Back"), photo("front.jpg", b"Front")])
    store.put("front.jpg", b"Edited")
    store.delete("back.jpg")
    snapshot = {approved_photos.KEY: rows}
    loaded = approved_photos.load(snapshot)
    assert [item.id for item in loaded] == ["back.jpg", "front.jpg"]
    assert [store.read(item.stored_filename) for item in loaded] == [b"Back", b"Front"]
    approved_photos.release(snapshot)
    assert all(not store.exists(item.stored_filename) for item in loaded)
    assert store.read("front.jpg") == b"Edited"


def test_a_partial_copy_failure_cleans_up_without_dispatchable_media(store):
    store.put("front.jpg", b"Front")
    with pytest.raises(FileNotFoundError):
        approved_photos.capture([photo("front.jpg", b"Front"), photo("missing.jpg", b"Missing")])
    assert [path.name for path in store.root.iterdir()] == ["front.jpg"]


@pytest.mark.parametrize("operation", ["read", "put"])
def test_transient_storage_failure_is_retried(store, monkeypatch, operation):
    store.put("front.jpg", b"Front")
    monkeypatch.setattr(approved_photos, "COPY_RETRY_DELAYS", (0, 0))
    original = getattr(store, operation)
    calls = 0

    def flaky(*args):
        nonlocal calls
        calls += 1
        if calls < 3:
            raise HTTPException(503, "Photo storage is temporarily unavailable")
        return original(*args)

    monkeypatch.setattr(store, operation, flaky)
    rows = approved_photos.capture([photo("front.jpg", b"Front")])
    assert calls == 3
    assert len(rows) == 1
    assert store.read(rows[0]["stored_filename"]) == b"Front"


def test_transient_storage_failure_gives_up_after_bounded_retries(store, monkeypatch):
    store.put("front.jpg", b"Front")
    monkeypatch.setattr(approved_photos, "COPY_RETRY_DELAYS", (0, 0))
    calls = 0

    def unavailable(_key):
        nonlocal calls
        calls += 1
        raise HTTPException(503, "Photo storage is temporarily unavailable")

    monkeypatch.setattr(store, "read", unavailable)
    with pytest.raises(HTTPException) as error:
        approved_photos.capture([photo("front.jpg", b"Front")])
    assert error.value.status_code == 503
    assert calls == 3
    assert [path.name for path in store.root.iterdir()] == ["front.jpg"]


def test_a_source_that_does_not_match_its_approved_checksum_is_refused(store):
    store.put("front.jpg", b"Changed")
    with pytest.raises(ValueError, match="changed"):
        approved_photos.capture([photo("front.jpg", b"Front")])
    assert [path.name for path in store.root.iterdir()] == ["front.jpg"]


def test_explicitly_approved_empty_photos_can_reach_marketplace_validation(store):
    assert approved_photos.load({approved_photos.KEY: approved_photos.capture([])}) == []
    with pytest.raises(ValueError):
        approved_photos.load({})


def test_photos_are_copied_side_by_side(store, monkeypatch):
    # On the web each copy is a Storage download and upload; one after another, seven took most of a minute.
    import threading
    import time

    names = [f"p{index}.jpg" for index in range(4)]
    for name in names:
        store.put(name, name.encode())
    read, running, peak = store.read, [0], [0]
    lock = threading.Lock()

    def slow_read(key):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.2)
        with lock:
            running[0] -= 1
        return read(key)

    monkeypatch.setattr(store, "read", slow_read)
    rows = approved_photos.capture([photo(name, name.encode()) for name in names])
    assert [row["id"] for row in rows] == names
    assert peak[0] > 1
