"""Real Postgres coverage for concurrent cadence reflows: never substitute SQLite."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

import pytest
from alembic import command
from sqlalchemy import text, update
from sqlalchemy.orm import Session

from test_seller_ownership import migration_engine  # noqa: F401
# Load every app module up front, as the running app does: a module imported lazily
# inside a worker thread registers Session listeners while the other thread commits.
import anteroom.main  # noqa: F401
from anteroom.models.automation import DraftScheduleCadence
from anteroom.models.conversation import Conversation, new_id
from anteroom.models.listing import Listing
from anteroom.services import draft_scheduling
from anteroom.services.schema_migrations import alembic_config


@pytest.fixture
def pg_engine(migration_engine):  # noqa: F811
    if migration_engine.dialect.name != "postgresql":
        pytest.skip("Requires real PostgreSQL row locks")
    command.upgrade(alembic_config(migration_engine.url.render_as_string(hide_password=False)), "head")
    return migration_engine


def _seed_cadence_drafts(engine, count: int) -> list[str]:
    ids: list[str] = []
    base = datetime.now() + timedelta(days=2)
    with Session(engine) as db:
        for idx in range(count):
            conv_id = new_id()
            db.add(Conversation(id=conv_id, title=f"Cadence draft {idx}", status="draft"))
            db.add(Listing(
                conversation_id=conv_id,
                ready_to_list=True,
                scheduled_publish_at=base + timedelta(hours=idx),
                scheduled_marketplaces=["ebay"],
                scheduled_confirmed_at=datetime.now(),
                scheduled_status="scheduled",
                scheduled_mode="cadence",
                scheduled_queue_position=idx + 1,
            ))
            ids.append(conv_id)
        db.commit()
    return ids


def test_concurrent_edits_to_two_cadence_drafts_both_commit(pg_engine):
    first, second, third = _seed_cadence_drafts(pg_engine, 3)
    barrier = threading.Barrier(2, timeout=10)
    errors: list[BaseException] = []
    sessions = [Session(pg_engine), Session(pg_engine)]
    for db in sessions:
        # Connect on this thread; fail fast instead of hanging if a lock wait regresses.
        db.execute(text("SET LOCAL lock_timeout = '15s'"))

    def edit(db: Session, conv_id: str) -> None:
        try:
            # The caller's save writes its own listing row before unscheduling.
            db.execute(update(Listing).where(Listing.conversation_id == conv_id).values(updated_at=datetime.now()))
            barrier.wait()
            assert draft_scheduling.unschedule_on_edit(db, conv_id) is True
            db.commit()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            db.rollback()
            errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=edit, args=pair) for pair in zip(sessions, (first, second), strict=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors

    with Session(pg_engine) as db:
        rows = {row.conversation_id: row for row in db.query(Listing).all()}
        assert rows[first].scheduled_status is None
        assert rows[second].scheduled_status is None
        remaining = rows[third]
        assert remaining.scheduled_status == "scheduled"
        assert remaining.scheduled_mode == "cadence"
        assert remaining.scheduled_queue_position == 1
        assert remaining.scheduled_publish_at is not None


def test_concurrent_cadence_additions_respect_the_daily_limit(pg_engine):
    with Session(pg_engine) as db:
        db.add(DraftScheduleCadence(
            id=new_id(),
            daily_limit=1,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="UTC",
            start_next_day=True,
        ))
        ids: list[str] = []
        for idx in range(2):
            conv_id = new_id()
            db.add(Conversation(id=conv_id, title=f"New cadence draft {idx}", status="draft"))
            db.add(Listing(conversation_id=conv_id, ready_to_list=True))
            ids.append(conv_id)
        db.commit()

    barrier = threading.Barrier(2, timeout=10)
    errors: list[BaseException] = []
    sessions = [Session(pg_engine), Session(pg_engine)]
    for db in sessions:
        db.execute(text("SET LOCAL lock_timeout = '15s'"))

    def add(db: Session, conv_id: str) -> None:
        try:
            # What schedule_draft writes for a cadence draft before it reflows the queue.
            db.execute(update(Listing).where(Listing.conversation_id == conv_id).values(
                scheduled_marketplaces=["ebay"],
                scheduled_confirmed_at=datetime.now(),
                scheduled_status="scheduled",
                scheduled_mode="cadence",
                scheduled_queue_position=1,
                scheduled_publish_at=None,
            ))
            barrier.wait()
            draft_scheduling.reflow_cadence(db, commit=False)
            db.commit()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            db.rollback()
            errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=add, args=pair) for pair in zip(sessions, ids, strict=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors

    with Session(pg_engine) as db:
        slots = [row.scheduled_publish_at for row in db.query(Listing).filter(Listing.conversation_id.in_(ids))]
        assert all(slot is not None for slot in slots)
        assert len({slot.date() for slot in slots if slot is not None}) == 2
