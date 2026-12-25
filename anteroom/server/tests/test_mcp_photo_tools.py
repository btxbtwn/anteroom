"""MCP tools that put photos on a listing: inline, by a single-use upload link, and the cover."""
from __future__ import annotations

import base64
import io
import json
import re
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.job import Job, JobEvent, VendooDraftCache
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.mcp_photo_upload import McpPhotoUpload
from anteroom.models.mcp_token import McpAccessToken
from anteroom.services import hosted_photos, mcp_http, mcp_photo_tools, mcp_tokens
from anteroom.services.photo_store import photo_store

PHOTO_TOOLS = {"add_listing_photos", "create_photo_upload_url", "set_cover_photo", "crop_listing_photos"}


@pytest.fixture(autouse=True)
def _clean():
    from anteroom.models.listing_evidence import ListingCorrection, SaleSnapshot
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.models.sourcing import SourceBox

    with SessionLocal() as db:
        for model in (McpPhotoUpload, McpAccessToken, BackgroundTask, ListingCorrection, SaleSnapshot, Message,
                      JobEvent, VendooDraftCache, Job,
                      MarketplaceSale, MarketplaceListing, Photo, Listing, ListingRevision, Conversation, SourceBox):
            db.query(model).delete()
        db.commit()
    mcp_tokens.clear_auth_failures()
    yield
    mcp_tokens.clear_auth_failures()


def _rpc(client, method, params=None, extra_headers=None):
    return client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                       headers=extra_headers or {})


def _call(client, name, arguments, extra_headers=None):
    resp = _rpc(client, "tools/call", {"name": name, "arguments": arguments}, extra_headers)
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert [item["type"] for item in result["content"]] == ["text"], result
    text = result["content"][0]["text"]
    if result["isError"]:
        return {"error": text}, True
    return json.loads(text), False


def _jpeg(width=640, height=480, color="navy", orientation=None) -> bytes:
    out = io.BytesIO()
    kwargs = {}
    if orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = orientation
        kwargs["exif"] = exif
    Image.new("RGB", (width, height), color).save(out, "JPEG", **kwargs)
    return out.getvalue()


def _png(width=300, height=200) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (width, height), (255, 0, 0, 128)).save(out, "PNG")
    return out.getvalue()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _draft(client, title="Wool coat", extra_headers=None) -> str:
    made, error = _call(client, "create_draft_listing", {"title": title}, extra_headers)
    assert not error, made
    return made["conversation_id"]


def _listing_photos(conv_id):
    with SessionLocal() as db:
        return db.query(Photo).filter(Photo.conversation_id == conv_id).order_by(Photo.display_order).all()


# ---------------------------------------------------------------------------
# Catalog and permissions
# ---------------------------------------------------------------------------


def test_photo_tools_are_listed_and_need_listings_write():
    names = {tool["name"] for tool in mcp_http.tool_definitions()}
    assert PHOTO_TOOLS <= names
    for name in PHOTO_TOOLS:
        assert mcp_http.TOOL_PERMISSIONS[name] == ("listings", "write")
    create = next(t for t in mcp_http.tool_definitions() if t["name"] == "create_draft_listing")
    assert "add_listing_photos" in create["description"]
    assert "create_photo_upload_url" in create["description"]

    client = TestClient(app)
    conv_id = _draft(client)
    made = client.post("/api/settings/mcp-tokens", json={"name": "Reader", "permissions": {"listings": "read"}})
    reader = {"Authorization": f"Bearer {made.json()['token']}"}
    listed = {t["name"] for t in _rpc(client, "tools/list", extra_headers=reader).json()["result"]["tools"]}
    assert not PHOTO_TOOLS & listed
    for name, args in [
        ("add_listing_photos", {"conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}]}),
        ("create_photo_upload_url", {"conversation_id": conv_id}),
        ("set_cover_photo", {"conversation_id": conv_id, "photo_id": "x"}),
        ("crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"}),
    ]:
        refused, error = _call(client, name, args, reader)
        assert error and f"not allowed to use {name}" in refused["error"]
    assert _listing_photos(conv_id) == []
    with SessionLocal() as db:
        assert db.query(McpPhotoUpload).count() == 0


# ---------------------------------------------------------------------------
# add_listing_photos
# ---------------------------------------------------------------------------


def test_add_listing_photos_saves_like_an_app_upload():
    client = TestClient(app)
    conv_id = _draft(client)
    portrait = _jpeg(800, 400, orientation=6)  # A phone's portrait shot: stored sideways, EXIF says turn.
    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [
            {"data": _b64(portrait), "filename": "front.jpg"},
            # A declared type is not trusted: this is a PNG, and it is stored as one.
            {"data": "data:image/jpeg;base64," + _b64(_png()), "filename": "../../etc/tag.jpg", "mime_type": "image/jpeg"},
        ],
    })
    assert not error, added
    assert added["published"] is False and added["pushed_to_marketplaces"] is False
    rows = _listing_photos(conv_id)
    assert [p.id for p in rows] == added["added_photo_ids"]
    assert added["photo_count"] == 2
    assert [p.mime_type for p in rows] == ["image/jpeg", "image/png"]
    assert rows[1].stored_filename.endswith(".png")
    assert "/" not in rows[1].original_filename and ".." not in rows[1].original_filename
    assert photo_store().read(rows[0].stored_filename) == portrait
    # The app's own thumbnail and the agent's view both stand the photo upright.
    thumb = client.get(f"/api/photos/{rows[0].id}/thumb?size=192")
    assert thumb.status_code == 200
    with Image.open(io.BytesIO(thumb.content)) as image:
        assert image.height > image.width

    more, error = _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}]})
    assert not error, more
    assert [p.display_order for p in _listing_photos(conv_id)] == [0, 1, 2]


