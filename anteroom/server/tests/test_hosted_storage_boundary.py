"""The privileged Storage credential may touch only the execution's namespace."""
from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException

from anteroom.services import hosted_photos, hosted_storage, service_context
from test_service_context import runtime

OWNER = 'a7a5ee16-9850-49ba-b5bd-83b8be54df46'
KEY = f'{OWNER}/draft_1/{"b" * 32}.jpg'


@pytest.mark.parametrize('key', [
    KEY.replace(OWNER, 'another-seller'), KEY.replace('draft_1', '..'),
    KEY.replace('draft_1', '%2e%2e'), KEY + '/extra', KEY.replace('.jpg', '.png'),
    KEY.replace('draft_1', 'draft?x=1'), KEY.replace('draft_1', 'draft#fragment'),
])
def test_foreign_and_malformed_keys_never_reach_storage(monkeypatch, key):
    request = Mock(side_effect=AssertionError('No privileged call'))
    monkeypatch.setattr(hosted_photos._storage, 'request', request)
    with service_context.use(runtime(OWNER)), pytest.raises(HTTPException) as error:
        hosted_storage.photo_call('GET', key)
    assert error.value.status_code == 404
    request.assert_not_called()


def test_background_storage_requires_verified_context(monkeypatch):
    request = Mock()
    monkeypatch.setattr(hosted_photos._storage, 'request', request)
    with pytest.raises(RuntimeError, match='verified seller'):
        hosted_storage.photo_call('GET', KEY)
    request.assert_not_called()


@pytest.mark.parametrize('method', ['GET', 'POST', 'DELETE'])
def test_background_storage_uses_server_apikey_without_a_user_bearer(monkeypatch, method):
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    request = Mock(return_value=httpx.Response(200, content=b'photo'))
    monkeypatch.setattr(hosted_photos._storage, 'request', request)
    with service_context.use(runtime(OWNER)):
        assert hosted_storage.photo_call(method, KEY, b'input') == b'photo'
    args, options = request.call_args
    assert args[0] == method
    assert options['headers']['apikey'] == 'fake-server-credential'
    assert 'Authorization' not in options['headers']
    assert options['follow_redirects'] is False
    if method == 'DELETE':
        # A photo's kept thumbnails go with it.
        assert options['json'] == {'prefixes': [KEY, KEY[:-4] + '.t96.jpg', KEY[:-4] + '.t192.jpg', KEY[:-4] + '.t384.jpg']}
    else:
        assert args[1].endswith('/' + KEY)
    if method == 'POST':
        assert options['headers'].get('Cache-Control') == 'max-age=31536000'
    elif method == 'GET':
        assert 'Cache-Control' not in options['headers']


def test_storage_and_video_uploads_set_immutable_cache_control_and_gets_allow_cdn(monkeypatch, tmp_path):
    """Immutable Storage uploads set long max-age; GET reads omit no-store so Smart CDN serves hits (#2652)."""
    from anteroom.services import hosted_videos

    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_PUBLISHABLE_KEY', 'fake-publishable-key')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')

    captured = []

    def fake_request(method, url, **kwargs):
        captured.append((method, url, kwargs))
        return httpx.Response(200, content=b'bytes')

    monkeypatch.setattr(hosted_photos._storage, 'request', fake_request)
    hosted_photos.storage_call('POST', KEY, 'seller-jwt', b'jpg-data')
    hosted_photos.storage_call('GET', KEY, 'seller-jwt')
    assert captured[0][2]['headers'].get('Cache-Control') == 'max-age=31536000'
    assert 'Cache-Control' not in captured[1][2]['headers']

    video_key = f'{OWNER}/draft_1/{"c" * 32}.video'
    video_file = tmp_path / 'clip.mp4'
    video_file.write_bytes(b'video-bytes')
    video_posts = []
    video_gets = []

    def fake_post(url, **kwargs):
        video_posts.append((url, kwargs))
        return httpx.Response(200, content=b'')

    def fake_get(url, **kwargs):
        video_gets.append((url, kwargs))
        return httpx.Response(200, content=b'video-bytes')

    monkeypatch.setattr(hosted_photos._storage, 'post', fake_post)
    monkeypatch.setattr(hosted_photos._storage, 'get', fake_get)
    with service_context.use(runtime(OWNER)):
        hosted_videos.upload(video_key, video_file, 'video/mp4')
        assert hosted_videos.read(video_key) == b'video-bytes'
    assert video_posts[0][1]['headers'].get('Cache-Control') == 'max-age=31536000'
    assert 'Cache-Control' not in video_gets[0][1]['headers']


def test_storage_failure_does_not_reflect_provider_details(monkeypatch):
    monkeypatch.setenv('SUPABASE_SERVER_SECRET_KEY', 'fake-server-credential')
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    monkeypatch.setattr(hosted_photos._storage, 'request', Mock(side_effect=httpx.ConnectError('sensitive diagnostic')))
    with service_context.use(runtime(OWNER)), pytest.raises(HTTPException) as error:
        hosted_storage.photo_call('GET', KEY)
    assert error.value.status_code == 503
    assert 'sensitive' not in str(error.value)
