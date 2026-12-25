from io import BytesIO
import json
from uuid import uuid4
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base, get_db, load_models
from anteroom.main import app
from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import listing_copy, photos
from anteroom.services.listing_delete import delete_listing
from anteroom.services.photo_store import LocalPhotoStore


@pytest.fixture
def source(tmp_path, monkeypatch):
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    monkeypatch.setattr("anteroom.services.photo_store._store", LocalPhotoStore(str(tmp_path)))
    notes = {"sku": "OLD-SKU", "cog": "9", "sellerNotes": "Seller fact", "measurements": {"top": {"length": "25"}},
             "vendooItemId": "vendoo-old", "vendooUrl": "https://web.vendoo.co/app/item/vendoo-old", "vendooSale": {"price": 80},
             "marketplaceMarks": {"ebay": {"status": "SOLD", "url": "https://www.ebay.com/itm/123456789012"}},
             "vendooListingUrls": {"ebay": "https://www.ebay.com/itm/123456789012"}, "vendooDates": {"sold": "2026-10-01"},
             "vendooSyncedRevision": "old", "privateUnrecognized": "do-not-copy"}
    conv = Conversation(id="source", title="Original coat", status="sold", notes=json.dumps(notes))
    db.add(conv)
    db.commit()
    data = {"title": "Wool coat M", "description": "Good coat", "price": 40, "cost": 9, "quantity": 0, "sku": "OLD-SKU", "labels": ["Winter"],
            "ebay_specifics": {"Size": "M", "listing_id": "old-ebay", "bestOffer": {"minimumOfferPrice": "30"}, "customAspect": "Keep"},
            "poshmark_specifics": {"videoId": "source-video", "originalPrice": 60}, "direct_category_ids": {"ebay": "123"},
            "marketplace_categories": {"ebay": "Clothing > Coats"}, "listing_id": "old", "form": {"status": "SOLD"},
            "job_id": "old-job", "photos": ["old-photo"], "access_token": "do-not-copy"}
    listing_persistence.save_revision(db, "source", data, "user_form")
    db.add(Message(conversation_id="source", role="user", text="old chat"))
    db.add(MarketplaceSale(marketplace="ebay", order_id="old-order", line_id="old-line", conversation_id="source", quantity=1))
    db.commit()
    MarketplaceListingRepo(db).save("source", "ebay", {"state": "published", "listing_id": "123456789012", "listing_url": "https://www.ebay.com/itm/123456789012"})
    for color in ("red", "blue"):
        image = BytesIO()
        Image.new("RGB", (24, 36), color).save(image, "PNG")
        meta = photos.process_bytes(image.getvalue(), f"{color}.png", "image/png", collection_id="source")
        listing_persistence.add_photo(db, "source", **meta)
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    yield SimpleNamespace(db=db, client=client, directory=tmp_path, data=data)
    client.close()
    app.dependency_overrides.pop(get_db, None)
    db.close()
    engine.dispose()


def preview(source):
    response = source.client.get("/api/conversations/source/copy-preview")
    assert response.status_code == 200, response.text
    return response.json()


def duplicate(source, **changes):
    body = {"request_id": uuid4().hex, "expected_basis": preview(source)["expected_basis"], "title": "Copy of coat", "sku": "NEW-SKU", "quantity": 2, **changes}
    return source.client.post("/api/conversations/source/copy", json=body)


def test_photos_are_independent_and_keep_their_order(source, monkeypatch):
    response = duplicate(source)
    assert response.status_code == 200, response.text
    key = response.json()["id"]
    old, copied = ConversationRepo(source.db).get_photos("source"), ConversationRepo(source.db).get_photos(key)
    assert [row.original_filename for row in copied] == ["red.png", "blue.png"]
    assert all(a.id != b.id and a.stored_filename != b.stored_filename and a.checksum == b.checksum for a, b in zip(old, copied, strict=True))
    original_bytes = [(source.directory / row.stored_filename).read_bytes() for row in old]
    copied_names = [row.stored_filename for row in copied]
    delete_listing(source.db, key)
    source.db.commit()
    assert [(source.directory / row.stored_filename).read_bytes() for row in old] == original_bytes
    assert not any((source.directory / name).exists() for name in copied_names)