@pytest.mark.parametrize(("photo", "message"), [
    ({"data": "not base64!!"}, "base64"),
    ({"data": _b64(b"hello, I am text pretending to be a photo"), "mime_type": "image/jpeg"}, "JPEG, PNG, WebP or HEIC"),
    ({"data": _b64(b"GIF89a" + b"\x00" * 64)}, "JPEG, PNG, WebP or HEIC"),
    ({"data": ""}, "data"),
    ("just a string", "object"),
])
def test_add_listing_photos_refuses_what_is_not_a_photo(photo, message):
    client = TestClient(app)
    conv_id = _draft(client)
    refused, error = _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": [photo]})
    assert error and message in refused["error"], refused
    assert _listing_photos(conv_id) == []


def test_add_listing_photos_names_a_photo_that_does_not_decode_and_keeps_the_others():
    client = TestClient(app)
    conv_id = _draft(client)
    broken = _jpeg()[:200]  # A JPEG header with the picture cut off.
    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}, {"data": _b64(broken)}],
    })
    assert not error, added
    assert len(added["added_photo_ids"]) == 1
    assert added["failed"] and "Photo 2" in added["failed"][0]
    assert len(_listing_photos(conv_id)) == 1


def test_add_listing_photos_respects_limits(monkeypatch):
    client = TestClient(app)
    conv_id = _draft(client)
    too_many = [{"data": _b64(_jpeg())}] * (mcp_photo_tools.MAX_INLINE_PHOTOS + 1)
    refused, error = _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": too_many})
    assert error and "create_photo_upload_url" in refused["error"]

    monkeypatch.setattr(mcp_photo_tools, "MAX_PHOTO_COUNT", 2)
    _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}]})
    refused, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}, {"data": _b64(_jpeg())}],
    })
    assert error and "at most 2 photos" in refused["error"]
    assert len(_listing_photos(conv_id)) == 1

    missing, error = _call(client, "add_listing_photos", {"conversation_id": "nope", "photos": [{"data": _b64(_jpeg())}]})
    assert error and "not found" in missing["error"].lower()

    with SessionLocal() as db:
        db.add(Job(conversation_id=conv_id, status="queued", approved_revision_id="r", listing_snapshot={}))
        db.commit()
    busy, error = _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}]})
    assert error and "active listing job" in busy["error"]


def test_add_listing_photos_stores_after_the_database_session_closes(monkeypatch):
    """Normalizing and storing run with no session open; the rows are saved in a second, short one."""
    from anteroom.database import in_worker_session as real_in_worker_session
    from anteroom.routes import mcp as mcp_route
    from anteroom.services import photos as photo_pipeline

    client = TestClient(app)
    conv_id = _draft(client)
    events: list[str] = []
    open_sessions = 0

    async def tracking_in_worker(work, *args):
        def wrapped(db, *inner):
            nonlocal open_sessions
            open_sessions += 1
            events.append("session")
            try:
                return work(db, *inner)
            finally:
                open_sessions -= 1
        return await real_in_worker_session(wrapped, *args)

    real_process = photo_pipeline.process_bytes

    def tracking_process(*args, **kwargs):
        assert open_sessions == 0, "photo stored while a database session was open"
        events.append("store")
        return real_process(*args, **kwargs)

    monkeypatch.setattr(mcp_route, "in_worker_session", tracking_in_worker)
    monkeypatch.setattr(mcp_photo_tools, "in_worker_session", tracking_in_worker)
    monkeypatch.setattr(photo_pipeline, "process_bytes", tracking_process)

    added, error = _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}]})
    assert not error, added
    assert events == ["session", "store", "session"]


def test_add_listing_photos_after_the_deadline_saves_nothing_and_removes_the_file(monkeypatch):
    client = TestClient(app)
    conv_id = _draft(client)
    kept: list[str] = []
    real_save = mcp_photo_tools.save_photos

    def late_save(db, conv, metas, expired):
        kept.extend(meta["stored_filename"] for meta in metas)
        return real_save(db, conv, metas, lambda: True)

    monkeypatch.setattr(mcp_photo_tools, "save_photos", late_save)
    refused, error = _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}]})
    assert error and "not saved" in refused["error"]
    assert _listing_photos(conv_id) == []
    assert kept and not photo_store().exists(kept[0])


# ---------------------------------------------------------------------------
# create_photo_upload_url
# ---------------------------------------------------------------------------


def _upload_links(client, conv_id, count=1, extra_headers=None):
    made, error = _call(client, "create_photo_upload_url", {"conversation_id": conv_id, "count": count}, extra_headers)
    assert not error, made
    return made


def _upload(client, link, data, token=None):
    path = httpx.URL(link["upload_url"]).path
    return client.post(path, content=data, headers={"X-Upload-Token": token or link["upload_token"]})


