"""Regression tests ensuring save_listing_edit and assistant apply never scan full revision history."""

from __future__ import annotations

import sqlite3

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base
import anteroom.main  # noqa: F401
import anteroom.models.sourcing  # noqa: F401
from anteroom.models.listing_evidence import ListingCorrection
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.routes.assistant import REVISION_SOURCE, STALE_PROPOSAL, _apply_to_listing
from anteroom.services import listing_persistence
from anteroom.services.listing_editor import save_listing_edit
from anteroom.services.vendoo_import import parse_notes


class _CountingCursor(sqlite3.Cursor):
    def execute(self, sql, *args):
        self._last_sql = sql
        return super().execute(sql, *args)

    def fetchall(self):
        rows = super().fetchall()
        self.connection._record(getattr(self, "_last_sql", ""), rows)
        return rows

    def fetchone(self):
        row = super().fetchone()
        self.connection._record(getattr(self, "_last_sql", ""), [row] if row is not None else [])
        return row

    def fetchmany(self, size=None):
        rows = super().fetchmany(size) if size is not None else super().fetchmany()
        self.connection._record(getattr(self, "_last_sql", ""), rows)
        return rows


class _CountingConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.recording = False
        self.revision_select_row_counts: list[int] = []

    def cursor(self, *args, **kwargs):
        return super().cursor(_CountingCursor)

    def _record(self, sql: str, rows: list):
        if not self.recording:
            return
        if "listing_revisions" in sql.lower() and sql.lstrip().upper().startswith("SELECT"):
            self.revision_select_row_counts.append(len(rows))


def _make_db():
    raw_conn = sqlite3.connect(":memory:", check_same_thread=False, factory=_CountingConnection)
    engine = create_engine("sqlite://", creator=lambda: raw_conn, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    return session, raw_conn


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


def test_save_listing_edit_fetches_o1_revisions_and_syncs_sku_notes():
    db, conn = _make_db()
    conv1, rev1, doc1 = _seed_with_history(db, 1)
    conv15, rev15, doc15 = _seed_with_history(db, 15)

    # 1 historical revision: change SKU and verify note sync
    conn.revision_select_row_counts.clear()
    conn.recording = True
    save_listing_edit(conv1, {**doc1, "sku": "BIN-NEW-1"}, db, expected_revision_id=rev1)
    conn.recording = False
    counts_1 = list(conn.revision_select_row_counts)

    # 15 historical revisions: change SKU and verify identical O(1) row fetches
    conn.revision_select_row_counts.clear()
    conn.recording = True
    res15 = save_listing_edit(conv15, {**doc15, "sku": "BIN-NEW-15"}, db, expected_revision_id=rev15)
    conn.recording = False
    counts_15 = list(conn.revision_select_row_counts)

    assert counts_1 == counts_15
    assert max(counts_15) <= 1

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


def test_apply_to_listing_fetches_o1_revisions_and_preserves_stale_and_source_behavior():
    db, conn = _make_db()
    conv1, rev1, _ = _seed_with_history(db, 1)
    conv15, rev15, _ = _seed_with_history(db, 15)

    # 1 historical revision
    conn.revision_select_row_counts.clear()
    conn.recording = True
    skipped1 = _apply_to_listing({"listing_id": conv1, "revision_id": rev1, "set": {"asking": 145}}, db)
    conn.recording = False
    assert skipped1 is None
    counts_1 = list(conn.revision_select_row_counts)
    db.commit()

    # 15 historical revisions
    conn.revision_select_row_counts.clear()
    conn.recording = True
    skipped15 = _apply_to_listing({"listing_id": conv15, "revision_id": rev15, "set": {"asking": 155}}, db)
    conn.recording = False
    assert skipped15 is None
    counts_15 = list(conn.revision_select_row_counts)
    db.commit()

    assert counts_1 == counts_15
    assert max(counts_15) <= 1

    # Verify saved revision source & correction source are tagged REVISION_SOURCE
    latest15 = ListingRepo(db).latest_revision(conv15)
    assert latest15 is not None
    assert latest15.listing_json["price"] == 155
    assert latest15.source == REVISION_SOURCE
    corrections = db.query(ListingCorrection).filter_by(revision_id=latest15.id).all()
    assert all(c.source == REVISION_SOURCE for c in corrections)

    # Stale revision_id is rejected without scanning full history
    conn.revision_select_row_counts.clear()
    conn.recording = True
    stale_msg = _apply_to_listing({"listing_id": conv15, "revision_id": rev15, "set": {"asking": 160}}, db)
    conn.recording = False
    assert stale_msg == STALE_PROPOSAL
    assert max(conn.revision_select_row_counts) <= 1

    # Conversation with no revisions is skipped cleanly
    empty_conv = ConversationRepo(db).create(title="Empty")
    assert _apply_to_listing({"listing_id": empty_conv.id, "revision_id": "none", "set": {"asking": 20}}, db) == (
        "It has no listing to change yet."
    )