def test_cost_and_photos_are_explicit_options_and_sku_defaults_to_empty(source):
    response = duplicate(source, include_photos=False, include_cost=True, sku="")
    assert response.status_code == 200, response.text
    key = response.json()["id"]
    listing = ListingRepo(source.db).get_revisions(key)[0].listing_json
    assert listing["cost"] == 9 and listing["sku"] == ""
    assert json.loads(response.json()["notes"])["cog"] == "9"
    assert not ConversationRepo(source.db).get_photos(key)


@pytest.mark.parametrize("change", ["revision", "notes", "photos"])
def test_source_changes_reject_old_review_without_creating_anything(source, change):
    before = preview(source)
    if change == "revision":
        listing_persistence.save_revision(source.db, "source", {**source.data, "description": "New"}, "user_form")
    elif change == "notes":
        source.db.get(Conversation, "source").notes = '{"sellerNotes":"New"}'
    else:
        ConversationRepo(source.db).get_photos("source")[0].display_order = 5
    source.db.commit()
    files = set(source.directory.iterdir())
    result = duplicate(source, expected_basis=before["expected_basis"])
    assert result.status_code == 409
    assert source.db.query(Conversation).count() == 1 and set(source.directory.iterdir()) == files


def test_missing_photo_rolls_back_new_rows_and_any_files_already_copied(source):
    images = ConversationRepo(source.db).get_photos("source")
    (source.directory / images[1].stored_filename).unlink()
    before = set(source.directory.iterdir())
    response = duplicate(source)
    assert response.status_code == 422, response.text
    assert source.db.query(Conversation).count() == 1 and source.db.query(Photo).count() == 2
    assert set(source.directory.iterdir()) == before
    assert duplicate(source, include_photos=False).status_code == 200


def test_running_marketplace_action_and_missing_source_are_rejected(source, monkeypatch):
    monkeypatch.setattr(listing_copy, "running_marketplace", lambda db, key: "ebay")
    assert source.client.get("/api/conversations/source/copy-preview").status_code == 409
    assert source.client.get("/api/conversations/missing/copy-preview").status_code == 404


@pytest.mark.parametrize("change", [{"title": " "}, {"quantity": 0}, {"quantity": True}, {"include_photos": "yes"}, {"status": "active"}])
def test_invalid_requests_cannot_create_copies(source, change):
    assert duplicate(source, **change).status_code == 422
    assert source.db.query(Conversation).count() == 1



def test_photo_only_item_becomes_a_partial_draft_with_its_new_sku_and_quantity(source):
    source.db.add(Conversation(id="empty", title="Photos next", notes='{"sellerNotes":"Known fact"}'))
    source.db.commit()
    response = source.client.get("/api/conversations/empty/copy-preview")
    assert response.status_code == 200 and response.json()["has_listing"] is False
    copied = source.client.post("/api/conversations/empty/copy", json={"request_id": uuid4().hex, "expected_basis": response.json()["expected_basis"], "title": "New partial", "sku": "NEW", "quantity": 3})
    assert copied.status_code == 200, copied.text
    listing = ListingRepo(source.db).get_revisions(copied.json()["id"])[0].listing_json
    assert listing == {"sku": "NEW", "quantity": 3}
    assert copied.json()["status"] == "draft"


def test_repeating_an_approved_request_returns_the_same_copy_after_source_changes(source):
    from anteroom.models.listing_copy import ListingCopyReceipt

    request_id = uuid4().hex
    basis = preview(source)["expected_basis"]
    first = duplicate(source, request_id=request_id, expected_basis=basis)
    assert first.status_code == 200, first.text
    source.db.get(Conversation, "source").notes = '{"sellerNotes":"Changed after successful copy"}'
    source.db.commit()
    second = duplicate(source, request_id=request_id, expected_basis=basis)
    assert second.status_code == 200 and second.json()["id"] == first.json()["id"]
    assert source.db.query(Conversation).count() == 2
    assert source.db.query(ListingCopyReceipt).count() == 1
    assert source.db.query(Photo).count() == 4
    checked = source.client.get(f"/api/conversations/source/copy-result/{request_id}")
    assert checked.status_code == 200 and checked.json()["id"] == first.json()["id"]
    assert checked.headers["cache-control"] == "no-store"
    changed = duplicate(source, request_id=request_id, expected_basis=basis, quantity=99)
    assert changed.status_code == 409
    assert source.db.query(Conversation).count() == 2


def _reviewed_row(row):
    return {key: row[key] for key in ("conversation_id", "expected_revision_id", "expected_basis", "expected_result")}