def test_upload_link_adds_one_photo_once():
    client = TestClient(app)
    conv_id = _draft(client)
    made = _upload_links(client, conv_id, count=2)
    assert made["expires_in_seconds"] == 15 * 60
    links = made["uploads"]
    assert len(links) == 2 and links[0]["upload_url"] != links[1]["upload_url"]
    for link in links:
        # It points back at the server the assistant reached.
        assert re.fullmatch(re.escape(str(client.base_url).rstrip("/")) + r"/api/mcp/photo-uploads/[0-9a-f]{32}",
                            link["upload_url"])
        # The secret travels in a header, never in the URL, and the command is ready to run.
        assert link["upload_token"] not in link["upload_url"]
        assert link["upload_token"] in link["curl"] and link["upload_url"] in link["curl"]
        assert "--data-binary @" in link["curl"]
    with SessionLocal() as db:
        rows = db.query(McpPhotoUpload).all()
        assert {r.conversation_id for r in rows} == {conv_id}
        for row in rows:
            assert all(link["upload_token"] not in (row.id, row.token_hash) for link in links)
            assert len(row.token_hash) == 64

    sent = _upload(client, links[0], _jpeg(1200, 900))
    assert sent.status_code == 201, sent.text
    assert sent.headers["cache-control"] == "no-store"
    body = sent.json()
    assert body["conversation_id"] == conv_id and body["photo_count"] == 1
    assert [p.id for p in _listing_photos(conv_id)] == [body["photo_id"]]

    again = _upload(client, links[0], _jpeg())
    assert again.status_code == 401
    assert len(_listing_photos(conv_id)) == 1


def test_upload_link_refuses_wrong_expired_and_non_photos(monkeypatch):
    client = TestClient(app)
    conv_id = _draft(client)
    links = _upload_links(client, conv_id, count=4)["uploads"]

    assert _upload(client, links[0], _jpeg(), token="aru_" + "x" * 43).status_code == 401
    assert client.post(httpx.URL(links[0]["upload_url"]).path, content=_jpeg()).status_code == 401
    assert client.post("/api/mcp/photo-uploads/not-an-id", content=_jpeg(),
                       headers={"X-Upload-Token": links[0]["upload_token"]}).status_code in (401, 404)
    # A token is bound to its own link.
    assert _upload(client, links[1], _jpeg(), token=links[0]["upload_token"]).status_code == 401

    with SessionLocal() as db:
        row = db.get(McpPhotoUpload, httpx.URL(links[1]["upload_url"]).path.rsplit("/", 1)[1])
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    assert _upload(client, links[1], _jpeg()).status_code == 401

    text = _upload(client, links[2], b"#!/bin/sh\necho not a photo\n")
    assert text.status_code == 422 and "JPEG, PNG, WebP or HEIC" in text.json()["detail"]
    # A failed upload spends the link.
    assert _upload(client, links[2], _jpeg()).status_code == 401

    monkeypatch.setattr(mcp_photo_tools, "MAX_UPLOAD_BYTES", 1000)
    big = _upload(client, links[3], _jpeg(1600, 1600, "white") + b"\x00" * 2000)
    assert big.status_code == 413
    assert _listing_photos(conv_id) == []


def test_upload_link_failures_are_rate_limited(monkeypatch):
    client = TestClient(app)
    conv_id = _draft(client)
    link = _upload_links(client, conv_id)["uploads"][0]
    monkeypatch.setattr(mcp_tokens, "AUTH_FAIL_MAX", 3)
    for _ in range(3):
        assert _upload(client, link, _jpeg(), token="aru_" + "y" * 43).status_code == 401
    limited = _upload(client, link, _jpeg())
    assert limited.status_code == 429
    assert _listing_photos(conv_id) == []


def test_upload_links_are_bounded():
    client = TestClient(app)
    conv_id = _draft(client)
    refused, error = _call(client, "create_photo_upload_url", {"conversation_id": conv_id, "count": 21})
    assert error and "at most" in refused["error"]
    missing, error = _call(client, "create_photo_upload_url", {"conversation_id": "nope"})
    assert error and "not found" in missing["error"].lower()
    with SessionLocal() as db:
        now = datetime.now(UTC)
        for _ in range(mcp_photo_tools.MAX_ACTIVE_UPLOADS):
            db.add(McpPhotoUpload(id=uuid.uuid4().hex, conversation_id=conv_id, token_hash="0" * 64,
                                  created_at=now, expires_at=now + timedelta(minutes=10)))
        # Spent and expired links do not count, and are cleared away.
        db.add(McpPhotoUpload(id=uuid.uuid4().hex, conversation_id=conv_id, token_hash="1" * 64,
                              created_at=now, expires_at=now - timedelta(minutes=1)))
        db.commit()
    refused, error = _call(client, "create_photo_upload_url", {"conversation_id": conv_id})
    assert error and "upload links" in refused["error"]
    with SessionLocal() as db:
        assert db.query(McpPhotoUpload).filter(McpPhotoUpload.token_hash == "1" * 64).count() == 0


def test_upload_link_for_a_deleted_listing_saves_nothing():
    client = TestClient(app)
    conv_id = _draft(client)
    link = _upload_links(client, conv_id)["uploads"][0]
    deleted, error = _call(client, "delete_draft_listing", {"conversation_id": conv_id, "confirm": True})
    assert not error, deleted
    gone = _upload(client, link, _jpeg())
    assert gone.status_code == 404
    with SessionLocal() as db:
        assert db.query(Photo).count() == 0


