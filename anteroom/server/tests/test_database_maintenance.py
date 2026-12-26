from __future__ import annotations

import unittest

import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base
from anteroom.models.fill_log import FillLogEntry  # noqa: F401
from anteroom.models.registry import FieldRegistry  # noqa: F401
from anteroom.repositories.queries import ConversationRepo, JobRepo


class _DbTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.conv = ConversationRepo(self.db).create(title="Tee")
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, {"title": "Tee"}, source="model")
        self.repo = JobRepo(self.db)
        self.job = self.repo.create(
            self.conv.id, self.rev.id, {"title": "Tee"},  status="completed",
        )

    def tearDown(self):
        self.db.close()


class EventBloatTest(_DbTest):
    def test_progress_keeps_one_row(self):
        for step in ("filling_general", "saving_general", "filling_ebay"):
            self.repo.add_event(self.job.id, "progress", step, {"step": step})

        events = self.repo.get_events(self.job.id)
        self.assertEqual([event.event_type for event in events], ["progress"])
        self.assertEqual(events[0].step, "filling_ebay")

    def test_step_results_keep_their_timings_and_drop_their_blobs(self):
        self.repo.add_event(self.job.id, "step_completed", "filling_ebay", {
            "step": "filling_ebay",
            "duration_ms": 4200,
            "item": {"generalDetails": {"description": "x" * 4000}},
            "schema": {"ebay": {"fields": [{"label": "Type"}]}},
            "fill_log": {"entries": [{"status": "filled"}]},
            "verification": {"readback": True},
        })
        event = self.repo.latest_event(self.job.id, "step_completed")
        self.assertEqual(event.payload, {"step": "filling_ebay", "duration_ms": 4200})


@pytest.mark.sqlite_only("the Mac's SQLite pool is unbounded; Postgres connections are capped")
class ConnectionPoolTest(unittest.TestCase):
    def test_a_checkout_never_waits_for_another_session_to_close(self):
        # A sweep on the event loop opening one more session than the pool's
        # old cap of 15 used to block the whole server for the pool timeout.
        from anteroom.database import engine

        held = [engine.connect() for _ in range(40)]
        try:
            self.assertEqual(len(held), 40)
        finally:
            for connection in held:
                connection.close()


if __name__ == "__main__":
    from anteroom.database import load_models

    load_models()
    unittest.main()
