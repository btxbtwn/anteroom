"""Private Storage calls made with the verified seller's JWT, never a service key."""
from __future__ import annotations

import io
import logging
import os
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import httpx
from fastapi import HTTPException
from PIL import Image

from anteroom.config import MAX_PHOTO_COUNT, MAX_PHOTO_SIZE_MB
from anteroom.services import hosted_photo_cache, image_decode

log = logging.getLogger(__name__)

BUCKET = 'anteroom-photos'
# Every stored object key is UUID-immutable (edits write a new key and delete the old one).
# Set a 1-year max-age on upload so Supabase Smart CDN serves cache hits instead of origin misses (#2652).
IMMUTABLE_CACHE_CONTROL = 'max-age=31536000'
MAX_BYTES = MAX_PHOTO_SIZE_MB * 1024 * 1024
MAX_PHOTOS = MAX_PHOTO_COUNT
# 2048 px satisfies every marketplace's minimums/recommendations (eBay 1600px zoom,
# Etsy 2000px recommended, Poshmark/Mercari/Depop), stays above VISION_MAX_SIDE (1600)
# for full-resolution tag retries, and keeps yardstick ticks and 1:1 crops crisp.
MAX_SIDE = 2048
# Thumbnail sizes the apps ask for (covers and photo strips). These are kept in
# Storage beside the photo, so a restart or deploy never has to remake them.
# 384 is the iPhone's photo tiles (about 136 pt at 3x).
KEPT_THUMB_SIZES = (96, 192, 384)
# A reused keepalive to Supabase can drop between calls; one immediate retry
# recovers AI Studio Apply and other photo saves without a second Photoroom charge.
# Match providers/http_retry: only errors before an answer starts, never a spent read.
_RETRY_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError)
# Thumbnails decode a JPEG at a fraction of its size, so they need little memory
# and never wait behind a full-size upload in ``image_decode``.
_thumb_slot = threading.Semaphore(2)
# One client for every Storage call, so each reuses an open TLS connection
# instead of paying a new handshake to Supabase. httpx clients are thread-safe.
_storage = httpx.Client(limits=httpx.Limits(max_connections=20, max_keepalive_connections=10))


def normalize(data: bytes) -> tuple[bytes, int, int]:
    try:
        return image_decode.normalized_jpeg(data, max_side=MAX_SIDE)
    except ValueError:
        raise HTTPException(422, f'Choose a JPEG, PNG, WebP or HEIC photo under {image_decode.MAX_PIXELS // 1_000_000} megapixels') from None


def new_key(user_id: str, draft_id: str) -> str:
    return f'{user_id}/{draft_id}/{uuid.uuid4().hex}.jpg'


def check_key(key: str, user_id: str, draft_id: str) -> None:
    prefix = f'{user_id}/{draft_id}/'
    if not key.startswith(prefix):
        raise HTTPException(404, 'Photo not found')
    suffix = key[len(prefix):]
    if len(suffix) != 36 or not suffix.endswith('.jpg') or any(c not in '0123456789abcdef' for c in suffix[:-4]):
        raise HTTPException(404, 'Photo not found')


def rendition_key(key: str, size: int) -> str:
    """Where a stored photo's thumbnail of ``size`` px is kept, beside the photo."""
    return f'{key[:-4]}.t{size}.jpg'


def with_renditions(key: str) -> list[str]:
    """A photo's key and its kept thumbnails, so a delete removes them together."""
    return [key, *(rendition_key(key, size) for size in KEPT_THUMB_SIZES)]


def _request(method: str, url: str, *, headers: dict, timeout: float,
             json: dict | None = None, content: bytes | None = None) -> httpx.Response:
    """One Storage HTTP call; retry once when a reused connection drops before answering."""
    last: BaseException | None = None
    for _attempt in range(2):
        try:
            return _storage.request(method, url, headers=headers, json=json, content=content,
                                    timeout=timeout, follow_redirects=False)
        except _RETRY_ERRORS as exc:
            # Type only: the exception can name the Storage URL.
            log.warning('Photo storage %s failed: %s', method, type(exc).__name__)
            last = exc
        except httpx.HTTPError as exc:
            log.warning('Photo storage %s failed: %s', method, type(exc).__name__)
            raise
    assert last is not None
    raise last


