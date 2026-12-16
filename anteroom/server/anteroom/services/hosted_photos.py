"""Private Storage calls made with the verified seller's JWT, never a service key."""
from __future__ import annotations

import io
import logging
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterable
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
# Content-Type negotiated by web and iOS clients that fetch photo bytes directly
# from reused Supabase Smart CDN signed URLs instead of proxying through Fly (#2654).
SIGNED_URL_CONTENT_TYPE = 'application/vnd.anteroom.signed-url+json'
# Mint for 1 hour and reuse while at least 15 minutes remain so Cloudflare Smart CDN
# sees identical signed URLs (warm cache keys) across renders, tabs, and devices.
SIGNED_URL_TTL_SECONDS = 60 * 60
SIGNED_URL_MIN_REMAINING_SECONDS = 15 * 60
SIGNED_URL_CACHE_MAX = 50_000
SIGN_WAIT_SECONDS = 25.0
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
_DRAFT_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,100}')
_RENDITION_RE = re.compile(r'[0-9a-f]{32}\.t(96|192|384)\.jpg')
# A reused keepalive to Supabase can drop between calls; one immediate retry
# recovers AI Studio Apply and other photo saves without a second Photoroom charge.
# Match providers/http_retry: only errors before an answer starts, never a spent read.
_RETRY_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError)
# Thumbnails decode a JPEG at a fraction of its size, so they need little memory
# and never wait behind a full-size upload in ``image_decode``.
_thumb_slot = threading.Semaphore(2)
# One client for every Storage call, so each reuses an open TLS connection
# instead of paying a new handshake to Supabase. httpx clients are thread-safe.
_storage = httpx.Client(
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    timeout=SIGN_WAIT_SECONDS,
)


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


def _send_request(method: str, url: str, *, headers: dict, timeout: float,
                  json: dict | None = None, content: bytes | None = None) -> tuple[httpx.Response, bool]:
    """One Storage HTTP call; retry once when a reused connection drops before answering.

    Returns the response and whether it came from the retry.
    """
    last: BaseException | None = None
    for attempt in range(2):
        try:
            response = _storage.request(method, url, headers=headers, json=json, content=content,
                                        timeout=timeout, follow_redirects=False)
            return response, attempt > 0
        except _RETRY_ERRORS as exc:
            # Type only: the exception can name the Storage URL.
            log.warning('Photo storage %s failed: %s', method, type(exc).__name__)
            last = exc
        except httpx.HTTPError as exc:
            log.warning('Photo storage %s failed: %s', method, type(exc).__name__)
            raise
    assert last is not None
    raise last


def _request(method: str, url: str, *, headers: dict, timeout: float,
             json: dict | None = None, content: bytes | None = None) -> httpx.Response:
    """One Storage HTTP call; retry once when a reused connection drops before answering."""
    response, _retried = _send_request(method, url, headers=headers, timeout=timeout, json=json, content=content)
    return response


def _is_safe_photo_key(key: str, owner: str | None = None) -> bool:
    """True when ``key`` names a seller photo or kept thumbnail rendition, never a path escape."""
    parts = key.split('/')
    if len(parts) != 3 or (owner is not None and parts[0] != owner):
        return False
    if not _DRAFT_ID_RE.fullmatch(parts[1]):
        return False
    name = parts[2]
    is_photo = len(name) == 36 and name.endswith('.jpg') and all(c in '0123456789abcdef' for c in name[:-4])
    return is_photo or _RENDITION_RE.fullmatch(name) is not None


def _uploaded_object_exists(key: str, token: str, *, owner: str | None, timeout: float) -> bool:
    """After a refused overwrite retry, check with the seller's JWT whether Storage saved the object.

    HEAD applies Storage RLS, so another seller's object never counts as ours; the key must
    also be a valid opaque photo/rendition key in this seller's namespace.
    """
    if not _is_safe_photo_key(key, owner):
        return False
    try:
        storage_call('HEAD', key, token, owner=owner, timeout=timeout)
    except HTTPException:
        return False
    return True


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
        renditions = with_renditions(key)
        _drop_thumbnails(key)
        hosted_photo_cache.cache().drop(renditions)
        signed_url_cache().drop(renditions)
    try:
        response, retried = _send_request(
            method, url, headers=headers, timeout=timeout,
            json={'prefixes': with_renditions(key)} if method == 'DELETE' else None,
            content=None if method == 'DELETE' else data,
        )
    except httpx.HTTPError:
        raise HTTPException(503, 'Photo storage is temporarily unavailable') from None
    if method == 'DELETE':
        # Again after the answer, in case a GET or sign in flight kept it meanwhile.
        renditions = with_renditions(key)
        _drop_thumbnails(key)
        hosted_photo_cache.cache().drop(renditions)
        signed_url_cache().drop(renditions)
        if response.status_code == 404:
            return b''
    if method == 'HEAD' and response.status_code in {400, 404}:
        # Storage answers a missing or unreadable object with 400 or 404.
        raise HTTPException(404, 'Photo not found')
    if method == 'POST' and retried and response.status_code == 403 and _uploaded_object_exists(
        key, token, owner=owner, timeout=timeout
    ):
        # The first POST saved the immutable key before the connection dropped. Retrying
        # with x-upsert asks Storage to UPDATE it, but the seller role has no UPDATE policy
        # on storage.objects and answers 403; the object being found by HEAD (same seller)
        # means the upload is safely stored (#2003).
        hosted_photo_cache.cache().keep(key, data or b'')
        return b''
    if not response.is_success:
        raise HTTPException(503, 'Could not upload or load the photo. Please try again.')
    if method in {'GET', 'POST'}:
        hosted_photo_cache.cache().keep(key, (data or b'') if method == 'POST' else response.content)
    return response.content


