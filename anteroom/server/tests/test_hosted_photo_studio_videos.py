"""AI Studio and listing videos on the web, under two seller identities.

Photoroom is never reached (sandbox mode draws its stand-in) and Storage is a
fake that checks every key stays in the calling seller's own folder.
"""
import asyncio
import io
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from anteroom.models.conversation import Photo
from anteroom.models.listing_video import ListingVideo
from anteroom.services import hosted_photos, hosted_videos

CLIP = (Path(__file__).parent / 'fixtures' / 'listing-video.mp4').read_bytes()


def _jpeg(size=(200, 100), color='red') -> bytes:
    image = io.BytesIO()
    Image.new('RGB', size, color).save(image, 'JPEG')
    return image.getvalue()


def test_hosted_ai_studio_keeps_the_private_original_and_resets(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    monkeypatch.setenv('ANTEROOM_SANDBOX', '1')
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Studio'}).json()['id']
    stored = {}

    def storage(method, key, token, data=None, **_kw):
        assert key.startswith(f'{USER_ID}/{identity}/')
        # Uploads also keep thumbnails (#2710); this test follows the photos only.
        if method == 'POST' and '.t' not in key.rsplit('/', 1)[-1]:
            stored[key] = data
        if method == 'DELETE':
            stored.pop(key, None)
        return stored.get(key, b'')

    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    photo_id = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=_jpeg()).json()['id']
    original_key = next(iter(stored))
    path = f'/api/conversations/{identity}/photos/studio'
    reviewed = client.get(f'/api/conversations/{identity}/photos', headers=alice).json()
    version = reviewed[0]['url'].partition('?v=')[2]
    payload = {'photo_ids': [photo_id], 'options': {'flat_lay': True, 'background': '#F5F0E6'},
               'review': {'photo_versions': {photo_id: version}}}

    # Another seller cannot run AI Studio on this photo.
    refused = client.post(path, headers=bob, json=payload)
    assert refused.status_code in (200, 404)
    if refused.status_code == 200:
        assert refused.json()['photos'] == [] and refused.json()['errors'][0]['detail'] in ('Photo not found', 'Listing not found')
    assert len(stored) == 1

    response = client.post(path, headers=alice, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()['errors'] == []
    saved = response.json()['photos'][0]
    studio_key = saved['edits']['studio']['key']
    assert studio_key.startswith(f'{USER_ID}/{identity}/')
    assert saved['edits']['studio']['options']['remove_background'] is True
    # The upload and the AI Studio result (reused directly without a duplicate rendered copy).
    assert len(stored) == 2 and original_key in stored and studio_key in stored

    reset = client.delete(f'/api/conversations/{identity}/photos/{photo_id}/edits', headers=alice)
    assert reset.status_code == 200, reset.text
    assert list(stored) == [original_key]
    with Session(engine) as db:
        assert db.get(Photo, photo_id).stored_filename == original_key


def test_hosted_ai_studio_result_is_deleted_with_its_photo(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, _engine = cloud
    monkeypatch.setenv('ANTEROOM_SANDBOX', '1')
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Studio delete'}).json()['id']
    stored = {}

    def storage(method, key, token, data=None, **_kw):
        # Uploads also keep thumbnails (#2710); this test follows the photos only.
        if method == 'POST' and '.t' not in key.rsplit('/', 1)[-1]:
            stored[key] = data
        if method == 'DELETE':
            stored.pop(key, None)
        return stored.get(key, b'')

    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    photo_id = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=_jpeg()).json()['id']
    assert client.post(f'/api/conversations/{identity}/photos/studio', headers=alice,
                       json={'photo_ids': [photo_id], 'options': {'remove_background': True}}).status_code == 200
    assert len(stored) == 2
    assert client.delete(f'/api/conversations/{identity}/photos/{photo_id}', headers=alice).status_code == 200
    assert stored == {}


def test_hosted_ai_studio_reuses_upload_and_preserves_studio_across_manual_edits(cloud, signing_keys, monkeypatch):  # noqa: F811
    """AI Studio reuses its uploaded result directly, keeps studio_key alive across manual edits, and resets cleanly."""
    client, engine = cloud
    monkeypatch.setenv('ANTEROOM_SANDBOX', '1')
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Studio lifecycle'}).json()['id']
    stored: dict[str, bytes] = {}
    calls: list[tuple[str, str]] = []

    def storage(method, key, token, data=None, **_kw):
        is_thumb = '.t' in key.rsplit('/', 1)[-1]
        if not is_thumb:
            calls.append((method, key))
        if method == 'POST' and not is_thumb:
            stored[key] = data
        elif method == 'DELETE' and not is_thumb:
            stored.pop(key, None)
        return stored.get(key, b'')

    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    photo_id = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=_jpeg()).json()['id']
    original_key = next(iter(stored))

    # 1. AI Studio save: 1 GET (to send to Photoroom), 1 PUT (studio result), 0 re-reads of original_key, 2 objects total.
    calls.clear()
    studio_resp = client.post(
        f'/api/conversations/{identity}/photos/studio',
        headers=alice,
        json={'photo_ids': [photo_id], 'options': {'remove_background': True, 'background': '#FFFFFF'}},
    )
    assert studio_resp.status_code == 200, studio_resp.text
    saved = studio_resp.json()['photos'][0]
    studio_key = saved['edits']['studio']['key']
    assert len(stored) == 2 and original_key in stored and studio_key in stored
    assert [m for m, _k in calls if m == 'POST'] == ['POST']
    assert [k for m, k in calls if m == 'GET'] == [original_key]
    with Session(engine) as db:
        row = db.get(Photo, photo_id)
        assert row is not None and row.stored_filename == studio_key and row.source_filename == original_key

    # 2. Manual edit #1 on top (rotate): studio_key MUST remain in Storage (not deleted as superseded).
    calls.clear()
    rot_resp = client.put(
        f'/api/conversations/{identity}/photos/{photo_id}/edits',
        headers=alice,
        json={**saved['edits'], 'rotate': 90},
    )
    assert rot_resp.status_code == 200, rot_resp.text
    assert studio_key in stored
    assert len(stored) == 3
    assert [k for m, k in calls if m == 'DELETE'] == []
    with Session(engine) as db:
        first_manual_key = db.get(Photo, photo_id).stored_filename
        assert first_manual_key != studio_key

    # 3. Manual edit #2 on top (crop + rotate): succeeds using studio_key and deletes only first_manual_key.
    calls.clear()
    crop_resp = client.put(
        f'/api/conversations/{identity}/photos/{photo_id}/edits',
        headers=alice,
        json={**rot_resp.json()['edits'], 'crop': {'x': 0.1, 'y': 0.1, 'width': 0.8, 'height': 0.8}},
    )
    assert crop_resp.status_code == 200, crop_resp.text
    assert studio_key in stored
    assert first_manual_key not in stored
    assert len(stored) == 3
    assert [k for m, k in calls if m == 'DELETE'] == [first_manual_key]

    # 4. Clear manual edits back to studio-only: reuses studio_key with 0 duplicate PUTs, deletes manual edit #2.
    with Session(engine) as db:
        second_manual_key = db.get(Photo, photo_id).stored_filename
    calls.clear()
    studio_only_resp = client.put(
        f'/api/conversations/{identity}/photos/{photo_id}/edits',
        headers=alice,
        json={'studio': saved['edits']['studio']},
    )
    assert studio_only_resp.status_code == 200, studio_only_resp.text
    assert len(stored) == 2 and studio_key in stored and original_key in stored
    assert [m for m, _k in calls if m == 'POST'] == []
    assert [k for m, k in calls if m == 'DELETE'] == [second_manual_key]

    # 5. Reset: deletes studio_key cleanly ONCE and restores original_key.
    calls.clear()
    reset_resp = client.delete(f'/api/conversations/{identity}/photos/{photo_id}/edits', headers=alice)
    assert reset_resp.status_code == 200, reset_resp.text
    assert list(stored) == [original_key]
    assert [k for m, k in calls if m == 'DELETE'] == [studio_key]
    with Session(engine) as db:
        row = db.get(Photo, photo_id)
        assert row is not None and row.stored_filename == original_key and row.source_filename is None


