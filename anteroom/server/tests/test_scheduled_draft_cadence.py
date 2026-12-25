from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from anteroom.database import Base, get_db
from anteroom.main import app
from anteroom.models.automation import DraftScheduleCadence, ScheduledPublishLog
from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation, Photo, new_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.services import draft_scheduling, listing_delete, listing_persistence


def _valid_listing_json(**overrides) -> dict:
    base = {
        "title": "Patagonia L Vintage Fleece Jacket Gray",
        "description": "Warm heather gray quarter-zip fleece jacket in great pre-owned condition.\n\nFlaws: None\nMeasurements: Chest 22 in, Length 28 in",
        "brand": "Patagonia",
        "category": "Men > Coats & Jackets",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
        "condition": "Good",
        "price": 58.0,
        "quantity": 1,
        "sku": "PAT-001",
        "size": "L",
        "color": "Gray",
        "weight_lb": 1,
        "weight_oz": 4,
        "package_dimensions_in": "13x10x3",
        "ebay_specifics": {
            "brand": "Patagonia",
            "department": "Women",
            "size": "L",
            "sizeType": "Regular",
            "style": "Straight",
            "color": "Gray",
            "type": "Jeans",
        },
    }
    base.update(overrides)
    return base


class ScheduledDraftCadenceTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        engine = create_engine(f"sqlite:///{folder}/cadence.db", connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        self.db = self.Session()
        app.dependency_overrides[get_db] = lambda: self.db
        self.enterContext(patch("anteroom.database.SessionLocal", self.Session))
        self.enterContext(patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]))
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()

    def _create_draft(self, suffix: str, *, with_photo: bool = True) -> tuple[Conversation, Listing, ListingRevision]:
        title = f"Patagonia L Vintage Jacket {suffix}"
        conv = Conversation(id=new_id(), title=title, status="draft")
        self.db.add(conv)
        self.db.flush()
        if with_photo:
            self.db.add(Photo(
                id=new_id(),
                conversation_id=conv.id,
                original_filename=f"{suffix}.jpg",
                stored_filename=f"{suffix}.jpg",
                mime_type="image/jpeg",
                size_bytes=1024,
                display_order=0,
            ))
        rev = listing_persistence.save_revision(
            self.db,
            conv.id,
            _valid_listing_json(title=title),
            source="manual",
            commit=True,
        )
        listing = self.db.query(Listing).filter_by(conversation_id=conv.id).one()
        return conv, listing, rev

    def _local_str(self, iso_utc: str, tz_name: str = "America/Chicago") -> str:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone(ZoneInfo(tz_name))
        return dt.strftime("%Y-%m-%d %H:%M")

    def test_cadence_defaults_validation_and_persistence(self):
        res = self.client.get("/api/automations/scheduled-drafts/cadence?timezone=America/Chicago")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["configured"])
        self.assertEqual(body["daily_limit"], 5)
        self.assertEqual(body["window_start"], "09:00")
        self.assertEqual(body["window_end"], "17:00")
        self.assertEqual(body["weekdays"], [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual(body["timezone"], "America/Chicago")
        self.assertTrue(body["start_next_day"])
        self.assertEqual(len(body["next_slots"]), 5)

        # Invalid window end before start is rejected.
        bad_window = self.client.put(
            "/api/automations/scheduled-drafts/cadence",
            json={
                "daily_limit": 5,
                "window_start": "17:00",
                "window_end": "09:00",
                "weekdays": [0, 1, 2, 3, 4],
                "timezone": "America/Chicago",
                "start_next_day": True,
            },
        )
        self.assertEqual(bad_window.status_code, 400)

        # Invalid timezone is rejected.
        bad_tz = self.client.put(
            "/api/automations/scheduled-drafts/cadence",
            json={
                "daily_limit": 5,
                "window_start": "09:00",
                "window_end": "17:00",
                "weekdays": [0, 1, 2, 3, 4],
                "timezone": "Mars/Olympus_Mons",
                "start_next_day": True,
            },
        )
        self.assertEqual(bad_tz.status_code, 400)

        # Saving valid cadence persists it.
        saved = self.client.put(
            "/api/automations/scheduled-drafts/cadence",
            json={
                "daily_limit": 4,
                "window_start": "10:00",
                "window_end": "16:00",
                "weekdays": [0, 1, 2, 3, 4],
                "timezone": "America/Chicago",
                "start_next_day": True,
            },
        )
        self.assertEqual(saved.status_code, 200)
        saved_body = saved.json()
        self.assertTrue(saved_body["configured"])
        self.assertEqual(saved_body["daily_limit"], 4)
        self.assertEqual(saved_body["weekdays"], [0, 1, 2, 3, 4])
        self.assertEqual(saved_body["reflowed_count"], 0)

    def test_cadence_fills_first_five_slots_of_next_day_and_rolls_over(self):
        # Monday 2026-12-07 14:00 Chicago (20:00 UTC)
        now = datetime(2026, 12, 7, 20, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=5,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=True,
            now=now,
        )
        drafts = [self._create_draft(f"Item {i}")[0] for i in range(1, 7)]

        # Confirm is still required in cadence mode.
        with self.assertRaises(draft_scheduling.SchedulePublishError):
            draft_scheduling.schedule_draft(
                self.db, drafts[0].id, marketplaces=["poshmark"], confirm=False, mode="cadence", now=now,
            )

        views = [
            draft_scheduling.schedule_draft(
                self.db, conv.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=now,
            )
            for conv in drafts
        ]
        assigned_local = [self._local_str(v["scheduled_publish_at"]) for v in views]
        self.assertEqual(
            assigned_local,
            [
                "2026-12-08 09:00",
                "2026-12-08 11:00",
                "2026-12-08 13:00",
                "2026-12-08 15:00",
                "2026-12-08 17:00",
                "2026-12-09 09:00",
            ],
        )
        self.assertEqual([v["scheduled_mode"] for v in views], ["cadence"] * 6)
        self.assertEqual([v["scheduled_queue_position"] for v in views], [1, 2, 3, 4, 5, 6])

    def test_cadence_skips_inactive_weekdays(self):
        # Friday 2026-12-04 12:00 Chicago (18:00 UTC) -> next active weekday for Mon-Fri is Monday 2026-12-07
        now = datetime(2026, 12, 4, 18, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=2,
            window_start="10:00",
            window_end="14:00",
            weekdays=[0, 1, 2, 3, 4],
            timezone="America/Chicago",
            start_next_day=True,
            now=now,
        )
        drafts = [self._create_draft(f"Weekday {i}")[0] for i in range(3)]
        views = [
            draft_scheduling.schedule_draft(
                self.db, conv.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=now,
            )
            for conv in drafts
        ]
        self.assertEqual(
            [self._local_str(v["scheduled_publish_at"]) for v in views],
            ["2026-12-07 10:00", "2026-12-07 14:00", "2026-12-08 10:00"],
        )

    def test_auto_reflow_on_unschedule_edit_sale_delete_and_cadence_change(self):
        # Monday 2026-12-07 14:00 Chicago (20:00 UTC)
        now = datetime(2026, 12, 7, 20, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=2,
            window_start="10:00",
            window_end="14:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=True,
            now=now,
        )
        items = [self._create_draft(f"Reflow {i}") for i in range(1, 7)]
        for conv, _listing, _rev in items:
            draft_scheduling.schedule_draft(
                self.db, conv.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=now,
            )

        def times_for(indices: list[int]) -> list[str]:
            self.db.expire_all()
            out: list[str] = []
            for idx in indices:
                listing = self.db.query(Listing).filter_by(conversation_id=items[idx][0].id).one()
                out.append(self._local_str(draft_scheduling.schedule_view(listing)["scheduled_publish_at"]))
            return out

        self.assertEqual(
            times_for([0, 1, 2, 3, 4, 5]),
            [
                "2026-12-08 10:00",
                "2026-12-08 14:00",
                "2026-12-09 10:00",
                "2026-12-09 14:00",
                "2026-12-10 10:00",
                "2026-12-10 14:00",
            ],
        )

        # 1) Unscheduling item 0 pulls 1..5 forward.
        with patch("anteroom.services.draft_scheduling._now", return_value=now):
            draft_scheduling.unschedule_draft(self.db, items[0][0].id, now=now)
        self.assertEqual(
            times_for([1, 2, 3, 4, 5]),
            [
                "2026-12-08 10:00",
                "2026-12-08 14:00",
                "2026-12-09 10:00",
                "2026-12-09 14:00",
                "2026-12-10 10:00",
            ],
        )

        # 2) Editing item 1 unschedules item 1 and pulls 2..5 forward.
        with patch("anteroom.services.draft_scheduling._now", return_value=now):
            listing_persistence.save_revision(
                self.db,
                items[1][0].id,
                _valid_listing_json(title="Edited Reflow 2", price=64.0),
                source="manual",
                parent_revision_id=items[1][2].id,
                expected_revision_id=items[1][2].id,
                commit=True,
            )
        self.assertEqual(
            times_for([2, 3, 4, 5]),
            [
                "2026-12-08 10:00",
                "2026-12-08 14:00",
                "2026-12-09 10:00",
                "2026-12-09 14:00",
            ],
        )

        # 3) Marking item 2 sold unschedules item 2 and pulls 3..5 forward.
        with patch("anteroom.services.draft_scheduling._now", return_value=now):
            conv2 = self.db.get(Conversation, items[2][0].id)
            assert conv2 is not None
            conv2.status = "sold"
            self.db.flush()
            self.assertTrue(draft_scheduling.unschedule_on_sale(self.db, conv2.id))
            self.db.commit()
        self.assertEqual(
            times_for([3, 4, 5]),
            ["2026-12-08 10:00", "2026-12-08 14:00", "2026-12-09 10:00"],
        )

        # 4) Deleting item 3 pulls 4..5 forward.
        with patch("anteroom.services.draft_scheduling._now", return_value=now):
            listing_delete.delete_listing(self.db, items[3][0].id)
        self.assertEqual(times_for([4, 5]), ["2026-12-08 10:00", "2026-12-08 14:00"])

        # 5) Changing cadence settings reflows active cadence drafts immediately.
        updated = draft_scheduling.save_cadence(
            self.db,
            daily_limit=1,
            window_start="11:30",
            window_end="15:30",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=True,
            now=now,
        )
        self.assertEqual(updated["reflowed_count"], 2)
        self.assertEqual(times_for([4, 5]), ["2026-12-08 11:30", "2026-12-09 11:30"])

    def test_individually_pinned_drafts_stay_fixed_and_count_toward_daily_cap(self):
        # Monday 2026-12-07 14:00 Chicago (20:00 UTC)
        now = datetime(2026, 12, 7, 20, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=3,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=True,
            now=now,
        )
        c1, _, _ = self._create_draft("Cadence 1")
        c2, _, _ = self._create_draft("Cadence 2")
        c3, _, _ = self._create_draft("Cadence 3")
        pinned, _, _ = self._create_draft("Pinned")

        # Queue 3 cadence drafts -> fill Tuesday 09:00, 13:00, 17:00.
        for conv in (c1, c2, c3):
            draft_scheduling.schedule_draft(
                self.db, conv.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=now,
            )

        # Pin a specific draft on Tuesday at 13:00 Chicago (19:00 UTC).
        pinned_time = datetime(2026, 12, 8, 19, 0, 0)
        draft_scheduling.schedule_draft(
            self.db, pinned.id, publish_at=pinned_time, marketplaces=["ebay"], confirm=True, mode="specific", now=now,
        )

        # Tuesday stays at 3 total: pinned stays at 13:00, c1/c2 take 09:00 & 17:00 (avoiding 13:00 collision),
        # and c3 shifts cleanly to Wednesday 09:00.
        self.db.expire_all()
        got = {
            name: self._local_str(draft_scheduling.schedule_view(self.db.query(Listing).filter_by(conversation_id=c.id).one())["scheduled_publish_at"])
            for name, c in (("pinned", pinned), ("c1", c1), ("c2", c2), ("c3", c3))
        }
        self.assertEqual(got["pinned"], "2026-12-08 13:00")
        self.assertEqual(got["c1"], "2026-12-08 09:00")
        self.assertEqual(got["c2"], "2026-12-08 17:00")
        self.assertEqual(got["c3"], "2026-12-09 09:00")

        # Unscheduling the pinned draft frees Tuesday's 3rd slot so c3 pulls back into Tuesday.
        draft_scheduling.unschedule_draft(self.db, pinned.id, now=now)
        self.db.expire_all()
        c3_after = self._local_str(draft_scheduling.schedule_view(self.db.query(Listing).filter_by(conversation_id=c3.id).one())["scheduled_publish_at"])
        self.assertEqual(c3_after, "2026-12-08 17:00")

    def test_start_next_day_keeps_existing_today_cadence_drafts_in_place(self):
        # Monday 2026-12-07 20:00 UTC -> queue 2 drafts for Tuesday 2026-12-08.
        monday = datetime(2026, 12, 7, 20, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=2,
            window_start="09:00",
            window_end="15:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=True,
            now=monday,
        )
        c1, _, _ = self._create_draft("Tuesday 1")
        c2, _, _ = self._create_draft("Tuesday 2")
        c3, _, _ = self._create_draft("Added Tuesday Morning")
        draft_scheduling.schedule_draft(self.db, c1.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=monday)
        draft_scheduling.schedule_draft(self.db, c2.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=monday)

        # Now it's Tuesday 08:00 Chicago (14:00 UTC). Adding c3 must NOT push c1/c2 to Wednesday.
        tuesday_morning = datetime(2026, 12, 8, 14, 0, 0)
        v3 = draft_scheduling.schedule_draft(
            self.db, c3.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=tuesday_morning,
        )
        self.db.expire_all()
        v1 = draft_scheduling.schedule_view(self.db.query(Listing).filter_by(conversation_id=c1.id).one())
        v2 = draft_scheduling.schedule_view(self.db.query(Listing).filter_by(conversation_id=c2.id).one())
        self.assertEqual(self._local_str(v1["scheduled_publish_at"]), "2026-12-08 09:00")
        self.assertEqual(self._local_str(v2["scheduled_publish_at"]), "2026-12-08 15:00")
        self.assertEqual(self._local_str(v3["scheduled_publish_at"]), "2026-12-09 09:00")

    def test_include_today_uses_remaining_future_slots_and_counts_published_today(self):
        # Tuesday 2026-12-08 10:00 Chicago (16:00 UTC). Slots for 3/day 09:00-17:00 are 09:00 (past), 13:00, 17:00.
        tuesday = datetime(2026, 12, 8, 16, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=3,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=tuesday,
        )
        # Pretend 2 drafts already published earlier today (09:00 Chicago = 15:00 UTC).
        published_conv, _, _ = self._create_draft("Already Published")
        for i in range(2):
            self.db.add(ScheduledPublishLog(
                id=new_id(),
                conversation_id=published_conv.id,
                revision_id=None,
                marketplaces=["poshmark"],
                scheduled_for=datetime(2026, 12, 8, 15, i, 0),
                status="published",
                created_at=datetime(2026, 12, 8, 15, i, 0),
                finished_at=datetime(2026, 12, 8, 15, i, 5),
            ))
        self.db.commit()

        # Only 1 slot left in today's cap (3 - 2 = 1 -> 13:00); second draft rolls to Wednesday 09:00.
        c1, _, _ = self._create_draft("Today Slot")
        c2, _, _ = self._create_draft("Tomorrow Slot")
        v1 = draft_scheduling.schedule_draft(self.db, c1.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=tuesday)
        v2 = draft_scheduling.schedule_draft(self.db, c2.id, marketplaces=["poshmark"], confirm=True, mode="cadence", now=tuesday)
        self.assertEqual(self._local_str(v1["scheduled_publish_at"]), "2026-12-08 13:00")
        self.assertEqual(self._local_str(v2["scheduled_publish_at"]), "2026-12-09 09:00")

    def test_bulk_schedule_cadence_and_due_publish_clears_mode(self):
        c1, _, _ = self._create_draft("Bulk 1")
        c2, _, _ = self._create_draft("Bulk 2")
        c_bad, _, _ = self._create_draft("No Photo", with_photo=False)

        res = self.client.post(
            "/api/automations/scheduled-drafts/bulk-schedule",
            json={
                "conversation_ids": [c1.id, c2.id, c_bad.id],
                "mode": "cadence",
                "marketplaces": ["poshmark"],
                "confirm": True,
                "timezone": "America/Chicago",
            },
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(data["scheduled"]), 2)
        self.assertEqual(len(data["failed"]), 1)
        self.assertEqual(data["failed"][0]["conversation_id"], c_bad.id)
        self.assertEqual(data["scheduled"][0]["scheduled_mode"], "cadence")
        self.assertEqual(data["scheduled"][1]["scheduled_mode"], "cadence")
        self.assertLess(data["scheduled"][0]["scheduled_publish_at"], data["scheduled"][1]["scheduled_publish_at"])

        due_time = datetime.fromisoformat(data["scheduled"][0]["scheduled_publish_at"].replace("Z", "+00:00")).replace(tzinfo=None)

        async def fake_publisher(conv_id: str, markets: list[str], _rev_id: str) -> dict:
            return {"ok": True, "marketplaces": {m: {"state": "published"} for m in markets}}

        outcomes = asyncio.run(
            draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(seconds=5), publisher=fake_publisher)
        )
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["ok"])
        self.db.expire_all()
        l1 = self.db.query(Listing).filter_by(conversation_id=c1.id).one()
        self.assertEqual(l1.scheduled_status, "published")
        self.assertIsNone(l1.scheduled_mode)
        self.assertIsNone(l1.scheduled_queue_position)

    def _count_db_ops(self, fn):
        engine = self.db.get_bind()
        queries: list[str] = []
        commits = [0]

        def before_cursor_execute(_conn, _cursor, statement, _params, _context, _executemany):
            queries.append(statement)

        def on_commit(_conn):
            commits[0] += 1

        event.listen(engine, "before_cursor_execute", before_cursor_execute)
        event.listen(engine, "commit", on_commit)
        try:
            result = fn()
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)
            event.remove(engine, "commit", on_commit)
        return result, len(queries), commits[0]

    def test_bulk_schedule_and_unschedule_o1_queries_and_single_commit(self):
        tuesday = datetime(2026, 12, 8, 16, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=10,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=True,
            now=tuesday,
        )

        ids_5 = [self._create_draft(f"Batch5-{i}")[0].id for i in range(5)]
        self.db.expire_all()
        res_s5, q_s5, c_s5 = self._count_db_ops(
            lambda: draft_scheduling.bulk_schedule(
                self.db,
                ids_5,
                marketplaces=["poshmark", "mercari", "ebay"],
                confirm=True,
                now=tuesday,
                mode="cadence",
                timezone="America/Chicago",
            )
        )
        self.assertEqual(len(res_s5["scheduled"]), 5)
        self.assertEqual(res_s5["failed"], [])
        self.assertEqual(c_s5, 1)

        res_u5, q_u5, c_u5 = self._count_db_ops(
            lambda: draft_scheduling.bulk_unschedule(self.db, ids_5, reason="cleanup")
        )
        self.assertEqual(len(res_u5["unscheduled"]), 5)
        self.assertEqual(res_u5["failed"], [])
        self.assertEqual(c_u5, 1)

        ids_25 = [self._create_draft(f"Batch25-{i}")[0].id for i in range(25)]
        self.db.expire_all()
        res_s25, q_s25, c_s25 = self._count_db_ops(
            lambda: draft_scheduling.bulk_schedule(
                self.db,
                ids_25,
                marketplaces=["poshmark", "mercari", "ebay"],
                confirm=True,
                now=tuesday,
                mode="cadence",
                timezone="America/Chicago",
            )
        )
        self.assertEqual(len(res_s25["scheduled"]), 25)
        self.assertEqual(res_s25["failed"], [])
        self.assertEqual(c_s25, 1)
        self.assertEqual(q_s25, q_s5)
        self.assertLessEqual(q_s25, 22)

        res_u25, q_u25, c_u25 = self._count_db_ops(
            lambda: draft_scheduling.bulk_unschedule(self.db, ids_25, reason="cleanup")
        )
        self.assertEqual(len(res_u25["unscheduled"]), 25)
        self.assertEqual(res_u25["failed"], [])
        self.assertEqual(c_u25, 1)
        self.assertEqual(q_u25, q_u5)
        self.assertLessEqual(q_u25, 8)

    def test_bulk_schedule_partial_failure_isolation_and_no_dirty_mutations(self):
        tuesday = datetime(2026, 12, 8, 16, 0, 0)

        # Upfront invalid marketplace returns partial-failure shape with 0 DB queries.
        c_ok1, _, _ = self._create_draft("Valid 1")
        c_ok2, _, _ = self._create_draft("Valid 2")
        ok1_id, ok2_id = c_ok1.id, c_ok2.id
        res_invalid_mkt, q_invalid, c_invalid = self._count_db_ops(
            lambda: draft_scheduling.bulk_schedule(
                self.db,
                [ok1_id, ok2_id],
                marketplaces=["not_a_marketplace"],
                confirm=True,
                now=tuesday,
                mode="cadence",
                timezone="America/Chicago",
            )
        )
        self.assertEqual(q_invalid, 0)
        self.assertEqual(c_invalid, 0)
        self.assertEqual(res_invalid_mkt["scheduled"], [])
        self.assertEqual(len(res_invalid_mkt["failed"]), 2)
        self.assertIsNone(self.db.query(DraftScheduleCadence).first())

        # All-fail batch does not create a default cadence row.
        c_no_photo, _, _ = self._create_draft("No Photo", with_photo=False)
        res_all_fail = draft_scheduling.bulk_schedule(
            self.db,
            [c_no_photo.id],
            marketplaces=["poshmark"],
            confirm=True,
            now=tuesday,
            mode="cadence",
            timezone="America/Chicago",
        )
        self.assertEqual(res_all_fail["scheduled"], [])
        self.assertEqual(len(res_all_fail["failed"]), 1)
        self.assertIsNone(self.db.query(DraftScheduleCadence).first())

        # Held, publishing, sold, missing-photo, bundled-component, and missing-id all fail cleanly.
        c_held, l_held, _ = self._create_draft("Held")
        draft_scheduling.set_draft_hold(self.db, c_held.id, "Needs measurements")

        c_pub, l_pub, _ = self._create_draft("Publishing")
        l_pub.scheduled_status = "publishing"
        l_pub.validation_status = "stale_before"
        l_pub.validation_errors = [{"message": "unchanged"}]

        c_sold, _, _ = self._create_draft("Sold")
        c_sold.status = "sold"

        c_bundle, _, _ = self._create_draft("Bundle Parent")
        c_comp, _, _ = self._create_draft("Bundled Component")
        self.db.add(BundleComponent(
            id=new_id(),
            bundle_conversation_id=c_bundle.id,
            component_conversation_id=c_comp.id,
            quantity=1,
        ))
        self.db.commit()

        res = draft_scheduling.bulk_schedule(
            self.db,
            [c_ok1.id, c_held.id, c_no_photo.id, c_pub.id, c_sold.id, c_comp.id, "missing-conv", c_ok2.id],
            marketplaces=["poshmark", "mercari"],
            confirm=True,
            now=tuesday,
            mode="cadence",
            timezone="America/Chicago",
        )
        self.assertEqual([item["conversation_id"] for item in res["scheduled"]], [c_ok1.id, c_ok2.id])
        failed_ids = {item["conversation_id"] for item in res["failed"]}
        self.assertEqual(failed_ids, {c_held.id, c_no_photo.id, c_pub.id, c_sold.id, c_comp.id, "missing-conv"})

        # Publishing draft's validation_status / validation_errors were NOT mutated.
        self.db.expire_all()
        l_pub_after = self.db.query(Listing).filter_by(conversation_id=c_pub.id).one()
        self.assertEqual(l_pub_after.validation_status, "stale_before")
        self.assertEqual(l_pub_after.validation_errors, [{"message": "unchanged"}])
        self.assertEqual(l_pub_after.scheduled_status, "publishing")

    def test_bulk_schedule_cadence_preserves_existing_queue_position_and_logs(self):
        tuesday = datetime(2026, 12, 8, 16, 0, 0)
        draft_scheduling.save_cadence(
            self.db,
            daily_limit=5,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=True,
            now=tuesday,
        )
        c1, _, _ = self._create_draft("Existing Cadence 1")
        c2, _, _ = self._create_draft("Existing Cadence 2")
        c3, _, _ = self._create_draft("New Cadence 3")
        c4, _, _ = self._create_draft("New Cadence 4")

        draft_scheduling.schedule_draft(self.db, c1.id, marketplaces=["poshmark"], confirm=True, now=tuesday, mode="cadence")
        draft_scheduling.schedule_draft(self.db, c2.id, marketplaces=["poshmark"], confirm=True, now=tuesday, mode="cadence")

        # Reschedule c1 (already pos 1) together with new drafts c3 and c4.
        res = draft_scheduling.bulk_schedule(
            self.db,
            [c3.id, c1.id, c4.id],
            marketplaces=["poshmark", "mercari"],
            confirm=True,
            now=tuesday,
            mode="cadence",
        )
        self.assertEqual(res["failed"], [])
        by_id = {item["conversation_id"]: item for item in res["scheduled"]}
        # c1 preserved its earlier position (1) ahead of c2 (2), then c3 (3), then c4 (4).
        self.assertEqual(by_id[c1.id]["scheduled_queue_position"], 1)
        self.assertEqual(by_id[c3.id]["scheduled_queue_position"], 3)
        self.assertEqual(by_id[c4.id]["scheduled_queue_position"], 4)
        self.assertLess(by_id[c1.id]["scheduled_publish_at"], by_id[c3.id]["scheduled_publish_at"])
        self.assertLess(by_id[c3.id]["scheduled_publish_at"], by_id[c4.id]["scheduled_publish_at"])

        # ScheduledPublishLog rows match each listing's assigned slot.
        for cid in (c1.id, c3.id, c4.id):
            listing = self.db.query(Listing).filter_by(conversation_id=cid).one()
            latest_log = (
                self.db.query(ScheduledPublishLog)
                .filter_by(conversation_id=cid, status="scheduled")
                .order_by(ScheduledPublishLog.created_at.desc(), ScheduledPublishLog.id.desc())
                .first()
            )
            self.assertIsNotNone(latest_log)
            assert latest_log is not None
            self.assertEqual(latest_log.scheduled_for, listing.scheduled_publish_at)

    def test_bulk_unschedule_partial_failure_and_empty_listing_parity(self):
        tuesday = datetime(2026, 12, 8, 16, 0, 0)
        c1, _, _ = self._create_draft("Unsched 1")
        c2, _, _ = self._create_draft("Unsched 2")
        c_pub, l_pub, _ = self._create_draft("Publishing Unsched")
        c_no_listing = Conversation(id=new_id(), title="No Listing Row", status="draft")
        self.db.add(c_no_listing)
        self.db.commit()

        draft_scheduling.bulk_schedule(
            self.db,
            [c1.id, c2.id],
            marketplaces=["poshmark"],
            confirm=True,
            now=tuesday,
            mode="cadence",
            timezone="America/Chicago",
        )
        l_pub.scheduled_status = "publishing"
        self.db.commit()

        res = draft_scheduling.bulk_unschedule(
            self.db,
            [c1.id, c_no_listing.id, c_pub.id, "missing-conv"],
            reason="Batch clear",
        )
        self.assertEqual([item["conversation_id"] for item in res["unscheduled"]], [c1.id, c_no_listing.id])
        self.assertEqual({item["conversation_id"] for item in res["failed"]}, {c_pub.id, "missing-conv"})
        # Remaining cadence draft c2 reflowed to position 1.
        self.db.expire_all()
        l2 = self.db.query(Listing).filter_by(conversation_id=c2.id).one()
        self.assertEqual(l2.scheduled_queue_position, 1)
        l_pub_after = self.db.query(Listing).filter_by(conversation_id=c_pub.id).one()
        self.assertEqual(l_pub_after.scheduled_status, "publishing")