def _expand_for_drop(keys: list[str]) -> list[str]:
    expanded: list[str] = []
    for key in keys:
        expanded.append(key)
        if key.endswith('.jpg') and not _RENDITION_RE.fullmatch(key.rsplit('/', 1)[-1]):
            expanded.extend(rendition_key(key, size) for size in KEPT_THUMB_SIZES)
    return expanded


def remove_objects(keys: list[str], token: str) -> None:
    """Delete many objects with the seller's JWT; Storage takes up to 1,000 names per call."""
    public_key = os.environ.get('SUPABASE_PUBLISHABLE_KEY', '')
    origin = os.environ.get('SUPABASE_URL', '').rstrip('/')
    if not public_key or not origin:
        raise HTTPException(503, 'Photo storage is not configured')
    for start in range(0, len(keys), 1000):
        batch = keys[start:start + 1000]
        drop_keys = _expand_for_drop(batch)
        for key in batch:
            _drop_thumbnails(key)
        signed_url_cache().drop(drop_keys)
        try:
            response = _request(
                'DELETE', f'{origin}/storage/v1/object/{BUCKET}',
                headers={'Authorization': f'Bearer {token}', 'apikey': public_key, 'Cache-Control': 'no-store'},
                timeout=60, json={'prefixes': batch})
        except httpx.HTTPError:
            raise HTTPException(503, 'Photo storage is temporarily unavailable') from None
        for key in batch:
            _drop_thumbnails(key)
        hosted_photo_cache.cache().drop(batch)
        signed_url_cache().drop(drop_keys)
        if not response.is_success and response.status_code != 404:
            raise HTTPException(503, 'Could not delete your photos. Please try again.')


# Made thumbnails, newest last. Stored photos never change in place (an edit
# writes a new key), so a kept thumbnail stays right. Covers are a few KB, so
# this holds thousands while bounding memory on the shared API.
THUMB_CACHE_BYTES = 64 * 1024 * 1024
_thumbs: OrderedDict[tuple[str, str, int], bytes] = OrderedDict()
_thumbs_bytes = 0
_thumbs_lock = threading.Lock()
# Keys whose thumbnails are already in ``_thumbs`` and being uploaded to Storage
# in a background task; skip Storage's 404 sign check while that upload runs.
_pending_renditions: set[str] = set()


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
        _pending_renditions.discard(key)
        for entry in [k for k in _thumbs if k[0] == key]:
            dropped = _thumbs.pop(entry)
            _thumbs_bytes -= len(dropped)


def photo_key_is_live(user_id: str, draft_id: str, photo_id: str, key: str) -> bool:
    """Short seller-scoped check that ``key`` is still this photo's active stored key."""
    from sqlalchemy import select

    from anteroom.database import engine
    from anteroom.models.conversation import Photo
    from anteroom.services.hosted_database import SellerDatabaseSession

    if engine.dialect.name != 'postgresql':
        return False
    try:
        with SellerDatabaseSession(user_id=user_id, bind=engine) as db:
            return db.scalar(
                select(Photo.id).where(
                    Photo.id == photo_id,
                    Photo.conversation_id == draft_id,
                    Photo.stored_filename == key,
                )
            ) is not None
    except Exception:
        return False


def has_pending_memory_thumbnail(key: str, version: str | None, size: int) -> bool:
    """True when ``key`` has a pre-warmed RAM thumbnail whose Storage upload is still running."""
    entry = (key, version or '', size)
    with _thumbs_lock:
        return key in _pending_renditions and entry in _thumbs


