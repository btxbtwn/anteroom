"""Whole-item photo cover warning (#2387).

A draft whose photos are only a measurement shot and tag close-ups, or whose
cover is a measurement shot while a whole-item photo sits later, gets a
non-blocking validation warning in the editor and MCP get_listing.
"""
from __future__ import annotations

import copy
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.main import app
from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.listing import Listing, ListingRevision
from anteroom.services import listing_generate, photo_store as photo_store_module
from anteroom.services.photo_roles import (
    classify_view,
    fallback_roles,
    parse_analysis_views,
    roles_from_analysis,
    warning_for_roles,
)
from anteroom.services.photo_store import LocalPhotoStore
from anteroom.services.validation import validate_listing
from test_ready_to_list_validation import VALID

MEASUREMENT_WARNING = "Add a photo of the whole item; the cover is a measurement photo"


def _photo(name: str) -> SimpleNamespace:
    return SimpleNamespace(original_filename=name, stored_filename=name)


def test_stored_views_classify_measurement_tag_closeup_and_whole_item():
    assert classify_view("crossed yardsticks measurement shot") == "measurement"
    assert classify_view("sleeve-cuff measurement shot") == "measurement"
    assert classify_view("front view with two yardsticks across") == "measurement"
    assert classify_view("size tag close-up") == "tag"
    assert classify_view("inside collar / neck tag") == "tag"
    assert classify_view("front close-up") == "closeup"
    assert classify_view("front") == "full"
    assert classify_view("back") == "full"
    assert classify_view("") == "unknown"
    assert classify_view("unknown") == "unknown"
    assert classify_view("unreadable") == "unknown"


def test_analysis_missing_view_stays_unknown_and_never_becomes_a_full_cover():
    analysis = "- photos checked for flaws: 1 tag; 2"
    assert parse_analysis_views(analysis) == {1: "tag", 2: "unknown"}
    roles = roles_from_analysis(analysis, [_photo("a.jpg"), _photo("b.jpg")])
    assert roles == ["tag", "unknown"]
    assert warning_for_roles(roles) is None
    cover_unknown = "- photos checked for flaws: 1; 2 tag"
    roles = roles_from_analysis(cover_unknown, [_photo("a.jpg"), _photo("b.jpg")])
    assert roles == ["unknown", "tag"]
    assert warning_for_roles(roles) is None


def test_analysis_review_line_yields_roles_by_photo_order():
    analysis = (
        "Photo analysis:\n- brand: Forever 21\n"
        "- photos checked for flaws: 1 crossed yardsticks measurement shot; "
        "2 sleeve-cuff measurement shot; 3 tag"
    )
    assert parse_analysis_views(analysis) == {
        1: "crossed yardsticks measurement shot",
        2: "sleeve-cuff measurement shot",
        3: "tag",
    }
    roles = roles_from_analysis(analysis, [_photo("a.jpg"), _photo("b.jpg"), _photo("c.jpg")])
    assert roles == ["measurement", "measurement", "tag"]
    assert warning_for_roles(roles) == MEASUREMENT_WARNING


def test_warning_for_measurement_cover_suggests_a_later_whole_item_photo_as_cover():
    assert warning_for_roles(["measurement", "full", "tag"]) == (
        "Make photo 2 the cover; it shows the whole item (the cover is a measurement photo)."
    )
    assert warning_for_roles(["tag", "full"]) == (
        "Make photo 2 the cover; it shows the whole item (the cover is a tag photo)."
    )
    assert warning_for_roles(["full", "measurement", "tag"]) is None
    assert warning_for_roles(["measurement", "unknown"]) is None


def test_validation_warns_without_blocking_or_adding_an_error():
    result = validate_listing(
        copy.deepcopy(VALID), 3, selected_marketplaces=[],
        photo_roles=["measurement", "measurement", "tag"],
    )
    assert result.valid is True
    assert result.can_send is True
    assert result.errors == []
    assert {"field": "photos", "message": MEASUREMENT_WARNING} in result.warnings


def test_validation_cover_suggestion_is_a_warning_only():
    result = validate_listing(
        copy.deepcopy(VALID), 2, selected_marketplaces=[],
        photo_roles=["measurement", "full"],
    )
    assert result.valid is True
    assert result.errors == []
    photo_warnings = [issue for issue in result.warnings if issue["field"] == "photos"]
    assert photo_warnings == [{
        "field": "photos",
        "message": "Make photo 2 the cover; it shows the whole item (the cover is a measurement photo).",
    }]