class FakeStorage:
    """Supabase Storage's object, sign and delete calls, kept in memory."""

    def __init__(self):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        prefix = f'/storage/v1/object/{hosted_photos.BUCKET}'
        if request.method == 'POST' and path.startswith('/storage/v1/object/sign/'):
            key = path.removeprefix(f'/storage/v1/object/sign/{hosted_photos.BUCKET}/')
            if key not in self.objects:
                return httpx.Response(404, json={'error': 'not found'})
            return httpx.Response(200, json={'signedURL': f'/object/sign/{hosted_photos.BUCKET}/{key}?token=t'})
        if request.method == 'POST':
            self.objects[path.removeprefix(prefix + '/')] = (request.read(), request.headers['content-type'])
            return httpx.Response(200, json={'Key': path})
        if request.method == 'GET':
            found = self.objects.get(path.removeprefix(prefix + '/'))
            return httpx.Response(200, content=found[0]) if found else httpx.Response(404)
        if request.method == 'DELETE':
            import json
            for key in json.loads(request.read())['prefixes']:
                self.objects.pop(key, None)
            return httpx.Response(200, json=[])
        return httpx.Response(405)


def test_hosted_listing_videos_upload_play_select_and_delete(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    monkeypatch.setenv('SUPABASE_PUBLISHABLE_KEY', 'publishable')
    fake = FakeStorage()
    monkeypatch.setattr(hosted_videos, '_storage', httpx.Client(transport=httpx.MockTransport(fake)))
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Video'}).json()['id']
    base = f'/api/conversations/{identity}/videos'

    assert client.get('/api/runtime', headers=alice).json()['features'].count('listing_videos') == 1
    assert client.post(base, headers=bob, files={'file': ('clip.mp4', CLIP, 'video/mp4')}).status_code == 404
    not_video = client.post(base, headers=alice, files={'file': ('notes.mp4', b'not a video', 'video/mp4')})
    assert not_video.status_code == 400
    uploaded = client.post(base, headers=alice, files={'file': ('clip.mp4', CLIP, 'video/mp4')})
    assert uploaded.status_code == 200, uploaded.text
    video = uploaded.json()
    assert video['duration_seconds'] > 0 and video['size_bytes'] == len(CLIP)
    [(key, (data, mime))] = fake.objects.items()
    assert key.startswith(f'{USER_ID}/{identity}/') and key.endswith('.video')
    assert data == CLIP and mime.startswith('video/')
    with Session(engine) as db:
        assert db.get(ListingVideo, video['id']).user_id == USER_ID

    library = client.get(base, headers=alice).json()
    assert [row['id'] for row in library['videos']] == [video['id']]
    assert library['max_bytes'] == hosted_videos.MAX_BYTES
    assert client.get(base, headers=bob).status_code == 404

    link = client.get(f"/api/videos/{video['id']}/link", headers=alice)
    assert link.status_code == 200, link.text
    assert link.json()['url'].startswith('https://project.supabase.co/storage/v1/object/sign/anteroom-photos/')
    assert client.get(f"/api/videos/{video['id']}/link", headers=bob).status_code == 404

    # A listing may select the video for a marketplace that takes one, never another listing's.
    save = client.put(f'/api/conversations/{identity}/listing', headers=alice, json={
        'listing': {'title': 'Video', 'poshmark_specifics': {'videoId': video['id']}}, 'expected_revision_id': ''})
    assert save.status_code == 200, save.text
    revision = save.json()['revision_id']
    foreign = client.put(f'/api/conversations/{identity}/listing', headers=alice, json={
        'listing': {'title': 'Video', 'poshmark_specifics': {'videoId': 'someone-else'}}, 'expected_revision_id': revision})
    assert foreign.status_code == 422
    mercari = client.put(f'/api/conversations/{identity}/listing', headers=alice, json={
        'listing': {'title': 'Video', 'mercari_specifics': {'videoId': video['id']}}, 'expected_revision_id': revision})
    assert mercari.status_code == 422

    # Still selected on Poshmark: it cannot be deleted yet.
    assert client.delete(f"{base}/{video['id']}", headers=alice).status_code == 409
    cleared = client.put(f'/api/conversations/{identity}/listing', headers=alice, json={
        'listing': {'title': 'Video', 'poshmark_specifics': {'videoId': ''}}, 'expected_revision_id': revision})
    assert cleared.status_code == 200, cleared.text
    assert client.delete(f"{base}/{video['id']}", headers=bob).status_code == 404
    assert client.delete(f"{base}/{video['id']}", headers=alice).json() == {'ok': True}
    assert fake.objects == {}


def test_video_keys_stay_in_the_sellers_folder():
    key = hosted_videos.new_key(USER_ID, 'listing1')
    assert hosted_videos.check_key(key, USER_ID, 'listing1') == key
    for bad in (key.replace(USER_ID, BOB), key.replace('.video', '.jpg'), f'{USER_ID}/../x/{"0" * 32}.video'):
        with pytest.raises(HTTPException):
            hosted_videos.check_key(bad, USER_ID)
    with pytest.raises(HTTPException):
        hosted_videos.check_key(key, USER_ID, 'listing2')


def test_relayed_poshmark_command_carries_a_signed_video_link(monkeypatch):
    from anteroom.services import hosted_browser_relay

    monkeypatch.setattr(hosted_videos, 'signed_url', lambda key: f'https://p.supabase.co/storage/v1/object/sign/anteroom-photos/{key}?token=t')
    command = {'type': 'marketplace.execute', 'job_id': 'j1',
               'payload': {'marketplace': 'poshmark', 'video': {'id': 'v1', 'stored_filename': 'u/l/k.video', 'url': '/api/videos/v1'}}}
    linked = asyncio.run(hosted_browser_relay.with_video_link(command))
    assert linked['payload']['video']['download_url'].endswith('u/l/k.video?token=t')
    assert linked['payload']['video']['url'] == '/api/videos/v1'
    assert 'download_url' not in command['payload']['video']
    other = {'type': 'marketplace.delete', 'payload': {'video': {'stored_filename': 'x'}}}
    assert asyncio.run(hosted_browser_relay.with_video_link(other)) is other

    def broken(_key):
        raise RuntimeError('storage down')

    monkeypatch.setattr(hosted_videos, 'signed_url', broken)
    assert asyncio.run(hosted_browser_relay.with_video_link(command)) is command


@pytest.mark.parametrize("stage", ["upload", "insert"])
def test_video_cancellation_waits_for_file_ownership(monkeypatch, stage):
    from types import SimpleNamespace
    from fastapi import UploadFile
    from threading import Event
    from anteroom.routes import hosted_listing_videos as route
    from anteroom.services import service_context

    entered, release = Event(), Event()
    stored, rows = set(), set()

    def gate(where):
        if stage == where:
            entered.set()
            assert release.wait(5)

    def store(key, path, _mime):
        gate("upload")
        assert path.read_bytes() == CLIP
        stored.add(key)

    async def session(_request, work, *args):
        if work is route._insert:
            await asyncio.to_thread(gate, "insert")
            rows.add(args[1])
        if work is route._saved:
            return args[0] in rows

    async def noop(_request):
        pass

    monkeypatch.setattr(route, "in_seller_session", session)
    monkeypatch.setattr(service_context, "current", lambda: SimpleNamespace(seller_id=USER_ID, acting_user_id=USER_ID))
    monkeypatch.setattr(hosted_videos, "upload", store)
    monkeypatch.setattr(hosted_videos, "delete", stored.discard)
    monkeypatch.setattr(route, "release_upload_slot", noop)

    async def run():
        task = asyncio.create_task(route.upload("listing1", None, UploadFile(io.BytesIO(CLIP), filename="clip.mp4")))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(rows) == 1 and rows == stored

    asyncio.run(run())


def test_hosted_video_rejects_unsupported_mime_before_storage_upload_and_streams_reads(cloud, signing_keys, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from anteroom.services import listing_videos, service_context

    client, _engine = cloud
    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    monkeypatch.setenv('SUPABASE_PUBLISHABLE_KEY', 'publishable')
    fake = FakeStorage()
    monkeypatch.setattr(hosted_videos, '_storage', httpx.Client(transport=httpx.MockTransport(fake)))
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Mime Check'}).json()['id']
    base = f'/api/conversations/{identity}/videos'

    # L5: unsupported MIME (e.g. video/webm) fails with 400 BEFORE touching Storage.
    class _WebmMeta:
        def get(self, key, default=None):
            from datetime import timedelta
            return {'duration': timedelta(seconds=5), 'width': 640, 'height': 480, 'mime_type': 'video/webm'}.get(key, default)

    with monkeypatch.context() as mp:
        mp.setattr(listing_videos, 'extractMetadata', lambda _parser: _WebmMeta())
        refused = client.post(base, headers=alice, files={'file': ('clip.webm', CLIP, 'video/webm')})
    assert refused.status_code == 400
    assert 'not supported' in refused.json()['detail'].lower()
    assert fake.objects == {}

    # Upload a real MP4, then stream-read it via open_verified_video without calling hosted_videos.read.
    uploaded = client.post(base, headers=alice, files={'file': ('clip.mp4', CLIP, 'video/mp4')})
    assert uploaded.status_code == 200
    video = uploaded.json()
    key = next(iter(fake.objects))
    monkeypatch.setattr(hosted_videos, 'read', lambda _k: (_ for _ in ()).throw(AssertionError('must stream, not read()')))
    import hashlib
    video_desc = {**video, 'stored_filename': key, 'checksum': hashlib.sha256(CLIP).hexdigest()}
    ctx = SimpleNamespace(seller_id=USER_ID, acting_user_id=USER_ID, photos=SimpleNamespace(storage_token=lambda: 'tok'))
    monkeypatch.setattr(service_context, 'current', lambda: ctx)
    with listing_videos.open_verified_video(video_desc) as local_path:
        assert local_path.read_bytes() == CLIP
    assert not local_path.exists()