def warm_memory_thumbnails(
    key: str,
    version: str,
    data: bytes,
    *,
    mark_pending: bool = False,
) -> dict[int, bytes]:
    """Build and cache kept thumbnails in RAM from encoded JPEG bytes."""
    try:
        made_by_size = _make_thumbnails(data, KEPT_THUMB_SIZES)
    except (OSError, ValueError):
        return {}
    ver = version or ''
    if mark_pending and made_by_size:
        with _thumbs_lock:
            _pending_renditions.add(key)
    for size, made in made_by_size.items():
        _keep((key, ver, size), made)
    return made_by_size


def upload_warmed_thumbnails(
    key: str,
    made_by_size: dict[int, bytes],
    token: str,
    *,
    still_live: Callable[[], bool] | None = None,
) -> None:
    """Upload pre-warmed thumbnails to Storage in the background; never raises."""
    try:
        if not made_by_size or (still_live is not None and not still_live()):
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
    finally:
        with _thumbs_lock:
            _pending_renditions.discard(key)


def _delete_renditions(key: str, token: str) -> None:
    """Best-effort delete of rendition objects only (never the parent photo key)."""
    renditions = [rendition_key(key, size) for size in KEPT_THUMB_SIZES]
    _drop_thumbnails(key)
    hosted_photo_cache.cache().drop(renditions)
    signed_url_cache().drop(renditions)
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


class SignedUrlUnavailable(Exception):
    """Storage could not mint a signed URL right now; callers may fall back to proxying bytes."""


class PhotoObjectMissing(Exception):
    """Storage reported the object does not exist (e.g., an ungenerated thumbnail rendition or deleted photo)."""


def _check_signed_key(key: str, owner: str) -> None:
    """Verify ``key`` names a photo or kept thumbnail rendition inside ``owner``'s namespace."""
    if not owner or not _is_safe_photo_key(key, owner):
        raise HTTPException(404, 'Photo not found')


def _is_missing_storage_object(response: httpx.Response) -> bool:
    if response.status_code == 404:
        return True
    if response.status_code != 400:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    return str(body.get('statusCode') or '') == '404' or str(body.get('error') or '').lower() == 'not_found'


def _mint_signed_url(key: str, token: str, *, ttl_seconds: int) -> tuple[str, float]:
    """Call Supabase Storage's sign endpoint using the seller's own JWT."""
    public_key = os.environ.get('SUPABASE_PUBLISHABLE_KEY', '')
    origin = os.environ.get('SUPABASE_URL', '').rstrip('/')
    if not public_key or not origin:
        raise SignedUrlUnavailable('Photo storage is not configured')
    started = time.monotonic()
    try:
        response = _request(
            'POST',
            f'{origin}/storage/v1/object/sign/{BUCKET}/{key}',
            headers={'Authorization': f'Bearer {token}', 'apikey': public_key, 'Content-Type': 'application/json'},
            json={'expiresIn': ttl_seconds},
            timeout=20,
        )
    except httpx.HTTPError:
        raise SignedUrlUnavailable('Photo storage sign endpoint did not answer') from None
    if _is_missing_storage_object(response):
        raise PhotoObjectMissing()
    if not response.is_success:
        log.warning('Photo storage sign returned status %s', response.status_code)
        raise SignedUrlUnavailable('Photo storage sign failed')
    try:
        payload = response.json()
    except ValueError:
        raise SignedUrlUnavailable('Photo storage sign returned invalid JSON') from None
    path = str((payload if isinstance(payload, dict) else {}).get('signedURL') or '')
    if not path.startswith(f'/object/sign/{BUCKET}/{key}?'):
        raise SignedUrlUnavailable('Photo storage sign returned an unexpected path')
    return f'{origin}/storage/v1{path}', started + ttl_seconds