def test_validation_has_no_photo_warning_when_cover_is_the_whole_item():
    result = validate_listing(
        copy.deepcopy(VALID), 2, selected_marketplaces=[],
        photo_roles=["full", "measurement"],
    )
    assert not any(issue["field"] == "photos" for issue in result.warnings)


def test_fallback_roles_detect_a_local_yardstick_cover_without_a_reading(monkeypatch, tmp_path):
    image = Image.new("RGB", (1000, 1000), (238, 232, 220))
    draw = ImageDraw.Draw(image)
    draw.rectangle((482, 60, 518, 940), fill=(148, 120, 78))
    for y in range(70, 930, 10):
        draw.line((482, y, 492, y), fill=(40, 32, 22), width=2)
    image.save(tmp_path / "cover.jpg", "JPEG", quality=92)
    Image.new("RGB", (400, 500), (90, 100, 120)).save(tmp_path / "front.jpg", "JPEG")
    monkeypatch.setattr(photo_store_module, "_store", LocalPhotoStore(tmp_path))

    cover = SimpleNamespace(original_filename="IMG_1.jpg", stored_filename="cover.jpg")
    front = SimpleNamespace(original_filename="IMG_2.jpg", stored_filename="front.jpg")
    roles = fallback_roles([cover, front])
    assert roles[0] == "measurement"
    assert warning_for_roles(roles) == (
        "Make photo 2 the cover; it shows the whole item (the cover is a measurement photo)."
    )

    # A normal non-measurement cover has no warning.
    assert warning_for_roles(fallback_roles([front, cover])) is None


def test_filename_fallback_marks_named_tag_and_measurement_uploads():
    roles = fallback_roles([_photo("ruler.jpg"), _photo("front.jpg"), _photo("size_tag.jpg")])
    assert roles == ["measurement", "full", "tag"]


def test_listing_get_validate_and_save_expose_the_warning_without_failing(migrated_engine):
    with Session(migrated_engine) as db:
        conv_id = "cover-item"
        db.add(Conversation(id=conv_id, title=VALID["title"]))
        listing = copy.deepcopy(VALID)
        db.add(ListingRevision(id="rev-1", conversation_id=conv_id, source="test", listing_json=listing))
        db.add(Listing(conversation_id=conv_id, current_revision_id="rev-1"))
        for order, filename in enumerate(("a.jpg", "b.jpg", "c.jpg")):
            db.add(Photo(
                conversation_id=conv_id, original_filename=filename, stored_filename=filename,
                mime_type="image/jpeg", size_bytes=1, display_order=order,
            ))
        db.flush()
        photos = db.query(Photo).filter(Photo.conversation_id == conv_id).order_by(Photo.display_order).all()
        db.add(Message(
            conversation_id=conv_id, role="system",
            text=("Photo analysis:\n- brand: Unbranded\n- photos checked for flaws: "
                  "1 crossed yardsticks measurement shot; 2 sleeve-cuff measurement shot; 3 tag"),
            photo_fingerprint=listing_generate.photo_fingerprint(photos),
            created_at=datetime.now(UTC),
        ))
        db.commit()

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            http = TestClient(app)
            read = http.get(f"/api/conversations/{conv_id}/listing")
            assert read.status_code == 200, read.text
            body = read.json()
            assert {"field": "photos", "message": MEASUREMENT_WARNING} in body["warnings"]
            assert not any(issue["field"] == "photos" for issue in body["errors"])

            checked = http.post(f"/api/conversations/{conv_id}/listing/validate")
            assert checked.status_code == 200, checked.text
            assert {"field": "photos", "message": MEASUREMENT_WARNING} in checked.json()["warnings"]

            saved = http.put(f"/api/conversations/{conv_id}/listing", json={
                "listing": listing, "expected_revision_id": "rev-1",
            })
            assert saved.status_code == 200, saved.text
            saved_body = saved.json()
            assert saved_body["ok"] is True
            assert {"field": "photos", "message": MEASUREMENT_WARNING} in saved_body["validation"]["warnings"]
            assert not any(issue["field"] == "photos" for issue in saved_body["validation"]["errors"])
        finally:
            app.dependency_overrides.pop(get_db, None)


