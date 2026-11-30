"""get_listing reports the same check scheduling runs on the same saved version (#2299)."""
from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base
from anteroom.models.conversation import Conversation, Photo, new_id
from anteroom.services import draft_scheduling, listing_persistence, mcp_http, native_contract
from tests.test_draft_scheduling_and_auto_relist import _valid_listing_json

STALE = "Mercari: The form's category or dependent choices changed. Reload its fields before listing."
FIELDS = [{"path": "mercari_specifics.package.fitsShoebox", "label": "Will your item fit in a shoebox?",
           "required": True, "options": ["Yes", "No"]}]


class ListingCheckMatchesPublishTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.enterContext(patch("anteroom.database.SessionLocal", sessionmaker(bind=engine)))
        # The seller sells nowhere by default here; a saved form still gets checked.
        self.enterContext(patch("anteroom.services.marketplaces.read_settings", return_value={"marketplaces": []}))

    def tearDown(self):
        self.db.close()

    def _draft(self, listing: dict, *, photo_marketplace: str | None = None) -> str:
        conv = Conversation(id=new_id(), title=listing["title"], status="draft")
        self.db.add(conv)
        self.db.flush()
        self.db.add(Photo(id=new_id(), conversation_id=conv.id, original_filename="a.jpg", stored_filename="a.jpg",
                          mime_type="image/jpeg", size_bytes=1024, display_order=0, marketplace=photo_marketplace))
        listing_persistence.save_revision(self.db, conv.id, listing, source="manual", commit=True)
        return conv.id

    def _schedule(self, conv_id: str, markets: list[str]):
        when = datetime.now(UTC) + timedelta(days=1)
        return draft_scheduling.schedule_draft(self.db, conv_id, publish_at=when, marketplaces=markets, confirm=True)

    def test_a_stale_saved_form_fails_get_listing_as_it_fails_scheduling_and_names_the_marketplace(self):
        listing = _valid_listing_json(direct_category_ids={"mercari": "303"},
                                      mercari_specifics={"package": {"fitsShoebox": "yes"}})
        listing[native_contract.KEY] = native_contract.capture(
            listing, {"mercari": {"category_id": "303", "fields": FIELDS}}, ["mercari"])
        # The category changed after the form was loaded.
        listing["direct_category_ids"] = {"mercari": "999"}
        conv_id = self._draft(listing)

        got = mcp_http._tool_get_listing(self.db, {"conversation_id": conv_id})
        validation = got["validation"]
        self.assertFalse(validation["valid"])
        self.assertIn(STALE, [error["message"] for error in validation["errors"]])
        self.assertEqual(validation["marketplaces"], ["mercari"])

        with self.assertRaises(draft_scheduling.SchedulePublishError) as refused:
            self._schedule(conv_id, ["mercari"])
        self.assertEqual(refused.exception.detail, f"Draft is not valid yet: {validation['errors'][0]['message']}")

    def test_a_photo_added_only_on_one_marketplace_does_not_count_toward_the_item(self):
        conv_id = self._draft(_valid_listing_json(), photo_marketplace="ebay")

        got = mcp_http._tool_get_listing(self.db, {"conversation_id": conv_id})
        self.assertFalse(got["validation"]["valid"])
        with self.assertRaises(draft_scheduling.SchedulePublishError):
            self._schedule(conv_id, ["poshmark"])

    def test_a_draft_get_listing_passes_schedules(self):
        conv_id = self._draft(_valid_listing_json())

        got = mcp_http._tool_get_listing(self.db, {"conversation_id": conv_id})
        self.assertTrue(got["validation"]["valid"], got["validation"]["errors"])
        self.assertEqual(self._schedule(conv_id, ["poshmark"])["scheduled_status"], "scheduled")
