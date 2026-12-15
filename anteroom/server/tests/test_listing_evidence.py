from __future__ import annotations

import copy
import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base, get_db, load_models
from anteroom.main import app
from anteroom.models.listing_evidence import ListingCorrection, SaleSnapshot
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services.generation_history import seller_history_context
from anteroom.services.listing_delete import delete_listing, wipe_contents
from anteroom.services.listing_evidence import (
    corrections_context, explicit_changes, generation_evidence_prompt,
    record_correction,
)
from anteroom.services.registry import MEN_TSHIRT_PATH
from anteroom.services.vendoo_import import merge_notes


@pytest.fixture
def workspace():
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda connection, record: connection.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    conv = ConversationRepo(db).create(title="Nike L Cotton Tee")
    listing = {"title": conv.title, "brand": "Nike", "size": "L", "condition": "Pre-Owned - Good",
               "category_path": MEN_TSHIRT_PATH, "price": 32, "quantity": 1}
    revision = listing_persistence.save_revision(db, conv.id, listing, source="generation")
    app.dependency_overrides[get_db] = lambda: db
    yield db, conv, revision, TestClient(app)
    app.dependency_overrides.pop(get_db, None)
    db.close()
    engine.dispose()


def stored_sale(db, conv_id):
    """Historical observations remain readable after the Vendoo connection is removed."""
    listing = {"title": "Nike L Original Tee", "brand": "Nike", "size": "L",
               "quantity": 1, "category_path": MEN_TSHIRT_PATH, "condition": "Good"}
    db.add(SaleSnapshot(conversation_id=conv_id, sale_key="ebay:2026-10-01T12:00:00+00:00",
                        listing=listing, source="vendoo_first_observed_sold"))
    db.commit()


def test_form_records_only_raw_changes_before_automatic_normalization(workspace):
    db, conv, revision, client = workspace
    submitted = {**revision.listing_json, "size": "M"}
    reply = client.put(f"/api/conversations/{conv.id}/listing", json={"expected_revision_id": ConversationRepo(db).current_revision_id(conv.id) or "", "listing": submitted})
    assert reply.status_code == 200
    correction = db.query(ListingCorrection).one()
    assert correction.changes == {"size": {"before": "L", "after": "M"}}
    current = ListingRepo(db).get_revision(reply.json()["revision_id"])
    assert "M" in current.listing_json["title"]
    assert correction.revision_id == current.id


def test_multi_value_form_edits_survive_save_reload_and_clear(workspace):
    db, conv, revision, client = workspace
    url = f"/api/conversations/{conv.id}/listing"
    submitted = {**revision.listing_json, "ebay_specifics": {
        "season": ["Spring", "Summer", "Fall"], "material": ["Cotton", "Polyester"],
    }}
    assert client.put(url, json={"expected_revision_id": ConversationRepo(db).current_revision_id(conv.id) or "", "listing": submitted}).status_code == 200
    saved = client.get(url).json()["listing"]
    assert saved["ebay_specifics"]["season"] == ["Spring", "Summer", "Fall"]
    assert saved["ebay_specifics"]["material"] == ["Cotton", "Polyester"]
    assert saved["ebay_specifics"]["fabricType"] == "Cotton"
    saved["ebay_specifics"]["season"].remove("Summer")
    saved["ebay_specifics"]["material"] = []
    assert client.put(url, json={"expected_revision_id": ConversationRepo(db).current_revision_id(conv.id) or "", "listing": saved}).status_code == 200
    reloaded = client.get(url).json()["listing"]
    assert reloaded["ebay_specifics"]["season"] == ["Spring", "Fall"]
    assert reloaded["ebay_specifics"]["material"] == []


def test_automated_and_legacy_revisions_do_not_become_corrections(workspace):
    db, conv, revision, _client = workspace
    for source in ("user_form", "generation", "dropdown_normalize", "vendoo_import"):
        listing_persistence.save_revision(db, conv.id, {**revision.listing_json, "size": "M"}, source=source)
    assert not corrections_context(db, conv.id, revision.listing_json)["current_item_corrections"]