def storage_call(method: str, key: str, token: str, data: bytes | None = None, *,
                 owner: str | None = None, timeout: float = 20) -> bytes:
    """One Storage call with the seller's session token. HEAD asks whether it exists, moving no bytes.

    ``owner`` is the verified seller the caller already checked ``key`` against.
    A GET that names it is answered from this process's photo cache when it
    holds the object; without it every GET goes to Storage, which applies RLS.
    """
    if method == 'GET' and owner is not None:
        kept = hosted_photo_cache.cache().read(key, owner)
        if kept is not None:
            return kept
    public_key = os.environ.get('SUPABASE_PUBLISHABLE_KEY', '')
    if not public_key:
        raise HTTPException(503, 'Photo storage is not configured')
    origin = os.environ.get('SUPABASE_URL', '').rstrip('/')
    if not origin:
        raise HTTPException(503, 'Photo storage is not configured')
    url = f'{origin}/storage/v1/object/{BUCKET}'
    if method != 'DELETE':
        url += '/' + key
    headers = {'Authorization': f'Bearer {token}', 'apikey': public_key,
               'Content-Type': 'application/json' if method == 'DELETE' else 'image/jpeg',
               **({'Cache-Control': IMMUTABLE_CACHE_CONTROL, 'x-upsert': 'true'} if method == 'POST' else {})}
    if method == 'DELETE':
        _drop_thumbnails(key)
        hosted_photo_cache.cache().drop(with_renditions(key))
    try:
        response = _request(method, url, headers=headers, timeout=timeout,
                            json={'prefixes': with_renditions(key)} if method == 'DELETE' else None,
                            content=None if method == 'DELETE' else data)
    except httpx.HTTPError:
        raise HTTPException(503, 'Photo storage is temporarily unavailable') from None
    if method == 'DELETE':
        # Again after the answer, in case a GET in flight kept it meanwhile.
        _drop_thumbnails(key)
        hosted_photo_cache.cache().drop(with_renditions(key))
        if response.status_code == 404:
            return b''
    if method == 'HEAD' and response.status_code in {400, 404}:
        # Storage answers a missing or unreadable object with 400 or 404.
        raise HTTPException(404, 'Photo not found')
    if not response.is_success:
        raise HTTPException(503, 'Could not upload or load the photo. Please try again.')
    if method in {'GET', 'POST'}:
        hosted_photo_cache.cache().keep(key, (data or b'') if method == 'POST' else response.content)
    return response.content


def remove_objects(keys: list[str], token: str) -> None:
    """Delete many objects with the seller's JWT; Storage takes up to 1,000 names per call."""
    public_key = os.environ.get('SUPABASE_PUBLISHABLE_KEY', '')
    origin = os.environ.get('SUPABASE_URL', '').rstrip('/')
    if not public_key or not origin:
        raise HTTPException(503, 'Photo storage is not configured')
    for start in range(0, len(keys), 1000):
        try:
            response = _request(
                'DELETE', f'{origin}/storage/v1/object/{BUCKET}',
                headers={'Authorization': f'Bearer {token}', 'apikey': public_key, 'Cache-Control': 'no-store'},
                timeout=60, json={'prefixes': keys[start:start + 1000]})
        except httpx.HTTPError:
            raise HTTPException(503, 'Photo storage is temporarily unavailable') from None
        hosted_photo_cache.cache().drop(keys[start:start + 1000])
        if not response.is_success and response.status_code != 404:
            raise HTTPException(503, 'Could not delete your photos. Please try again.')


# Made thumbnails, newest last. Stored photos never change in place (an edit
# writes a new key), so a kept thumbnail stays right. Covers are a few KB, so
# this holds thousands while bounding memory on the shared API.
THUMB_CACHE_BYTES = 64 * 1024 * 1024
_thumbs: OrderedDict[tuple[str, str, int], bytes] = OrderedDict()
_thumbs_bytes = 0
_thumbs_lock = threading.Lock()


def thumbnail(key: str, version: str | None, size: int, token: str, *, owner: str | None = None) -> bytes:
    """A JPEG at most ``size`` px on a side, made once per stored photo.

    Kept in memory for repeat requests, and for the sizes the apps use, in
    Storage beside the photo so a new server process does not remake it from
    the full photo. The caller has already checked that the seller owns ``key``.
    """
    entry = (key, version or '', size)
    with _thumbs_lock:
        kept = _thumbs.get(entry)
        if kept is not None:
            _thumbs.move_to_end(entry)
            return kept
        build = _building.get(entry)
        builder = build is None
        if build is None:
            build = _building[entry] = _Build()
    if not builder:
        # Another request is already making this one: take its answer instead of
        # reading and decoding the same photo again.
        if not build.done.wait(THUMB_WAIT_SECONDS):
            raise HTTPException(503, 'Could not upload or load the photo. Please try again.')
        if build.error is not None:
            raise build.error
        return build.made
    keep_in_storage = False
    try:
        stored = size in KEPT_THUMB_SIZES
        made = _stored_thumbnail(rendition_key(key, size), token, owner=owner) if stored else None
        if made is None:
            made = _make_thumbnail(storage_call('GET', key, token, owner=owner), size)
            keep_in_storage = stored
        _keep(entry, made)
        build.made = made
    except BaseException as error:
        build.error = error
        raise
    finally:
        # Out of the table before waking the others, so a request after a
        # failure starts a fresh attempt instead of joining a finished one.
        with _thumbs_lock:
            _building.pop(entry, None)
        build.done.set()
    if keep_in_storage:
        # After the waiting requests have their answer: they need the bytes, not the copy.
        _store_thumbnail(rendition_key(key, size), made, token)
    return made


