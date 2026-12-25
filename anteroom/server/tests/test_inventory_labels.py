"""Regression tests for batched conversation note rewrites in ``services/inventory_labels.py``."""
from __future__ import annotations

import importlib
import json
import pkgutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import anteroom.models
from anteroom.database import Base
from anteroom.models.conversation import Conversation
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import inventory_labels
from anteroom.services.hosted_database import _note_statement
from anteroom.services.vendoo_import import parse_notes

for _mod in pkgutil.iter_modules(anteroom.models.__path__):
    importlib.import_module(f"anteroom.models.{_mod.name}")


def _make_engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine


def _seed_labelled(db: Session, count: int, *, labels: str = "bin 4, vintage") -> list[str]:
    base_time = datetime(2026, 1, 1, 12, 0, 0)
    ids: list[str] = []
    for i in range(count):
        conv_id = f"lbl-{i:04d}"
        db.add(
            Conversation(
                id=conv_id,
                title=f"Item {i}",
                notes=json.dumps({"vendooLabels": labels}),
                created_at=base_time + timedelta(seconds=i),
                updated_at=base_time + timedelta(seconds=i),
            )
        )
        ids.append(conv_id)
    db.commit()
    return ids


@contextmanager
def _capture_sql(engine) -> Iterator[list[str]]:
    verbs: list[str] = []

    def _on_exec(_conn, _cursor, statement, _parameters, _context, _executemany):
        verbs.append(statement.strip().split()[0].upper())

    event.listen(engine, "before_cursor_execute", _on_exec)
    try:
        yield verbs
    finally:
        event.remove(engine, "before_cursor_execute", _on_exec)


def test_rename_and_delete_label_use_o1_sql_for_5_vs_50_items():
    def run_for(count: int) -> tuple[list[str], list[str]]:
        engine = _make_engine()
        try:
            SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
            with SessionLocal() as db:
                _seed_labelled(db, count)
            with SessionLocal() as db:
                with _capture_sql(engine) as rename_sql:
                    renamed = inventory_labels.rename_label(db, "bin 4", "bin 9")
                assert renamed["items_changed"] == count
                with _capture_sql(engine) as delete_sql:
                    deleted = inventory_labels.delete_label(db, "bin 9")
                assert deleted["items_changed"] == count
            return rename_sql, delete_sql
        finally:
            engine.dispose()

    rename_5, delete_5 = run_for(5)
    rename_50, delete_50 = run_for(50)

    assert rename_5 == rename_50
    assert delete_5 == delete_50
    assert rename_50.count("UPDATE") == 1
    assert delete_50.count("UPDATE") == 1
    assert len(rename_50) == 3  # SELECT conversations, UPDATE conversations, SELECT business_expenses
    assert len(delete_50) == 2  # SELECT conversations, UPDATE conversations


def test_bulk_rewrite_preserves_updated_at_and_refreshes_identity_map():
    engine = _make_engine()
    try:
        SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
        with SessionLocal() as db:
            ids = _seed_labelled(db, 6, labels="bin 4, vintage")
            loaded = [db.get(Conversation, cid) for cid in ids]
            assert all(c is not None for c in loaded)
            before_stamps = {c.id: c.updated_at for c in loaded if c is not None}

            # Direct write_notes_bulk before commit: in-memory notes fresh, session not dirtied.
            repo = ConversationRepo(db)
            updates = [(c, json.dumps({"vendooLabels": "shelf a, vintage"})) for c in loaded if c is not None]
            written = repo.write_notes_bulk(updates, bump_updated_at=False)
            assert written == 6
            assert not db.dirty
            for conv in loaded:
                assert conv is not None
                assert parse_notes(conv.notes)["vendooLabels"] == "shelf a, vintage"
                assert conv.updated_at == before_stamps[conv.id]
            db.commit()

            # Service rename_label and delete_label preserve updated_at in DB and identity map.
            inventory_labels.rename_label(db, "shelf a", "shelf b")
            for conv in loaded:
                assert conv is not None
                assert parse_notes(conv.notes)["vendooLabels"] == "shelf b, vintage"
                assert conv.updated_at == before_stamps[conv.id]

            inventory_labels.delete_label(db, "shelf b")
            for conv in loaded:
                assert conv is not None
                assert parse_notes(conv.notes)["vendooLabels"] == "vintage"
                assert conv.updated_at == before_stamps[conv.id]

        with SessionLocal() as verify_db:
            for cid, expected_ts in before_stamps.items():
                row = verify_db.get(Conversation, cid)
                assert row is not None
                assert row.updated_at == expected_ts
                assert parse_notes(row.notes)["vendooLabels"] == "vintage"
    finally:
        engine.dispose()


def test_noop_rename_issues_zero_updates_and_reports_matched_ids():
    engine = _make_engine()
    try:
        SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
        with SessionLocal() as db:
            ids = _seed_labelled(db, 5, labels="bin 4, vintage")

        with SessionLocal() as db:
            with _capture_sql(engine) as verbs:
                result = inventory_labels.rename_label(db, "bin 4", "bin 4")

        assert verbs.count("UPDATE") == 0
        assert result["items_changed"] == 5
        assert result["conversation_ids"] == ids
    finally:
        engine.dispose()


def test_bulk_rewrite_chunks_over_200_items():
    engine = _make_engine()
    try:
        SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
        with SessionLocal() as db:
            ids = _seed_labelled(db, 250, labels="bin 4, vintage")

        with SessionLocal() as db:
            with _capture_sql(engine) as verbs:
                result = inventory_labels.rename_label(db, "bin 4", "bin 9")

        assert result["items_changed"] == 250
        assert verbs.count("UPDATE") == 2  # ceil(250 / 200)

        with SessionLocal() as verify_db:
            for cid in ids:
                row = verify_db.get(Conversation, cid)
                assert row is not None
                assert parse_notes(row.notes)["vendooLabels"] == "bin 9, vintage"
    finally:
        engine.dispose()


def test_write_notes_bulk_triggers_seller_changes_and_background_write_tracking():
    engine = _make_engine()
    try:
        with Session(engine) as seed_db:
            _seed_labelled(seed_db, 3, labels="bin 4")

        with Session(engine, expire_on_commit=False) as db:
            event.listen(db, "do_orm_execute", _note_statement)
            try:
                db.info["background_lease"] = ("task-1", "token-1")
                convs = db.query(Conversation).order_by(Conversation.id).all()
                ConversationRepo(db).write_notes_bulk(
                    [(conv, json.dumps({"vendooLabels": "bin 9"})) for conv in convs],
                    bump_updated_at=False,
                )
                assert "listings" in db.info.get("changed_topics", set())
                assert db.info.get("background_lease_writes") is True
            finally:
                event.remove(db, "do_orm_execute", _note_statement)
                db.rollback()
    finally:
        engine.dispose()
