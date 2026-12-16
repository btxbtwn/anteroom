"""A marketplace's "needs these fields" error clears once a save changes those fields."""
from __future__ import annotations

import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base
from anteroom.models.fill_log import FillLogEntry  # noqa: F401
from anteroom.models.marketplace_listing import MarketplaceListing  # noqa: F401
from anteroom.models.registry import FieldRegistry  # noqa: F401
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, ListingRepo

CATEGORY = {"field": "direct_category_ids.mercari", "message": "Mercari needs a category Mercari offers"}
TITLE = {"field": "title", "message": "Mercari needs a title"}


class MarketplaceErrorClearsTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.conv = ConversationRepo(self.db).create(title="Trousers")
        self.listings = ListingRepo(self.db)
        self.records = MarketplaceListingRepo(self.db)
        listing_persistence.save_revision(self.listings.db, self.conv.id, {"title": "Trousers", "direct_category_ids": {
            "mercari": "1931"}}, "test")

    def tearDown(self):
        self.db.close()

    def _fail(self, fields: list[dict], state: str = "not_saved") -> None:
        self.records.save(self.conv.id, "mercari", {"state": state, "error": "Mercari needs a category Mercari offers.",
                                                   "error_code": "missing_fields", "error_fields": fields})

    def _save(self, listing: dict) -> dict:
        listing_persistence.save_revision(self.listings.db, self.conv.id, listing, "model_refinement")
        return self.records.get(self.conv.id, "mercari")

    def test_changing_the_named_field_clears_the_error(self):
        self._fail([CATEGORY])
        record = self._save({"title": "Trousers", "direct_category_ids": {
            "mercari": "1934"}})
        self.assertNotIn("error", record)
        self.assertNotIn("error_code", record)
        self.assertNotIn("error_fields", record)
        self.assertEqual(record["state"], "not_saved")

    def test_an_unrelated_change_keeps_the_error(self):
        self._fail([CATEGORY])
        record = self._save({"title": "Gray trousers", "direct_category_ids": {"mercari": "1931"}})
        self.assertEqual(record["error_code"], "missing_fields")

    def test_only_the_fixed_field_leaves_the_error(self):
        self._fail([CATEGORY, TITLE])
        record = self._save({"title": "Trousers", "direct_category_ids": {"mercari": "1934"}})
        self.assertEqual(record["error_fields"], [TITLE])
        self.assertEqual(record["error"], "Mercari needs a title.")

    def test_a_marketplace_copy_of_a_top_level_field_counts(self):
        self._fail([TITLE])
        record = self._save({"title": "Trousers", "direct_category_ids": {
            "mercari": "1931"}, "mercari_specifics": {"title": "Mercari trousers"}})
        self.assertNotIn("error", record)

    def test_an_unsettled_action_keeps_its_error(self):
        self._fail([CATEGORY], state="unknown")
        record = self._save({"title": "Trousers", "direct_category_ids": {"mercari": "1934"}})
        self.assertEqual(record["error_code"], "missing_fields")


    def test_two_blockers_clear_one_at_a_time_without_marking_the_item_listed(self):
        parcel = {"field": "depop_specifics.parcelSize", "message": "Depop does not offer Medium (Under 1lb) as a package size."}
        garment = {"field": "depop_specifics.size", "message": "Depop does not offer garment size “40R” for this category."}
        self.records.save(self.conv.id, "depop", {
            "state": "not_saved", "error": "Depop needs a package size and a garment size.",
            "error_code": "missing_fields", "marketplace_message": "missing_fields: parcel_size, size",
            "error_fields": [parcel, garment],
        })
        base = {"title": "Trousers", "direct_category_ids": {"depop": "menswear_shirts"}}
        listing_persistence.save_revision(self.db, self.conv.id, {
            **base, "depop_specifics": {"parcelSize": "Large", "size": "40R"},
        }, "user_form")
        record = self.records.get(self.conv.id, "depop")
        self.assertEqual(record["state"], "not_saved")
        self.assertNotIn("listing_url", record)
        self.assertEqual(record["error_fields"], [garment])
        self.assertIn("garment size", record["error"])
        self.assertNotIn("marketplace_message", record)
        summaries = self.records.summaries(self.conv.id)[self.conv.id]
        self.assertTrue(summaries["depop"]["failed"])

        listing_persistence.save_revision(self.db, self.conv.id, {
            **base, "depop_specifics": {"parcelSize": "Large", "size": "M"},
        }, "user_form")
        record = self.records.get(self.conv.id, "depop")
        self.assertEqual(record["state"], "not_saved")
        self.assertNotIn("listing_url", record)
        self.assertNotIn("error", record)
        self.assertNotIn("error_code", record)
        self.assertNotIn("error_fields", record)
        self.assertNotIn("marketplace_message", record)
        summaries = self.records.summaries(self.conv.id)[self.conv.id]
        self.assertFalse(summaries["depop"]["failed"])

    def test_another_invalid_value_keeps_the_blocker_warning(self):
        parcel = {"field": "depop_specifics.parcelSize", "message": "Depop does not offer Medium (Under 1lb) as a package size."}
        garment = {"field": "depop_specifics.size", "message": "Depop does not offer garment size “40R” for this category."}
        self.records.save(self.conv.id, "depop", {
            "state": "not_saved", "error": "Depop needs a package size and a garment size.",
            "error_code": "missing_fields", "marketplace_message": "missing_fields: parcel_size, size",
            "error_fields": [parcel, garment],
        })
        base = {"title": "Trousers", "direct_category_ids": {"depop": "menswear_shirts"},
                "depop_specifics": {"parcelSize": "spaceship", "size": "40R"}}
        listing_persistence.save_revision(self.db, self.conv.id, base, "user_form")
        self.records.save(self.conv.id, "depop", {
            "state": "not_saved", "error": "Depop needs a package size and a garment size.",
            "error_code": "missing_fields", "marketplace_message": "missing_fields: parcel_size, size",
            "error_fields": [parcel, garment],
        })
        listing_persistence.save_revision(self.db, self.conv.id, {
            **base, "depop_specifics": {"parcelSize": "rocket", "size": "41R"},
            "_native_forms": {"depop": {"fields": [{
                "path": "depop_specifics.size", "label": "Size", "required": True,
                "options": ["M", "L"],
            }]}},
        }, "user_form")
        record = self.records.get(self.conv.id, "depop")
        self.assertEqual([item["field"] for item in record["error_fields"]],
                         ["depop_specifics.parcelSize", "depop_specifics.size"])
        self.assertNotIn("listing_url", record)

    def test_rejected_field_errors_clear_when_the_field_is_fixed(self):
        self.records.save(self.conv.id, "mercari", {
            "state": "not_saved", "error": "Mercari needs a category Mercari offers.",
            "error_code": "rejected", "error_fields": [CATEGORY],
        })
        record = self._save({"title": "Trousers", "direct_category_ids": {"mercari": "1934"}})
        self.assertNotIn("error", record)
        self.assertNotIn("error_code", record)
        self.assertNotIn("error_fields", record)

    def test_depop_parcel_refusal_message_stores_choice_labels_not_raw_codes(self):
        from anteroom.services.native_marketplaces import _contract

        result = _contract({
            "error_code": "missing_fields",
            "fields": [{
                "field": "depop_specifics.parcelSize",
                "message": "Depop needs a package size it offers for this item (it does not offer under_1lb)",
            }],
        }, "depop")
        message = result["error_fields"][0]["message"]
        self.assertNotIn("under_1lb", message)
        self.assertIn("Medium (Under 1lb)", message)

    def test_depop_top_level_error_stores_choice_labels_not_raw_codes(self):
        from anteroom.services.native_marketplaces import _outcome

        values = _outcome("depop", "save_draft", {"state": "not_saved"}, {
            "ok": False, "safe_to_retry": True,
            "error": "Depop needs a package size it offers for this item (it does not offer under_1lb)",
        })
        self.assertNotIn("under_1lb", values["error"])
        self.assertIn("Medium (Under 1lb)", values["error"])


if __name__ == "__main__":
    unittest.main()