# ---------------------------------------------------------------------------
# set_cover_photo
# ---------------------------------------------------------------------------


def test_set_cover_photo_moves_the_photo_first():
    client = TestClient(app)
    conv_id = _draft(client)
    added, _ = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [{"data": _b64(_jpeg(color=c))} for c in ("red", "green", "blue")],
    })
    first, second, third = added["added_photo_ids"]
    with SessionLocal() as db:
        db.add(Photo(id=f"{conv_id}-depop", conversation_id=conv_id, original_filename="d.jpg",
                     stored_filename="d.jpg", mime_type="image/jpeg", size_bytes=1, display_order=0,
                     marketplace="depop"))
        db.commit()

    cover, error = _call(client, "set_cover_photo", {"conversation_id": conv_id, "photo_id": third})
    assert not error, cover
    assert cover["ordered_photo_ids"] == [third, first, second]
    assert cover["pushed_to_marketplaces"] is False
    assert [p.id for p in _listing_photos(conv_id) if p.marketplace is None] == [third, first, second]

    refused, error = _call(client, "set_cover_photo", {"conversation_id": conv_id, "photo_id": f"{conv_id}-depop"})
    assert error and "not found" in refused["error"].lower()
    refused, error = _call(client, "set_cover_photo", {"conversation_id": conv_id, "photo_id": "nope"})
    assert error and "not found" in refused["error"].lower()


# ---------------------------------------------------------------------------
# Hosted: private Storage, seller isolation, and the upload link's narrow reach
# ---------------------------------------------------------------------------


@pytest.fixture
def storage(monkeypatch):
    from anteroom.services import hosted_photos

    objects: dict[str, bytes] = {}
    calls: list[tuple[str, str, str | None]] = []

    def request(method, url, **kwargs):
        headers = kwargs.get("headers") or {}
        calls.append((method, url, headers.get("Authorization")))
        if method == "DELETE":
            for key in kwargs["json"]["prefixes"]:
                objects.pop(key, None)
            return httpx.Response(200)
        key = url.split("/anteroom-photos/", 1)[1]
        if method == "POST":
            objects[key] = kwargs["content"]
            return httpx.Response(200)
        return httpx.Response(200, content=objects[key]) if key in objects else httpx.Response(404)

    monkeypatch.setenv("SUPABASE_URL", "https://storage.example.test")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "fixture-public")
    monkeypatch.setenv("SUPABASE_SERVER_SECRET_KEY", "fixture-only")
    monkeypatch.setattr(hosted_photos._storage, "request", request)
    return objects, calls


def _hosted_token(client, keys, seller, level="write"):
    made = client.post("/api/settings/mcp-tokens", headers=headers(keys, seller),
                       json={"name": "Photos", "permissions": {"listings": level}})
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def test_hosted_inline_photos_go_to_the_sellers_private_storage(cloud, signing_keys, storage):  # noqa: F811
    client, engine = cloud
    objects, calls = storage
    alice = _hosted_token(client, signing_keys, USER_ID)
    bob = _hosted_token(client, signing_keys, BOB)
    conv_id = _draft(client, extra_headers=alice)

    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id, "photos": [{"data": _b64(_jpeg(3000, 2000, orientation=6))}],
    }, alice)
    assert not error, added
    with Session(engine) as db:
        rows = db.query(Photo).filter(Photo.conversation_id == conv_id).all()
    assert len(rows) == 1 and rows[0].user_id == USER_ID
    key = rows[0].stored_filename
    assert key.startswith(f"{USER_ID}/{conv_id}/") and key in objects
    # Hosted photos are stored upright, bounded and without EXIF, like the web app's uploads.
    with Image.open(io.BytesIO(objects[key])) as image:
        assert image.format == "JPEG" and max(image.size) <= hosted_photos.MAX_SIDE and image.height > image.width
        assert not image.getexif()
    # An MCP token never reaches Storage: the server key writes, scoped to this seller.
    assert all(auth is None for _method, _url, auth in calls)

    refused, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}],
    }, bob)
    assert error and "not found" in refused["error"].lower()
    refused, error = _call(client, "create_photo_upload_url", {"conversation_id": conv_id}, bob)
    assert error and "not found" in refused["error"].lower()
    refused, error = _call(client, "set_cover_photo", {"conversation_id": conv_id, "photo_id": rows[0].id}, bob)
    assert error and "not found" in refused["error"].lower()
    refused, error = _call(client, "crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"}, bob)
    assert error and "not found" in refused["error"].lower()

    cropped, error = _call(client, "crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"}, alice)
    assert not error, cropped
    assert cropped["cropped_count"] == 1 and cropped["skipped_count"] == 0 and cropped["failed"] == []
    with Session(engine) as db:
        after = db.query(Photo).filter(Photo.conversation_id == conv_id).all()
    # 3000x2000 rotated 90° -> 1365x2048 at MAX_SIDE=2048; centered 1:1 crop is 1365x1364 (1px rounding).
    assert len(after) == 1 and after[0].width == 1365 and abs(after[0].width - after[0].height) <= 1
    assert after[0].source_filename == key and after[0].stored_filename in objects
    assert after[0].stored_filename.startswith(f"{USER_ID}/{conv_id}/")


