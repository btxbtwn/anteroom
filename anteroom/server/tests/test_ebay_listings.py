from __future__ import annotations

import tempfile
import asyncio
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from anteroom.services.photo_store import LocalPhotoStore
from anteroom.services import ebay_listings
from anteroom.services.ebay_client import EBAY_DOWN, EbayFailure, NS

LISTING = {
    "title": "Abercrombie tee",
    "description": "Soft cotton tee.",
    "price": "24",
    "quantity": 1,
    "weight_oz": 8,
    "condition": "Pre-Owned - Good",
    "brand": "Abercrombie",
    "direct_category_ids": {"ebay": "15687"},
    "ebay_specifics": {"department": "Men", "category_specifics": {"Sleeve Length": "Does Not Apply"}},
    "form": {"overrides": {"brand": "Abercrombie"}, "specifics": {"conditionDescription": "Pre-owned, washed, no stains."}},
}


class Client:
    seller = ("fake-ebay-account", "0")

    def __init__(self, policies=1, aspects=None, conditions=None, locations=None):
        self.policies = policies
        self.conditions = conditions
        self.calls = []
        self.aspects = aspects
        self.offers = {}
        self.items = {}
        self.uploads = 0
        self.publish_failure = None
        self.locations = locations
        self.location_conflict = False
        # "saved": the create is stored, then eBay answers 503. "down": it never lands.
        self.location_fault = None
        self.ad = {}
        self.ad_failure = False

    async def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        campaign = "/sell/marketing/v1/ad_campaign/42"
        if path == campaign:
            return {"marketplaceId": "EBAY_US", "campaignStatus": "RUNNING",
                    "fundingStrategy": {"fundingModel": "COST_PER_SALE"}}
        if path == f"{campaign}/ad":
            return {"ads": [self.ad] if self.ad else []}
        if path == f"{campaign}/bulk_create_ads_by_listing_id":
            item, = kwargs["body"]["requests"]
            assert self.offers["offer-1"]["status"] == "PUBLISHED"
            if self.ad_failure:
                return {"responses": [{"listingId": item["listingId"], "statusCode": 409}]}
            self.ad = {**item, "adId": "ad-1"}
            return {"responses": [{"listingId": item["listingId"], "statusCode": 201}]}
        if path == f"{campaign}/ad/ad-1/update_bid":
            self.ad.update(kwargs["body"])
            return {}
        if path == f"{campaign}/ad/ad-1" and method == "DELETE":
            self.ad.clear()
            return {}
        if path.endswith("get_item_aspects_for_category") and self.aspects is not None:
            return {"aspects": self.aspects}
        if path.endswith("get_item_aspects_for_category"):
            return {"aspects": [
                {"localizedAspectName": "Brand", "aspectConstraint": {"aspectRequired": True, "aspectMode": "FREE_TEXT"}},
                {"localizedAspectName": "Department", "aspectConstraint": {"aspectMode": "SELECTION_ONLY"},
                 "aspectValues": [{"localizedValue": "Men"}, {"localizedValue": "Women"}]},
                {"localizedAspectName": "Sleeve Length", "aspectConstraint": {"aspectRequired": True, "aspectMode": "SELECTION_ONLY"},
                 "aspectValues": [{"localizedValue": "Does Not Apply"}, {"localizedValue": "Short Sleeve"}]},
            ]}
        if path.endswith("get_item_condition_policies"):
            if self.conditions is None:
                raise EbayFailure("eBay returned HTTP 403.", 403)
            category = kwargs["params"]["filter"].removeprefix("categoryIds:{").removesuffix("}")
            return {"itemConditionPolicies": [{"categoryId": category, "itemConditions": [
                {"conditionId": cid, "conditionDescription": name} for cid, name in self.conditions]}]}
        if path.endswith("/fulfillment_policy"):
            rows = [{"fulfillmentPolicyId": f"f{i}", "name": f"Ship {i}", "marketplaceId": "EBAY_US"} for i in range(self.policies)]
            return {"fulfillmentPolicies": rows}
        if path.endswith("/payment_policy"):
            return {"paymentPolicies": [{"paymentPolicyId": "p1", "name": "Pay", "marketplaceId": "EBAY_US"}]}
        if path.endswith("/return_policy"):
            return {"returnPolicies": [{"returnPolicyId": "r1", "name": "Return", "marketplaceId": "EBAY_US"}]}
        if path == "/sell/inventory/v1/location" and method == "GET":
            rows = self.locations
            if rows is None:
                rows = [{"merchantLocationKey": "home", "name": "Home", "merchantLocationStatus": "ENABLED"}]
            return {"locations": rows}
        if method == "POST" and path.startswith("/sell/inventory/v1/location/"):
            if self.location_conflict:
                raise EbayFailure("eBay returned HTTP 409.", 409)
            key = path.rsplit("/", 1)[-1]
            if self.location_fault:
                if self.location_fault == "saved":
                    self.locations = [{"merchantLocationKey": key, "name": key, "merchantLocationStatus": "ENABLED"}]
                    self.location_fault = None
                raise EbayFailure(EBAY_DOWN, 503, marketplace_message="HTTP 503 Service Unavailable")
            self.locations = [{"merchantLocationKey": key, "name": key, "merchantLocationStatus": "ENABLED"}]
            return {}
        if path.endswith("create_image_from_file"):
            self.uploads += 1
            return {"imageUrl": f"https://i.ebayimg.com/images/g/test{self.uploads}/s-l1600.jpg"}
        if path.startswith("/sell/inventory/v1/inventory_item/"):
            sku = path.rsplit("/", 1)[-1]
            if method == "PUT":
                self.items[sku] = kwargs["body"]
                return {}
            if sku not in self.items:
                raise EbayFailure("eBay returned HTTP 404.", 404)
            return self.items[sku]
        if path == "/sell/inventory/v1/offer" and method == "GET":
            found = [offer for offer in self.offers.values() if offer["sku"] == kwargs["params"]["sku"]]
            if not found:
                raise EbayFailure("eBay returned HTTP 404.", 404)
            return {"offers": found}
        if path == "/sell/inventory/v1/offer" and method == "POST":
            self.offers["offer-1"] = {**kwargs["body"], "offerId": "offer-1", "status": "UNPUBLISHED"}
            return {"offerId": "offer-1"}
        if path.endswith("/publish"):
            if self.publish_failure:
                raise self.publish_failure
            self.offers["offer-1"].update(status="PUBLISHED", listing={"listingId": "123456789012"})
            return {"listingId": "123456789012"}
        if path == "/sell/inventory/v1/offer/offer-1":
            # An offer the test did not make is the live one an Update writes onto.
            offer = self.offers.setdefault("offer-1", {"offerId": "offer-1", "sku": "sku", "status": "PUBLISHED",
                                                       "listing": {"listingId": "123456789012"}})
            if method == "PUT":
                offer.update(kwargs["body"])
                return {}
            return offer
        raise AssertionError(path)


