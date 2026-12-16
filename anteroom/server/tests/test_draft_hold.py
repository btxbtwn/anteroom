"""A draft on hold ("Needs model photo") stays out of Ready to list and every kind of scheduling (#2509)."""
from __future__ import annotations

import unittest
from datetime import timedelta

import pytest

import test_draft_scheduling_and_auto_relist as scheduling

from anteroom.models.automation import ScheduledPublishLog
from anteroom.services import draft_scheduling


class DraftHoldTest(unittest.TestCase):
    # The scheduling suite's database, client and draft maker, without running its tests again.
    @pytest.fixture(autouse=True)
    def _inject_migrated_engine(self, migrated_engine):
        self._migrated_engine = migrated_engine

    setUp = scheduling.DraftSchedulingAndAutoRelistTest.setUp
    tearDown = scheduling.DraftSchedulingAndAutoRelistTest.tearDown
    _create_draft = scheduling.DraftSchedulingAndAutoRelistTest._create_draft

    def _hold(self, conv_id: str, reason: str | None):
        return self.client.put(f"/api/conversations/{conv_id}/schedule/hold", json={"reason": reason})

    def _future(self) -> str:
        return (scheduling._now() + timedelta(hours=2)).isoformat() + "Z"

    def test_a_held_draft_cannot_be_marked_ready_or_scheduled(self):
        conv, _listing, _rev = self._create_draft()
        held = self._hold(conv.id, "  Needs model photo  ")
        self.assertEqual(held.status_code, 200, held.text)
        self.assertEqual(held.json()["draft_hold_reason"], "Needs model photo")
        self.assertEqual(self.client.get(f"/api/conversations/{conv.id}/schedule").json()["draft_hold_reason"],
                         "Needs model photo")

        ready = self.client.put(f"/api/conversations/{conv.id}/schedule/ready", json={"ready_to_list": True})
        self.assertEqual(ready.status_code, 409)
        self.assertIn("Needs model photo", ready.json()["detail"])

        for body in (
            {"publish_at": self._future(), "marketplaces": ["poshmark"], "confirm": True},
            {"mode": "cadence", "marketplaces": ["poshmark"], "confirm": True, "timezone": "UTC"},
        ):
            refused = self.client.post(f"/api/conversations/{conv.id}/schedule", json=body)
            self.assertEqual(refused.status_code, 409, refused.text)
            self.assertIn("Needs model photo", refused.json()["detail"])

        bulk = self.client.post("/api/automations/scheduled-drafts/bulk-schedule", json={
            "conversation_ids": [conv.id], "publish_at": self._future(), "marketplaces": ["poshmark"], "confirm": True,
        })
        self.assertEqual(bulk.status_code, 200, bulk.text)
        self.assertEqual(bulk.json()["scheduled"], [])
        (failed,) = bulk.json()["failed"]
        self.assertIn("Needs model photo", failed["error"])

        self.db.expire_all()
        state = draft_scheduling.schedule_view(self.db.get(type(_listing), conv.id))
        self.assertFalse(state["ready_to_list"])
        self.assertIsNone(state["scheduled_status"])

    def test_holding_a_scheduled_draft_unschedules_it_and_turns_off_ready(self):
        conv, _listing, _rev = self._create_draft()
        scheduled = self.client.post(f"/api/conversations/{conv.id}/schedule",
                                     json={"publish_at": self._future(), "marketplaces": ["poshmark"], "confirm": True})
        self.assertEqual(scheduled.status_code, 200, scheduled.text)
        self.assertTrue(scheduled.json()["ready_to_list"])

        held = self._hold(conv.id, "Needs model photo")
        self.assertEqual(held.status_code, 200, held.text)
        body = held.json()
        self.assertFalse(body["ready_to_list"])
        self.assertIsNone(body["scheduled_publish_at"])
        self.assertIsNone(body["scheduled_status"])
        self.assertEqual(body["draft_hold_reason"], "Needs model photo")
        log = (self.db.query(ScheduledPublishLog)
               .filter_by(conversation_id=conv.id, status="unscheduled").one())
        self.assertIn("Needs model photo", log.error)

    def test_clearing_the_hold_lets_the_draft_be_scheduled_again(self):
        conv, _listing, _rev = self._create_draft()
        self.assertEqual(self._hold(conv.id, "Needs model photo").status_code, 200)
        cleared = self._hold(conv.id, None)
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertIsNone(cleared.json()["draft_hold_reason"])
        # An empty reason clears it as well.
        self.assertIsNone(self._hold(conv.id, "   ").json()["draft_hold_reason"])
        ready = self.client.put(f"/api/conversations/{conv.id}/schedule/ready", json={"ready_to_list": True})
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertTrue(ready.json()["ready_to_list"])

    def test_a_publishing_draft_cannot_be_put_on_hold(self):
        conv, listing, _rev = self._create_draft()
        listing.scheduled_status = "publishing"
        self.db.commit()
        refused = self._hold(conv.id, "Needs model photo")
        self.assertEqual(refused.status_code, 409)
        self.db.expire_all()
        self.assertIsNone(self.db.get(type(listing), conv.id).draft_hold_reason)

    def test_a_long_reason_is_refused(self):
        conv, _listing, _rev = self._create_draft()
        self.assertEqual(self._hold(conv.id, "x" * 121).status_code, 422)

    def test_the_inventory_row_shows_the_hold(self):
        conv, _listing, _rev = self._create_draft()
        self._hold(conv.id, "Needs model photo")
        rows = {row["id"]: row for row in self.client.get("/api/conversations").json()}
        self.assertEqual(rows[conv.id]["draft_hold_reason"], "Needs model photo")
        self.assertEqual(self.client.get(f"/api/conversations/{conv.id}").json()["draft_hold_reason"],
                         "Needs model photo")

    def test_a_held_draft_already_due_is_never_claimed(self):
        conv, listing, _rev = self._create_draft()
        scheduled = self.client.post(f"/api/conversations/{conv.id}/schedule",
                                     json={"publish_at": self._future(), "marketplaces": ["poshmark"], "confirm": True})
        self.assertEqual(scheduled.status_code, 200, scheduled.text)
        # A hold written by something other than set_draft_hold (an older build, a hand edit).
        self.db.expire_all()
        row = self.db.get(type(listing), conv.id)
        row.draft_hold_reason = "Needs model photo"
        row.scheduled_publish_at = scheduling._now() - timedelta(minutes=1)
        self.db.commit()
        self.assertEqual(draft_scheduling._claim_due_drafts(self.db, scheduling._now()), [])
        self.db.expire_all()
        self.assertIsNone(self.db.get(type(listing), conv.id).scheduled_status)
