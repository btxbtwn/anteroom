"""Regression tests ensuring save_listing_edit and assistant apply never scan full revision history."""

from __future__ import annotations

from contextlib import contextmanager

from sqlalchemy import event
from sqlalchemy.orm import Session

from anteroom.models.listing_evidence import ListingCorrection
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.routes.assistant import REVISION_SOURCE, STALE_PROPOSAL, _apply_to_listing
from anteroom.services import listing_persistence
from anteroom.services.listing_editor import save_listing_edit
from anteroom.services.vendoo_import import parse_notes


class _RevisionSelectRecorder:
    def __init__(self) -> None:
        self.sql_selects: list[str] = []
        self.row_counts: list[int] = []


@contextmanager
def _record_revision_selects(engine, db: Session):
    recorder = _RevisionSelectRecorder()

    def _on_before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if "listing_revisions" in statement.lower() and statement.lstrip().upper().startswith("SELECT"):
            recorder.sql_selects.append(statement)

    def _on_do_orm_execute(orm_execute_state):
        if not orm_execute_state.is_select:
            return None
        compiled = str(orm_execute_state.statement.compile(dialect=engine.dialect))
        if "listing_revisions" not in compiled.lower():
            return None
        result = orm_execute_state.invoke_statement()
        frozen = result.freeze()
        recorder.row_counts.append(len(frozen.data))
        return frozen()

    event.listen(engine, "before_cursor_execute", _on_before_cursor_execute)
    event.listen(db, "do_orm_execute", _on_do_orm_execute)
    try:
        yield recorder
    finally:
        event.remove(db, "do_orm_execute", _on_do_orm_execute)
        event.remove(engine, "before_cursor_execute", _on_before_cursor_execute)


def _seed_with_history(db, count: int, *, sku_prefix: str = "BIN"):
    conv = ConversationRepo(db).create(title=f"Item {count}")
    base = {
        "title": "Carhartt Chore Coat",
        "description": "Canvas chore coat.",
        "price": 100,
        "_native_forms": {
            "ebay": {"fields": [{"id": f"f{i}", "options": [f"o{j}" for j in range(10)]} for i in range(5)]}
        },
    }
    last_rev = None
    for i in range(count):
        last_rev = listing_persistence.save_revision(
            db,
            conv.id,
            {**base, "price": 100 + i, "sku": f"{sku_prefix}-{i + 1}"},
            source="user_form",
        )
    assert last_rev is not None
    db.commit()
    db.expire_all()
    return conv.id, last_rev.id, dict(last_rev.listing_json)


def test_save_listing_edit_fetches_o1_revisions_and_syncs_sku_notes(migrated_engine):
    with Session(migrated_engine) as db:
        conv1, rev1, doc1 = _seed_with_history(db, 1)
        conv15, rev15, doc15 = _seed_with_history(db, 15)

        # 1 historical revision: change SKU and verify note sync
        with _record_revision_selects(migrated_engine, db) as rec1:
            save_listing_edit(conv1, {**doc1, "sku": "BIN-NEW-1"}, db, expected_revision_id=rev1)
        assert len(rec1.row_counts) == len(rec1.sql_selects)

        # 15 historical revisions: change SKU and verify identical O(1) row fetches
        with _record_revision_selects(migrated_engine, db) as rec15:
            res15 = save_listing_edit(conv15, {**doc15, "sku": "BIN-NEW-15"}, db, expected_revision_id=rev15)
        assert len(rec15.row_counts) == len(rec15.sql_selects)

        assert rec1.row_counts == rec15.row_counts
        assert rec15.row_counts
        assert max(rec15.row_counts) <= 1

        # Verify SKU change synced to Item Details notes, and unchanged SKU does not clobber notes
        conv_row_15 = ConversationRepo(db).get(conv15)
        assert conv_row_15 is not None
        assert parse_notes(conv_row_15.notes).get("sku") == "BIN-NEW-15"

        # Editing a non-SKU field leaves the synced SKU note intact
        latest_doc_15 = ListingRepo(db).get_revision(res15["revision_id"]).listing_json
        save_listing_edit(conv15, {**latest_doc_15, "price": 199}, db, expected_revision_id=res15["revision_id"])
        conv_row_15 = ConversationRepo(db).get(conv15)
        assert conv_row_15 is not None
        assert parse_notes(conv_row_15.notes).get("sku") == "BIN-NEW-15"

        # Clearing SKU clears the note
        cur_id = ListingRepo(db).get_current(conv15).current_revision_id
        cur_doc = ListingRepo(db).get_revision(cur_id).listing_json
        save_listing_edit(conv15, {**cur_doc, "sku": ""}, db, expected_revision_id=cur_id)
        conv_row_15 = ConversationRepo(db).get(conv15)
        assert conv_row_15 is not None
        assert not parse_notes(conv_row_15.notes).get("sku")


def test_apply_to_listing_fetches_o1_revisions_and_preserves_stale_and_source_behavior(migrated_engine):
    with Session(migrated_engine) as db:
        conv1, rev1, _ = _seed_with_history(db, 1)
        conv15, rev15, _ = _seed_with_history(db, 15)

        # 1 historical revision
        with _record_revision_selects(migrated_engine, db) as rec1:
            skipped1 = _apply_to_listing({"listing_id": conv1, "revision_id": rev1, "set": {"asking": 145}}, db)
        assert skipped1 is None
        assert len(rec1.row_counts) == len(rec1.sql_selects)
        db.commit()

        # 15 historical revisions
        with _record_revision_selects(migrated_engine, db) as rec15:
            skipped15 = _apply_to_listing({"listing_id": conv15, "revision_id": rev15, "set": {"asking": 155}}, db)
        assert skipped15 is None
        assert len(rec15.row_counts) == len(rec15.sql_selects)
        db.commit()

        assert rec1.row_counts == rec15.row_counts
        assert rec15.row_counts
        assert max(rec15.row_counts) <= 1

        # Verify saved revision source & correction source are tagged REVISION_SOURCE
        latest15 = ListingRepo(db).latest_revision(conv15)
        assert latest15 is not None
        assert latest15.listing_json["price"] == 155
        assert latest15.source == REVISION_SOURCE
        corrections = db.query(ListingCorrection).filter_by(revision_id=latest15.id).all()
        assert all(c.source == REVISION_SOURCE for c in corrections)

        # Stale revision_id is rejected without scanning full history
        with _record_revision_selects(migrated_engine, db) as rec_stale:
            stale_msg = _apply_to_listing({"listing_id": conv15, "revision_id": rev15, "set": {"asking": 160}}, db)
        assert stale_msg == STALE_PROPOSAL
        assert len(rec_stale.row_counts) == len(rec_stale.sql_selects)
        assert rec_stale.row_counts
        assert max(rec_stale.row_counts) <= 1

        # Conversation with no revisions is skipped cleanly
        empty_conv = ConversationRepo(db).create(title="Empty")
        assert _apply_to_listing({"listing_id": empty_conv.id, "revision_id": "none", "set": {"asking": 20}}, db) == (
            "It has no listing to change yet."
        )