def test_hosted_upload_link_reaches_one_listing_and_nothing_else(cloud, signing_keys, storage):  # noqa: F811
    client, engine = cloud
    objects, _calls = storage
    alice = _hosted_token(client, signing_keys, USER_ID)
    conv_id = _draft(client, extra_headers=alice)
    bob_conv = _draft(client, title="Bob's boots", extra_headers=_hosted_token(client, signing_keys, BOB))
    link = _upload_links(client, conv_id, extra_headers=alice)["uploads"][0]
    upload_path = httpx.URL(link["upload_url"]).path
    secret = link["upload_token"]

    # The link's secret is not a session: no other route takes it, in any header.
    for auth in ({"X-Upload-Token": secret}, {"Authorization": f"Bearer {secret}"}):
        assert client.get("/api/drafts", headers=auth).status_code == 401
        assert client.get(f"/api/drafts/{conv_id}", headers=auth).status_code == 401
        assert client.post(f"/api/drafts/{conv_id}/photos", content=_jpeg(), headers=auth).status_code == 401
        assert _rpc(client, "tools/list", extra_headers=auth).status_code == 401
        assert client.get(upload_path, headers=auth).status_code == 401
        assert client.post(upload_path + "/extra", content=_jpeg(), headers=auth).status_code == 401
        assert client.post(f"/api/mcp/photo-uploads/{uuid.uuid4().hex}", content=_jpeg(), headers=auth).status_code == 401

    sent = client.post(upload_path, content=_jpeg(2000, 1500), headers={"X-Upload-Token": secret})
    assert sent.status_code == 201, sent.text
    with Session(engine) as db:
        rows = db.query(Photo).filter(Photo.conversation_id == conv_id).all()
        assert db.query(Photo).filter(Photo.conversation_id == bob_conv).count() == 0
        assert db.get(McpPhotoUpload, upload_path.rsplit("/", 1)[1]).used_at is not None
    assert [r.id for r in rows] == [sent.json()["photo_id"]]
    assert rows[0].user_id == USER_ID and rows[0].stored_filename in objects
    assert rows[0].stored_filename.startswith(f"{USER_ID}/{conv_id}/")
    assert client.post(upload_path, content=_jpeg(), headers={"X-Upload-Token": secret}).status_code == 401

    # Alice's app sees it; the cover can be set through MCP.
    got, error = _call(client, "set_cover_photo", {"conversation_id": conv_id, "photo_id": rows[0].id}, alice)
    assert not error, got


# ---------------------------------------------------------------------------
# Busy uploads and cancelled saves
# ---------------------------------------------------------------------------


def _busy_once(monkeypatch, status=429):
    """The seller's upload slot is taken for the next upload only."""
    from contextlib import asynccontextmanager

    calls = {"n": 0}
    real = mcp_photo_tools.hold_upload_slot

    @asynccontextmanager
    async def slot(request, *, per_seller=True):
        calls["n"] += 1
        if calls["n"] == 1:
            raise HTTPException(status, "Another upload is still running. Try again in a moment.")
        async with real(request, per_seller=per_seller):
            yield

    from fastapi import HTTPException

    monkeypatch.setattr(mcp_photo_tools, "hold_upload_slot", slot)


def test_upload_link_turned_away_as_busy_can_be_retried(monkeypatch):
    client = TestClient(app)
    conv_id = _draft(client)
    link = _upload_links(client, conv_id)["uploads"][0]
    _busy_once(monkeypatch)
    busy = _upload(client, link, _jpeg())
    assert busy.status_code == 429
    # Nothing was stored, so the link is not spent: the same command works again.
    retried = _upload(client, link, _jpeg())
    assert retried.status_code == 201, retried.text
    assert len(_listing_photos(conv_id)) == 1
    assert _upload(client, link, _jpeg()).status_code == 401


def test_add_listing_photos_reports_a_busy_upload_slot_as_a_tool_error(monkeypatch):
    client = TestClient(app)
    conv_id = _draft(client)
    _busy_once(monkeypatch, status=503)
    refused, error = _call(client, "add_listing_photos", {"conversation_id": conv_id, "photos": [{"data": _b64(_jpeg())}]})
    assert error and "No photo was added" in refused["error"] and "Try again" in refused["error"]
    assert _listing_photos(conv_id) == []


def test_cancelled_upload_keeps_files_whose_rows_were_saved(monkeypatch):
    """A cancelled request does not stop the database worker: files go only if its rows were not saved."""
    import asyncio
    import threading

    conv_id = _draft(TestClient(app))
    meta = photo_pipeline_store(conv_id)
    started, release = threading.Event(), threading.Event()
    real_save = mcp_photo_tools.save_photos

    def slow_save(db, conv, metas, expired):
        started.set()
        release.wait(5)
        return real_save(db, conv, metas, expired)

    monkeypatch.setattr(mcp_photo_tools, "save_photos", slow_save)

    async def exercise():
        call = asyncio.create_task(mcp_photo_tools._save(conv_id, [meta], lambda: False))
        await asyncio.to_thread(started.wait, 5)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        release.set()
        for _ in range(100):
            if len(_listing_photos(conv_id)) == 1:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)

    asyncio.run(exercise())
    rows = _listing_photos(conv_id)
    assert [r.stored_filename for r in rows] == [meta["stored_filename"]]
    assert photo_store().exists(meta["stored_filename"])