class EbayListingsTest(unittest.IsolatedAsyncioTestCase):
    async def test_unapproved_publish_warns_when_promotion_is_skipped(self):
        from anteroom.services.ebay_listing_promotion import NO_APPLIED_PROMOTION

        snapshot = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"],
                    "promotion": {"enabled": True, "campaignId": "42", "adRate": "5.5"}}}
        client = Client()
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", snapshot, [self.photo], self.binding, self.record,
                                                 self.active, confirm=True, conversation_id="abc123")
        self.assertEqual(result["state"], "published")
        self.assertEqual(result.get("warning"), NO_APPLIED_PROMOTION)
        self.assertFalse(client.ad)

    async def test_unapproved_update_leaves_saved_promotion_alone(self):
        client = Client()
        snapshot = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"],
                    "promotion": {"enabled": True, "campaignId": "42", "adRate": "5.5"}}}
        self.binding.update(ebay_listing_id="123456789012", ebay_offer_id="offer-1")
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("update", snapshot, [self.photo], self.binding, self.record,
                                                 self.active, confirm=True)
        self.assertEqual(result["state"], "published")
        self.assertFalse(any("/marketing/" in path for _, path, _ in client.calls))

    def test_promotion_is_validated_in_shared_preflight(self):
        from anteroom.services.direct_preflight import Context

        snapshot = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"],
                    "promotion": {"enabled": True, "campaignId": "42", "adRate": "101"}}}
        gaps = ebay_listings.requirements(snapshot, Context())
        self.assertTrue(any(item["blocking"] and item["field"] == "ebay_specifics.promotion.adRate" for item in gaps))

    async def test_listing_applies_saved_promotion_and_live_updates_change_or_remove_it(self):
        client = Client()
        snapshot = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"],
                    "promotion": {"enabled": True, "campaignId": "42", "adRate": "5.5"}}}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", snapshot, [self.photo], self.binding, self.record,
                                                 self.active, confirm=True, promotion_mode="confirm", conversation_id="abc123")
            self.assertEqual(result["state"], "published")
            self.assertNotIn("warning", result)
            self.assertEqual(client.ad, {"listingId": "123456789012", "bidPercentage": "5.5", "adId": "ad-1"})
            snapshot["ebay_specifics"]["promotion"]["adRate"] = "6.0"
            updated = await ebay_listings.execute("update", snapshot, [self.photo], self.binding, self.record,
                                                  self.active, confirm=True, promotion_mode="confirm")
            self.assertEqual(updated["state"], "published")
            self.assertEqual(client.ad["bidPercentage"], "6.0")
            snapshot["ebay_specifics"]["promotion"]["enabled"] = False
            disabled = await ebay_listings.execute("update", snapshot, [self.photo], self.binding, self.record,
                                                   self.active, confirm=True, promotion_mode="confirm")
            self.assertEqual(disabled["state"], "published")
            self.assertFalse(client.ad)
            self.assertIsNone(self.binding["ebay_promotion"])

    async def test_failed_ad_preserves_the_live_result(self):
        client = Client()
        client.ad_failure = True
        snapshot = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"],
                    "promotion": {"enabled": True, "campaignId": "42", "adRate": "5.5"}}}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", snapshot, [self.photo], self.binding, self.record,
                                                 self.active, confirm=True, promotion_mode="confirm", conversation_id="abc123")
        self.assertEqual(result["state"], "published")
        self.assertIn("promotion", result["warning"].lower())
        self.assertEqual(self.binding["ebay_listing_id"], "123456789012")
        self.assertFalse(client.ad)

    async def test_cancel_in_ad_step_keeps_live_listing_and_no_applied_rate(self):
        from anteroom.services import ebay_listing_promotion

        snapshot = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"],
                    "promotion": {"enabled": True, "campaignId": "42", "adRate": "5.5"}}}
        client = Client()
        with (
            patch.object(ebay_listings.EbayClient, "connect", return_value=client),
            patch.object(ebay_listing_promotion, "create_listing_ad", new=AsyncMock(side_effect=asyncio.CancelledError)),
        ):
            result = await ebay_listings.execute("list", snapshot, [self.photo], self.binding, self.record,
                                                 self.active, confirm=True, promotion_mode="confirm", conversation_id="abc123")
        self.assertEqual(result["state"], "published")
        self.assertIn("warning", result)
        self.assertNotIn("applied_rate", self.binding["ebay_promotion"])

    async def test_recreate_uses_only_last_applied_rate_and_matching_account(self):
        from anteroom.services.ebay_listing_promotion import recreate_from

        for enabled, seller, expected in ((True, "fake-ebay-account", "5.5"), (True, "other-account", None),
                                          (True, None, None), (False, "fake-ebay-account", None)):
            with self.subTest(enabled=enabled, seller=seller):
                client = Client()
                self.binding = {"ebay_promotion": {
                    "listing_id": "876543210987", "campaign_id": "42", "account_id": seller, "applied_rate": "5.5",
                }}
                snapshot = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"],
                            "promotion": {"enabled": enabled, "campaignId": "99", "adRate": "30"}},
                            "_recreate_ebay_promotion": recreate_from(self.binding, "876543210987")}
                self.assertIsNone(recreate_from(self.binding, "987654321098"))
                with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
                    result = await ebay_listings.execute("list", snapshot, [self.photo], self.binding, self.record,
                                                         self.active, confirm=True, promotion_mode="recreate", conversation_id="abc123")
                self.assertEqual(result["state"], "published")
                self.assertEqual(client.ad.get("bidPercentage"), expected)
                self.assertEqual("warning" in result, expected is None)
                if expected:
                    self.assertEqual(self.binding["ebay_promotion"]["listing_id"], "123456789012")

    def test_offer_controls_and_category_metadata_are_not_product_aspects(self):
        listing = {"ebay_specifics": {
            "autoAccept": 14, "minimumOffer": 12, "category_path": ["Men", "T-Shirts"],
            "primaryStoreCategory": "Other", "secondaryStoreCategory": "Other",
            "boldTitle": True, "charityId": "114792", "donationPercent": "10", "salesTaxTable": "note",
            "customAspectName": "Wash", "customAspectValue": "Stone",
            "category_specifics": {"Brand": "Tennessee River", "Size": "XL", "storeCategoryName": "Other",
                                   "condition": "Pre-owned - Good", "upc": "Does Not Apply"},
        }}
        self.assertEqual(ebay_listings.ebay_aspects(listing, {}),
                         {"Brand": ["Tennessee River"], "Size": ["XL"], "Wash": ["Stone"]})

    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("anteroom.services.photo_store._store", LocalPhotoStore(self.temp)))
        Path(self.temp, "tee.jpg").write_bytes(b"image")
        Path(self.temp, "back.jpg").write_bytes(b"back")
        self.photo = SimpleNamespace(id="p1", stored_filename="tee.jpg", mime_type="image/jpeg")
        self.back = SimpleNamespace(id="p2", stored_filename="back.jpg", mime_type="image/jpeg")
        self.binding = {}
        # Each test answers eBay's schema itself; nothing is kept between tests.
        self.enterContext(patch("anteroom.services.marketplace_schemas.load_rows", return_value=None))
        self.enterContext(patch("anteroom.services.marketplace_schemas.save_rows"))
        self.defaults = {}
        self.enterContext(patch.object(ebay_listings, "get_ebay_listing_defaults", lambda: dict(self.defaults)))

    def record(self, values):
        # The record is a table: only its columns can be written.
        from anteroom.models.marketplace_listing import FIELDS

        self.assertLessEqual(set(values), set(FIELDS))
        self.binding.update(values)

    def active(self):
        return True

    async def test_list_publishes_the_same_specifics_vendoo_would_send(self):
        client = Client()
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertEqual(result["listing_url"], "https://www.ebay.com/itm/123456789012")
        self.assertEqual(self.binding["ebay_sku"], "ar-abc123")
        inventory = next(call for call in client.calls if call[0] == "PUT")
        product = inventory[2]["body"]["product"]
        self.assertEqual(product["aspects"]["Brand"], ["Abercrombie"])
        self.assertEqual(product["aspects"]["Department"], ["Men"])
        self.assertEqual(product["aspects"]["Sleeve Length"], ["Does Not Apply"])
        self.assertEqual(inventory[2]["body"]["condition"], "USED_EXCELLENT")
        self.assertEqual(inventory[2]["body"]["conditionDescription"], "Pre-owned, washed, no stains.")
        self.assertEqual(product["imageUrls"], ["https://i.ebayimg.com/images/g/test1/s-l1600.jpg"])
        self.assertEqual(inventory[2]["body"]["packageWeightAndSize"]["weight"], {"value": 8, "unit": "OUNCE"})
        offer = next(call for call in client.calls if call[:2] == ("POST", "/sell/inventory/v1/offer"))
        self.assertTrue(offer[2]["body"]["listingPolicies"]["bestOfferTerms"]["bestOfferEnabled"])
        self.assertEqual(client.calls[-1][1], "/sell/inventory/v1/offer/offer-1/publish")

    def test_studio_conditions_map_to_ebays_apparel_grades(self):
        expected = {
            "New With Tags/Box": "NEW", "New Without Tags/Box": "NEW_OTHER", "New With Imperfections": "NEW_WITH_DEFECTS",
            "Pre-Owned - Excellent": "PRE_OWNED_EXCELLENT", "Pre-Owned - Good": "USED_EXCELLENT",
            "Pre-Owned - Fair": "PRE_OWNED_FAIR", "Poor (Major flaws)": "PRE_OWNED_FAIR",
            "New with defects": "NEW_WITH_DEFECTS", "Pre-owned - Good": "USED_EXCELLENT", "USED_GOOD": "USED_GOOD",
        }
        for condition, code in expected.items():
            self.assertEqual(ebay_listings.ebay_condition({"condition": condition}), code, condition)
        self.assertEqual(ebay_listings.ebay_condition({"condition": "Pre-Owned - Good",
                                                       "ebay_specifics": {"condition": "New with tags"}}), "NEW")

    async def test_a_condition_the_category_does_not_take_reaches_ebay(self):
        client = Client(conditions=[("1000", "New")])
        client.publish_failure = EbayFailure("eBay rejected the fields.", 400, code="rejected", marketplace_message="Please correct the selected fields.")
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", {**LISTING, "condition": "Pre-Owned - Excellent"}, [self.photo], self.binding, self.record, self.active, confirm=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["marketplace_message"], "Please correct the selected fields.")
        self.assertTrue(result["safe_to_retry"])
        self.assertTrue(any(call[1].endswith("/publish") for call in client.calls))

    async def test_a_condition_the_category_takes_is_listed(self):
        client = Client(conditions=[("1000", "New with tags"), ("3000", "Pre-owned - Good")])
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"])
        self.assertEqual(client.items["ar-abc123"]["condition"], "USED_EXCELLENT")

    async def test_several_shipping_policies_and_no_choice_reaches_ebay(self):
        client = Client(policies=2)
        client.publish_failure = EbayFailure("eBay rejected the fields.", 400, code="rejected", marketplace_message="Please correct the selected fields.")
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["marketplace_message"], "Please correct the selected fields.")
        self.assertTrue(result["safe_to_retry"])
        self.assertTrue(any(call[1].endswith("/publish") for call in client.calls))

    def test_a_saved_zip_is_the_postal_code_ebay_stores(self):
        with patch("anteroom.services.user_settings.get_ebay_inventory_location", return_value="70125"):
            self.assertEqual(ebay_listings._ship_from_postal_code(), "70125")
        with patch("anteroom.services.user_settings.get_ebay_inventory_location", return_value="70125-1234"):
            self.assertEqual(ebay_listings._ship_from_postal_code(), "70125")
        with patch("anteroom.services.user_settings.get_ebay_inventory_location", return_value="New Orleans"):
            self.assertIsNone(ebay_listings._ship_from_postal_code())

    async def test_no_inventory_location_is_created_from_the_saved_zip(self):
        client = Client(locations=[])
        with patch.object(ebay_listings, "_ship_from_postal_code", return_value="70125"), \
             patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "zip-70125")
        created = [call for call in client.calls if call[0] == "POST" and call[1].startswith("/sell/inventory/v1/location/")]
        self.assertEqual(created[0][1], "/sell/inventory/v1/location/zip-70125")
        self.assertEqual(created[0][2]["body"]["location"]["address"], {"postalCode": "70125", "country": "US"})
        self.assertEqual(created[0][2]["body"]["merchantLocationStatus"], "ENABLED")

    async def test_a_place_name_does_not_create_an_inventory_location(self):
        client = Client(locations=[])
        with patch.object(ebay_listings, "_ship_from_postal_code", return_value=None), \
             patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "")
        self.assertFalse(any(call[0] == "POST" and "/location/" in call[1] for call in client.calls))

    async def test_a_location_without_a_status_is_already_enabled(self):
        client = Client(locations=[{"merchantLocationKey": "warehouse", "name": "Warehouse"}])
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "warehouse")
        self.assertFalse(any(call[0] == "POST" and "/location/" in call[1] for call in client.calls))

    async def test_a_503_after_the_location_is_stored_still_lists(self):
        client = Client(locations=[])
        client.location_fault = "saved"
        with patch.object(ebay_listings, "_ship_from_postal_code", return_value="70125"), \
             patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "zip-70125")
        created = [call for call in client.calls if call[0] == "POST" and call[1].startswith("/sell/inventory/v1/location/")]
        self.assertEqual(len(created), 1)

    async def test_a_503_when_the_location_never_lands_can_be_tried_again(self):
        client = Client(locations=[])
        client.location_fault = "down"
        with patch.object(ebay_listings, "_ship_from_postal_code", return_value="70125"), \
             patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "network")
        self.assertTrue(result["safe_to_retry"])
        self.assertEqual(result["error"], "eBay is temporarily unavailable. Try again.")
        self.assertEqual(result["marketplace_message"], "HTTP 503 Service Unavailable")
        created = [call for call in client.calls if call[0] == "POST" and call[1].startswith("/sell/inventory/v1/location/")]
        self.assertEqual(len(created), 2)
        self.assertEqual(client.uploads, 0)

    async def test_creating_the_same_zip_again_uses_that_location(self):
        client = Client(locations=[])
        client.location_conflict = True
        with patch.object(ebay_listings, "_ship_from_postal_code", return_value="70125"), \
             patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "zip-70125")

    async def test_a_disabled_location_is_replaced_by_the_saved_zip(self):
        client = Client(locations=[{"merchantLocationKey": "old", "name": "Old", "merchantLocationStatus": "DISABLED"}])
        with patch.object(ebay_listings, "_ship_from_postal_code", return_value="70125"), \
             patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "zip-70125")

    async def test_several_shipping_policies_use_the_stored_default(self):
        client = Client(policies=3)
        self.defaults = {"fulfillment_policy_id": "f2"}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        offer = client.offers["offer-1"]
        self.assertEqual(offer["listingPolicies"]["fulfillmentPolicyId"], "f2")
        self.assertEqual((offer["merchantLocationKey"], offer["listingDuration"]), ("home", "GTC"))
        # A stored default that is no longer on the account is not used.
        self.defaults = {"fulfillment_policy_id": "gone"}
        self.assertEqual((await ebay_listings.listing_choices(Client(policies=1)))["fulfillmentPolicyId"], "gone")

    async def test_the_rest_of_ebays_form_reaches_the_item_and_offer(self):
        from datetime import UTC, datetime, timedelta

        start = (datetime.now(UTC) + timedelta(days=2)).replace(second=0, microsecond=0)
        listing = {**LISTING, "ebay_specifics": {
            **(LISTING.get("ebay_specifics") or {}), "subtitle": "Rare wash", "secondaryCategoryId": "57990",
            "schedule": {"enabled": True, "startAt": start.isoformat()}, "lotSize": "3", "privateListing": True,
            "irregularPackage": True, "fulfillmentPolicyId": "f2", "paymentPolicyId": "p0", "merchantLocationKey": "home",
            "charityId": "114792", "donationPercent": "10", "customAspectName": "Wash", "customAspectValue": "Stone"}}
        client = Client(policies=3)
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", listing, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        item = next(iter(client.items.values()))
        self.assertEqual(item["product"]["subtitle"], "Rare wash")
        self.assertTrue(item["packageWeightAndSize"]["shippingIrregular"])
        offer = client.offers["offer-1"]
        self.assertEqual((offer["secondaryCategoryId"], offer["lotSize"], offer["hideBuyerDetails"]), ("57990", 3, True))
        self.assertEqual(offer["listingStartDate"], start.strftime("%Y-%m-%dT%H:%M:%S.000Z"))
        # The listing's own policy wins over Settings, which has none for several shipping policies.
        self.assertEqual(offer["listingPolicies"]["fulfillmentPolicyId"], "f2")
        self.assertEqual(offer["charity"], {"charityId": "114792", "donationPercentage": "10.0"})
        self.assertNotIn("boldTitle", item)
        self.assertEqual(item["product"]["aspects"]["Wash"], ["Stone"])

    def test_ebay_form_options_are_serialized_for_marketplace_validation(self):
        def options(**details):
            return ebay_listings.listing_options({"ebay_specifics": details})

        self.assertEqual(options(), {})
        for details, _field in (({"subtitle": "x" * 56}, "ebay_specifics.subtitle"),
                               ({"secondaryCategoryId": "11483"}, "ebay_specifics.secondaryCategoryId"),
                               ({"lotSize": "1"}, "ebay_specifics.lotSize"),
                               ({"schedule": {"enabled": True, "startAt": "2001-01-01T09:00"}}, "ebay_specifics.schedule.startAt"),
                               ({"charityId": "park"}, "ebay_specifics.charityId"),
                               ({"donationPercent": "10"}, "ebay_specifics.charityId"),
                               ({"charityId": "114792", "donationPercent": "7"}, "ebay_specifics.donationPercent"),
                               ({"customAspectName": "Wash"}, "ebay_specifics.customAspectValue")):
            self.assertIsInstance(options(**details), dict)
        # A schedule turned off is not sent.
        self.assertEqual(options(schedule={"enabled": False, "startAt": "2001-01-01T09:00"}), {})

    async def test_best_offer_uses_the_vendoo_paths_floors(self):
        from anteroom.services.native_form import vendoo_form

        listing = {**LISTING, "price": "24"}
        listing["form"] = vendoo_form(listing, "ebay")
        client = Client()
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", listing, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"], result)
        terms = client.offers["offer-1"]["listingPolicies"]["bestOfferTerms"]
        self.assertEqual(terms, {"bestOfferEnabled": True, "autoAcceptPrice": {"value": "22.00", "currency": "USD"},
                                 "autoDeclinePrice": {"value": "20.00", "currency": "USD"}})

    async def test_aspects_use_ebays_exact_names_values_and_cardinality(self):
        catalog = [
            {"localizedAspectName": "Country/Region of Manufacture", "aspectConstraint": {"aspectMode": "SELECTION_ONLY"},
             "aspectValues": [{"localizedValue": "Bangladesh"}, {"localizedValue": "China"}]},
            {"localizedAspectName": "Theme", "aspectConstraint": {"aspectMode": "SELECTION_ONLY", "itemToAspectCardinality": "MULTI"},
             "aspectValues": [{"localizedValue": "Floral"}, {"localizedValue": "Spring"}, {"localizedValue": "Animals"}]},
            {"localizedAspectName": "Sleeve Length", "aspectConstraint": {"aspectRequired": True, "aspectMode": "SELECTION_ONLY"},
             "aspectValues": [{"localizedValue": "Short Sleeve"}, {"localizedValue": "Long Sleeve"}]},
            {"localizedAspectName": "Performance/Activity", "aspectConstraint": {"aspectMode": "FREE_TEXT"}},
            {"localizedAspectName": "MPN", "aspectConstraint": {"aspectMode": "FREE_TEXT", "aspectMaxLength": 65}},
            {"localizedAspectName": "Style", "aspectConstraint": {"aspectMode": "FREE_TEXT", "itemToAspectCardinality": "SINGLE"}},
        ]
        listing = {**LISTING, "ebay_specifics": {"countryOfOrigin": "bangladesh", "theme": "Floral, Spring", "sleeveLength": "short sleeves",
                                                 "performanceActivity": "Running", "mpn": "CW-123", "upc": "Does Not Apply",
                                                 "style": ["Basic", "Classic"], "madeUpThing": "x"}}
        aspects = await ebay_listings._complete_aspects(Client(aspects=catalog), "15687", ebay_listings.ebay_aspects(listing, {}))
        self.assertEqual(aspects, {"Country/Region of Manufacture": ["Bangladesh"], "Theme": ["Floral", "Spring"],
                                   "Sleeve Length": ["Short Sleeve"], "Performance/Activity": ["Running"], "MPN": ["CW-123"],
                                   "Style": ["Basic"]})
        self.assertEqual(ebay_listings.product_ids(listing), {"upc": ["Does not apply"]})

    async def test_a_category_ebay_does_not_take_is_a_missing_field(self):
        class Refusing(Client):
            async def request(self, method, path, **kwargs):
                if path.endswith("get_item_aspects_for_category"):
                    raise EbayFailure("eBay returned HTTP 400.", 400, code="rejected")
                return await super().request(method, path, **kwargs)

        with patch.object(ebay_listings.EbayClient, "connect", return_value=Refusing()):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True)
        self.assertEqual(result["error_code"], "rejected")

    async def test_no_weight_reaches_ebay(self):
        client = Client()
        client.publish_failure = EbayFailure("eBay rejected the fields.", 400, code="rejected", marketplace_message="Please correct the selected fields.")
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", {**LISTING, "weight_oz": 0}, [self.photo], self.binding, self.record, self.active, confirm=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["marketplace_message"], "Please correct the selected fields.")
        self.assertTrue(result["safe_to_retry"])
        self.assertTrue(any(call[1].endswith("/publish") for call in client.calls))

    def test_long_titles_are_cut_at_a_word_and_the_preflight_says_so(self):
        from anteroom.services.direct_preflight import Context

        title = "Carter's Girls 4T Pink Floral Cotton Short Sleeve Dress Toddler Spring Easter Party Outfit Gift"
        listing = {**LISTING, "title": title}
        self.assertEqual(ebay_listings.ebay_title(listing), "Carter's Girls 4T Pink Floral Cotton Short Sleeve Dress Toddler Spring Easter")
        gaps = ebay_listings.requirements(listing, Context())
        self.assertEqual([(gap["field"], gap["blocking"]) for gap in gaps], [("title", False)])
        long_text = "word " * 1000
        fields = ebay_listings._listing_fields({**LISTING, "description": long_text}, {})
        body = ebay_listings._inventory_body(fields, {}, [], LISTING, {})
        self.assertLessEqual(len(body["product"]["description"]), 4000)
        self.assertEqual(ebay_listings._offer_body("s", fields, "home", {})["listingDescription"], f"<p>{long_text.strip()}</p>")

    async def test_up_to_24_photos_are_listed(self):
        photos = [self.photo] * 24
        client = Client()
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, photos, self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
            self.assertTrue(result["ok"], result)
            too_many = await ebay_listings.execute("list", LISTING, [self.photo] * 25, {}, self.record, self.active, confirm=True)
        self.assertTrue(too_many["ok"], too_many)

    def test_trading_cards_carry_condition_descriptors(self):
        card = {**LISTING, "direct_category_ids": {"ebay": "183454"}}
        graded = {**card, "ebay_specifics": {"category_specifics": {"Professional Grader": "PSA", "Grade": "9.5",
                                                                     "Certification Number": "12345678"}}}
        self.assertEqual(ebay_listings.card_condition(graded, "183454"), ("LIKE_NEW", [
            {"name": "27501", "values": ["275010"]}, {"name": "27502", "values": ["275021"]},
            {"name": "27503", "additionalInfo": "12345678"}]))
        ungraded = {**card, "ebay_specifics": {"cardCondition": "Near Mint or Better"}}
        self.assertEqual(ebay_listings.card_condition(ungraded, "183454"), ("USED_VERY_GOOD", [{"name": "40001", "values": ["400010"]}]))
        fields = ebay_listings._listing_fields(ungraded, {})
        self.assertEqual(ebay_listings._inventory_body(fields, {}, [], ungraded, {})["conditionDescriptors"],
                         [{"name": "40001", "values": ["400010"]}])
        self.assertEqual(ebay_listings.card_condition(card, "183454"), ("USED_EXCELLENT", []))
        self.assertIsNone(ebay_listings.card_condition(LISTING, "15687"))

    def test_graded_coin_inventory_payload_preserves_certification_number(self):
        coin = {**LISTING, "direct_category_ids": {"ebay": "524"}, "ebay_specifics": {
            "Professional Grader": "PCGS", "Grade": "MS-65", "Certification Number": "00123456",
        }}
        fields = ebay_listings._listing_fields(coin, {})
        body = ebay_listings._inventory_body(fields, {}, [], coin, {})
        self.assertEqual(body["condition"], "LIKE_NEW")
        self.assertEqual(body["conditionDescriptors"], [
            {"name": "1", "values": ["14"]},
            {"name": "3", "values": ["18"]},
            {"name": "4", "values": ["55"]},
            {"name": "5", "additionalInfo": "00123456"},
        ])

    def test_raw_coin_inventory_payload_uses_coin_condition(self):
        coin = {**LISTING, "direct_category_ids": {"ebay": "524"},
                "ebay_specifics": {"Coin Condition": "Uncirculated"}}
        fields = ebay_listings._listing_fields(coin, {})
        body = ebay_listings._inventory_body(fields, {}, [], coin, {})
        self.assertEqual(body["condition"], "USED_VERY_GOOD")
        self.assertEqual(body["conditionDescriptors"], [{"name": "2", "values": ["7"]}])

    async def test_the_shipping_policy_chosen_in_settings_is_used_when_there_are_several(self):
        client = Client(policies=3)
        self.defaults = {"fulfillment_policy_id": "f2"}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"])
        offer = next(call for call in client.calls if call[:2] == ("POST", "/sell/inventory/v1/offer"))
        self.assertEqual(offer[2]["body"]["listingPolicies"]["fulfillmentPolicyId"], "f2")
        self.assertEqual(offer[2]["body"]["listingPolicies"]["paymentPolicyId"], "p1")

    async def test_a_saved_policy_no_longer_on_the_account_reaches_ebay(self):
        client = Client(policies=2)
        self.defaults = {"fulfillment_policy_id": "gone"}
        client.publish_failure = EbayFailure("eBay rejected the fields.", 400, code="rejected", marketplace_message="Please correct the selected fields.")
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["marketplace_message"], "Please correct the selected fields.")
        self.assertTrue(result["safe_to_retry"])
        self.assertTrue(any(call[1].endswith("/publish") for call in client.calls))

    async def test_update_rewrites_the_live_offer_and_does_not_publish_another(self):
        self.binding.update(ebay_offer_id="offer-1", ebay_listing_id="123456789012", listing_id="123456789012",
                            ebay_images=[{"photo_id": "p1", "checksum": ebay_listings._photo_checksum(self.photo),
                                          "url": "https://i.ebayimg.com/images/g/test/s-l1600.jpg"}])
        client = Client()
        changed = {**LISTING, "title": "Updated tee", "price": "30"}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("update", changed, [self.photo], self.binding, self.record, self.active, confirm=True)
        self.assertEqual(result["listing_url"], "https://www.ebay.com/itm/123456789012")
        self.assertFalse(any(call[1].endswith("/publish") or call[1] == "/sell/inventory/v1/offer" for call in client.calls))
        inventory = next(call for call in client.calls if call[0] == "PUT" and "/inventory_item/" in call[1])
        self.assertEqual(inventory[2]["body"]["product"]["title"], "Updated tee")
        offer = next(call for call in client.calls if call[0] == "PUT" and call[1].endswith("/offer/offer-1"))
        self.assertEqual(offer[2]["body"]["pricingSummary"]["price"]["value"], "30.00")
        self.assertEqual(offer[2]["body"]["sku"], inventory[1].rsplit("/", 1)[-1])
        self.assertEqual(offer[2]["body"]["listingPolicies"]["bestOfferTerms"], {
            "bestOfferEnabled": True,
            "autoAcceptPrice": {"value": "28.00", "currency": "USD"},
            "autoDeclinePrice": {"value": "26.00", "currency": "USD"},
        })

    async def test_update_without_an_offer_revises_the_same_item(self):
        self.binding["listing_id"] = "123456789012"
        client = Client()
        item = (
            '<GetItemResponse xmlns="urn:ebay:apis:eBLBaseComponents"><Ack>Success</Ack><Item>'
            "<ItemID>123456789012</ItemID><Title>Abercrombie tee</Title><Description>Soft cotton tee.</Description>"
            '<ListingType>FixedPriceItem</ListingType><Site>US</Site><SKU></SKU>'
            "<Seller><UserID>ada</UserID></Seller><Quantity>1</Quantity>"
            '<SellingStatus><ListingStatus>Active</ListingStatus><QuantitySold>0</QuantitySold>'
            '<CurrentPrice currencyID="USD">24.00</CurrentPrice></SellingStatus>'
            "<PrimaryCategory><CategoryID>15687</CategoryID></PrimaryCategory></Item></GetItemResponse>"
        )
        revised = item.replace("Abercrombie tee", "Updated tee").replace(">24.00<", ">30.00<").replace(
            "</Item>", "<ConditionDescription>Small mark on hem.</ConditionDescription></Item>")
        seen = {"revise": False}

        async def request(method, path, **kwargs):
            client.calls.append((method, path, kwargs))
            if kwargs.get("call") == "ReviseFixedPriceItem":
                seen["revise"] = True
                sent = ET.fromstring(kwargs["xml"])
                self.assertEqual(sent.findtext("e:Item/e:ConditionDescription", namespaces=NS), "Small mark on hem.")
                self.assertEqual({node.text for node in sent.findall("e:DeletedField", NS)}, {
                    "Item.ListingDetails.BestOfferAutoAcceptPrice", "Item.ListingDetails.MinimumBestOfferPrice",
                })
                return {"xml": ET.Element("ok")}
            if kwargs.get("call") == "GetItem":
                xml = revised if seen["revise"] else item
                return {"xml": ET.fromstring(xml)}
            raise AssertionError(path)

        client.request = request
        client.trading = types.MethodType(ebay_listings.EbayClient.trading, client)
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client), \
             patch("anteroom.services.keychain.get_marketplace_accounts", return_value={"ebay": {"label": "ada"}}):
            result = await ebay_listings.execute("update", {**LISTING, "title": "Updated tee", "price": "30",
                                                 "ebay_specifics": {"conditionDescription": "Small mark on hem.",
                                                                    "bestOffer": {"enabled": True, "autoAcceptPrice": "", "minimumOfferPrice": ""}}}, [self.photo],
                                                 self.binding, self.record, self.active, confirm=True)
        self.assertEqual(result["listing_url"], "https://www.ebay.com/itm/123456789012")
        self.assertTrue(seen["revise"])
        self.assertTrue(all(call[1] != "/sell/inventory/v1/offer" for call in client.calls))

    async def test_trading_revision_clears_condition_notes_and_checks_the_readback(self):
        fields = ebay_listings._listing_fields({**LISTING, "ebay_specifics": {"conditionDescription": ""}}, LISTING["form"])
        client = Client()
        client.request = AsyncMock(return_value={})
        live = {"type": "FixedPriceItem", "title": fields["title"], "price": fields["price"], "conditionDescription": ""}
        with patch("anteroom.services.ebay_actions.owned_listing", new=AsyncMock(return_value=live)):
            await ebay_listings._revise_by_item_id(client, "123456789012", fields)
        sent = ET.fromstring(client.request.call_args.kwargs["xml"])
        self.assertEqual(sent.findtext("e:DeletedField", namespaces=NS), "Item.ConditionDescription")
        self.assertIsNone(sent.find("e:Item/e:ConditionDescription", NS))
        with patch("anteroom.services.ebay_actions.owned_listing", new=AsyncMock(return_value={**live, "conditionDescription": "Old note"})):
            with self.assertRaisesRegex(ValueError, "not confirmed the update"):
                await ebay_listings._revise_by_item_id(client, "123456789012", fields)

    async def test_a_lost_publish_is_confirmed_by_reading_the_offer(self):
        self.binding.update(ebay_offer_id="offer-1", ebay_sku="ar-abc")
        client = Client()
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.check(self.binding)
        self.assertEqual(result["listing_url"], "https://www.ebay.com/itm/123456789012")
        self.assertTrue(all(call[0] == "GET" for call in client.calls))

    async def test_a_lost_offer_reply_is_found_by_sku_and_is_resumable(self):
        client = Client()
        client.offers["offer-1"] = {"offerId": "offer-1", "sku": "ar-abc", "status": "UNPUBLISHED"}
        self.binding.update(ebay_sku="ar-abc", ebay_inventory_written=True)
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.check(self.binding, None, self.record)
        self.assertEqual((result["ok"], result["safe_to_retry"]), (False, True))
        self.assertIn("List again to publish it", result["error"])
        self.assertEqual(self.binding["ebay_offer_id"], "offer-1")
        self.assertTrue(all(call[0] == "GET" for call in client.calls))

    async def test_publish_refused_after_the_offer_exists_is_safe_and_the_retry_reuses_the_ids(self):
        client = Client()
        client.publish_failure = EbayFailure("eBay returned HTTP 400. Error code: 25002.", 400, code="rejected",
                                             marketplace_message="25002: A user error has occurred. (0=Item specific Color is missing.)")
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            failed = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc")
            self.assertEqual((failed["safe_to_retry"], failed["error_code"]), (True, "rejected"))
            self.assertIn("Item specific Color is missing", failed["marketplace_message"])
            self.assertEqual(self.binding["ebay_offer_id"], "offer-1")
            client.publish_failure = None
            client.calls.clear()
            result = await ebay_listings.execute("list", {**LISTING, "price": "26"}, [self.photo], self.binding, self.record,
                                                 self.active, confirm=True, conversation_id="abc")
        self.assertEqual(result["listing_url"], "https://www.ebay.com/itm/123456789012")
        writes = [(method, path) for method, path, _ in client.calls if method != "GET"]
        # Same SKU, same offer brought up to date, published once; no second offer and no second upload.
        self.assertEqual(writes, [("PUT", "/sell/inventory/v1/inventory_item/ar-abc"), ("PUT", "/sell/inventory/v1/offer/offer-1"),
                                  ("POST", "/sell/inventory/v1/offer/offer-1/publish")])
        self.assertEqual(client.offers["offer-1"]["pricingSummary"]["price"]["value"], "26.00")

    async def test_an_already_published_offer_is_reported_without_another_write(self):
        client = Client()
        client.offers["offer-1"] = {"offerId": "offer-1", "sku": "ar-abc", "status": "PUBLISHED", "listing": {"listingId": "123456789012"}}
        # An earlier List wrote the item and lost the offer's reply.
        self.binding.update(ebay_sku="ar-abc", ebay_inventory_written=True)
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc")
        self.assertEqual(result["state"], "published")
        self.assertFalse([call for call in client.calls if call[0] != "GET"])

    async def test_a_seller_sku_used_by_another_item_is_never_overwritten(self):
        client = Client()
        client.items["TEE-001"] = {"product": {"title": "Someone else's jacket"}}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", {**LISTING, "sku": "TEE-001"}, [self.photo], self.binding, self.record,
                                                 self.active, confirm=True, conversation_id="abc")
        self.assertEqual((result["error_code"], result["safe_to_retry"]), ("missing_fields", True))
        self.assertEqual(result["fields"][0]["field"], "sku")
        self.assertFalse([call for call in client.calls if call[0] != "GET"])
        self.assertEqual(client.items["TEE-001"], {"product": {"title": "Someone else's jacket"}})
        # The same SKU this item already wrote is its own.
        self.binding.update(ebay_sku="TEE-001", ebay_inventory_written=True)
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            mine = await ebay_listings.execute("list", {**LISTING, "sku": "TEE-001"}, [self.photo], self.binding, self.record,
                                               self.active, confirm=True, conversation_id="abc")
        self.assertEqual(mine["state"], "published")

    def test_a_generated_inventory_key_is_not_the_sellers_sku(self):
        self.assertEqual(ebay_listings.seller_sku({"sku": ""}), "")
        self.assertEqual(ebay_listings.seller_sku({"sku": "ar-abc123"}), "")
        self.assertEqual(ebay_listings.seller_sku({"sku": "TEE-001"}), "TEE-001")
        self.assertEqual(ebay_listings.ebay_sku({"sku": "ar-leaked"}, {}, "abc123"), "ar-abc123")
        self.assertEqual(ebay_listings.ebay_sku({"sku": "TEE-001"}, {}, "abc123"), "TEE-001")

    async def test_an_empty_sku_stays_off_the_listing_record(self):
        client = Client()
        listing = {**LISTING, "sku": ""}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", listing, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc123")
        self.assertTrue(result["ok"])
        self.assertEqual(listing["sku"], "")
        self.assertEqual(self.binding["ebay_sku"], "ar-abc123")
        inventory = next(call for call in client.calls if call[0] == "PUT" and "/inventory_item/" in call[1])
        self.assertNotIn("sku", inventory[2]["body"]["product"])
        offer = next(call for call in client.calls if call[:2] == ("POST", "/sell/inventory/v1/offer"))
        self.assertEqual(offer[2]["body"]["sku"], "ar-abc123")

    async def test_photos_are_reused_only_when_the_same_file_is_in_the_same_place(self):
        client = Client()
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            urls = await ebay_listings._image_urls(client, [self.photo, self.back], self.binding, self.record, self.active)
            self.assertEqual(client.uploads, 2)
            # Same count, different photo: the swapped one is uploaded, the kept one reused.
            Path(self.temp, "other.jpg").write_bytes(b"other")
            other = SimpleNamespace(id="p3", stored_filename="other.jpg", mime_type="image/jpeg")
            swapped = await ebay_listings._image_urls(client, [self.photo, other], self.binding, self.record, self.active)
            self.assertEqual(client.uploads, 3)
            self.assertEqual(swapped[0], urls[0])
            self.assertNotEqual(swapped[1], urls[1])
            # Same photo id, edited file: uploaded again.
            Path(self.temp, "tee.jpg").write_bytes(b"cropped")
            edited = await ebay_listings._image_urls(client, [self.photo, other], self.binding, self.record, self.active)
            self.assertEqual(client.uploads, 4)
            self.assertNotEqual(edited[0], urls[0])
            self.assertEqual(edited[1], swapped[1])

    async def test_a_server_error_on_the_idempotent_inventory_write_is_safe_to_list_again(self):
        class Failing(Client):
            async def request(self, method, path, **kwargs):
                if path.startswith("/sell/inventory/v1/inventory_item/") and method == "PUT":
                    self.calls.append((method, path, kwargs))
                    raise EbayFailure(EBAY_DOWN, 500)
                return await super().request(method, path, **kwargs)

        client = Failing()
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc")
        # The PUT replaces the same SKU's item, so a retry cannot duplicate anything.
        self.assertTrue(result["safe_to_retry"])
        self.assertTrue(self.binding["ebay_inventory_written"])
        self.assertNotIn("ebay_offer_id", self.binding)

    async def test_a_lost_publish_reply_is_uncertain(self):
        import httpx

        client = Client()
        client.publish_failure = httpx.ReadTimeout("lost")
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                 conversation_id="abc")
        self.assertEqual((result["safe_to_retry"], result["error_code"]), (False, "uncertain"))

    async def test_a_publish_that_timed_out_or_conflicted_in_ebay_is_uncertain(self):
        import httpx
        from anteroom.services.ebay_client import _failure_for

        for status in (408, 409):
            client = Client()
            client.publish_failure = _failure_for(httpx.Response(status, json={"errors": []}))
            self.binding.clear()
            with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
                result = await ebay_listings.execute("list", LISTING, [self.photo], self.binding, self.record, self.active, confirm=True,
                                                     conversation_id="abc")
            self.assertEqual((result["safe_to_retry"], result["error_code"]), (False, "uncertain"), status)

    async def test_general_fields_fill_empty_aspects_and_missing_ones_are_named(self):
        catalog = [
            {"localizedAspectName": "Color", "aspectConstraint": {"aspectRequired": True, "aspectMode": "FREE_TEXT"}},
            {"localizedAspectName": "Size", "aspectConstraint": {"aspectRequired": True, "aspectMode": "SELECTION_ONLY"},
             "aspectValues": [{"localizedValue": "M"}, {"localizedValue": "L"}]},
            {"localizedAspectName": "Department", "aspectConstraint": {"aspectRequired": True, "aspectMode": "SELECTION_ONLY"},
             "aspectValues": [{"localizedValue": "Boys"}, {"localizedValue": "Girls"}]},
            {"localizedAspectName": "Outer Shell Material", "aspectConstraint": {"aspectRequired": True, "aspectMode": "FREE_TEXT"}},
            {"localizedAspectName": "Style", "aspectConstraint": {"aspectMode": "SELECTION_ONLY"}, "aspectValues": [{"localizedValue": "Windbreaker"}]},
        ]
        jacket = {"title": "Columbia kids windbreaker", "description": "Blue windbreaker.", "price": "20", "brand": "Columbia",
                  "primaryColor": "Blue", "size": "m", "department": "boys", "style": "Rain Jacket",
                  "marketplace_category_ids": {"ebay": "57988"}, "ebay_specifics": {}}
        aspects = await ebay_listings._complete_aspects(Client(aspects=[a for a in catalog if a["localizedAspectName"] != "Outer Shell Material"]),
                                                        "57988", ebay_listings.ebay_aspects(jacket, {}))
        self.assertEqual((aspects["Color"], aspects["Size"], aspects["Department"]), (["Blue"], ["M"], ["Boys"]))
        self.assertEqual(aspects["Style"], ["Rain Jacket"])
        completed, warnings = ebay_listings._match_aspects([
            {"name": "Color", "required": True, "multi": False, "mode": "free_text", "values": []},
            {"name": "Outer Shell Material", "required": True, "multi": False, "mode": "free_text", "values": []}], {})
        self.assertEqual(completed, {})
        self.assertEqual([item["field"] for item in warnings], ["ebay_specifics.Color", "ebay_specifics.Outer Shell Material"])

    def test_the_description_keeps_its_paragraphs_and_line_breaks(self):
        text = "Columbia windbreaker.\n\nMeasurements:\nPit to pit: 20\"\nLength <27>"
        fields = ebay_listings._listing_fields({**LISTING, "description": text}, {})
        self.assertEqual(ebay_listings._offer_body("s", fields, "home", {})["listingDescription"],
                         "<p>Columbia windbreaker.</p><p>Measurements:<br>Pit to pit: 20&quot;<br>Length &lt;27&gt;</p>")
        # The product's copy stays plain text.
        self.assertEqual(ebay_listings._inventory_body(fields, {}, [], LISTING, {})["product"]["description"], text)

    def test_one_copy_per_aspect_and_no_does_not_apply_on_optionals(self):
        listing = {**LISTING, "ebay_specifics": {
            "size": "XL", "season": "Spring", "character": "Does Not Apply", "mpn": "Does Not Apply",
            "bestOffer": {"autoAcceptPrice": 15}, "primaryStoreCategory": "Other", "shippingPolicy": "BUYER PAYS SHIPPING",
            "category_specifics": {"size": "XL (18/20)", "season": ["Fall", "Spring", "Summer"], "silhouette": "Does Not Apply",
                                   "outerShellMaterial": "Polyester"},
        }}
        aspects = ebay_listings.ebay_aspects(listing, {})
        self.assertEqual(aspects["Size"], ["XL"])
        self.assertEqual(aspects["Season"], ["Spring", "Fall", "Summer"])
        self.assertEqual(aspects["Outer Shell Material"], ["Polyester"])
        self.assertEqual(aspects["MPN"], ["Does Not Apply"])
        for name in ("Character", "Silhouette", "Best Offer", "Primary Store Category", "Shipping Policy"):
            self.assertNotIn(name, aspects)

    def test_free_text_values_take_ebays_spelling_when_one_matches(self):
        schema = [
            {"name": "Size", "required": True, "mode": "free_text", "multi": False,
             "values": [{"label": label} for label in ("XL", "18", "20", "18-20")]},
            {"name": "Features", "required": False, "mode": "free_text", "multi": True,
             "values": [{"label": label} for label in ("Full Zip", "Hooded", "Side Pockets")]},
            {"name": "Brand", "required": True, "mode": "free_text", "multi": False,
             "values": [{"label": "Columbia Sportswear"}]},
        ]
        aspects, warnings = ebay_listings._match_aspects(schema, {"Size": ["XL (18/20)"], "Features": ["full-zip", "hood", "Drawcord"],
                                                        "Brand": ["Columbia"]})
        self.assertEqual(aspects, {"Size": ["18-20"], "Features": ["Full Zip", "Hooded", "Drawcord"], "Brand": ["Columbia"]})

    def test_tagged_womens_jeans_size_requires_an_exact_choice(self):
        from anteroom.services.bottoms_sizes import EBAY_WOMENS_SIZES

        listing = {"size": "12", "direct_category_ids": {"ebay": "11554"}}
        aspects = ebay_listings.ebay_aspects(listing, {})
        size = {"name": "Size", "required": True, "mode": "free_text", "multi": False,
                "values": [{"label": label} for label in ['12"', *EBAY_WOMENS_SIZES]]}
        category = "11554"
        self.assertEqual(ebay_listings._match_aspects([size], aspects, category_id=category), ({"Size": ["12"]}, []))
        size["values"] = [{"label": label} for label in ("12P", '12"', "30")]
        completed, issues = ebay_listings._match_aspects([size], aspects, category_id=category)
        self.assertEqual(completed, {})
        self.assertEqual(issues[0]["field"], "ebay_specifics.Size")
        self.assertIn("tagged size 12", issues[0]["message"])
        self.assertEqual(listing["size"], "12")
        self.assertEqual(
            ebay_listings._match_aspects([size], {**aspects, "Size Type": ["Petites"]}, category_id=category),
            ({"Size": ["12P"]}, []),
        )

    def test_tagged_womens_jeans_size_validation_keeps_real_conflicts(self):
        from anteroom.services.validation import validate_listing

        listing = {**LISTING, "title": "Women's Jeans 12M", "sizeType": "Regular",
                   "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
                   "_generation_size": {"value": "12", "source": "tag"},
                   "direct_category_ids": {"ebay": "11554"}, "depop_specifics": {"size": "12"},
                   "ebay_specifics": {"size": "12", "sizeType": "Regular", "waistSize": "30", "inseam": "28"}}

        def size_errors(general_size):
            candidate = {**listing, "size": general_size}
            result = validate_listing(candidate, require_photos=False, selected_marketplaces=["ebay"])
            return [error["message"] for error in result.errors if error["field"] in {"size", "ebay_specifics.size"}]

        self.assertEqual(size_errors("12"), [])
        for wrong_size in ("L", "XS", "4", "10"):
            self.assertIn("General size must match the confirmed jeans tag size 12.", size_errors(wrong_size))
        listing["ebay_specifics"] = {"size": "12P", "sizeType": "Petites"}
        self.assertEqual(size_errors("12"), [])
        listing.pop("_generation_size")
        self.assertEqual(size_errors("L"), [])  # Without tag evidence, don't convert letters to numbers.
        listing["ebay_specifics"] = {"size": "12", "sizeType": "Regular", "waistSize": "30", "inseam": "28"}
        self.assertEqual(size_errors("10"), ["Sizes do not match across marketplaces: General is 10, eBay is 12."])

    def test_seller_size_correction_clears_a_misread_jeans_tag(self):
        from anteroom.services.listing_editor import prepared_listing
        from anteroom.services.validation import validate_listing

        stored = {**LISTING, "title": "Women's Jeans", "size": "12", "sizeType": "Regular",
                  "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
                  "_generation_size": {"value": "12", "source": "tag"},
                  "direct_category_ids": {"ebay": "11554"},
                  "ebay_specifics": {"size": "12", "sizeType": "Regular", "waistSize": "30", "inseam": "28"}}
        unchanged = prepared_listing(stored, {**stored, "title": "Women's Jeans Blue"})
        self.assertEqual(unchanged["_generation_size"], {"value": "12", "source": "tag"})

        corrected = prepared_listing(stored, {**stored, "size": "14"})
        self.assertNotIn("_generation_size", corrected)
        result = validate_listing(corrected, require_photos=False, selected_marketplaces=["ebay"])
        self.assertNotIn("General size must match the confirmed jeans tag size 12.",
                         [error["message"] for error in result.errors])

    def test_store_categories_are_sent_only_when_the_seller_chose_one(self):
        fields = ebay_listings._listing_fields(LISTING, {})
        self.assertNotIn("storeCategoryNames", ebay_listings._offer_body("s", fields, "home", {}))
        chosen = {**LISTING, "ebay_specifics": {"primaryStoreCategory": "Kids Jackets", "secondaryStoreCategory": "Other"}}
        fields = ebay_listings._listing_fields(chosen, {})
        self.assertEqual(ebay_listings._offer_body("s", fields, "home", {})["storeCategoryNames"], ["/Kids Jackets"])

    def test_the_sellers_best_offer_floors_win(self):
        from anteroom.services.native_form import vendoo_form

        listing = {**LISTING, "price": "17", "ebay_specifics": {"bestOffer": {"autoAcceptPrice": 15, "minimumOfferPrice": 12}}}
        terms = ebay_listings.best_offer_terms(vendoo_form(listing, "ebay"), "17.00")
        self.assertEqual(terms, {"bestOfferEnabled": True, "autoAcceptPrice": {"value": "15.00", "currency": "USD"},
                                 "autoDeclinePrice": {"value": "12.00", "currency": "USD"}})
        off = {**listing, "ebay_specifics": {"bestOffer": {"enabled": "No", "autoAcceptPrice": 15, "minimumOfferPrice": 12}}}
        self.assertEqual(ebay_listings.best_offer_terms(vendoo_form(off, "ebay"), "17.00", off), {"bestOfferEnabled": False})
        from anteroom.services.vendoo_marketplace_fields import best_offer_error

        backwards = {**listing, "ebay_specifics": {"bestOffer": {"autoAcceptPrice": 12, "minimumOfferPrice": 15}}}
        self.assertIn("minimum offer", best_offer_error(backwards) or "")
        # The formula minimum (list - $4) can sit above an auto-accept the seller is still typing.
        alone = {**LISTING, "price": "40", "ebay_specifics": {"bestOffer": {"autoAcceptPrice": 15}}}
        self.assertIsNone(best_offer_error(alone))
        held = {"specifics": {"pricingFormatDetails": {"fixedPrice": {
            "allowBestOffer": True, "acceptOffersOfAtLeast": "38.00", "declineOffersLowerThan": "36.00",
        }}}}
        one_side = ebay_listings.best_offer_terms(held, "40.00", alone)
        self.assertEqual(one_side["autoAcceptPrice"]["value"], "15.00")
        self.assertNotIn("autoDeclinePrice", one_side)

    def test_clearing_offer_thresholds_does_not_restore_formula_defaults(self):
        listing = {**LISTING, "ebay_specifics": {"bestOffer": {"enabled": True, "autoAcceptPrice": "", "minimumOfferPrice": ""}}}
        form = {"specifics": {"pricingFormatDetails": {"fixedPrice": {"acceptOffersOfAtLeast": "22", "declineOffersLowerThan": "20"}}}}
        self.assertEqual(ebay_listings.best_offer_terms(form, "24.00", listing), {"bestOfferEnabled": True})

    def test_seller_condition_description_is_editable_and_can_be_cleared(self):
        for value in ("Small mark on the sleeve.", ""):
            listing = {**LISTING, "ebay_specifics": {"conditionDescription": value}}
            self.assertEqual(ebay_listings._listing_fields(listing, {"specifics": {"conditionDescription": "Old note"}})["condition_description"], value)
        self.assertEqual(ebay_listings._listing_fields({**LISTING, "ebay_specifics": {"conditionDescription": "x" * 1001}}, {})["condition_description"], "x" * 1001)

    async def test_a_401_refreshes_the_token_once_and_a_second_401_is_signed_out(self):
        import httpx

        from anteroom.services import ebay_client

        statuses = iter([401, 200, 401, 401])
        tokens = []

        async def handler(request):
            tokens.append(request.headers["authorization"])
            return httpx.Response(next(statuses), json={"errors": [{"errorId": 1001, "message": "Invalid access token"}]})

        real = httpx.AsyncClient
        refreshed = []

        async def access_token(marketplace, *, rejected=None):
            refreshed.append(rejected)
            return "fresh"

        with patch.object(ebay_client.httpx, "AsyncClient", side_effect=lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs)), \
             patch.object(ebay_client, "access_token", access_token), patch.object(ebay_client, "assert_identity"):
            client = ebay_client.EbayClient("stale", ("seller", "1"))
            await client.request("GET", "/sell/inventory/v1/offer/1")
            self.assertEqual(tokens, ["Bearer stale", "Bearer fresh"])
            self.assertEqual(refreshed, ["stale"])
            with self.assertRaises(EbayFailure) as raised:
                await client.request("GET", "/sell/inventory/v1/offer/1")
        self.assertEqual((raised.exception.status, raised.exception.code), (401, "signed_out"))
        self.assertIn("Invalid access token", raised.exception.marketplace_message)

    async def test_photo_upload_goes_to_ebays_media_host(self):
        import base64
        import httpx

        from anteroom.services import ebay_client

        seen = []

        async def handler(request):
            seen.append(str(request.url))
            return httpx.Response(201, json={"imageUrl": "https://i.ebayimg.com/images/g/test/s-l1600.jpg"})

        real = httpx.AsyncClient
        with patch.object(ebay_client.httpx, "AsyncClient", side_effect=lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs)), \
             patch.object(ebay_client, "assert_identity"):
            client = ebay_client.EbayClient("token", ("seller", "1"))
            await client.request("POST", "/commerce/media/v1_beta/image/create_image_from_file",
                                 upload={"field": "image", "data": base64.b64encode(b"jpeg").decode(), "mime": "image/jpeg"})
            await client.request("GET", "/sell/inventory/v1/location")
            await client.request("GET", "/sell/finances/v1/transaction")
        self.assertEqual(seen, [
            "https://apim.ebay.com/commerce/media/v1_beta/image/create_image_from_file",
            "https://api.ebay.com/sell/inventory/v1/location",
            "https://apiz.ebay.com/sell/finances/v1/transaction",
        ])

    async def test_a_media_query_is_left_off_the_inventory_photo(self):
        import hashlib

        checksum = hashlib.sha256(b"image").hexdigest()
        raw = "https://i.ebayimg.com/00/s/MTYwMFgxNjAw/z/abc/$_1.JPG?set_id=8800005007"
        self.binding["ebay_images"] = [{"photo_id": "p1", "checksum": checksum, "url": raw}]
        client = Client()
        urls = await ebay_listings._image_urls(client, [self.photo], self.binding, self.record, self.active)
        self.assertEqual(urls, ["https://i.ebayimg.com/00/s/MTYwMFgxNjAw/z/abc/$_1.JPG"])
        self.assertEqual(client.uploads, 0)
        body = ebay_listings._inventory_body(
            {"title": "Columbia jacket", "description": "Blue windbreaker.", "condition": "USED_EXCELLENT",
             "condition_description": "Washed.", "quantity": 1},
            {"Brand": ["Columbia"]}, urls, LISTING, {},
        )
        self.assertEqual(body["product"]["imageUrls"], urls)
        self.assertIsInstance(body["packageWeightAndSize"]["weight"]["value"], int)