def test_clears_are_recorded_private_fields_are_excluded_and_input_is_not_mutated():
    previous = {"brand": "Nike", "description": "Long text", "sku": "secret", "internal_notes": "private", "unknown": "secret"}
    submitted = {**previous, "brand": "", "sku": "new-secret", "internal_notes": "new-private", "unknown": "new"}
    before = copy.deepcopy(previous)
    assert explicit_changes(previous, submitted) == {"brand": {"before": "Nike", "after": ""}}
    assert previous == before


def test_related_edits_are_copy_examples_only_and_latest_current_clear_wins(workspace):
    db, conv, revision, _client = workspace
    record_correction(db, conv.id, revision.id, revision.listing_json, {"brand": {"before": "Nike", "after": ""}})
    other = ConversationRepo(db).create(title="Other")
    record_correction(db, other.id, "r2", revision.listing_json, {
        "brand": {"before": "Unknown", "after": "Nike"},
        "title": {"before": "NIKE SHIRT!!!", "after": "Nike M Cotton Tee"},
    })
    db.commit()
    context = corrections_context(db, conv.id, revision.listing_json)
    assert context["current_item_corrections"]["brand"]["value"] == ""
    assert set(context["related_copy_edits"][0]["changes"]) == {"title"}
    prompt = generation_evidence_prompt(db, conv.id)
    assert "NIKE SHIRT!!!" in prompt
    assert '"r2"' not in prompt








def test_history_matches_snapshot_instead_of_later_edited_brand_and_title(workspace):
    db, conv, revision, _client = workspace
    other = ConversationRepo(db).create(title="Sold")
    other.notes = merge_notes(None, {"vendooStatus": "sold", "vendooSale": {"marketplace": "ebay", "price": 24}, "vendooDates": {"sold": "2026-10-01T12:00:00Z", "listed": "2026-09-01T12:00:00Z"}})
    db.commit()
    stored_sale(db, other.id)
    listing_persistence.save_revision(db, other.id, {**revision.listing_json, "brand": "Adidas", "title": "Edited after sale"}, source="user_form")
    context = seller_history_context(db, conv.id, "- brand: Nike\n- condition: Good", now=datetime(2026, 10, 7, tzinfo=UTC))
    assert context["sales"]["count"] == 1
    example = context["sales"]["examples"][0]
    assert example["title"] == "Nike L Original Tee"
    assert example["listing_text_source"] == "vendoo_first_observed_sold"
    assert example["snapshot_observed_at"]
    assert "PRIVATE-REMOTE-NOTE" not in json.dumps(context)


def test_evidence_survives_regeneration_and_is_deleted_with_listing(workspace):
    db, conv, revision, _client = workspace
    record_correction(db, conv.id, revision.id, revision.listing_json, {"size": {"before": "L", "after": "M"}})
    stored_sale(db, conv.id)
    wipe_contents(db, conv.id, keep_photos=True)
    db.commit()
    assert db.query(ListingCorrection).count() == 1
    assert db.query(SaleSnapshot).count() == 1
    delete_listing(db, conv.id)
    assert db.query(ListingCorrection).count() == db.query(SaleSnapshot).count() == 0


def test_revision_restore_supersedes_current_corrections_without_teaching_related_preferences(workspace):
    from anteroom.repositories.revision_retention import prune_listing
    from test_revision_retention import seed_older_copies

    db, conv, original, client = workspace
    changed = client.put(f"/api/conversations/{conv.id}/listing", json={"expected_revision_id": ConversationRepo(db).current_revision_id(conv.id) or "", "listing": {**original.listing_json, "size": "M"}}).json()
    seed_older_copies(db, original)
    assert prune_listing(db, conv.user_id, conv.id) == 3
    db.commit()
    response = client.post(f"/api/conversations/{conv.id}/revisions/{original.id}/restore", json={"expected_revision_id": changed["revision_id"]})
    assert response.status_code == 200
    context = corrections_context(db, conv.id, original.listing_json)
    assert context["current_item_corrections"]["size"]["value"] == "L"
    assert context["current_item_corrections"]["size"]["source"] == "restore"