# A request waits this long for another request's build of the same thumbnail.
# Each Storage step of a build has its own deadline, but a photo that arrives
# slowly can outlast them, and a waiting request must not hang with it.
THUMB_WAIT_SECONDS = 60.0


class _Build:
    """One thumbnail being made; requests for the same one wait here for it."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.made = b''
        self.error: BaseException | None = None


# Thumbnails being made right now, guarded by ``_thumbs_lock``. A list screen
# asks for the same cover from several requests at once after a deploy empties
# ``_thumbs``; without this each one read the full photo, decoded it and tried
# to store it, and Storage kept only the first (#2426).
_building: dict[tuple[str, str, int], _Build] = {}


def _stored_thumbnail(name: str, token: str, *, owner: str | None = None) -> bytes | None:
    try:
        return storage_call('GET', name, token, owner=owner) or None
    except HTTPException:
        # Not made yet, or Storage is slow to say so: make it from the photo.
        return None


def _store_thumbnail(name: str, data: bytes, token: str) -> None:
    try:
        storage_call('POST', name, token, data)
    except HTTPException:
        # Another request stored it first, or Storage is busy; the next ask makes it again.
        pass


def _drop_thumbnails(key: str) -> None:
    """Evict all in-memory cached thumbnails for ``key``."""
    global _thumbs_bytes
    with _thumbs_lock:
        for entry in [k for k in _thumbs if k[0] == key]:
            dropped = _thumbs.pop(entry)
            _thumbs_bytes -= len(dropped)


def _delete_renditions(key: str, token: str) -> None:
    """Best-effort delete of rendition objects only (never the parent photo key)."""
    renditions = [rendition_key(key, size) for size in KEPT_THUMB_SIZES]
    _drop_thumbnails(key)
    hosted_photo_cache.cache().drop(renditions)
    try:
        remove_objects(renditions, token)
    except HTTPException:
        pass


def store_thumbnails(
    key: str,
    data: bytes,
    token: str,
    *,
    version: str | None = None,
    still_live: Callable[[], bool] | None = None,
) -> None:
    """Pre-generate and store all kept thumbnails for a newly uploaded photo (#2710).

    Never raises: a failed thumbnail upload falls back to on-demand generation later.
    When ``still_live`` is provided, checks that the photo still references ``key``
    before encoding, before writing to Storage, and again after writing (removing only
    the newly written rendition objects if the photo was deleted or replaced mid-flight).
    """
    if still_live is not None and not still_live():
        return
    try:
        made_by_size = _make_thumbnails(data, KEPT_THUMB_SIZES)
    except (OSError, ValueError):
        return
    if still_live is not None and not still_live():
        return
    with ThreadPoolExecutor(max_workers=len(made_by_size)) as pool:
        futures = [
            pool.submit(_store_thumbnail, rendition_key(key, size), made, token)
            for size, made in made_by_size.items()
        ]
        for future in futures:
            future.result()
    if still_live is not None and not still_live():
        _delete_renditions(key, token)
        return
    ver = version or ''
    for size, made in made_by_size.items():
        _keep((key, ver, size), made)


def _make_thumbnails(data: bytes, sizes: tuple[int, ...]) -> dict[int, bytes]:
    descending = sorted(sizes, reverse=True)
    largest = descending[0]
    results: dict[int, bytes] = {}
    with _thumb_slot, Image.open(io.BytesIO(data)) as image:
        image.draft('RGB', (largest, largest))
        rgb = image.convert('RGB')
        for size in descending:
            rgb.thumbnail((size, size))
            output = io.BytesIO()
            rgb.save(output, 'JPEG', quality=82)
            results[size] = output.getvalue()
    return results


def _make_thumbnail(data: bytes, size: int) -> bytes:
    with _thumb_slot, Image.open(io.BytesIO(data)) as image:
        # Decode the JPEG at a fraction of its size; the cover is 96px.
        image.draft('RGB', (size, size))
        image.thumbnail((size, size))
        output = io.BytesIO()
        image.convert('RGB').save(output, 'JPEG', quality=82)
    return output.getvalue()


def _keep(entry: tuple[str, str, int], made: bytes) -> None:
    global _thumbs_bytes
    with _thumbs_lock:
        if entry not in _thumbs:
            _thumbs[entry] = made
            _thumbs_bytes += len(made)
        while _thumbs_bytes > THUMB_CACHE_BYTES:
            _old, dropped = _thumbs.popitem(last=False)
            _thumbs_bytes -= len(dropped)