def photo_pipeline_store(conv_id):
    from anteroom.services import photos as photo_pipeline

    return photo_pipeline.process_bytes(_jpeg(), "front.jpg", "image/jpeg", collection_id=conv_id)


# ---------------------------------------------------------------------------
# crop_listing_photos
# ---------------------------------------------------------------------------


def test_crop_listing_photos_crops_portrait_and_landscape_square_and_skips_matching():
    client = TestClient(app)
    conv_id = _draft(client)
    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [
            {"data": _b64(_jpeg(600, 800, "navy")), "filename": "portrait.jpg"},
            {"data": _b64(_jpeg(800, 600, "olive")), "filename": "landscape.jpg"},
            {"data": _b64(_jpeg(600, 600, "maroon")), "filename": "already-square.jpg"},
        ],
    })
    assert not error, added
    p_portrait, p_landscape, p_square = added["added_photo_ids"]

    # Custom square crop on a fourth portrait photo should be preserved when skip_matching=True.
    extra, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [{"data": _b64(_jpeg(600, 800, "teal")), "filename": "custom-square.jpg"}],
    })
    assert not error, extra
    p_custom = extra["added_photo_ids"][0]
    custom_crop = {"x": 0.0, "y": 0.2, "width": 1.0, "height": 0.75}
    res = client.put(f"/api/conversations/{conv_id}/photos/{p_custom}/edits", json={"crop": custom_crop})
    assert res.status_code == 200, res.text

    got, error = _call(client, "crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"})
    assert not error, got
    assert got["pushed_to_marketplaces"] is False
    assert got["cropped_count"] == 2
    assert got["skipped_count"] == 2
    assert got["failed"] == []

    by_id = {p.id: p for p in _listing_photos(conv_id)}
    assert (by_id[p_portrait].width, by_id[p_portrait].height) == (600, 600)
    assert by_id[p_portrait].source_filename is not None
    assert by_id[p_portrait].edits["crop"] == pytest.approx({"x": 0.0, "y": 0.125, "width": 1.0, "height": 0.75})

    assert (by_id[p_landscape].width, by_id[p_landscape].height) == (600, 600)
    assert by_id[p_landscape].edits["crop"] == pytest.approx({"x": 0.125, "y": 0.0, "width": 0.75, "height": 1.0})

    # Already-square and custom-square photos stayed untouched.
    assert by_id[p_square].edits is None
    assert by_id[p_custom].edits["crop"] == pytest.approx(custom_crop)

    # skip_matching=False re-centers the custom-cropped photo on its full frame.
    recentered, error = _call(client, "crop_listing_photos", {
        "conversation_id": conv_id, "photo_ids": [p_custom], "aspect": "1:1", "skip_matching": False,
    })
    assert not error, recentered
    assert recentered["cropped_count"] == 1
    by_id = {p.id: p for p in _listing_photos(conv_id)}
    assert by_id[p_custom].edits["crop"] == pytest.approx({"x": 0.0, "y": 0.125, "width": 1.0, "height": 0.75})

    # get_listing_photos reports dimensions and crop state.
    rpc_resp = _rpc(client, "tools/call", {"name": "get_listing_photos", "arguments": {"conversation_id": conv_id}})
    assert rpc_resp.status_code == 200
    listed_photos = json.loads(rpc_resp.json()["result"]["content"][0]["text"])["photos"]
    listed_by_id = {row["id"]: row for row in listed_photos}
    assert listed_by_id[p_portrait]["width"] == 600 and listed_by_id[p_portrait]["height"] == 600
    assert listed_by_id[p_portrait]["has_crop"] is True
    assert listed_by_id[p_square]["has_crop"] is False


