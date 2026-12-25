"""A new photo goes after every photo the item already has, even after deletes."""
from __future__ import annotations

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.item_event import ItemEvent
from anteroom.repositories.queries import ConversationRepo
from anteroom.routes import hosted_photos
from anteroom.services import listing_persistence, similar_items


def _session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    conv = Conversation(title="Tee", status="draft")
    db.add(conv)
    db.commit()
    return db, conv.id


def _names(db, conv_id):
    rows = db.scalars(select(Photo).where(Photo.conversation_id == conv_id, Photo.marketplace.is_(None))
                      .order_by(Photo.display_order, Photo.id)).all()
    return [row.stored_filename for row in rows]


def _delete(db, conv_id, names):
    for row in db.scalars(select(Photo).where(Photo.conversation_id == conv_id,
                                              Photo.stored_filename.in_(names))).all():
        db.delete(row)
    db.commit()


def test_local_photo_added_after_deletes_goes_last():
    db, conv_id = _session()
    repo = ConversationRepo(db)
    for name in ("A.jpg", "B.jpg", "C.jpg"):
        repo.insert_photo(conv_id, name, name, "image/jpeg", 10)
        db.commit()
    _delete(db, conv_id, ["A.jpg", "B.jpg"])
    repo.insert_photo(conv_id, "D.jpg", "D.jpg", "image/jpeg", 10)
    db.commit()
    assert _names(db, conv_id) == ["C.jpg", "D.jpg"]


def test_hosted_photo_added_after_deletes_goes_last():
    db, conv_id = _session()
    for name in ("A.jpg", "B.jpg", "C.jpg"):
        hosted_photos.save_photo(db, conv_id, name, b"x", 10, 10)
    _delete(db, conv_id, ["A.jpg", "B.jpg"])
    hosted_photos.save_photo(db, conv_id, "D.jpg", b"x", 10, 10)
    assert _names(db, conv_id) == ["C.jpg", "D.jpg"]


def test_hosted_photo_added_after_one_delete_does_not_tie():
    db, conv_id = _session()
    for name in ("A.jpg", "B.jpg", "C.jpg"):
        hosted_photos.save_photo(db, conv_id, name, b"x", 10, 10)
    _delete(db, conv_id, ["A.jpg"])
    hosted_photos.save_photo(db, conv_id, "D.jpg", b"x", 10, 10)
    assert _names(db, conv_id) == ["B.jpg", "C.jpg", "D.jpg"]


def test_cover_stays_an_item_photo_when_a_marketplace_photo_is_added():
    # A marketplace's first photo is numbered 0 within its own group, so it
    # sorted ahead of an item photo left at 1 after the cover was deleted.
    db, conv_id = _session()
    repo = ConversationRepo(db)
    for name in ("A.jpg", "B.jpg"):
        repo.insert_photo(conv_id, name, name, "image/jpeg", 10, checksum=name)
        db.commit()
    _delete(db, conv_id, ["A.jpg"])
    repo.insert_photo(conv_id, "M.jpg", "M.jpg", "image/jpeg", 10, checksum="M.jpg", marketplace="ebay")
    db.commit()
    cover = db.scalar(select(Photo.id).where(Photo.stored_filename == "B.jpg"))
    assert repo.cover_photo(conv_id) == (cover, "B.jpg")
    assert repo.cover_photos([conv_id])[conv_id] == (cover, "B.jpg")
    assert similar_items._load(db)[conv_id].cover_id == cover


def _stored_metas(count: int, *, prefix: str = "img") -> list[dict]:
    return [
        {
            "original_filename": f"{prefix}_{i}.jpg",
            "stored_filename": f"{prefix}_stored_{i}.jpg",
            "mime_type": "image/jpeg",
            "size_bytes": 128,
            "checksum": f"{prefix}_chk_{i}",
            "width": 100,
            "height": 100,
        }
        for i in range(count)
    ]


def _count_queries(engine):
    statements: list[str] = []

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    return statements, lambda: event.remove(engine, "before_cursor_execute", _before_cursor_execute)