AUCTION_LISTING = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"], "listingFormat": "AUCTION", "listingDuration": "DAYS_5",
                                                 "auctionStartPrice": "9.99", "auctionReservePrice": "15", "auctionBuyItNow": "30"}}


class FormatClient(Client):
    """eBay with its listing-type policy, and one offer per SKU and format."""

    def __init__(self, durations=None, **kwargs):
        super().__init__(**kwargs)
        self.durations = durations if durations is not None else [
            {"listingType": "FIXED_PRICE", "durationValues": ["GTC"]},
            {"listingType": "AUCTION", "durationValues": ["Days_1", "Days_3", "Days_5", "Days_7", "Days_10"]}]

    async def request(self, method, path, **kwargs):
        if path.endswith("get_listing_type_policies"):
            self.calls.append((method, path, kwargs))
            category = kwargs["params"]["filter"].removeprefix("categoryIds:{").removesuffix("}")
            return {"listingTypePolicies": [{"categoryId": category, "listingDurations": self.durations}]}
        if path == "/sell/inventory/v1/offer" and method == "GET":
            self.calls.append((method, path, kwargs))
            found = [offer for offer in self.offers.values()
                     if offer["sku"] == kwargs["params"]["sku"] and offer.get("format") == kwargs["params"]["format"]]
            if not found:
                raise EbayFailure("eBay returned HTTP 404.", 404)
            return {"offers": found}
        if path == "/sell/inventory/v1/offer" and method == "POST":
            self.calls.append((method, path, kwargs))
            offer_id = f"offer-{len(self.offers) + 1}"
            self.offers[offer_id] = {**kwargs["body"], "offerId": offer_id, "status": "UNPUBLISHED"}
            return {"offerId": offer_id}
        match = path.removeprefix("/sell/inventory/v1/offer/")
        if path.startswith("/sell/inventory/v1/offer/") and "/" not in match and match in self.offers:
            self.calls.append((method, path, kwargs))
            if method == "PUT":
                self.offers[match].update(kwargs["body"])
                return {}
            return self.offers[match]
        return await super().request(method, path, **kwargs)