def _quantity_bulk_edit(source, key, *, expect_specifics):
    previewed = source.client.post("/api/listings/bulk-edit/preview", json={
        "conversation_ids": [key], "edits": {"values": {"quantity": 3}},
    })
    assert previewed.status_code == 200, previewed.text
    [row] = previewed.json()["rows"]
    assert row["changes"] == [{"field": "quantity", "old": 2, "new": 3}], row
    applied = source.client.post("/api/listings/bulk-edit/apply", json={
        "edits": {"values": {"quantity": 3}}, "rows": [_reviewed_row(row)],
    })
    assert applied.status_code == 200, applied.text
    assert applied.json()["applied"], applied.json()
    saved = ListingRepo(source.db).get_revisions(key)[0].listing_json
    assert saved["quantity"] == 3
    for field, expected in expect_specifics.items():
        assert saved[field] == expected, (field, saved[field])


def test_copy_keeps_native_forms_and_quantity_bulk_edit_lists_only_quantity(source):
    forms = {market: {"fields": []} for market in ("ebay", "poshmark", "mercari", "depop")}
    specific = {
        "ebay_specifics": {"Brand": "Levi's", "Size": "M"},
        "poshmark_specifics": {"brand": "Levi's", "description": "Blue cotton crew neck"},
        "mercari_specifics": {"brand": "Levi's", "description": "Blue cotton crew neck",
                              "shippingLabel": "USPS Ground Advantage"},
        "depop_specifics": {"style": ["Casual"], "occasion": ["Casual"], "source": "Vintage", "age": "90s"},
    }
    listing_persistence.save_revision(source.db, "source", {
        **source.data, "brand": "Levi's", "description": "Blue cotton crew neck", "condition": "Pre-Owned - Good",
        "_native_forms": forms, **specific,
    }, "user_form")
    response = duplicate(source)
    assert response.status_code == 200, response.text
    key = response.json()["id"]
    copied = ListingRepo(source.db).get_revisions(key)[0].listing_json
    assert copied.get("_native_forms") == forms
    _quantity_bulk_edit(source, key, expect_specifics=specific)


def test_bulk_edit_quantity_on_draft_without_native_forms_lists_only_quantity(source):
    specific = {
        "ebay_specifics": {"Brand": "Levi's", "Size": "M"},
        "poshmark_specifics": {"brand": "Levi's", "description": "Blue cotton crew neck", "originalPrice": 0},
        "mercari_specifics": {"brand": "Levi's", "description": "Blue cotton crew neck",
                              "shippingLabel": "USPS Ground Advantage"},
        "depop_specifics": {"style": ["Casual"], "occasion": ["Casual"], "source": "Vintage", "age": "90s"},
    }
    listing_persistence.save_revision(source.db, "source", {
        **source.data, "brand": "Levi's", "description": "Blue cotton crew neck", "condition": "Pre-Owned - Good",
        **specific,
    }, "user_form")
    response = duplicate(source)
    assert response.status_code == 200, response.text
    key = response.json()["id"]
    assert "_native_forms" not in ListingRepo(source.db).get_revisions(key)[0].listing_json
    _quantity_bulk_edit(source, key, expect_specifics=specific)


def test_removed_copy_is_not_recreated_by_replaying_its_request(source, monkeypatch):

    request_id = uuid4().hex
    basis = preview(source)["expected_basis"]
    first = duplicate(source, request_id=request_id, expected_basis=basis)
    delete_listing(source.db, first.json()["id"])
    source.db.commit()
    result = duplicate(source, request_id=request_id, expected_basis=basis)
    assert result.status_code == 410
    assert source.client.get(f"/api/conversations/source/copy-result/{request_id}").status_code == 410
    assert source.db.query(Conversation).count() == 1


def test_failed_copy_leaves_no_receipt_and_same_approval_can_be_retried(source):
    from anteroom.models.listing_copy import ListingCopyReceipt

    image = ConversationRepo(source.db).get_photos("source")[1]
    path = source.directory / image.stored_filename
    contents = path.read_bytes()
    path.unlink()
    request_id = uuid4().hex
    basis = preview(source)["expected_basis"]
    assert duplicate(source, request_id=request_id, expected_basis=basis).status_code == 422
    assert source.db.query(ListingCopyReceipt).count() == 0
    path.write_bytes(contents)
    assert duplicate(source, request_id=request_id, expected_basis=basis).status_code == 200
    assert source.db.query(ListingCopyReceipt).count() == 1


