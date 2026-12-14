"""Bottoms sizes for every marketplace, and eBay Best Offer floors."""

from __future__ import annotations

import copy
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence, native_contract
from anteroom.database import Base, get_db
from anteroom.main import app
from anteroom.models.conversation import Conversation
from anteroom.models.fill_log import FillLogEntry  # noqa: F401
from anteroom.models.job import Job  # noqa: F401
from anteroom.models.registry import FieldRegistry  # noqa: F401
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services.bottoms_sizes import apply_bottoms_sizes
from anteroom.services.etsy_listings import property_values
from anteroom.services.listing_editor import prepared_listing
from anteroom.services.listing_generate import _follow_native_size_rows, align_size_fields, using_ebay_size_choices
from anteroom.services.mercari_form import match_size_id
from anteroom.services.validation import validate_listing
from anteroom.services.vendoo_marketplace_fields import best_offer_error


def _client(db):
    def override():
        yield db
    app.dependency_overrides[get_db] = override
    return TestClient(app)


JEANS = {
    "title": "Levi's 32x30 Vintage 501 Jeans Blue Straight",
    "description": "Vintage jeans.\n\nMeasurements: Waist: 16\"; Inseam: 30\"",
    "price": 40,
    "brand": "Levi's",
    "size": "32x30",
    "department": "Men",
    "condition": "Pre-Owned - Good",
    "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Jeans",
    "ebay_specifics": {"type": "Jeans", "size": "32x30"},
    "poshmark_specifics": {},
    "mercari_specifics": {},
    "depop_specifics": {"source": "Preloved", "age": "90s", "style": ["Casual"], "parcelSize": "Medium"},
    "etsy_specifics": {"who_made": "Another company or person", "what_is": "A finished product", "when_made": "1990s"},
}