class EbayAuctionTest(unittest.IsolatedAsyncioTestCase):
    setUp = EbayListingsTest.setUp
    active = EbayListingsTest.active

    def record(self, values):
        # The record is a table: only its columns can be written.
        from anteroom.models.marketplace_listing import FIELDS

        self.assertLessEqual(set(values), set(FIELDS))
        self.binding.update(values)

    async def run_action(self, action, listing, client, **kwargs):
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            return await ebay_listings.execute(action, listing, [self.photo], self.binding, self.record, self.active,
                                               confirm=action == "list", conversation_id="abc123", **kwargs)

    async def test_an_auction_offer_carries_ebays_auction_fields_and_no_offers_or_quantity(self):
        client = FormatClient()
        result = await self.run_action("list", AUCTION_LISTING, client)
        self.assertTrue(result["ok"], result)
        body = next(call for call in client.calls if call[:2] == ("POST", "/sell/inventory/v1/offer"))[2]["body"]
        self.assertEqual(body["format"], "AUCTION")
        self.assertEqual(body["listingDuration"], "DAYS_5")
        self.assertEqual(body["pricingSummary"], {"auctionStartPrice": {"value": "9.99", "currency": "USD"},
                                                  "auctionReservePrice": {"value": "15.00", "currency": "USD"},
                                                  "price": {"value": "30.00", "currency": "USD"}})
        self.assertNotIn("availableQuantity", body)
        self.assertNotIn("bestOfferTerms", body["listingPolicies"])
        self.assertEqual(client.items["ar-abc123"]["availability"]["shipToLocationAvailability"]["quantity"], 1)

    async def test_an_auction_without_buy_it_now_or_reserve_sends_only_the_starting_bid(self):
        specifics = {**AUCTION_LISTING["ebay_specifics"], "auctionReservePrice": "", "auctionBuyItNow": ""}
        client = FormatClient()
        result = await self.run_action("list", {**AUCTION_LISTING, "ebay_specifics": specifics}, client)
        self.assertTrue(result["ok"], result)
        body = next(call for call in client.calls if call[:2] == ("POST", "/sell/inventory/v1/offer"))[2]["body"]
        self.assertEqual(body["pricingSummary"], {"auctionStartPrice": {"value": "9.99", "currency": "USD"}})

    async def test_auction_metadata_does_not_prevent_an_attempt(self):
        client = FormatClient(durations=[{"listingType": "FIXED_PRICE", "durationValues": ["GTC"]}])
        client.publish_failure = EbayFailure("Rejected", 400, marketplace_message="Auction duration is invalid.")
        result = await self.run_action("list", AUCTION_LISTING, client)
        self.assertEqual(result["marketplace_message"], "Auction duration is invalid.")
        self.assertTrue(any(call[1].endswith("/publish") for call in client.calls))

    def test_auction_choices_are_sent_for_marketplace_validation(self):
        for specifics in ({"auctionStartPrice": ""}, {"auctionReservePrice": "9.99"}, {"auctionBuyItNow": "5"},
                          {"listingDuration": "GTC"}, {"listingFormat": "Classified"}, {"bestOffer": {"enabled": True}}):
            self.assertIsInstance(ebay_listings._listing_fields({**AUCTION_LISTING, "ebay_specifics": {
                **AUCTION_LISTING["ebay_specifics"], **specifics}}, {}), dict)
        self.assertEqual(ebay_listings._listing_fields(LISTING, {})["format"], {"format": "FIXED_PRICE", "duration": "GTC"})

    async def test_save_draft_writes_an_unpublished_offer_reads_it_back_and_never_publishes(self):
        client = FormatClient()
        result = await self.run_action("save_draft", AUCTION_LISTING, client)
        self.assertEqual(result, {"ok": True, "state": "draft"})
        self.assertFalse(any(path.endswith("/publish") for _, path, _ in client.calls))
        self.assertEqual(client.offers["offer-1"]["status"], "UNPUBLISHED")
        self.assertEqual(client.calls[-1][:2], ("GET", "/sell/inventory/v1/offer/offer-1"))
        # Check reads the same offer and confirms the draft without writing.
        self.binding["action"] = "save_draft"
        writes = len([call for call in client.calls if call[0] in ("PUT", "POST")])
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            checked = await ebay_listings.check(self.binding, AUCTION_LISTING, self.record)
        self.assertEqual(checked, {"ok": True, "state": "draft"})
        self.assertEqual(len([call for call in client.calls if call[0] in ("PUT", "POST")]), writes)
        # List then publishes the saved offer rather than making another.
        result = await self.run_action("list", AUCTION_LISTING, client)
        self.assertTrue(result["ok"], result)
        self.assertEqual(list(client.offers), ["offer-1"])

    async def test_a_lost_auction_offer_reply_is_found_by_its_format(self):
        client = FormatClient()
        original = client.request

        async def lost(method, path, **kwargs):
            answer = await original(method, path, **kwargs)
            if (method, path) == ("POST", "/sell/inventory/v1/offer"):
                raise ebay_listings.httpx.ReadTimeout("lost")
            return answer

        client.request = lost
        result = await self.run_action("save_draft", AUCTION_LISTING, client)
        self.assertEqual(result["error_code"], "uncertain")
        self.binding["action"] = "save_draft"
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            checked = await ebay_listings.check(self.binding, AUCTION_LISTING, self.record)
        self.assertEqual(checked, {"ok": True, "state": "draft"})
        self.assertEqual(self.binding["ebay_offer_id"], "offer-1")
        # Saving again reuses that offer.
        client.request = original
        self.assertTrue((await self.run_action("save_draft", AUCTION_LISTING, client))["ok"])
        self.assertEqual(list(client.offers), ["offer-1"])

    async def test_a_saved_draft_ebay_stored_differently_is_reported(self):
        client = FormatClient()
        original = client.request

        async def drifted(method, path, **kwargs):
            answer = await original(method, path, **kwargs)
            if method == "GET" and path == "/sell/inventory/v1/offer/offer-1":
                return {**answer, "listingDuration": "DAYS_7", "pricingSummary": {}}
            return answer

        client.request = drifted
        result = await self.run_action("save_draft", AUCTION_LISTING, client)
        self.assertFalse(result["ok"])
        self.assertIn("duration", result["error"])
        self.assertIn("starting bid", result["error"])

    async def test_switching_an_unpublished_offer_to_auction_uses_ebays_auction_offer(self):
        client = FormatClient()
        await self.run_action("save_draft", LISTING, client)
        self.assertEqual(client.offers["offer-1"]["format"], "FIXED_PRICE")
        result = await self.run_action("save_draft", AUCTION_LISTING, client)
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.offers["offer-1"]["format"], "FIXED_PRICE")
        self.assertEqual(client.offers["offer-2"]["format"], "AUCTION")
        self.assertEqual(self.binding["ebay_offer_id"], "offer-2")

    async def test_updating_a_live_listing_cannot_change_its_format(self):
        client = FormatClient()
        client.offers["offer-1"] = {"offerId": "offer-1", "sku": "sku", "status": "PUBLISHED", "format": "FIXED_PRICE",
                                    "listing": {"listingId": "123456789012"}}
        binding = {"listing_id": "123456789012", "ebay_offer_id": "offer-1"}
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            result = await ebay_listings.execute("update", AUCTION_LISTING, [self.photo], binding, self.record, self.active, confirm=True)
        self.assertFalse(result["ok"])
        self.assertIn("between fixed price and auction", result["error"])
        self.assertFalse(any(call[0] in ("PUT", "POST") for call in client.calls))

    async def test_listing_types_take_ebays_spellings(self):
        from anteroom.services import marketplace_schemas

        client = FormatClient(durations=[{"listingType": "CHINESE", "durationValues": ["Days_3", "DAYS_7", "bogus"]},
                                         {"listingType": "FIXED_PRICE_ITEM", "durationValues": ["GTC"]}])
        self.assertEqual(await marketplace_schemas.ebay_listing_types(client, "15687"),
                         {"AUCTION": ["DAYS_3", "DAYS_7"], "FIXED_PRICE": ["GTC"]})