class _Sign:
    """One in-flight Storage sign call; concurrent callers for the same photo wait here."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: tuple[str, float] | None = None
        self.error: BaseException | None = None


class SignedUrlCache:
    """Bounded per-process cache of reusable signed Storage URLs, keyed by ``(owner, key)``.

    Reusing the same signed URL across renders, tabs and devices keeps Cloudflare Smart CDN
    cache keys warm instead of minting a fresh token per request (1-hour signed TTL, reused
    while at least 15 minutes remain). Local entries are evicted on delete, photo replacement,
    rendition cleanup, and account deletion; a generation counter (``_drop_epoch``) prevents
    an in-flight sign from re-populating a key that was dropped concurrently.

    Provider-side bounds (per Supabase Smart CDN docs): signed token expiry alone does not
    evict already-cached edge bytes; object deletion triggers Smart CDN invalidation after
    propagation rather than instantaneous revocation. Clients fetch signed URLs without
    browser HTTP disk caching and clear seller-scoped caches on sign-out/switch.
    """

    def __init__(
        self,
        *,
        max_entries: int = SIGNED_URL_CACHE_MAX,
        ttl_seconds: int = SIGNED_URL_TTL_SECONDS,
        min_remaining_seconds: int = SIGNED_URL_MIN_REMAINING_SECONDS,
    ) -> None:
        self.max_entries = max(1, max_entries)
        self.ttl_seconds = max(60, ttl_seconds)
        self.min_remaining_seconds = max(0, min_remaining_seconds)
        self._entries: OrderedDict[tuple[str, str], tuple[str, float]] = OrderedDict()
        self._signing: dict[tuple[str, str], _Sign] = {}
        self._drop_epoch = 0
        self._lock = threading.Lock()

    def get_or_mint(self, owner: str, key: str, token: str) -> tuple[str, int]:
        _check_signed_key(key, owner)
        cache_key = (owner, key)
        now = time.monotonic()
        with self._lock:
            kept = self._entries.get(cache_key)
            if kept is not None:
                url, expires_at = kept
                remaining = expires_at - now
                if remaining >= self.min_remaining_seconds:
                    self._entries.move_to_end(cache_key)
                    return url, max(1, int(remaining))
                self._entries.pop(cache_key, None)
            op = self._signing.get(cache_key)
            leader = op is None
            if op is None:
                op = self._signing[cache_key] = _Sign()
            epoch = self._drop_epoch
        if not leader:
            if not op.done.wait(SIGN_WAIT_SECONDS):
                raise SignedUrlUnavailable('Timed out waiting for signed photo URL')
            if op.error is not None:
                raise op.error
            if op.result is None:
                raise SignedUrlUnavailable('Signed photo URL unavailable')
            url, expires_at = op.result
            return url, max(1, int(expires_at - time.monotonic()))
        try:
            url, expires_at = _mint_signed_url(key, token, ttl_seconds=self.ttl_seconds)
            op.result = (url, expires_at)
            with self._lock:
                if self._drop_epoch == epoch:
                    self._entries[cache_key] = (url, expires_at)
                    self._entries.move_to_end(cache_key)
                    while len(self._entries) > self.max_entries:
                        self._entries.popitem(last=False)
            return url, max(1, int(expires_at - time.monotonic()))
        except BaseException as exc:
            op.error = exc
            raise
        finally:
            with self._lock:
                self._signing.pop(cache_key, None)
            op.done.set()

    def drop(self, keys: Iterable[str]) -> None:
        key_list = list(keys)
        if not key_list:
            return
        with self._lock:
            self._drop_epoch += 1
            for key in key_list:
                owner = key.split('/', 1)[0]
                self._entries.pop((owner, key), None)

    def drop_seller(self, owner: str) -> None:
        if not owner:
            return
        with self._lock:
            self._drop_epoch += 1
            for cache_key in [entry for entry in self._entries if entry[0] == owner]:
                self._entries.pop(cache_key, None)

    def has(self, owner: str, key: str) -> bool:
        _check_signed_key(key, owner)
        now = time.monotonic()
        with self._lock:
            kept = self._entries.get((owner, key))
            return kept is not None and (kept[1] - now) >= self.min_remaining_seconds


_signed_urls = SignedUrlCache()


def signed_url_cache() -> SignedUrlCache:
    return _signed_urls


def reset_signed_url_cache(
    *,
    max_entries: int = SIGNED_URL_CACHE_MAX,
    ttl_seconds: int = SIGNED_URL_TTL_SECONDS,
    min_remaining_seconds: int = SIGNED_URL_MIN_REMAINING_SECONDS,
) -> SignedUrlCache:
    """Replace the process signed-URL cache; tests use this to isolate runs and tune TTL/bounds."""
    global _signed_urls
    _signed_urls = SignedUrlCache(
        max_entries=max_entries,
        ttl_seconds=ttl_seconds,
        min_remaining_seconds=min_remaining_seconds,
    )
    return _signed_urls


def signed_url(key: str, token: str, *, owner: str) -> tuple[str, int]:
    """Return a reused short-lived signed Storage URL for ``owner``'s photo or rendition."""
    return signed_url_cache().get_or_mint(owner, key, token)


def thumbnail_signed_url(key: str, size: int, token: str, *, owner: str) -> tuple[str, int] | None:
    """Return a reused signed Storage URL for a kept thumbnail rendition if it exists in Storage.

    Returns ``None`` for non-kept sizes, renditions not yet written to Storage, or when
    Storage signing is temporarily unavailable, so the caller can fall back cleanly.
    """
    if size not in KEPT_THUMB_SIZES:
        return None
    try:
        return signed_url(rendition_key(key, size), token, owner=owner)
    except (PhotoObjectMissing, SignedUrlUnavailable):
        return None