@pytest.mark.parametrize("legacy_hash", [False, True])
def test_save_revision_reuses_current_normalized_content(workspace, legacy_hash):
    db, conv, original, _client = workspace
    repo = ListingRepo(db)
    current = repo.get_current(conv.id)
    current.validation_status = "error"
    current.scheduled_status = "scheduled"
    current.scheduled_revision_id = original.id
    if legacy_hash:
        original.normalized_hash = None
    db.commit()
    previous_updated_at = current.updated_at

    saved = listing_persistence.save_revision(
        db, conv.id, {**original.listing_json, "price": 32.0}, "user_form",
        expected_revision_id=original.id,
    )
    assert saved.id == original.id
    assert repo.revision_count(conv.id) == 1
    assert current.current_revision_id == original.id
    assert current.updated_at > previous_updated_at
    # #2309: a no-op save keeps the publish schedule intact.
    assert current.scheduled_status == "scheduled"
    assert current.validation_errors

    changed = listing_persistence.save_revision(
        db, conv.id, {**original.listing_json, "price": 36}, "user_form",
        expected_revision_id=original.id, parent_revision_id=original.id,
    )
    assert changed.id != original.id
    assert changed.parent_revision_id == original.id
    assert current.scheduled_status != "scheduled"
    assert repo.revision_count(conv.id) == 2


def test_save_revision_keeps_a_title_edit_that_comparison_normalizes(workspace):
    from anteroom.services.unsent_edits import normalized_listing_hash

    db, conv, original, _client = workspace
    candidate = {**original.listing_json, "title": "Nike Cotton Tee"}
    assert normalized_listing_hash(candidate) == original.normalized_hash

    saved = listing_persistence.save_revision(
        db, conv.id, candidate, "user_form", expected_revision_id=original.id,
    )
    assert saved.id != original.id
    assert saved.listing_json["title"] == candidate["title"]


def test_restoring_the_current_revision_keeps_its_source_and_corrections(workspace):
    db, conv, original, client = workspace
    path = f"/api/conversations/{conv.id}"
    saved = client.put(f"{path}/listing", json={
        "expected_revision_id": original.id,
        "listing": {**original.listing_json, "title": "Nike L Cotton Shirt"},
    })
    assert saved.status_code == 200, saved.text
    identity = saved.json()["revision_id"]

    response = client.post(f"{path}/revisions/{identity}/restore", json={"expected_revision_id": identity})
    assert response.status_code == 200, response.text
    assert response.json()["revision_id"] == identity
    db.expire_all()
    assert ListingRepo(db).get_revision(identity).source == "user_form"
    assert db.query(ListingCorrection).filter_by(revision_id=identity).one().source == "user_form"


def test_desktop_revision_history_reads_only_summary_fields(workspace):
    db, conv, original, client = workspace
    path = f"/api/conversations/{conv.id}/revisions"
    statements = []

    def capture(_conn, cursor, statement, *_args):
        if "FROM listing_revisions" in statement:
            statements.append((statement, len(cursor.description)))

    engine = db.get_bind()
    event.listen(engine, "after_cursor_execute", capture)
    try:
        response = client.get(path)
    finally:
        event.remove(engine, "after_cursor_execute", capture)
    assert response.status_code == 200, response.text
    assert response.json() == [{
        "id": original.id, "source": original.source, "created_at": original.created_at.isoformat(),
        "parent_revision_id": None, "title": original.listing_json["title"],
    }]
    assert len(statements) == 1
    statement, columns = statements[0]
    assert "listing_revisions.listing_json" not in statement
    assert columns == 5
    assert client.get(f"{path}/{original.id}").json()["listing"] == original.listing_json


def test_corrections_reach_initial_generation_with_canonical_rules(workspace):
    from anteroom.services.chat_prompts import listing_generation_messages
    from anteroom.services.skill_formulas import with_pinned_formulas
    db, conv, original, client = workspace
    client.put(f"/api/conversations/{conv.id}/listing", json={"expected_revision_id": ConversationRepo(db).current_revision_id(conv.id) or "", "listing": {**original.listing_json, "size": "M"}})
    prompt = listing_generation_messages(with_pinned_formulas(""), "", "- brand: Nike", db, conv.id)[0]["content"]
    assert "--- Seller corrections ---" in prompt
    assert '"size": {"value": "M"' in prompt
    assert "Never transfer another item's facts" in prompt
    assert "buyer-facing listing copy" in prompt