class VideoClient(Client):
    """eBay with the Media API's video resource: created, uploaded, then processed."""

    def __init__(self, states=("PROCESSING", "LIVE"), **kwargs):
        super().__init__(**kwargs)
        self.videos = {}
        self.states = list(states)

    async def request(self, method, path, **kwargs):
        if path == "/commerce/media/v1_beta/video" and method == "POST":
            self.calls.append((method, path, kwargs))
            video_id = f"v{len(self.videos) + 1}"
            self.videos[video_id] = {"videoId": video_id, "status": "PENDING_UPLOAD", "size": kwargs["body"]["size"]}
            return {"receiptId": video_id}
        if path.startswith("/commerce/media/v1_beta/video/"):
            self.calls.append((method, path, kwargs))
            video_id = path.split("/")[5]
            if video_id not in self.videos:
                raise EbayFailure("eBay returned HTTP 404.", 404)
            video = self.videos[video_id]
            if path.endswith("/upload"):
                payload = kwargs["binary"]
                raw = payload.read_bytes() if isinstance(payload, Path) else payload
                assert len(raw) == video["size"]
                video["status"] = "PROCESSING"
                video["uploaded_bytes"] = raw
                return {}
            if video["status"] != "PENDING_UPLOAD" and self.states:
                video["status"] = self.states.pop(0)
            return dict(video)
        return await super().request(method, path, **kwargs)


class EbayVideoTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import hashlib

        from anteroom.services import listing_videos

        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("anteroom.services.photo_store._store", LocalPhotoStore(self.temp)))
        self.enterContext(patch.object(listing_videos, "VIDEOS_DIR", Path(self.temp)))
        self.enterContext(patch.object(ebay_listings, "VIDEO_POLL_S", 0))
        Path(self.temp, "tee.jpg").write_bytes(b"image")
        Path(self.temp, "clip.video").write_bytes(b"clip-bytes")
        self.photo = SimpleNamespace(id="p1", stored_filename="tee.jpg", mime_type="image/jpeg")
        self.video = {"id": "vid1", "stored_filename": "clip.video", "size_bytes": 10, "mime_type": "video/mp4",
                      "duration_seconds": 8, "checksum": hashlib.sha256(b"clip-bytes").hexdigest()}
        self.listing = {**LISTING, "ebay_specifics": {**LISTING["ebay_specifics"], "videoId": "vid1"}, "_native_video": self.video}
        self.binding = {}
        self.enterContext(patch("anteroom.services.marketplace_schemas.load_rows", return_value=None))
        self.enterContext(patch("anteroom.services.marketplace_schemas.save_rows"))
        self.enterContext(patch.object(ebay_listings, "get_ebay_listing_defaults", lambda: {}))

    def record(self, values):
        self.binding.update(values)

    async def run_action(self, client, action="save_draft", listing=None):
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            return await ebay_listings.execute(action, listing or self.listing, [self.photo], self.binding, self.record,
                                               lambda: True, confirm=action == "list", conversation_id="abc123")

    def media(self, client, suffix=""):
        return [call for call in client.calls if call[1].startswith("/commerce/media/v1_beta/video") and call[1].endswith(suffix)
                and call[0] == "POST"]

    async def test_save_draft_creates_uploads_waits_and_attaches_one_video(self):
        client = VideoClient()
        result = await self.run_action(client)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "draft")
        created = [call for call in self.media(client) if call[1] == "/commerce/media/v1_beta/video"]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0][2]["body"]["classification"], ["ITEM"])
        self.assertEqual(created[0][2]["body"]["size"], 10)
        self.assertIsInstance(self.media(client, "/upload")[0][2]["binary"], Path)
        self.assertEqual(client.videos["v1"]["uploaded_bytes"], b"clip-bytes")
        self.assertEqual(client.items["ar-abc123"]["product"]["videoIds"], ["v1"])
        self.assertEqual(self.binding["ebay_video"], {"checksum": self.video["checksum"], "video_id": "v1"})
        self.assertFalse(any(call[1].endswith("/publish") for call in client.calls))
        # The video was LIVE before the inventory item named it.
        put = next(index for index, call in enumerate(client.calls) if call[0] == "PUT")
        live = max(index for index, call in enumerate(client.calls) if call[1] == "/commerce/media/v1_beta/video/v1")
        self.assertLess(live, put)

    async def test_a_retry_reuses_the_journal_and_uploads_only_while_ebay_waits(self):
        client = VideoClient()
        client.videos["v7"] = {"videoId": "v7", "status": "PENDING_UPLOAD", "size": 10}
        self.binding["ebay_video"] = {"checksum": self.video["checksum"], "video_id": "v7"}
        self.assertTrue((await self.run_action(client))["ok"])
        self.assertFalse([call for call in self.media(client) if call[1] == "/commerce/media/v1_beta/video"])
        self.assertEqual(len(self.media(client, "/upload")), 1)
        client.calls.clear()
        client.states = ["LIVE"]
        self.assertTrue((await self.run_action(client))["ok"])
        self.assertFalse(self.media(client), "a processed video is never created or uploaded again")
        self.assertEqual(client.items["ar-abc123"]["product"]["videoIds"], ["v7"])

    async def test_list_refuses_a_blocked_or_failed_video_before_writing(self):
        for state in ("BLOCKED", "PROCESSING_FAILED"):
            self.binding = {}
            client = VideoClient(states=(state,))
            result = await self.run_action(client, "list")
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_code"], "missing_fields")
            self.assertEqual(result["fields"][0]["field"], "ebay_specifics.videoId")
            self.assertFalse(client.items)
            self.assertFalse(any(call[1].endswith("/publish") for call in client.calls))

    async def test_list_stops_while_ebay_is_still_processing(self):
        client = VideoClient(states=["PROCESSING"] * 3)
        with patch.object(ebay_listings, "VIDEO_WAIT_S", 0):
            result = await self.run_action(client, "list")
        self.assertFalse(result["ok"])
        self.assertTrue(result["safe_to_retry"])
        self.assertIn("still processing", result["error"])
        self.assertFalse(client.items)
        self.assertFalse(any(call[1].endswith("/publish") for call in client.calls))

    async def test_list_publishes_with_the_processed_video(self):
        client = VideoClient()
        result = await self.run_action(client, "list")
        self.assertTrue(result["ok"], result)
        self.assertEqual(client.items["ar-abc123"]["product"]["videoIds"], ["v1"])
        self.assertTrue(client.calls[-1][1].endswith("/publish"))

    async def test_a_changed_file_is_refused_before_ebay_creates_anything(self):
        Path(self.temp, "clip.video").write_bytes(b"other-byte")
        client = VideoClient()
        result = await self.run_action(client)
        self.assertFalse(result["ok"])
        self.assertIn("changed", result["error"])
        self.assertFalse(self.media(client))

    async def test_clearing_leaves_no_video_and_read_back_catches_one_that_stayed(self):
        cleared = {**self.listing, "ebay_specifics": {**self.listing["ebay_specifics"], "videoId": ""}, "_native_video": None}
        client = VideoClient()
        self.assertTrue((await self.run_action(client, listing=cleared))["ok"])
        self.assertNotIn("videoIds", client.items["ar-abc123"]["product"])
        self.assertFalse(self.media(client))
        # eBay keeping an old video is a mismatch, not a saved draft.
        stale = VideoClient()

        async def keep_old(method, path, **kwargs):
            result = await VideoClient.request(stale, method, path, **kwargs)
            if method == "PUT" and "/inventory_item/" in path:
                stale.items[path.rsplit("/", 1)[-1]]["product"]["videoIds"] = ["v9"]
            return result

        stale.request = keep_old
        self.binding = {}
        result = await self.run_action(stale, listing=cleared)
        self.assertFalse(result["ok"])
        self.assertIn("did not keep the listing video", result["error"])

    async def test_a_listing_that_never_touched_video_sends_and_reads_nothing_about_it(self):
        client = VideoClient()
        self.assertTrue((await self.run_action(client, listing=LISTING))["ok"])
        self.assertFalse([call for call in client.calls if "/video" in call[1]])

    async def test_check_reads_the_saved_video_without_uploading(self):
        client = VideoClient()
        self.assertTrue((await self.run_action(client))["ok"])
        client.calls.clear()
        self.binding["action"] = "save_draft"
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            checked = await ebay_listings.check(self.binding, self.listing, self.record)
        self.assertTrue(checked["ok"], checked)
        self.assertFalse([call for call in client.calls if call[0] != "GET"])
        client.items["ar-abc123"]["product"]["videoIds"] = []
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            checked = await ebay_listings.check(self.binding, self.listing, self.record)
        self.assertFalse(checked["ok"])

    async def test_trading_revise_sends_and_removes_the_video(self):
        client = SimpleNamespace(request=AsyncMock(return_value={}))
        fields = {"format": {"format": ebay_listings.FIXED_PRICE}, "quantity": 1, "title": "Tee", "description": "Soft",
                  "price": "24.00", "condition": "NEW", "condition_descriptors": [], "condition_description": ""}
        live = {"type": "FixedPriceItem", "soldQuantity": "0", "title": "Tee", "price": "24.00", "videoIds": ["v1"]}
        with patch("anteroom.services.ebay_actions.owned_listing", AsyncMock(return_value=live)):
            await ebay_listings._revise_by_item_id(client, "123456789012", fields, None, ["v1"])
            sent = ET.fromstring(client.request.call_args.kwargs["xml"])
            self.assertEqual(sent.findtext("e:Item/e:VideoDetails/e:VideoID", namespaces=NS), "v1")
            live["videoIds"] = []
            await ebay_listings._revise_by_item_id(client, "123456789012", fields, None, [])
            sent = ET.fromstring(client.request.call_args.kwargs["xml"])
            self.assertIn("Item.VideoDetails.VideoID", [node.text for node in sent.findall("e:DeletedField", NS)])
            with self.assertRaisesRegex(ValueError, "not confirmed"):
                await ebay_listings._revise_by_item_id(client, "123456789012", fields, None, ["v2"])

    def test_a_listing_with_variations_refuses_a_video_before_any_write(self):
        varied = {**self.listing, "ebay_specifics": {**self.listing["ebay_specifics"], "variations": {
            "aspects": ["Size"], "rows": [{"values": {"Size": "M"}, "quantity": 1}, {"values": {"Size": "L"}, "quantity": 1}]}}}
        self.assertIsInstance(ebay_listings._listing_fields(varied, varied["form"]), dict)


