"""Tests for Auto-Relist daily cadence scheduling, slot execution, and queue reflow."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from anteroom.database import Base, get_db, load_models
from anteroom.models.automation import MarketplaceRelistRule
from anteroom.models.conversation import Conversation, new_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.routes import automations as automations_routes
from anteroom.services import auto_relist, listing_delete
import anteroom.services.native_marketplaces  # noqa: F401 - register Session listeners before first commit

CHICAGO = ZoneInfo("America/Chicago")


def _utc_naive(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=CHICAGO).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


class AutoRelistCadenceTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            f"sqlite:///{self._dir.name}/relist_cadence.db",
            connect_args={"check_same_thread": False},
        )
        load_models()
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.Session()

        app = FastAPI()
        app.include_router(automations_routes.router)

        def _override_db():
            s = self.Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = _override_db
        self.client = TestClient(app)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        self._dir.cleanup()

    def _create_live_item(
        self,
        title: str,
        marketplace: str,
        *,
        listing_id: str,
        listed_at: datetime,
        price: float = 50.0,
    ) -> Conversation:
        conv = Conversation(id=new_id(), title=title, status="listed")
        self.db.add(conv)
        rev = ListingRevision(
            id=new_id(),
            conversation_id=conv.id,
            listing_json={"title": title, "price": price, "condition": "Good"},
            source="seller",
        )
        self.db.add(rev)
        self.db.flush()
        self.db.add(Listing(conversation_id=conv.id, current_revision_id=rev.id))
        urls = {
            "poshmark": f"https://poshmark.com/listing/{listing_id}",
            "ebay": f"https://www.ebay.com/itm/{listing_id}",
            "mercari": f"https://www.mercari.com/us/item/{listing_id}/",
            "depop": f"https://www.depop.com/products/{listing_id}/",
        }
        self.db.add(MarketplaceListing(
            id=new_id(),
            conversation_id=conv.id,
            marketplace=marketplace,
            state="published",
            listing_id=listing_id,
            listing_url=urls[marketplace],
            listed_at=listed_at,
            listed_price=price,
        ))
        self.db.commit()
        return conv

    def test_cadence_defaults_validation_and_persistence(self):
        res = self.client.get("/api/automations/auto-relist/cadence?timezone=America/Chicago")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["configured"])
        self.assertFalse(body["enabled"])
        self.assertEqual(body["window_start"], "09:00")
        self.assertEqual(body["window_end"], "17:00")
        self.assertEqual(body["weekdays"], [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual(body["timezone"], "America/Chicago")
        self.assertFalse(body["start_next_day"])
        self.assertEqual(body["scheduled_count"], 0)
        self.assertIsNone(body["next_scheduled_at"])

        bad_window = self.client.put(
            "/api/automations/auto-relist/cadence",
            json={
                "enabled": True,
                "window_start": "18:00",
                "window_end": "09:00",
                "weekdays": [0, 1, 2],
                "timezone": "America/Chicago",
                "start_next_day": False,
            },
        )
        self.assertEqual(bad_window.status_code, 400)

        bad_tz = self.client.put(
            "/api/automations/auto-relist/cadence",
            json={
                "enabled": True,
                "window_start": "09:00",
                "window_end": "17:00",
                "weekdays": [0, 1, 2],
                "timezone": "Mars/Olympus",
                "start_next_day": False,
            },
        )
        self.assertEqual(bad_tz.status_code, 400)

        saved = self.client.put(
            "/api/automations/auto-relist/cadence",
            json={
                "enabled": True,
                "window_start": "10:00",
                "window_end": "14:00",
                "weekdays": [0, 2, 4],
                "timezone": "America/Chicago",
                "start_next_day": True,
            },
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        saved_body = saved.json()
        self.assertTrue(saved_body["configured"])
        self.assertTrue(saved_body["enabled"])
        self.assertEqual(saved_body["window_start"], "10:00")
        self.assertEqual(saved_body["window_end"], "14:00")
        self.assertEqual(saved_body["weekdays"], [0, 2, 4])
        self.assertTrue(saved_body["start_next_day"])

    def test_cadence_spreads_relists_across_window_and_rolls_over_inactive_days(self):
        # Monday 08:00 Chicago (2026-12-07 is Monday).
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        convs = [
            self._create_live_item(
                f"Posh Item {idx}",
                "poshmark",
                listing_id=f"5f000000000000000000010{idx}",
                listed_at=monday_8am - timedelta(days=50 - idx),
                price=40.0,
            )
            for idx in range(5)
        ]
        self.db.add(MarketplaceRelistRule(
            id=new_id(),
            marketplace="poshmark",
            enabled=True,
            min_age_days=30,
            daily_cap=3,
            price_adjust_mode="amount",
            price_adjust_value=5.0,
            price_floor=20.0,
        ))
        self.db.commit()

        # Active Mon (0) and Wed (2) only, 09:00-17:00, daily_cap=3 -> 09:00, 13:00, 17:00.
        res = auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 2],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        self.assertEqual(res["scheduled_count"], 5)
        scheduled = auto_relist.list_scheduled_relists(self.db)
        self.assertEqual([item["conversation_id"] for item in scheduled], [c.id for c in convs])
        self.assertEqual([item["proposed_price"] for item in scheduled], [35.0] * 5)
        expected_times = [
            _utc_naive(2026, 12, 7, 9, 0),
            _utc_naive(2026, 12, 7, 13, 0),
            _utc_naive(2026, 12, 7, 17, 0),
            _utc_naive(2026, 12, 9, 9, 0),   # skips Tuesday (weekday 1) -> Wednesday
            _utc_naive(2026, 12, 9, 13, 0),
        ]
        actual_times = [
            datetime.fromisoformat(item["scheduled_for"].replace("Z", "+00:00")).replace(tzinfo=None)
            for item in scheduled
        ]
        self.assertEqual(actual_times, expected_times)

    def test_scheduled_pass_runs_only_due_slot_and_day_two_first_slot_is_not_blocked(self):
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        c1 = self._create_live_item("Item 1", "poshmark", listing_id="5f0000000000000000000201",
                                    listed_at=monday_8am - timedelta(days=45))
        c2 = self._create_live_item("Item 2", "poshmark", listing_id="5f0000000000000000000202",
                                    listed_at=monday_8am - timedelta(days=44))
        c3 = self._create_live_item("Item 3", "poshmark", listing_id="5f0000000000000000000203",
                                    listed_at=monday_8am - timedelta(days=43))
        self.db.add(MarketplaceRelistRule(
            id=new_id(), marketplace="poshmark", enabled=True, min_age_days=30, daily_cap=2,
        ))
        self.db.commit()

        auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        # Slots: Mon 09:00 (c1), Mon 17:00 (c2), Tue 09:00 (c3).
        delister = AsyncMock(return_value={"ok": True})
        counter = {"n": 0}

        async def lister(_conv_id, _market, _rev_id):
            counter["n"] += 1
            return {"ok": True, "listing_id": f"new-id-{counter['n']}", "listing_url": f"https://poshmark.com/listing/new-id-{counter['n']}"}

        with (
            patch.object(auto_relist, "in_worker_session", new=self._run_in_session),
            patch.object(auto_relist, "_executor_refusal", return_value=None),
        ):
            # At 08:30 (before 09:00 slot): nothing runs.
            before = asyncio.run(auto_relist.run_auto_relist(
                now=_utc_naive(2026, 12, 7, 8, 30), scheduled=True, delister=delister, lister=lister,
            ))
            self.assertEqual(before, [])

            # At 08:55, rule last_run_at was 08:30 -> not due yet.
            self.assertFalse(auto_relist.has_due_relist_rules(self.db, _utc_naive(2026, 12, 7, 8, 55)))
            # At 09:00:05, c1's slot is due immediately even though 08:30 was only 30m ago (test 08:45 stamp).
            rule = self.db.query(MarketplaceRelistRule).filter_by(marketplace="poshmark").first()
            rule.last_run_at = _utc_naive(2026, 12, 7, 8, 50)
            self.db.commit()
            self.assertTrue(auto_relist.has_due_relist_rules(self.db, _utc_naive(2026, 12, 7, 9, 0)))

            # At 09:01 (first slot due): ONLY c1 runs, NOT c2!
            slot1 = asyncio.run(auto_relist.run_auto_relist(
                now=_utc_naive(2026, 12, 7, 9, 1), scheduled=True, delister=delister, lister=lister,
            ))
            self.assertEqual([o["conversation_id"] for o in slot1], [c1.id])
            self.assertEqual(slot1[0]["status"], "completed")

            # Remaining scheduled items keep their exact slots (Mon 17:00, Tue 09:00).
            remaining = auto_relist.list_scheduled_relists(self.db)
            self.assertEqual([r["conversation_id"] for r in remaining], [c2.id, c3.id])
            self.assertEqual(remaining[0]["scheduled_for"], _utc_naive(2026, 12, 7, 17, 0).isoformat() + "Z")
            self.assertEqual(remaining[1]["scheduled_for"], _utc_naive(2026, 12, 8, 9, 0).isoformat() + "Z")

            # At Mon 17:01: ONLY c2 runs!
            slot2 = asyncio.run(auto_relist.run_auto_relist(
                now=_utc_naive(2026, 12, 7, 17, 1), scheduled=True, delister=delister, lister=lister,
            ))
            self.assertEqual([o["conversation_id"] for o in slot2], [c2.id])

            # At Tue 09:00 (23h59m after Mon 09:01!): local calendar day cap resets -> c3 MUST run!
            slot3 = asyncio.run(auto_relist.run_auto_relist(
                now=_utc_naive(2026, 12, 8, 9, 0), scheduled=True, delister=delister, lister=lister,
            ))
            self.assertEqual([o["conversation_id"] for o in slot3], [c3.id])
            self.assertEqual(slot3[0]["status"], "completed")

    def test_skip_reflow_rule_change_disable_and_delete(self):
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        c1 = self._create_live_item("Alpha", "poshmark", listing_id="5f0000000000000000000301",
                                    listed_at=monday_8am - timedelta(days=50))
        c2 = self._create_live_item("Beta", "poshmark", listing_id="5f0000000000000000000302",
                                    listed_at=monday_8am - timedelta(days=49))
        c3 = self._create_live_item("Gamma", "poshmark", listing_id="5f0000000000000000000303",
                                    listed_at=monday_8am - timedelta(days=48))
        self.db.add(MarketplaceRelistRule(
            id=new_id(), marketplace="poshmark", enabled=True, min_age_days=30, daily_cap=2,
        ))
        self.db.commit()

        auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        initial = auto_relist.list_scheduled_relists(self.db)
        self.assertEqual([item["conversation_id"] for item in initial], [c1.id, c2.id, c3.id])

        # Skip c1 -> c2 moves into 09:00 and c3 moves into 17:00 today!
        skip_res = auto_relist.skip_scheduled_relist(self.db, initial[0]["id"], now=monday_8am)
        self.assertTrue(skip_res["ok"])
        self.assertEqual(skip_res["reflowed_count"], 2)
        after_skip = auto_relist.list_scheduled_relists(self.db)
        self.assertEqual([item["conversation_id"] for item in after_skip], [c2.id, c3.id])
        self.assertEqual(after_skip[0]["scheduled_for"], _utc_naive(2026, 12, 7, 9, 0).isoformat() + "Z")
        self.assertEqual(after_skip[1]["scheduled_for"], _utc_naive(2026, 12, 7, 17, 0).isoformat() + "Z")

        # Delete c2 -> c3 moves into 09:00!
        with patch.object(listing_delete, "wipe_contents", return_value=(0, 0)), \
                patch.object(auto_relist, "_now", return_value=monday_8am):
            listing_delete.delete_listing(self.db, c2.id)
        after_delete = auto_relist.list_scheduled_relists(self.db)
        self.assertEqual([item["conversation_id"] for item in after_delete], [c3.id])
        self.assertEqual(after_delete[0]["scheduled_for"], _utc_naive(2026, 12, 7, 9, 0).isoformat() + "Z")

        # Turning cadence off clears all scheduled rows.
        auto_relist.save_cadence(
            self.db,
            enabled=False,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        self.assertEqual(auto_relist.list_scheduled_relists(self.db), [])

    def test_save_cadence_reflows_today_and_grace_slots_on_window_weekday_or_start_next_day_change(self):
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        c1 = self._create_live_item("Slot One", "poshmark", listing_id="5f0000000000000000000351",
                                    listed_at=monday_8am - timedelta(days=50))
        c2 = self._create_live_item("Slot Two", "poshmark", listing_id="5f0000000000000000000352",
                                    listed_at=monday_8am - timedelta(days=49))
        self.db.add(MarketplaceRelistRule(
            id=new_id(), marketplace="poshmark", enabled=True, min_age_days=30, daily_cap=2,
        ))
        self.db.commit()

        auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        # At Monday 09:10 (c1 is within 60m grace, c2 is later today at 17:00),
        # narrowing window to 12:00-16:00 and enabling start_next_day must move BOTH to Tuesday!
        monday_910am = _utc_naive(2026, 12, 7, 9, 10)
        updated = auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="12:00",
            window_end="16:00",
            weekdays=[1, 2, 3, 4],  # Monday removed too!
            timezone="America/Chicago",
            start_next_day=True,
            now=monday_910am,
        )
        self.assertEqual(updated["reflowed_count"], 2)
        after = auto_relist.list_scheduled_relists(self.db)
        self.assertEqual([item["conversation_id"] for item in after], [c1.id, c2.id])
        self.assertEqual(after[0]["scheduled_for"], _utc_naive(2026, 12, 8, 12, 0).isoformat() + "Z")
        self.assertEqual(after[1]["scheduled_for"], _utc_naive(2026, 12, 8, 16, 0).isoformat() + "Z")

    def test_stale_missed_slots_reflow_forward_instead_of_bursting(self):
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        c1 = self._create_live_item("Missed 1", "poshmark", listing_id="5f0000000000000000000401",
                                    listed_at=monday_8am - timedelta(days=50))
        c2 = self._create_live_item("Missed 2", "poshmark", listing_id="5f0000000000000000000402",
                                    listed_at=monday_8am - timedelta(days=49))
        self.db.add(MarketplaceRelistRule(
            id=new_id(), marketplace="poshmark", enabled=True, min_age_days=30, daily_cap=2,
        ))
        self.db.commit()

        auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="09:00",
            window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        # Chrome was offline until Monday 14:00 (5 hours past the 09:00 slot).
        monday_2pm = _utc_naive(2026, 12, 7, 14, 0)
        auto_relist.sync_relist_schedules(self.db, now=monday_2pm, commit=True)
        after = auto_relist.list_scheduled_relists(self.db)
        # Missed 09:00 slot reflowed forward instead of firing immediately at 14:00!
        self.assertEqual([r["conversation_id"] for r in after], [c1.id, c2.id])
        self.assertEqual(after[0]["scheduled_for"], _utc_naive(2026, 12, 7, 17, 0).isoformat() + "Z")
        self.assertEqual(after[1]["scheduled_for"], _utc_naive(2026, 12, 8, 9, 0).isoformat() + "Z")

    def test_ebay_auto_recreate_stays_on_gtc_window_when_cadence_enabled(self):
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        ebay_item = self._create_live_item(
            "eBay GTC Jacket",
            "ebay",
            listing_id="123456789012",
            listed_at=monday_8am - auto_relist.EBAY_GTC_CYCLE + timedelta(minutes=15),
        )
        self.db.add(MarketplaceRelistRule(
            id=new_id(), marketplace="ebay", enabled=True, ebay_recreate_before_gtc_minutes=30, daily_cap=10,
        ))
        self.db.commit()

        auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="10:00",
            window_end="16:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        # eBay is not placed in the cadence schedule table.
        self.assertEqual(auto_relist.list_scheduled_relists(self.db), [])
        # At 08:00 (outside the 10:00-16:00 cadence window), eBay GTC still fires immediately!
        with patch.object(auto_relist, "_executor_refusal", return_value=None):
            plan = auto_relist._load_enabled_rules_and_candidates(
                self.db, monday_8am, marketplace="ebay", scheduled=True, dry_run=False,
            )
        self.assertEqual([entry["conversation_id"] for entry in plan], [ebay_item.id])

    def test_mid_pass_skip_or_cadence_edit_aborts_queued_item_before_reservation(self):
        # Two items scheduled for the exact same 09:00 slot (window 09:00-09:00, cap 2).
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        monday_901am = _utc_naive(2026, 12, 7, 9, 1)
        c1 = self._create_live_item("Midpass 1", "poshmark", listing_id="5f0000000000000000000701",
                                    listed_at=monday_8am - timedelta(days=50), price=50.0)
        c2 = self._create_live_item("Midpass 2", "poshmark", listing_id="5f0000000000000000000702",
                                    listed_at=monday_8am - timedelta(days=49), price=50.0)
        c3 = self._create_live_item("Midpass 3", "poshmark", listing_id="5f0000000000000000000703",
                                    listed_at=monday_8am - timedelta(days=48), price=50.0)
        self.db.add(MarketplaceRelistRule(
            id=new_id(), marketplace="poshmark", enabled=True, min_age_days=30, daily_cap=3,
            price_adjust_mode="amount", price_adjust_value=5.0,
        ))
        self.db.commit()

        auto_relist.save_cadence(
            self.db,
            enabled=True,
            window_start="09:00",
            window_end="09:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            timezone="America/Chicago",
            start_next_day=False,
            now=monday_8am,
        )
        initial = {item["conversation_id"]: item["id"] for item in auto_relist.list_scheduled_relists(self.db)}
        self.assertEqual(set(initial), {c1.id, c2.id, c3.id})

        delisted_ids: list[str] = []

        async def fake_delister(conv_id, _market):
            delisted_ids.append(conv_id)
            if conv_id == c1.id:
                # While c1 is mid-delist: seller skips c2 AND moves cadence to 14:00 (moving c3 into the future).
                with self.Session() as s:
                    auto_relist.skip_scheduled_relist(s, initial[c2.id], now=monday_901am)
                    auto_relist.save_cadence(
                        s,
                        enabled=True,
                        window_start="14:00",
                        window_end="14:00",
                        weekdays=[0, 1, 2, 3, 4, 5, 6],
                        timezone="America/Chicago",
                        start_next_day=False,
                        now=monday_901am,
                    )
            return {"ok": True}

        async def fake_lister(conv_id, _market, _rev_id):
            return {"ok": True, "listing_id": f"new-{conv_id}", "listing_url": f"https://poshmark.com/listing/new-{conv_id}"}

        with (
            patch.object(auto_relist, "in_worker_session", new=self._run_in_session),
            patch.object(auto_relist, "_executor_refusal", return_value=None),
        ):
            outcomes = asyncio.run(auto_relist.run_auto_relist(
                now=monday_901am, scheduled=True, delister=fake_delister, lister=fake_lister,
            ))

        # Only c1 ran; c2 (skipped mid-pass) and c3 (moved to 14:00 mid-pass) were neither delisted nor price-modified!
        self.assertEqual(delisted_ids, [c1.id])
        self.assertEqual([o["conversation_id"] for o in outcomes], [c1.id])
        self.db.expire_all()
        for untouched in (c2, c3):
            listing = self.db.get(Listing, untouched.id)
            rev = self.db.get(ListingRevision, listing.current_revision_id)
            self.assertEqual(rev.listing_json["price"], 50.0)
        remaining = auto_relist.list_scheduled_relists(self.db)
        self.assertEqual([r["conversation_id"] for r in remaining], [c3.id])
        self.assertEqual(remaining[0]["scheduled_for"], _utc_naive(2026, 12, 7, 14, 0).isoformat() + "Z")

    def _measure_cadence_plan_load(self, count: int, *, respect_backoff: bool = True) -> tuple[list[dict], int, int, list[dict]]:
        monday_8am = _utc_naive(2026, 12, 7, 8, 0)
        monday_905am = _utc_naive(2026, 12, 7, 9, 5)
        with tempfile.TemporaryDirectory() as tmpdir:
            engine = create_engine(
                f"sqlite:///{tmpdir}/cadence_perf.db",
                connect_args={"check_same_thread": False},
            )
            load_models()
            Base.metadata.create_all(engine)
            Session = sessionmaker(bind=engine, expire_on_commit=False)
            db = Session()
            try:
                for idx in range(count):
                    conv = Conversation(id=new_id(), title=f"Cadence Item {idx}", status="listed")
                    db.add(conv)
                    rev = ListingRevision(
                        id=new_id(),
                        conversation_id=conv.id,
                        listing_json={"title": f"Cadence Item {idx}", "price": 50.0, "condition": "Good"},
                        source="seller",
                    )
                    db.add(rev)
                    db.flush()
                    db.add(Listing(conversation_id=conv.id, current_revision_id=rev.id))
                    listing_id = f"5f000000000000000000{idx:04d}"
                    db.add(MarketplaceListing(
                        id=new_id(),
                        conversation_id=conv.id,
                        marketplace="poshmark",
                        state="published",
                        listing_id=listing_id,
                        listing_url=f"https://poshmark.com/listing/{listing_id}",
                        listed_at=monday_8am - timedelta(days=50 + idx),
                        listed_price=50.0,
                    ))
                rule = MarketplaceRelistRule(
                    id=new_id(),
                    marketplace="poshmark",
                    enabled=True,
                    min_age_days=30,
                    daily_cap=50,
                    price_adjust_mode="amount",
                    price_adjust_value=5.0,
                )
                db.add(rule)
                db.commit()

                auto_relist.save_cadence(
                    db,
                    enabled=True,
                    window_start="09:00",
                    window_end="09:00",
                    weekdays=[0, 1, 2, 3, 4, 5, 6],
                    timezone="America/Chicago",
                    start_next_day=False,
                    now=monday_8am,
                )

                sql_count = 0

                @event.listens_for(engine, "before_cursor_execute")
                def _on_execute(_conn, _cursor, _statement, _params, _context, _executemany):
                    nonlocal sql_count
                    sql_count += 1

                orig_eligible = auto_relist._eligible_candidates
                eligible_calls = 0

                def _counting_eligible(*args, **kwargs):
                    nonlocal eligible_calls
                    eligible_calls += 1
                    return orig_eligible(*args, **kwargs)

                with patch.object(auto_relist, "_eligible_candidates", side_effect=_counting_eligible):
                    plan = auto_relist._load_enabled_rules_and_candidates(
                        db,
                        monday_905am,
                        marketplace="poshmark",
                        scheduled=True,
                        respect_backoff=respect_backoff,
                    )
                load_sql_count = sql_count
                event.remove(engine, "before_cursor_execute", _on_execute)

                cadence = auto_relist._effective_cadence(db)
                direct_items = []
                for entry in plan:
                    matched = orig_eligible(
                        db,
                        rule,
                        monday_905am,
                        conv_id=entry["conversation_id"],
                        respect_backoff=respect_backoff,
                        cadence=cadence,
                    )
                    self.assertEqual(len(matched), 1)
                    direct_items.append({
                        "rule_id": rule.id,
                        "marketplace": rule.marketplace,
                        "new_price": auto_relist.compute_relist_price(matched[0]["price"], rule),
                        "scheduled_for": entry["scheduled_for"],
                        **matched[0],
                    })
                return plan, eligible_calls, load_sql_count, direct_items
            finally:
                db.close()
                engine.dispose()

    def test_load_enabled_rules_and_candidates_reuses_synced_candidates_in_o1_queries(self):
        plan_5, calls_5, sql_5, direct_5 = self._measure_cadence_plan_load(5, respect_backoff=True)
        plan_20, calls_20, sql_20, direct_20 = self._measure_cadence_plan_load(20, respect_backoff=True)

        self.assertEqual(len(plan_5), 5)
        self.assertEqual(len(plan_20), 20)
        self.assertEqual(calls_5, 1)
        self.assertEqual(calls_20, 1)
        self.assertEqual(sql_5, sql_20)
        self.assertEqual(plan_5, direct_5)
        self.assertEqual(plan_20, direct_20)

    def test_load_enabled_rules_and_candidates_respect_backoff_false_falls_back(self):
        plan_5, calls_5, _sql_5, direct_5 = self._measure_cadence_plan_load(5, respect_backoff=False)
        self.assertEqual(len(plan_5), 5)
        # 1 call inside sync_relist_schedules + 1 per-schedule fallback call with respect_backoff=False.
        self.assertEqual(calls_5, 6)
        self.assertEqual(plan_5, direct_5)

    async def _run_in_session(self, fn, *args, **kwargs):
        s = self.Session()
        try:
            return fn(s, *args, **kwargs)
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