class BottomsSizeTest(unittest.TestCase):
    def test_juniors_uses_the_juniors_scale_where_available(self):
        listing = {
            "title": "Mudd Juniors Jeans",
            "department": "Women",
            "size": "Juniors 15",
            "direct_category_ids": {"depop": "womenswear_jeans", "mercari": "276"},
        }
        align_size_fields(listing)
        self.assertEqual(listing["size"], "Juniors 15")
        self.assertEqual(listing["sizeType"], "Juniors")
        self.assertEqual(listing["poshmark_specifics"], {"size": "15", "sizeType": "Juniors"})
        self.assertEqual(match_size_id(listing, "276"), "355")  # Juniors XL (15–17)
        self.assertEqual(listing["depop_specifics"]["size"], "16")
        self.assertFalse(any(issue["field"] == "size" for issue in validate_listing(
            listing, require_photos=False, selected_marketplaces=["depop", "mercari"],
        ).errors))

    def test_etsy_uses_a_combined_size_if_its_property_offers_one(self):
        listing = {**JEANS, "size": "32 x 32"}
        properties = [{"name": "Size", "id": 1, "values": [
            {"id": 2, "label": "32"}, {"id": 3, "label": "32x32"},
        ]}]
        self.assertEqual(property_values(listing, properties)[0]["value_ids"], [3])

    def test_plus_size_keeps_the_w_suffix_in_poshmarks_plus_scale(self):
        listing = {"title": "Lee Jeans", "department": "Women", "size": "14W"}
        align_size_fields(listing)
        self.assertEqual(listing["size"], "14W")
        self.assertEqual(listing["poshmark_specifics"], {"size": "14W", "sizeType": "Plus"})

    def test_ebay_size_uses_the_sellers_ebay_size_type(self):
        listing = {
            "title": "Lee Jeans", "department": "Women", "size": "12",
            "direct_category_ids": {"ebay": "11554"},
            "ebay_specifics": {"Size": "12P", "Size Type": "Petites"},
            "seller_fields": ["ebay_specifics.Size Type"],
        }
        choices = ["12", "12P"]
        with using_ebay_size_choices({"11554": choices}):
            align_size_fields(listing)
        self.assertEqual(listing["ebay_specifics"]["Size"], "12P")
        self.assertEqual(listing["size"], "12")

        seed = {**listing, native_contract.KEY: {"ebay": {"fields": [
            {"path": "ebay_specifics.Size", "label": "Size", "selection_only": True, "options": choices},
        ]}}}
        _follow_native_size_rows(listing, seed, "12")
        self.assertEqual(listing["ebay_specifics"]["Size"], "12P")

    def test_general_size_edit_refreshes_inherited_native_size_and_inseam(self):
        previous = {**JEANS, "ebay_specifics": {"Size": "32", "Inseam": "30"}}
        previous[native_contract.KEY] = native_contract.capture(previous, {"ebay": {"fields": [
            {"path": "ebay_specifics.Size", "label": "Size", "selection_only": True, "options": ["32", "34"]},
            {"path": "ebay_specifics.Inseam", "label": "Inseam", "selection_only": True, "options": ["30", "32"]},
        ]}}, ["ebay"])
        updated = prepared_listing(previous, {**previous, "size": "34 x 32"})
        form = native_contract.editor_form(updated, "ebay")
        self.assertIsNotNone(form)
        assert form is not None
        self.assertEqual({row["label"]: row["value"] for row in form["fields"]}, {"Size": "34", "Inseam": "32"})

    def test_general_size_edit_preserves_independent_poshmark_inventory(self):
        rows = [{"sizeId": "32", "quantity": 2, "sku": "jeans-32"}, {"sizeId": "34", "quantity": 1, "sku": "jeans-34"}]
        previous = {**JEANS, "poshmark_specifics": {"inventoryRows": rows}}
        previous[native_contract.KEY] = native_contract.capture(previous, {"poshmark": {"fields": [
            {"path": "poshmark_specifics.inventoryRows", "label": "Size"},
        ]}}, ["poshmark"])
        updated = prepared_listing(previous, {**previous, "size": "34 x 32"})
        self.assertEqual(updated["poshmark_specifics"]["inventoryRows"], rows)

    def test_a_mens_waist_and_inseam_lands_on_every_marketplace(self):
        listing = copy.deepcopy(JEANS)
        self.assertTrue(align_size_fields(listing))
        self.assertEqual(listing["size"], "32x30")
        self.assertEqual(listing["title"], "Levi's 32x30 Vintage 501 Jeans Blue Straight")
        self.assertEqual(listing["ebay_specifics"]["size"], "32")
        self.assertEqual(listing["ebay_specifics"]["inseam"], "30")
        self.assertEqual(listing["poshmark_specifics"]["size"], "Waist 32")
        self.assertEqual(listing["mercari_specifics"]["size"], "32")
        self.assertEqual(listing["depop_specifics"]["size"], "32")
        self.assertEqual(listing["etsy_specifics"]["size"], "32")
        self.assertEqual(listing["etsy_specifics"]["inseam"], "30")
        # A second pass keeps the marketplace spelling. It does not collapse Waist 32.
        again = copy.deepcopy(listing)
        align_size_fields(again)
        self.assertEqual(again["poshmark_specifics"]["size"], "Waist 32")
        self.assertEqual(again["ebay_specifics"]["inseam"], "30")

    def test_an_explicit_inseam_can_equal_the_waist(self):
        listing = {
            "title": "Levi's 34x34 Y2K 501 Straight Jeans Blue Denim",
            "brand": "Levi's", "size": "34x34", "department": "Men",
            "description": "Y2K straight jeans.",
            "ebay_specifics": {"type": "Jeans", "size": "34x34"},
        }
        align_size_fields(listing)
        self.assertEqual(listing["size"], "34x34")
        self.assertEqual(listing["ebay_specifics"]["inseam"], "34")

    def test_womens_numeric_and_petite_map_without_a_mens_waist(self):
        listing = {
            "title": "Anne Klein 8P Ankle Pants Black Slim",
            "brand": "Anne Klein", "size": "8P", "department": "Women",
            "description": "Ankle pants.",
            "category_path": "Clothing > Women > Pants",
            "ebay_specifics": {"type": "Pants"},
            "depop_specifics": {"source": "Preloved", "age": "Modern", "style": ["Casual"], "parcelSize": "Small"},
        }
        apply_bottoms_sizes(listing)
        self.assertEqual(listing["ebay_specifics"]["size"], "8")
        self.assertEqual(listing["ebay_specifics"]["sizeType"], "Petites")
        self.assertEqual(listing["poshmark_specifics"]["size"], "8P")
        self.assertEqual(listing["poshmark_specifics"]["sizeType"], "Petite")
        self.assertEqual(listing["mercari_specifics"]["size"], "8")
        self.assertEqual(listing["depop_specifics"]["size"], "8")
        self.assertEqual(listing["depop_specifics"]["sizeGrouping"], "Petite")
        self.assertEqual(listing["etsy_specifics"]["size"], "8")

    def test_a_seller_size_is_not_replaced(self):
        listing = copy.deepcopy(JEANS)
        listing["size"] = "32"
        listing["ebay_specifics"]["size"] = "32"
        listing["ebay_specifics"]["inseam"] = "30"
        listing["poshmark_specifics"] = {"size": "Waist 40"}
        listing["seller_fields"] = ["poshmark_specifics.size"]
        apply_bottoms_sizes(listing)
        self.assertEqual(listing["poshmark_specifics"]["size"], "Waist 40")

    def test_best_offer_order_is_minimum_then_auto_accept_then_price(self):
        listing = {"price": 17, "ebay_specifics": {"bestOffer": {"autoAcceptPrice": 15, "minimumOfferPrice": 12}}}
        self.assertIsNone(best_offer_error(listing))
        listing["ebay_specifics"]["bestOffer"]["minimumOfferPrice"] = 16
        self.assertIn("minimum", best_offer_error(listing) or "")
        listing["ebay_specifics"]["bestOffer"] = {"enabled": "No", "minimumOfferPrice": 16, "autoAcceptPrice": 12}
        self.assertIsNone(best_offer_error(listing))


class BottomsAndOfferRouteTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.conv = Conversation(title="Jeans")
        self.db.add(self.conv)
        self.db.commit()
        self.client = _client(self.db)
        listing_persistence.save_revision(self.db, self.conv.id, copy.deepcopy(JEANS), source="model")

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()

    def test_general_save_round_trips_a_waist_equal_to_the_inseam(self):
        listing = copy.deepcopy(JEANS)
        listing["size"] = "32 x 32"
        response = self.client.put(
            f"/api/conversations/{self.conv.id}/listing",
            json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "",
                  "listing": listing},
        )
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]
        self.assertEqual(saved["size"], "32 x 32")
        self.assertEqual(saved["ebay_specifics"]["size"], "32")
        self.assertEqual(saved["ebay_specifics"]["inseam"], "32")
        self.assertEqual(saved["poshmark_specifics"]["size"], "Waist 32")
        self.assertEqual(saved["mercari_specifics"]["size"], "32")

    def test_cli_fields_set_a_bottoms_size_and_it_sticks(self):
        url = f"/api/conversations/{self.conv.id}/fields"
        response = self.client.post(url, json={"path": "poshmark_specifics.size", "value": "Waist 38"})
        self.assertEqual(response.status_code, 200, response.text)
        listing = self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]
        self.assertEqual(listing["poshmark_specifics"]["size"], "Waist 38")
        self.assertIn("poshmark_specifics.size", listing["seller_fields"])
        self.assertEqual(listing["ebay_specifics"]["inseam"], "30")
        saved = self.client.put(
            f"/api/conversations/{self.conv.id}/listing",
            json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "", "listing": {**listing, "title": listing["title"]}},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        again = self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]
        self.assertEqual(again["poshmark_specifics"]["size"], "Waist 38")

    def test_cli_and_chat_reject_a_best_offer_minimum_above_the_auto_accept(self):
        listing = copy.deepcopy(JEANS)
        listing["price"] = 17
        listing["ebay_specifics"]["bestOffer"] = {"enabled": "Yes", "autoAcceptPrice": 12, "minimumOfferPrice": 15}
        response = self.client.put(f"/api/conversations/{self.conv.id}/listing", json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "", "listing": listing})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("minimum", response.json()["detail"])
        kept = self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]
        self.assertNotIn("bestOffer", kept.get("ebay_specifics") or {})

        valid = copy.deepcopy(JEANS)
        valid["price"] = 17
        valid["ebay_specifics"]["bestOffer"] = {"enabled": "Yes", "autoAcceptPrice": 15, "minimumOfferPrice": 12}
        saved = self.client.put(f"/api/conversations/{self.conv.id}/listing", json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "", "listing": valid})
        self.assertEqual(saved.status_code, 200, saved.text)
        bad = self.client.post(
            f"/api/conversations/{self.conv.id}/fields",
            json={"path": "ebay_specifics.bestOffer.minimumOfferPrice", "value": 16},
        )
        self.assertEqual(bad.status_code, 400, bad.text)
        stored = self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]
        self.assertEqual(stored["ebay_specifics"]["bestOffer"]["autoAcceptPrice"], 15)
        self.assertEqual(stored["ebay_specifics"]["bestOffer"]["minimumOfferPrice"], 12)

    def test_chat_json_sets_a_size_and_refuses_a_bad_offer(self):
        from anteroom.services.chat_listing import apply_listing_payload

        _ops, saved = apply_listing_payload(
            self.db, self.conv.id,
            'Set the Mercari size.\n```json\n{"fields":[{"path":"mercari_specifics.size","value":"34"}]}\n```',
        )
        self.assertTrue(saved)
        current = ListingRepo(self.db).get_current(self.conv.id)
        listing = ListingRepo(self.db).get_revision(current.current_revision_id).listing_json
        self.assertEqual(listing["mercari_specifics"]["size"], "34")
        _ops, saved = apply_listing_payload(
            self.db, self.conv.id,
            '```json\n{"fields":[{"path":"ebay_specifics.bestOffer.autoAcceptPrice","value":12},'
            '{"path":"ebay_specifics.bestOffer.minimumOfferPrice","value":15}]}\n```',
        )
        self.assertFalse(saved)
        from anteroom.repositories.queries import ConversationRepo

        notes = [message.text for message in ConversationRepo(self.db).get_messages(self.conv.id)]
        self.assertTrue(any("minimum offer" in note for note in notes), notes)
        kept = ListingRepo(self.db).get_revision(
            ListingRepo(self.db).get_current(self.conv.id).current_revision_id
        ).listing_json
        self.assertEqual(kept["mercari_specifics"]["size"], "34")
        self.assertNotIn("bestOffer", kept.get("ebay_specifics") or {})
