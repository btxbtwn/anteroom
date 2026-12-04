"""Server-side Storage access for verified, durable seller work.

The server credential bypasses Storage RLS, so this boundary independently
requires the current seller and validates the complete object namespace.
Foreground HTTP photo routes continue using their seller's session JWT.
"""
import os
import re

import httpx
from fastapi import HTTPException

from anteroom.services import hosted_photo_cache, hosted_photos
from anteroom.services.hosted_photos import BUCKET, IMMUTABLE_CACHE_CONTROL, check_key, with_renditions
from anteroom.services.service_context import current


def checked_photo_key(key: str, owner: str) -> str:
    parts = key.split('/')
    if len(parts) != 3 or parts[0] != owner or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', parts[1]):
        raise HTTPException(404, 'Photo not found')
    check_key(key, owner, parts[1])
    return key


def photo_call(method: str, key: str, data: bytes | None = None, *, timeout: float = 30) -> bytes:
    """One Storage call on the server key for the current seller. HEAD asks whether it exists, moving no bytes."""
    context = current()
    if context is None:
        raise RuntimeError('Background Storage requires a verified seller context')
    checked_photo_key(key, context.seller_id)
    if method not in {'GET', 'HEAD', 'POST', 'DELETE'}:
        raise ValueError('Unsupported photo operation')
    kept = hosted_photo_cache.cache()
    if method == 'GET':
        cached = kept.read(key, context.seller_id)
        if cached is not None:
            return cached
    secret, origin = _server_storage()
    url = f'{origin}/storage/v1/object/{BUCKET}'
    if method != 'DELETE':
        url += '/' + key
    if method == 'DELETE':
        renditions = with_renditions(key)
        kept.drop(renditions)
        hosted_photos.signed_url_cache().drop(renditions)
    try:
        response = hosted_photos._request(method, url, headers={
            'apikey': secret,
            'Content-Type': 'application/json' if method == 'DELETE' else 'image/jpeg',
            **({'Cache-Control': IMMUTABLE_CACHE_CONTROL, 'x-upsert': 'true'} if method == 'POST' else {}),
        }, timeout=timeout, json={'prefixes': with_renditions(key)} if method == 'DELETE' else None,
                                          content=None if method == 'DELETE' else data)
    except httpx.HTTPError:
        raise HTTPException(503, 'Background photo storage is temporarily unavailable') from None
    if method == 'DELETE':
        # Again after the answer, in case a GET or sign in flight kept it meanwhile.
        renditions = with_renditions(key)
        kept.drop(renditions)
        hosted_photos.signed_url_cache().drop(renditions)
    if response.status_code == 404 or (method == 'HEAD' and response.status_code == 400):
        if method == 'DELETE':
            return b''
        raise HTTPException(404, 'Photo not found')
    if not response.is_success:
        raise HTTPException(503, 'Could not access the saved photo')
    if method in {'GET', 'POST'}:
        kept.keep(key, (data or b'') if method == 'POST' else response.content)
    return response.content


def _server_storage() -> tuple[str, str]:
    secret = os.environ.get('SUPABASE_SERVER_SECRET_KEY', '')
    origin = os.environ.get('SUPABASE_URL', '').rstrip('/')
    if not secret or not origin:
        raise HTTPException(503, 'Background photo storage is not configured')
    return secret, origin