def test_crop_listing_photos_preserves_rotation_studio_and_redactions_and_can_clear_crop():
    from anteroom.services import photo_edits

    client = TestClient(app)
    conv_id = _draft(client)
    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [
            {"data": _b64(_jpeg(800, 600, "navy")), "filename": "rotated.jpg"},
            {"data": _b64(_jpeg(600, 800, "white")), "filename": "studio.jpg"},
        ],
    })
    assert not error, added
    p_rot, p_studio = added["added_photo_ids"]

    # Rotate 90° clockwise (800x600 -> 600x800) and add a redaction.
    r = client.put(f"/api/conversations/{conv_id}/photos/{p_rot}/edits", json={
        "rotate": 90,
        "redactions": [{"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.25, "style": "blur"}],
    })
    assert r.status_code == 200, r.text

    # Give the second photo a stored AI Studio cutout base (600x800) via apply_photo_edit, just like photo_studio._save.
    from anteroom.repositories.queries import ConversationRepo
    from anteroom.services.photoroom import StudioOptions

    with SessionLocal() as db:
        row = db.get(Photo, p_studio)
        assert row is not None
        studio_key = photo_store().edited_key(row.stored_filename)
        photo_store().put(studio_key, _jpeg(600, 800, "white"))
        photo_edits.apply_photo_edit(
            ConversationRepo(db),
            conv_id,
            p_studio,
            lambda _cur: photo_edits.PhotoEdits(
                studio=photo_edits.StudioEdit(key=studio_key, options=StudioOptions(remove_background=True, background="#FFFFFF"))
            ),
        )

    got, error = _call(client, "crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"})
    assert not error, got
    assert got["cropped_count"] == 2

    by_id = {p.id: p for p in _listing_photos(conv_id)}
    assert (by_id[p_rot].width, by_id[p_rot].height) == (600, 600)
    assert by_id[p_rot].edits["rotate"] == 90
    assert len(by_id[p_rot].edits["redactions"]) == 1
    assert by_id[p_rot].edits["redactions"][0]["y"] == pytest.approx((0.25 - 0.125) / 0.75)

    assert (by_id[p_studio].width, by_id[p_studio].height) == (600, 600)
    assert by_id[p_studio].edits["studio"]["key"] == studio_key
    assert by_id[p_studio].edits["studio"]["options"]["remove_background"] is True

    # Clear crop on the studio photo: returns to 600x800 while preserving studio.
    cleared, error = _call(client, "crop_listing_photos", {
        "conversation_id": conv_id, "photo_ids": [p_studio], "clear_crop": True,
    })
    assert not error, cleared
    assert cleared["cropped_count"] == 1
    by_id = {p.id: p for p in _listing_photos(conv_id)}
    assert (by_id[p_studio].width, by_id[p_studio].height) == (600, 800)
    assert by_id[p_studio].edits["crop"] is None
    assert by_id[p_studio].edits["studio"]["key"] == studio_key


def test_crop_listing_photos_supports_explicit_crop_and_validates_inputs():
    client = TestClient(app)
    conv_id = _draft(client)
    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [
            {"data": _b64(_jpeg(800, 600, "navy")), "filename": "a.jpg"},
            {"data": _b64(_jpeg(800, 600, "olive")), "filename": "b.jpg"},
        ],
    })
    assert not error, added
    p1, p2 = added["added_photo_ids"]

    # Explicit crop requires a single photo_id.
    refused, error = _call(client, "crop_listing_photos", {
        "conversation_id": conv_id, "crop": {"x": 0.1, "y": 0.1, "width": 0.5, "height": 0.5},
    })
    assert error and "photo_ids" in refused["error"]

    refused, error = _call(client, "crop_listing_photos", {
        "conversation_id": conv_id, "photo_ids": [p1, p2],
        "crop": {"x": 0.1, "y": 0.1, "width": 0.5, "height": 0.5},
    })
    assert error and "one photo" in refused["error"].lower()

    # Valid explicit crop on one photo.
    got, error = _call(client, "crop_listing_photos", {
        "conversation_id": conv_id, "photo_ids": [p1],
        "crop": {"x": 0.25, "y": 0.0, "width": 0.5, "height": 1.0},
    })
    assert not error, got
    by_id = {p.id: p for p in _listing_photos(conv_id)}
    assert (by_id[p1].width, by_id[p1].height) == (400, 600)

    # Missing or conflicting modes are refused.
    for bad in [
        {"conversation_id": conv_id},
        {"conversation_id": conv_id, "aspect": "1:1", "clear_crop": True},
        {"conversation_id": conv_id, "aspect": "16:9"},
        {"conversation_id": conv_id, "photo_ids": ["nope"], "aspect": "1:1"},
        {"conversation_id": "missing", "aspect": "1:1"},
    ]:
        _refused, error = _call(client, "crop_listing_photos", bad)
        assert error, bad


def test_crop_listing_photos_runs_outside_initial_session_and_honors_deadline(monkeypatch):
    from anteroom.services import photo_edits

    client = TestClient(app)
    conv_id = _draft(client)
    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [{"data": _b64(_jpeg(600, 800, "navy")), "filename": "a.jpg"}],
    })
    assert not error, added
    original_key = _listing_photos(conv_id)[0].stored_filename

    # Busy listing is refused before any work starts.
    with SessionLocal() as db:
        db.add(Job(id="busy-crop", conversation_id=conv_id, status="queued", approved_revision_id="r", listing_snapshot={}))
        db.commit()
    refused, error = _call(client, "crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"})
    assert error and "active listing job" in refused["error"].lower()
    with SessionLocal() as db:
        db.query(Job).filter(Job.id == "busy-crop").delete()
        db.commit()

    # After deadline, render aborts before commit and removes the uncommitted edited file.
    real_write = photo_edits.write_edit
    written_keys: list[str] = []

    def slow_write(source, mime, edits):
        meta = real_write(source, mime, edits)
        written_keys.append(meta["stored_filename"])
        return meta

    monkeypatch.setattr(photo_edits, "write_edit", slow_write)
    real_finish = mcp_photo_tools.finish_pending_crops

    async def expired_finish(pending, *, expired, deadline):
        await real_finish(pending, expired=lambda: True, deadline=deadline)

    monkeypatch.setattr(mcp_photo_tools, "finish_pending_crops", expired_finish)
    refused, error = _call(client, "crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"})
    assert error and "time" in refused["error"].lower()
    row = _listing_photos(conv_id)[0]
    assert row.stored_filename == original_key and row.edits is None
    assert not any(photo_store().exists(k) for k in written_keys)


