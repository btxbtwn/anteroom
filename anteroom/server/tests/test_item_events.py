"""Tests for append-only item_events attribution, photo metadata, and EXIF extraction (#2551)."""
from __future__ import annotations

import io
import json
import re
from datetime import datetime
from types import SimpleNamespace

from PIL import Image
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from anteroom.models.automation import Automation, AutomationApproval
from anteroom.models.item_event import ItemEvent
from anteroom.models.stock_location import StockLocation
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import (
    automations,
    image_decode,
    item_events,
    listing_persistence,
    native_marketplaces,
    relay_sales,
    stock_locations,
)


def _jpeg_with_exif_and_gps(taken_at_str: str = "2026:08:15 14:30:22") -> bytes:
    img = Image.new("RGB", (32, 32), color=(120, 80, 40))
    exif = Image.Exif()
    # Standard DateTimeOriginal (36867) and GPSInfo (34853)
    exif[36867] = taken_at_str
    exif[34853] = {1: "N", 2: (30.0, 15.0, 0.0)}
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def test_extract_taken_at_reads_exif_and_normalized_jpeg_strips_all_metadata():
    raw = _jpeg_with_exif_and_gps("2026:08:15 14:30:22")
    taken = image_decode.extract_taken_at(raw)
    assert taken == datetime(2026, 8, 15, 14, 30, 22)

    normalized, width, height = image_decode.normalized_jpeg(raw, max_side=64)
    assert (width, height) == (32, 32)
    with Image.open(io.BytesIO(normalized)) as out:
        assert len(out.getexif()) == 0
    assert image_decode.extract_taken_at(normalized) is None
    assert image_decode.extract_taken_at(b"not-an-image") is None


def test_surface_header_normalization_never_guesses():
    assert item_events.normalize_surface("web") == "web"
    assert item_events.normalize_surface("IPHONE") == "iphone"
    assert item_events.normalize_surface("mac") == "mac"
    assert item_events.normalize_surface("mcp") == "mcp"
    assert item_events.normalize_surface(None) == "unknown"
    assert item_events.normalize_surface("") == "unknown"
    assert item_events.normalize_surface("Mozilla/5.0 iPhone Safari") == "unknown"


def test_uploaded_filename_preserves_basename_and_sanitizes():
    from anteroom.routes.hosted_photos import _uploaded_filename

    req_hdr = SimpleNamespace(headers={"x-anteroom-filename": "../../DCIM/IMG_1234.HEIC"})
    assert _uploaded_filename(req_hdr) == "IMG_1234.HEIC"

    req_cd = SimpleNamespace(headers={"content-disposition": 'attachment; filename="jacket_front.jpg"'})
    assert _uploaded_filename(req_cd) == "jacket_front.jpg"

    req_empty = SimpleNamespace(headers={})
    assert _uploaded_filename(req_empty) == "photo.jpg"


