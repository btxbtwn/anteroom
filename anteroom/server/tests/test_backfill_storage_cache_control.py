import base64
import json
import runpy
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).parents[2] / 'scripts' / 'backfill-storage-cache-control.py'
TARGET = 'max-age=31536000'
SELLER = '3ef42fda-9ea0-4d67-a987-954a61431de4'
KEYS = [f'{SELLER}/test-draft/{number:032x}.jpg' for number in range(5)]
SECRET = 'synthetic-server-secret'


@pytest.fixture
def bucket_settings():
    return {'id': 'anteroom-photos', 'versioning_status': 'DISABLED'}


@pytest.fixture
def storage(monkeypatch, bucket_settings):
    main = runpy.run_path(str(SCRIPT))['main']
    monkeypatch.setenv('SUPABASE_URL', 'https://storage.example.test')
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', SECRET)
    metadata = dict(zip(KEYS, [TARGET, 'no-store', None, 'max-age=3600', 'no-store'], strict=True))
    pages = []
    copies = []
    failures = {}
    user_metadata = {'caption': 'test image'}

    def handle(request):
        assert request.headers['apikey'] == SECRET
        path = request.url.path
        if path == '/storage/v1/bucket/anteroom-photos':
            assert request.method == 'GET'
            return httpx.Response(200, json=bucket_settings)
        if path == '/storage/v1/object/list-v2/anteroom-photos':
            assert request.method == 'POST'
            body = json.loads(request.content)
            assert body['with_delimiter'] is False
            pages.append((body.get('cursor'), body['limit']))
            start = int(body.get('cursor', '0'))
            end = start + body['limit']
            objects = [
                {'id': str(index), 'name': key, 'metadata': {'cacheControl': metadata[key]}}
                for index, key in enumerate(KEYS[start:end], start)
            ]
            result = {'objects': objects, 'folders': [], 'hasNext': end < len(KEYS)}
            if result['hasNext']:
                result['nextCursor'] = str(end)
            return httpx.Response(200, json=result)
        if path.startswith('/storage/v1/object/info/authenticated/anteroom-photos/'):
            assert request.method == 'GET'
            key = path.rsplit('anteroom-photos/', 1)[1]
            return httpx.Response(200, json={
                'id': str(KEYS.index(key)), 'name': key, 'version': 'source-version',
                'cache_control': metadata[key], 'content_type': 'image/jpeg',
                'content_encoding': 'identity', 'metadata': user_metadata, 'size': 123,
            })
        assert path == '/storage/v1/object/copy'
        assert request.method == 'POST'
        assert request.headers['x-upsert'] == 'true'
        assert json.loads(base64.b64decode(request.headers['x-metadata'])) == user_metadata
        body = json.loads(request.content)
        key = body['sourceKey']
        copies.append(key)
        assert body == {
            'bucketId': 'anteroom-photos', 'sourceKey': key, 'destinationKey': key,
            'sourceVersionId': 'source-version', 'copyMetadata': False,
            'metadata': {
                'cacheControl': body['metadata']['cacheControl'],
                'mimetype': 'image/jpeg', 'contentEncoding': 'identity',
            },
        }
        if statuses := failures.get(key):
            status = statuses.pop(0)
            return httpx.Response(status, text=f'{key} {SECRET}')
        metadata[key] = body['metadata']['cacheControl']
        return httpx.Response(200, json={
            'id': str(KEYS.index(key)), 'name': key,
            'metadata': {**body['metadata'], 'size': 123}, 'user_metadata': user_metadata,
        })

    client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setitem(main.__globals__, 'sleep', lambda _seconds: None)
    return main, pages, copies, failures


def test_dry_run_and_apply_skip_target(storage, capsys):
    run, pages, copies, _ = storage
    assert run(['--batch-size', '2']) == 0
    assert copies == []
    assert pages == [(None, 2), ('2', 2), ('4', 2)]
    assert 'scanned=5 already_immutable=1 eligible=4 updated=0 failed=0' in capsys.readouterr().out

    assert run(['--apply']) == 0
    assert copies == KEYS[1:]
    assert 'scanned=5 already_immutable=1 eligible=4 updated=4 failed=0' in capsys.readouterr().out
    assert run([]) == 0
    assert 'scanned=5 already_immutable=5 eligible=0 updated=0 failed=0' in capsys.readouterr().out


def test_limit_resume_and_custom_cache_control(storage, tmp_path, capsys):
    run, pages, copies, _ = storage
    checkpoint = tmp_path / 'cursor.json'
    args = ['--apply', '--cache-control', 'max-age=600', '--checkpoint', str(checkpoint)]
    assert run([*args, '--batch-size', '3', '--limit', '2']) == 0
    assert pages == [(None, 2)]
    assert copies == KEYS[:2]
    assert checkpoint.stat().st_mode & 0o777 == 0o600
    # A dry-run never consumes a checkpoint written by an applying run.
    assert run(args[1:]) == 1
    assert run([*args, '--batch-size', '2']) == 0
    assert pages == [(None, 2), ('2', 2), ('4', 2)]
    assert copies == KEYS
    assert not checkpoint.exists()
    assert 'scanned=3 already_immutable=0 eligible=3 updated=3 failed=0' in capsys.readouterr().out


def test_retries_and_failed_page_can_resume_without_logging_keys(storage, tmp_path, capsys):
    run, pages, copies, failures = storage
    failures[KEYS[1]] = [429, 503]
    failures[KEYS[3]] = [403]
    args = ['--apply', '--batch-size', '2', '--checkpoint', str(tmp_path / 'cursor.json')]
    assert run(args) == 1
    assert copies == [KEYS[1]] * 3 + KEYS[2:4]
    captured = capsys.readouterr()
    assert captured.out.splitlines()[-1].startswith('scanned=4 already_immutable=1 eligible=3 updated=2 failed=1 ')
    assert captured.err == ''
    assert all(value not in captured.out for value in [SELLER, 'test-draft', SECRET])
    assert run(args) == 0
    assert pages == [(None, 2), ('2', 2), ('2', 2), ('4', 2)]
    assert copies[-2:] == KEYS[3:]


def test_invalid_argument_and_exhausted_retries_report_only_counts(storage, capsys):
    run, pages, copies, failures = storage
    assert run(['--unexpected', KEYS[0], SECRET]) == 1
    assert run(['--app']) == 1
    assert pages == copies == []
    failures[KEYS[1]] = [503] * 4
    assert run(['--apply']) == 1
    assert copies == [KEYS[1]] * 3
    captured = capsys.readouterr()
    assert captured.err == ''
    assert captured.out.splitlines()[-1].startswith('scanned=2 already_immutable=1 eligible=1 updated=0 failed=1 ')
    assert all(value not in captured.out for value in [SELLER, 'test-draft', SECRET])


def test_apply_refuses_a_versioned_bucket(storage, bucket_settings):
    run, pages, copies, _ = storage
    bucket_settings['versioning_status'] = 'ENABLED'
    assert run(['--apply']) == 1
    assert pages == copies == []