def test_crop_listing_photos_records_http_storage_error_per_photo_without_losing_partial_results(monkeypatch):
    from fastapi import HTTPException
    from anteroom.services import photo_edits

    client = TestClient(app)
    conv_id = _draft(client)
    added, error = _call(client, "add_listing_photos", {
        "conversation_id": conv_id,
        "photos": [
            {"data": _b64(_jpeg(600, 800, "navy")), "filename": "first.jpg"},
            {"data": _b64(_jpeg(600, 800, "olive")), "filename": "second.jpg"},
        ],
    })
    assert not error, added
    first_id, second_id = added["added_photo_ids"]

    real_write = photo_edits.write_edit
    second_source = next(
        p.original_filename or p.stored_filename
        for p in _listing_photos(conv_id)
        if p.id == second_id
    )

    def fail_second(source, mime, edits):
        if source == second_source:
            raise HTTPException(502, "Storage temporarily unavailable")
        return real_write(source, mime, edits)

    monkeypatch.setattr(photo_edits, "write_edit", fail_second)
    got, error = _call(client, "crop_listing_photos", {"conversation_id": conv_id, "aspect": "1:1"})
    assert not error, got
    assert got["cropped_count"] == 1
    assert got["skipped_count"] == 0
    assert got["failed"] == [{"photo_id": second_id, "detail": "Storage temporarily unavailable"}]
    by_id = {p.id: p for p in _listing_photos(conv_id)}
    assert (by_id[first_id].width, by_id[first_id].height) == (600, 600)
    assert (by_id[second_id].width, by_id[second_id].height) == (600, 800)


def test_create_photo_upload_url_ignores_forged_host_on_hosted(monkeypatch):
    """A forged Host header on hosted cannot inject an arbitrary domain into upload_url or curl."""
    from types import SimpleNamespace
    from starlette.datastructures import Headers
    from anteroom import config
    from anteroom.services import local_requests, mcp_photo_tools

    def fake_request(host: str, *, tailnet: bool = False):
        hdrs = {"host": host}
        if tailnet:
            hdrs["tailscale-user-login"] = "owner@example.com"
        return SimpleNamespace(headers=Headers(hdrs), base_url=f"http://{host}/")

    assert mcp_photo_tools.origin_for(fake_request("evil.example"), hosted=True) == "https://myanteroom.com"
    assert mcp_photo_tools.origin_for(fake_request("myanteroom.com"), hosted=True) == "https://myanteroom.com"
    assert mcp_photo_tools.origin_for(fake_request("127.0.0.1:4320"), hosted=True) == "http://127.0.0.1:4320"
    assert mcp_photo_tools.origin_for(fake_request("testserver"), hosted=True) == "http://testserver"

    monkeypatch.setattr(config, "HOSTED_URL", "https://staging.myanteroom.com")
    assert mcp_photo_tools.origin_for(fake_request("evil.example"), hosted=True) == "https://staging.myanteroom.com"
    assert mcp_photo_tools.origin_for(fake_request("staging.myanteroom.com"), hosted=True) == "https://staging.myanteroom.com"

    # Tailnet desktop uses configured private_origin rather than arbitrary Host header.
    monkeypatch.setattr(local_requests, "_private_origin", "https://mac.tailnet.ts.net")
    assert mcp_photo_tools.origin_for(fake_request("evil.example", tailnet=True), hosted=False) == "https://mac.tailnet.ts.net"



@pytest.mark.parametrize("cancel", [False, True])
def test_interrupted_upload_drains_pending_writes_and_discards_unsaved_files(monkeypatch, cancel):
    import asyncio

    removed = []
    photos = [{"data": b"", "filename": name, "mime": "image/jpeg"} for name in ("first", "second")]

    async def exercise():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def store(_conv, _data, filename, _mime):
            if filename == "first":
                await asyncio.wait_for(started.wait(), timeout=5)
                if not cancel:
                    raise OSError("write failed")
            started.set()
            await finish.wait()
            return {"stored_filename": filename}

        monkeypatch.setattr(mcp_photo_tools, "_store", store)
        monkeypatch.setattr(mcp_photo_tools, "_discard", removed.extend)
        task = asyncio.create_task(mcp_photo_tools._store_and_save(
            "draft", photos, expired=lambda: False, request=None,
        ))
        await asyncio.wait_for(started.wait(), timeout=5)
        if cancel:
            task.cancel()
        await asyncio.sleep(0)
        finish.set()
        with pytest.raises(asyncio.CancelledError if cancel else OSError):
            await task

    asyncio.run(exercise())
    assert removed == (["first", "second"] if cancel else ["second"])


def test_hosted_batch_keeps_one_active_upload_per_seller(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(upload_slots=object())))
    active = 0

    async def store(_conv, _data, filename, _mime):
        nonlocal active
        active += 1
        assert active == 1
        await asyncio.sleep(0)
        active -= 1
        return {"stored_filename": filename}

    async def save(_conv, metas, _expired):
        return [meta["stored_filename"] for meta in metas], len(metas)

    monkeypatch.setattr(mcp_photo_tools, "_store", store)
    monkeypatch.setattr(mcp_photo_tools, "_save", save)
    photos = [{"data": b"", "filename": name, "mime": "image/jpeg"} for name in ("first", "second")]
    result = asyncio.run(mcp_photo_tools._store_and_save("draft", photos, expired=lambda: False, request=request))
    assert result["added_photo_ids"] == ["first", "second"]
