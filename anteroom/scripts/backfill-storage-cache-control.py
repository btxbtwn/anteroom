#!/usr/bin/env python3
"""Backfill private Storage cache metadata with server-side copies."""

import argparse
import base64
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from urllib.parse import quote

import httpx

from anteroom.services.hosted_photos import BUCKET, IMMUTABLE_CACHE_CONTROL


class BackfillError(Exception):
    """The run cannot safely advance to the next page."""


class Parser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        # argparse echoes unexpected values, which may contain keys or credentials.
        raise BackfillError


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise ValueError
    return number


def arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = Parser(prog='backfill-storage-cache-control.py', description=__doc__, allow_abbrev=False)
    parser.add_argument('--apply', action='store_true', help='Write changes. Default is a dry run.')
    parser.add_argument('--limit', type=positive_int, help='Maximum objects scanned this run.')
    parser.add_argument('--batch-size', type=positive_int, default=100, help='Objects per page (1–1000).')
    parser.add_argument('--bucket', default=BUCKET, help=f'Immutable-key bucket (default: {BUCKET}).')
    parser.add_argument('--cache-control', default=IMMUTABLE_CACHE_CONTROL,
                        help=f'Target Cache-Control (default: {IMMUTABLE_CACHE_CONTROL}).')
    parser.add_argument('--checkpoint', type=Path, help='Private cursor file to save and resume.')
    args = parser.parse_args(argv)
    if (args.batch_size > 1000 or not re.fullmatch(r'[A-Za-z0-9_-]+', args.bucket)
            or not re.fullmatch(r'[ -~]{1,256}', args.cache_control)
            or args.cache_control != args.cache_control.strip()):
        raise BackfillError
    return args


def request_json(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
    for delay in (0.0, 1.0, 2.0):
        if delay:
            sleep(delay)
        try:
            response = client.request(method, path, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            continue
        if response.status_code in {408, 429} or response.status_code >= 500:
            continue
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise BackfillError
        return payload
    raise BackfillError


def copy_metadata(client: httpx.Client, bucket: str, entry: dict, target: str) -> bool:
    key = entry['name']
    # /info returns metadata only. The list endpoint omits custom metadata.
    info = request_json(client, 'GET', f'object/info/authenticated/{bucket}/{quote(key, safe="/")}')
    if (info['name'] != key or info['id'] != entry['id']
            or info.get('is_versioned') or not info.get('version')):
        raise BackfillError
    if info.get('cache_control') == target:
        return False

    file_metadata = {'cacheControl': target}
    for field, response_field in (('mimetype', 'content_type'), ('contentEncoding', 'content_encoding')):
        if info.get(response_field) is not None:
            file_metadata[field] = info[response_field]

    headers = {'x-upsert': 'true'}
    custom = info.get('metadata')
    if custom is not None:
        headers['x-metadata'] = base64.b64encode(json.dumps(custom).encode()).decode('ascii')

    result = request_json(client, 'POST', 'object/copy', headers=headers, json={
        'bucketId': bucket,
        'sourceKey': key,
        'sourceVersionId': info['version'],
        'destinationKey': key,
        'copyMetadata': False,
        'metadata': file_metadata,
    })
    stored = result['metadata']
    # Storage's info endpoint converts legacy numeric strings to numbers.
    if (result['id'] != info['id'] or result['name'] != key
            or any(stored.get(field) != value for field, value in file_metadata.items())
            or str(stored.get('size')) != str(info.get('size'))
            or result.get('user_metadata') != custom):
        raise BackfillError
    return True


def save_cursor(path: Path, settings: list[str | bool], cursor: str) -> None:
    # The Storage cursor can encode a key. Keep it in a mode-0600 file.
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump({'settings': settings, 'cursor': cursor}, handle)
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def summarize(counts: dict[str, int], start: float) -> None:
    counters = ' '.join(f'{name}={count}' for name, count in counts.items())
    print(f'{counters} elapsed_s={monotonic() - start:.2f}', flush=True)


def scan(client: httpx.Client, args: argparse.Namespace, counts: dict[str, int], start: float) -> None:
    checkpoint = args.checkpoint
    settings = [str(client.base_url), args.bucket, args.cache_control, args.apply]
    cursor = None
    if checkpoint and checkpoint.exists():
        state = json.loads(checkpoint.read_text(encoding='utf-8'))
        cursor = state['cursor']
        if state['settings'] != settings or not isinstance(cursor, str) or not cursor:
            raise BackfillError
    if args.apply:
        bucket = request_json(client, 'GET', f'bucket/{args.bucket}')
        if bucket['id'] != args.bucket or bucket.get('versioning_status', 'DISABLED') != 'DISABLED':
            raise BackfillError

    while args.limit is None or counts['scanned'] < args.limit:
        page_size = args.batch_size
        if args.limit is not None:
            page_size = min(page_size, args.limit - counts['scanned'])
        body = {'limit': page_size, 'with_delimiter': False, 'sortBy': {'column': 'name', 'order': 'asc'}}
        if cursor is not None:
            body['cursor'] = cursor
        page = request_json(client, 'POST', f'object/list-v2/{args.bucket}', json=body)
        entries = page['objects']
        more = page['hasNext']
        next_cursor = page.get('nextCursor')
        if (not isinstance(entries, list) or len(entries) > page_size or page['folders']
                or not isinstance(more, bool)
                or (more and (not entries or not isinstance(next_cursor, str)
                              or not next_cursor or next_cursor == cursor))):
            raise BackfillError

        for entry in entries:
            counts['scanned'] += 1
            if (entry.get('metadata') or {}).get('cacheControl') == args.cache_control:
                counts['already_immutable'] += 1
                continue
            counts['eligible'] += 1
            if args.apply:
                if copy_metadata(client, args.bucket, entry, args.cache_control):
                    counts['updated'] += 1
                else:
                    counts['eligible'] -= 1
                    counts['already_immutable'] += 1

        if not more:
            if checkpoint:
                checkpoint.unlink(missing_ok=True)
            return
        cursor = next_cursor
        if checkpoint:
            save_cursor(checkpoint, settings, cursor)
        if args.limit is None or counts['scanned'] < args.limit:
            summarize(counts, start)


def main(argv: list[str] | None = None) -> int:
    start = monotonic()
    counts = dict(scanned=0, already_immutable=0, eligible=0, updated=0, failed=0)
    try:
        args = arguments(argv)
        origin = httpx.URL(os.environ['SUPABASE_URL'].strip().rstrip('/'))
        secret = os.environ['SUPABASE_SERVER_SECRET_KEY'].strip()
        if (not secret or not origin.host or origin.userinfo or origin.query or origin.fragment
                or origin.path != '/'
                or (origin.scheme != 'https' and not (
                    origin.scheme == 'http' and origin.host in {'localhost', '127.0.0.1', '::1'}
                ))):
            raise BackfillError
        headers = {'apikey': secret}
        if secret.count('.') == 2:  # Local/legacy Supabase service-role JWT.
            headers['Authorization'] = f'Bearer {secret}'
        with httpx.Client(base_url=f'{origin}/storage/v1/', headers=headers, timeout=30,
                          follow_redirects=False, trust_env=False) as client:
            scan(client, args, counts, start)
    except (Exception, KeyboardInterrupt):
        # HTTP, checkpoint and parsing errors can contain sensitive URLs or values.
        counts['failed'] += 1
    summarize(counts, start)
    return int(bool(counts['failed']))


if __name__ == '__main__':
    raise SystemExit(main())