def test_add_photos_and_reorder_use_constant_query_counts():
    counts: dict[int, tuple[int, int, int]] = {}
    for n in (5, 16):
        db, conv_id = _session()
        engine = db.get_bind()
        statements, detach = _count_queries(engine)
        try:
            statements.clear()
            photos = listing_persistence.add_photos(db, conv_id, _stored_metas(n))
            add_queries = len(statements)
            assert [p.display_order for p in photos] == list(range(n))
            events = db.scalars(
                select(ItemEvent).where(ItemEvent.conversation_id == conv_id, ItemEvent.action == "photo_added")
            ).all()
            assert len(events) == n

            reversed_ids = [p.id for p in reversed(photos)]
            statements.clear()
            ConversationRepo(db).update_photo_order(conv_id, reversed_ids)
            db.commit()
            repo_reorder_queries = len(statements)
            assert [p.id for p in ConversationRepo(db).get_photos(conv_id)] == reversed_ids

            original_ids = [p.id for p in photos]
            statements.clear()
            listing_persistence.reorder_photos(db, conv_id, original_ids)
            service_reorder_queries = len(statements)
            assert [p.id for p in ConversationRepo(db).get_photos(conv_id)] == original_ids

            counts[n] = (add_queries, repo_reorder_queries, service_reorder_queries)
        finally:
            detach()

    # Query counts must be O(1) across 5 vs 16 photos.
    assert counts[5] == counts[16]
    assert counts[16][0] <= 6
    assert counts[16][1] == 1
    assert counts[16][2] <= 3


def test_add_photos_empty_skips_max_order_query():
    db, conv_id = _session()
    engine = db.get_bind()
    statements, detach = _count_queries(engine)
    try:
        statements.clear()
        assert listing_persistence.add_photos(db, conv_id, []) == []
        assert not any("max(" in s.lower() for s in statements)
    finally:
        detach()


def test_update_photo_order_empty_is_noop():
    db, conv_id = _session()
    photos = listing_persistence.add_photos(db, conv_id, _stored_metas(2))
    engine = db.get_bind()
    statements, detach = _count_queries(engine)
    try:
        statements.clear()
        ConversationRepo(db).update_photo_order(conv_id, [])
        assert statements == []
    finally:
        detach()
    assert [p.id for p in ConversationRepo(db).get_photos(conv_id)] == [p.id for p in photos]


def test_update_photo_order_duplicate_ids_last_occurrence_wins():
    db, conv_id = _session()
    photos = listing_persistence.add_photos(db, conv_id, _stored_metas(3))
    p0, p1, p2 = photos
    ConversationRepo(db).update_photo_order(conv_id, [p0.id, p1.id, p0.id, p2.id])
    db.commit()
    by_id = {p.id: p.display_order for p in ConversationRepo(db).get_photos(conv_id)}
    assert by_id == {p1.id: 1, p0.id: 2, p2.id: 3}


def test_update_photo_order_updates_loaded_identity_map_without_commit_or_extra_queries():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    conv = Conversation(title="Jacket", status="draft")
    other_conv = Conversation(title="Hat", status="draft")
    db.add_all([conv, other_conv])
    db.commit()

    p0, p1, p2 = listing_persistence.add_photos(db, conv.id, _stored_metas(3, prefix="main"))
    mkt_photo = ConversationRepo(db).insert_photo(
        conv.id, "mkt.jpg", "mkt.jpg", "image/jpeg", 10, marketplace="ebay",
    )
    other_photo = ConversationRepo(db).insert_photo(
        other_conv.id, "other.jpg", "other.jpg", "image/jpeg", 10,
    )
    db.commit()

    statements, detach = _count_queries(engine)
    orm_updates: list[str] = []

    def _on_orm_execute(state):
        if state.is_update:
            orm_updates.append(state.statement.table.name)

    event.listen(db, "do_orm_execute", _on_orm_execute)
    try:
        statements.clear()
        ConversationRepo(db).update_photo_order(conv.id, [p2.id, p0.id, p1.id, mkt_photo.id, other_photo.id])
        # Single SQL UPDATE, no commit, no extra SELECTs, and session stays clean.
        assert len(statements) == 1
        assert orm_updates == ["photos"]
        assert not db.dirty
        # Loaded Photo instances reflect the new order immediately in memory.
        assert (p2.display_order, p0.display_order, p1.display_order) == (0, 1, 2)
        # Marketplace-specific and other-conversation photos are untouched.
        assert mkt_photo.display_order == 0
        assert other_photo.display_order == 0
    finally:
        event.remove(db, "do_orm_execute", _on_orm_execute)
        detach()