def test_roles_for_conversation_reuses_preloaded_messages_without_querying_db():
    from types import SimpleNamespace

    from anteroom.services import photo_roles
    from anteroom.services.listing_generate import photo_fingerprint

    photos = [
        SimpleNamespace(id="p1", original_filename="a.jpg", stored_filename="", checksum="111"),
        SimpleNamespace(id="p2", original_filename="b.jpg", stored_filename="", checksum="222"),
    ]
    preloaded = [
        SimpleNamespace(role="user", text="Please list this", photo_fingerprint=None),
        SimpleNamespace(
            role="system",
            text="Photo analysis:\n- photos checked for flaws: 1 tag; 2 front",
            photo_fingerprint=photo_fingerprint(photos),
        ),
    ]

    class _NoQueryDB:
        def query(self, *_args, **_kwargs):
            raise AssertionError("roles_for_conversation should not query Message when messages are preloaded")

    roles = photo_roles.roles_for_conversation(_NoQueryDB(), "conv-1", photos, messages=preloaded)
    assert roles == [photo_roles.TAG, photo_roles.FULL]


def test_roles_for_conversations_batches_queries_ignores_marketplace_photos_and_isolates_errors(
    migrated_engine, monkeypatch,
):
    from sqlalchemy import event

    from anteroom.services import listing_generate as lg, photo_roles

    with Session(migrated_engine) as db:
        for cid in ("c1", "c2", "c3"):
            db.add(Conversation(id=cid, title=cid))
        db.add(Photo(
            conversation_id="c1", original_filename="a.jpg", stored_filename="a.jpg",
            mime_type="image/jpeg", size_bytes=1, display_order=0,
        ))
        db.add(Photo(
            conversation_id="c1", original_filename="b.jpg", stored_filename="b.jpg",
            mime_type="image/jpeg", size_bytes=1, display_order=1,
        ))
        db.add(Photo(
            conversation_id="c1", marketplace="ebay", original_filename="tag.jpg", stored_filename="ebay.jpg",
            mime_type="image/jpeg", size_bytes=1, display_order=0,
        ))
        db.add(Photo(
            conversation_id="c2", original_filename="size_tag.jpg", stored_filename="c2_tag.jpg",
            mime_type="image/jpeg", size_bytes=1, display_order=0,
        ))
        # c3 only has a marketplace photo -> treated as having no item photos.
        db.add(Photo(
            conversation_id="c3", marketplace="poshmark", original_filename="p.jpg", stored_filename="p.jpg",
            mime_type="image/jpeg", size_bytes=1, display_order=0,
        ))
        db.flush()
        c1_photos = (db.query(Photo)
                     .filter(Photo.conversation_id == "c1", Photo.marketplace.is_(None))
                     .order_by(Photo.display_order).all())
        db.add(Message(
            conversation_id="c1", role="system",
            text="Photo analysis:\n- photos checked for flaws: 1 tag; 2 front",
            photo_fingerprint=lg.photo_fingerprint(c1_photos),
            created_at=datetime.now(UTC),
        ))
        db.add(Message(
            conversation_id="c2", role="system",
            text="Photo analysis:\n- photos checked for flaws: 1 front",
            photo_fingerprint="will-raise",
            created_at=datetime.now(UTC),
        ))
        db.commit()

        real_latest = lg.latest_photo_analysis

        def _flaky_latest(messages, *, fingerprint):
            if any(getattr(m, "photo_fingerprint", None) == "will-raise" for m in messages):
                raise RuntimeError("corrupt analysis")
            return real_latest(messages, fingerprint=fingerprint)

        monkeypatch.setattr(lg, "latest_photo_analysis", _flaky_latest)

        selects: list[str] = []

        def _count(_conn, _cursor, statement, _parameters, _context, _executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                selects.append(statement)

        event.listen(migrated_engine, "before_cursor_execute", _count)
        try:
            roles_map = photo_roles.roles_for_conversations(db, ["c1", "c2", "c3"])
        finally:
            event.remove(migrated_engine, "before_cursor_execute", _count)

        assert len(selects) == 2
        assert roles_map == {
            "c1": [photo_roles.TAG, photo_roles.FULL],
            "c2": [photo_roles.TAG],  # fell back to filename after per-conversation exception
            "c3": [],
        }