def test_bulk_review_deduplicates_and_explains_missing_or_busy_sources(source, monkeypatch):
    source.db.add(Conversation(id="busy", title="Busy"))
    source.db.commit()
    monkeypatch.setattr(listing_copy, "running_marketplace", lambda db, key: "ebay" if key == "busy" else None)
    response = source.client.post("/api/listings/copies/preview", json={"conversation_ids": ["source", "missing", "busy", "source"]})
    assert response.status_code == 200, response.text
    rows = response.json()["rows"]
    assert [row["source_id"] for row in rows] == ["source", "missing", "busy"]
    assert rows[0]["photo_count"] == 2 and rows[0]["skip_reason"] is None
    assert rows[1]["skip_reason"] and rows[2]["skip_reason"]
    assert source.db.query(Conversation).count() == 2
    assert source.client.post("/api/listings/copies/preview", json={"conversation_ids": []}).status_code == 422
    assert source.client.post("/api/listings/copies/preview", json={"conversation_ids": ["source"] * 301}).status_code == 422


def test_copy_result_does_not_expose_a_different_sources_request(source):
    request_id = uuid4().hex
    assert duplicate(source, request_id=request_id).status_code == 200
    assert source.client.get(f"/api/conversations/another-source/copy-result/{request_id}").status_code == 404


def test_concurrent_retries_create_one_draft_and_one_set_of_photos(source, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from anteroom.models.listing_copy import ListingCopyReceipt

    # Separate request sessions on a file database model real simultaneous API calls.
    engine = create_engine(f"sqlite:///{tmp_path / 'concurrent-copy.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(Conversation(id="original", title="Coat", status="draft"))
        db.commit()
        original_photo = ConversationRepo(source.db).get_photos("source")[0]
        db.add(Photo(conversation_id="original", original_filename=original_photo.original_filename,
                     stored_filename=original_photo.stored_filename, mime_type=original_photo.mime_type,
                     size_bytes=original_photo.size_bytes, checksum=original_photo.checksum, display_order=0))
        db.commit()
        snapshot = listing_copy.preview(db, "original")
    body = listing_copy.CopyRequest(request_id=uuid4().hex, expected_basis=snapshot["expected_basis"], title="Copy")

    def submit(_index):
        with factory() as db:
            return listing_copy.create_copy(db, "original", body)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, range(2)))
        assert results[0] == results[1]
        with factory() as db:
            assert db.query(Conversation).count() == 2
            assert db.query(ListingCopyReceipt).count() == 1
            assert db.query(Photo).count() == 2
    finally:
        engine.dispose()


def test_batch_preview_basis_matches_create_copy_with_tied_display_order(source):
    """Photos sharing display_order must sort identically in batch_preview and create_copy."""
    existing = ConversationRepo(source.db).get_photos("source")
    # Insert two photos with the same display_order in reverse Photo.id order so
    # SQLite rowid order differs from Photo.id order.
    source.db.add(Conversation(id="tied-photos", title="Tied Photos", status="draft"))
    source.db.flush()
    source.db.add(Photo(
        id="photo-z", conversation_id="tied-photos", original_filename=existing[0].original_filename,
        stored_filename=existing[0].stored_filename, mime_type=existing[0].mime_type,
        size_bytes=existing[0].size_bytes, checksum=existing[0].checksum, display_order=0,
    ))
    source.db.add(Photo(
        id="photo-a", conversation_id="tied-photos", original_filename=existing[1].original_filename,
        stored_filename=existing[1].stored_filename, mime_type=existing[1].mime_type,
        size_bytes=existing[1].size_bytes, checksum=existing[1].checksum, display_order=0,
    ))
    source.db.commit()

    single = listing_copy.preview(source.db, "tied-photos")
    [batch_row] = listing_copy.batch_preview(
        source.db,
        listing_copy.BatchPreviewRequest(conversation_ids=["tied-photos"]),
    )["rows"]
    assert batch_row["expected_basis"] == single["expected_basis"]

    copied = listing_copy.create_copy(
        source.db,
        "tied-photos",
        listing_copy.CopyRequest(
            request_id=uuid4().hex,
            expected_basis=batch_row["expected_basis"],
            title="Tied Photos Copy",
        ),
    )
    assert copied
    assert [p.id for p in ConversationRepo(source.db).get_photos("tied-photos")] == ["photo-a", "photo-z"]