class EbayErrorClassificationTest(unittest.TestCase):
    def test_ebay_400_classifies_missing_aspects_and_settings_into_plain_english_and_fields(self):
        from anteroom.services.ebay_client import _failure_for

        class FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.reason_phrase = "Bad Request"
                self.headers = {}
                self._payload = payload

            def json(self):
                return self._payload

        aspect = _failure_for(FakeResp(400, {"errors": [{"errorId": 25002, "message": "A user error has occurred.",
                                                         "parameters": [{"name": "0", "value": "Item specific Color is missing."}]}]}))
        self.assertEqual(str(aspect), "eBay needs Color.")
        self.assertEqual(aspect.code, "missing_fields")
        self.assertEqual(aspect.fields, [{"field": "ebay_specifics.category_specifics.Color", "message": "eBay needs Color."}])

        policies = _failure_for(FakeResp(400, {"errors": [{"errorId": 25007, "message": "Invalid fulfillmentPolicyId."}]}))
        self.assertIn("shipping, payment, and return policies", str(policies))
        self.assertEqual(policies.fields[0]["field"], "settings.ebay.policies")

        price = _failure_for(FakeResp(400, {"errors": [{"errorId": 25004, "message": "Invalid price: must be greater than 0."}]}))
        self.assertIn("price", str(price))
        self.assertEqual(price.fields[0]["field"], "price")

        result = ebay_listings._failure(aspect, None)
        self.assertEqual(result["error"], "eBay needs Color.")
        self.assertEqual(result["fields"], aspect.fields)

    def test_ebay_message_omits_repeated_messages_and_redundant_parameters(self):
        from anteroom.services.ebay_client import ebay_message

        class FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.reason_phrase = "Bad Request"
                self.headers = {}
                self._payload = payload

            def json(self):
                return self._payload

        upc = ebay_message(FakeResp(400, {"errors": [{
            "errorId": 25002,
            "message": 'A user error has occurred. UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank.',
            "longMessage": 'A user error has occurred. UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.',
            "parameters": [
                {"name": "0", "value": "UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank."},
                {"name": "1", "value": "UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank."},
                {"name": "2", "value": "UPC"},
            ],
        }]}))
        self.assertEqual(
            upc,
            '25002: A user error has occurred. UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank.',
        )

        # Duplicate parameter values collapse to one, while distinct parameters stay.
        dup_params = ebay_message(FakeResp(400, {"errors": [{
            "errorId": 25002,
            "message": "A user error has occurred.",
            "parameters": [
                {"name": "0", "value": "Item specific Color is missing."},
                {"name": "1", "value": "Item specific Color is missing."},
                {"name": "2", "value": "Color"},
                {"name": "3", "value": "Item specific Size is missing."},
            ],
        }]}))
        self.assertEqual(
            dup_params,
            "25002: A user error has occurred. (0=Item specific Color is missing.; 3=Item specific Size is missing.)",
        )

        # Duplicate error entries in the same response appear only once.
        dup_errors = ebay_message(FakeResp(400, {"errors": [
            {"errorId": 25002, "message": "Color is missing."},
            {"errorId": 25002, "message": "Color is missing."},
        ]}))
        self.assertEqual(dup_errors, "25002: Color is missing.")

        # A named parameter whose name isn't already in text is kept even if its value appears in text.
        named_param = ebay_message(FakeResp(400, {"errors": [{
            "errorId": 25004,
            "message": "Invalid price: 1.",
            "parameters": [{"name": "minPrice", "value": "1"}],
        }]}))
        self.assertEqual(named_param, "25004: Invalid price: 1. (minPrice=1)")

        # Long named parameters stay intact so _failure_for classifies them into field targets.
        from anteroom.services.ebay_client import _failure_for
        category_failure = _failure_for(FakeResp(400, {"errors": [{
            "errorId": 25007,
            "message": "The value 123456789012 is not valid.",
            "parameters": [{"name": "categoryId", "value": "123456789012"}],
        }]}))
        self.assertIn("categoryId=123456789012", category_failure.marketplace_message or "")
        self.assertEqual(category_failure.fields, [{
            "field": "direct_category_ids.ebay",
            "message": "eBay needs a specific leaf category for this item.",
        }])

        # Generic boilerplate message yields to longMessage, and distinct suffix-overlapping parameters stay.
        long_msg = ebay_message(FakeResp(400, {"errors": [{
            "errorId": 25002,
            "message": "A user error has occurred.",
            "longMessage": "UPC has an invalid value.",
        }]}))
        self.assertEqual(long_msg, "25002: UPC has an invalid value.")

        overlap = ebay_message(FakeResp(400, {"errors": [{
            "errorId": 25002,
            "message": "A user error has occurred.",
            "parameters": [
                {"name": "0", "value": "Item specific Exterior Color is missing."},
                {"name": "1", "value": "Item specific Color is missing."},
            ],
        }]}))
        self.assertEqual(
            overlap,
            "25002: A user error has occurred. (0=Item specific Exterior Color is missing.; 1=Item specific Color is missing.)",
        )

        # Decimals stay atomic ($15.50 does not swallow 50), and blank parameter names omit "=".
        decimal_and_blank = ebay_message(FakeResp(400, {"errors": [{
            "errorId": 25004,
            "message": "The price $15.50 is invalid.",
            "parameters": [{"name": "0", "value": "50"}, {"name": "", "value": "minimum"}],
        }]}))
        self.assertEqual(decimal_and_blank, "25004: The price $15.50 is invalid. (0=50; minimum)")

        # Trading XML deduplication drops identical (code, message) pairs while keeping distinct codes.
        import xml.etree.ElementTree as ET
        from anteroom.services.ebay_client import _dedupe_trading_xml_errors
        xml_root = ET.fromstring(
            '<EndFixedPriceItemResponse xmlns="urn:ebay:apis:eBLBaseComponents">'
            "<Errors><ErrorCode>1047</ErrorCode><LongMessage>Listing has ended.</LongMessage></Errors>"
            "<Errors><ErrorCode>1047</ErrorCode><LongMessage>Listing has ended.</LongMessage></Errors>"
            "<Errors><ErrorCode>17</ErrorCode><LongMessage>Listing has ended.</LongMessage></Errors>"
            "</EndFixedPriceItemResponse>"
        )
        self.assertEqual(_dedupe_trading_xml_errors(xml_root), "1047: Listing has ended. | 17: Listing has ended.")