def test_mutations_append_item_events_in_same_transaction_and_pass_payload_scanner(migrated_engine):
    Session = sessionmaker(bind=migrated_engine)
    with Session() as db, item_events.use_surface("web"):
        conv = ConversationRepo(db).create(title="Vintage Jacket")
        db.commit()

        # 1. Draft revision + price & SKU change
        listing_persistence.save_revision(
            db, conv.id, {"title": "Vintage Jacket", "price": 50.0, "sku": "BIN-1"}, "user",
        )
        listing_persistence.save_revision(
            db, conv.id, {"title": "Vintage Jacket", "price": 45.0, "sku": "BIN-2"}, "user",
        )

        # 2. Photo add & delete with taken_at and surface
        taken = datetime(2026, 8, 15, 14, 30, 22)
        photo = listing_persistence.add_photo(
            db, conv.id, "IMG_001.jpg", "stored_1.jpg", "image/jpeg", 1024, taken_at=taken,
        )
        assert photo.uploaded_by == "This Mac"
        assert photo.upload_surface == "web"
        assert photo.taken_at == taken
        assert listing_persistence.delete_photo(db, conv.id, photo.id) is True

        # 3. Native marketplace state change
        native_marketplaces._store(
            db,
            conv.id,
            "ebay",
            {"state": "published", "listing_id": "1234567890", "listing_url": "https://www.ebay.com/itm/1234567890"},
        )
        db.commit()

        # 4. Sale recorded (webhook)
        sale = relay_sales.record_sale(
            db,
            marketplace="ebay",
            order_id="ord-1",
            line_id="line-1",
            listing_id="1234567890",
            quantity=1,
            sold_at=datetime(2026, 12, 1, 12, 0, 0),
            conversation_id=conv.id,
        )
        assert sale is not None

        # 5. Approval decision
        auto = Automation(
            name="Relist stale",
            prompt="Relist stale items",
            status="active",
            schedule={"kind": "manual"},
            filters={},
            actions=[],
            marketplaces=["ebay"],
        )
        db.add(auto)
        db.flush()
        approval = AutomationApproval(
            automation_id=auto.id,
            conversation_id=conv.id,
            action="publish",
            marketplaces=["ebay"],
            status="pending",
        )
        db.add(approval)
        db.commit()
        automations.dismiss_approval(db, approval.id)
        db.refresh(approval)
        assert approval.decided_by == "This Mac"

        # 6. Stock location change
        loc = StockLocation(name="Closet A", postal_code="78701")
        db.add(loc)
        db.flush()
        stock_locations.assign_location(db, conv, loc.id)
        db.commit()

        # 7. Attempt to inject secrets/PII into record_event -> must be stripped by allowlist
        item_events.record_event(
            db,
            conv.id,
            "revision_saved",
            payload={
                "revision_id": "rev-safe",
                "access_token": "secret-tok-123",
                "password": "hunter2",
                "session_id": "sess-999",
                "buyer_email": "buyer@example.com",
                "buyer_address": "123 Main St",
            },
        )
        db.commit()

        events = (
            db.query(ItemEvent)
            .filter(ItemEvent.conversation_id == conv.id)
            .order_by(ItemEvent.created_at.asc())
            .all()
        )
        actions = [e.action for e in events]
        assert "draft_created" in actions
        assert "revision_saved" in actions
        assert "photo_added" in actions
        assert "photo_removed" in actions
        assert "marketplace_state_changed" in actions
        assert "sale_recorded" in actions
        assert "approval_decided" in actions
        assert "stock_location_changed" in actions

        rev_events = [e for e in events if e.action == "revision_saved" and "new_price" in e.payload_json]
        assert len(rev_events) == 1
        assert rev_events[0].payload_json["previous_price"] == 50.0
        assert rev_events[0].payload_json["new_price"] == 45.0
        assert rev_events[0].payload_json["previous_sku"] == "BIN-1"
        assert rev_events[0].payload_json["new_sku"] == "BIN-2"
        assert rev_events[0].actor_label == "This Mac"
        assert rev_events[0].surface == "web"

        # Payload scanner: no token, password, session id, or buyer PII may appear in any event payload.
        forbidden_re = re.compile(
            r"(secret-tok-123|hunter2|sess-999|buyer@example\.com|123 Main St|access_token|password|session_id|buyer_)",
            re.IGNORECASE,
        )
        for ev in events:
            serialized = json.dumps(ev.payload_json, sort_keys=True)
            assert not forbidden_re.search(serialized), f"Sensitive data leaked in event {ev.action}: {serialized}"


def test_migration_upgrade_from_prior_release_does_not_invent_actors(engine_at_revision):
    """Upgrading a pre-#2551 DB adds nullable attribution columns without inventing fake actors."""
    from anteroom.services import schema_migrations

    engine = engine_at_revision("c8f4a2e9d613")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO conversations (id, title, status, created_at, updated_at) "
                "VALUES ('conv-legacy', 'Legacy Coat', 'draft', '2026-10-01 00:00:00', '2026-10-01 00:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO photos (id, conversation_id, original_filename, stored_filename, "
                "mime_type, size_bytes, display_order) "
                "VALUES ('photo-legacy', 'conv-legacy', 'old.jpg', 'old.jpg', 'image/jpeg', 100, 0)"
            )
        )

    schema_migrations.ensure_schema(engine)

    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT uploaded_by, upload_surface, taken_at FROM photos WHERE id = 'photo-legacy'")
        ).one()
        assert (row.uploaded_by, row.upload_surface, row.taken_at) == (None, None, None)
        event_count = conn.scalar(text("SELECT count(*) FROM item_events"))
        assert event_count == 0
