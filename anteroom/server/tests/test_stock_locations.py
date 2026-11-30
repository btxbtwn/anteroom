"""An item's stock location decides its ship-from; a default is never substituted for it."""
from __future__ import annotations

import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.stock_location import StockLocation
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import direct_preflight, ebay_listings, stock_locations
from anteroom.services.photo_store import LocalPhotoStore
from tests.test_ebay_listings import LISTING, Client

CITY_A = {"id": "loc-a", "name": "City A", "postal_code": "71101"}


def _location(key: str, postal: str) -> dict:
    return {"merchantLocationKey": key, "name": key, "merchantLocationStatus": "ENABLED",
            "location": {"address": {"postalCode": postal, "country": "US"}}}


class _Locations(unittest.TestCase):
    def setUp(self):
        self.db = SessionLocal()
        self.made: list[str] = []

    def tearDown(self):
        # The database is shared: a second location left behind would ask every later List where its item is.
        for location_id in self.made:
            row = self.db.get(StockLocation, location_id)
            if row is not None:
                stock_locations.delete_location(self.db, row)
        self.db.close()

    def location(self, name: str, postal: str) -> StockLocation:
        row = stock_locations.create_location(self.db, f"{name} {uuid.uuid4().hex[:6]}", postal)
        self.made.append(row.id)
        return row


class StockLocationRulesTest(_Locations):
    def test_a_location_needs_a_name_and_a_five_digit_zip(self):
        for name, postal in (("", "71101"), ("City A", "7110"), ("City A", "abcde"), ("x" * 81, "71101")):
            with self.assertRaises(stock_locations.StockLocationError):
                stock_locations.create_location(self.db, name, postal)

    def test_two_locations_cannot_share_a_name(self):
        first = self.location("Shop", "71101")
        with self.assertRaises(stock_locations.StockLocationError):
            stock_locations.create_location(self.db, first.name.upper(), "70112")

    def test_deleting_a_location_leaves_its_items_without_one(self):
        location = self.location("Shop", "71101")
        conv = ConversationRepo(self.db).create(title="Tee")
        stock_locations.assign_location(self.db, conv, location.id)
        self.db.commit()
        self.made.remove(location.id)
        stock_locations.delete_location(self.db, location)
        self.db.refresh(conv)
        self.assertIsNone(conv.stock_location_id)

    def test_an_unknown_location_is_refused(self):
        conv = ConversationRepo(self.db).create(title="Tee")
        with self.assertRaises(LookupError):
            stock_locations.assign_location(self.db, conv, "missing")


class ShipFromFollowsTheItemTest(_Locations):
    def snapshot(self, conv, marketplace: str) -> dict:
        with patch("anteroom.services.user_settings.get_ships_from_zip", return_value="70112"):
            return direct_preflight.prepare(self.db, conv, dict(LISTING), marketplace)

    def test_the_items_zip_replaces_the_saved_zip_on_every_form(self):
        city_a = self.location("City A", "71101")
        conv = ConversationRepo(self.db).create(title="Tee")
        stock_locations.assign_location(self.db, conv, city_a.id)
        self.db.commit()
        for marketplace in ("mercari", "depop"):
            snapshot = self.snapshot(conv, marketplace)
            self.assertEqual(snapshot["form"]["ships_from_zip"], "71101", marketplace)
        mercari = self.snapshot(conv, "mercari")
        self.assertEqual(mercari["mercari_specifics"]["shipsFrom"], "71101")
        self.assertEqual(mercari["zipCode"], "71101")

    def test_a_listings_own_zip_does_not_override_where_the_item_is(self):
        city_a = self.location("City A", "71101")
        conv = ConversationRepo(self.db).create(title="Tee")
        stock_locations.assign_location(self.db, conv, city_a.id)
        self.db.commit()
        listing = {**LISTING, "zipCode": "70112", "mercari_specifics": {"shipsFrom": "70112"}}
        with patch("anteroom.services.user_settings.get_ships_from_zip", return_value="70112"):
            snapshot = direct_preflight.prepare(self.db, conv, listing, "mercari")
        self.assertEqual((snapshot["zipCode"], snapshot["mercari_specifics"]["shipsFrom"]), ("71101", "71101"))
        self.assertEqual(listing["mercari_specifics"]["shipsFrom"], "70112")

    def test_an_account_address_marketplace_is_told_the_item_is_elsewhere_without_being_stopped(self):
        city_a = self.location("City A", "71101")
        conv = ConversationRepo(self.db).create(title="Tee")
        stock_locations.assign_location(self.db, conv, city_a.id)
        self.db.commit()
        with patch("anteroom.services.user_settings.get_ships_from_zip", return_value="70112"):
            for marketplace in ("poshmark", "etsy"):
                found = [gap for gap in direct_preflight.gaps(self.snapshot(conv, marketplace), marketplace)
                         if gap["field"] == "stock_location"]
                self.assertEqual([gap["blocking"] for gap in found], [False], marketplace)
                self.assertIn("71101", found[0]["message"])
            self.assertFalse([gap for gap in direct_preflight.gaps(self.snapshot(conv, "mercari"), "mercari")
                              if gap["field"] == "stock_location"])
        with patch("anteroom.services.user_settings.get_ships_from_zip", return_value="71101"):
            self.assertFalse([gap for gap in direct_preflight.gaps(self.snapshot(conv, "poshmark"), "poshmark")
                              if gap["field"] == "stock_location"])

    def test_one_location_and_no_choice_lists_from_the_saved_zip_as_before(self):
        self.location("Only", "71101")
        conv = ConversationRepo(self.db).create(title="Tee")
        snapshot = self.snapshot(conv, "mercari")
        self.assertEqual(snapshot["form"]["ships_from_zip"], "70112")
        self.assertFalse(any(gap["field"] == "stock_location" for gap in direct_preflight.gaps(snapshot, "mercari")))

    def test_two_locations_and_no_choice_stops_every_marketplace(self):
        self.location("City A", "71101")
        self.location("City B", "70112")
        conv = ConversationRepo(self.db).create(title="Tee")
        for marketplace in ("ebay", "etsy", "poshmark", "mercari", "depop"):
            found = direct_preflight.gaps(self.snapshot(conv, marketplace), marketplace)
            stop = [gap for gap in found if gap["field"] == "stock_location"]
            self.assertTrue(stop and stop[0]["blocking"], marketplace)
            self.assertIn("Choose where this item is stocked", stop[0]["message"])


class ReadinessAgreesWithListTest(_Locations):
    """The marketplace panel must not show Ready for an item List would refuse."""

    def item(self) -> str:
        from anteroom.services.listing_persistence import save_revision

        conv = ConversationRepo(self.db).create(title="Tee")
        save_revision(self.db, conv.id, dict(LISTING), "user_form")
        self.db.commit()
        return conv.id

    def test_two_locations_and_no_choice_is_not_ready_anywhere(self):
        from anteroom.services import native_marketplaces

        self.location("City A", "71101")
        self.location("City B", "70112")
        answer = native_marketplaces.preflight(self.item(), self.db)["marketplaces"]
        self.assertTrue(answer)
        for marketplace, result in answer.items():
            self.assertFalse(result["ready"], marketplace)
            self.assertTrue(any(gap["field"] == "stock_location" and gap["blocking"] for gap in result["gaps"]), marketplace)

    def test_the_account_address_note_reaches_the_panel(self):
        from anteroom.services import native_marketplaces

        city_a = self.location("City A", "71101")
        conv_id = self.item()
        stock_locations.assign_location(self.db, ConversationRepo(self.db).get(conv_id), city_a.id)
        self.db.commit()
        with patch("anteroom.services.user_settings.get_ships_from_zip", return_value="70112"):
            gaps = native_marketplaces.preflight(conv_id, self.db)["marketplaces"]["poshmark"]["gaps"]
        note = [gap for gap in gaps if gap["field"] == "stock_location"]
        self.assertEqual([gap["blocking"] for gap in note], [False])


class ScheduledPublishNeedsReviewAfterAMoveTest(_Locations):
    """A publish scheduled for one ship-from is not sent from another the seller never reviewed."""

    def scheduled(self, location: StockLocation):
        from datetime import UTC, datetime, timedelta

        from anteroom.models.listing import Listing
        from anteroom.services.listing_persistence import save_revision

        conv = ConversationRepo(self.db).create(title="Tee")
        save_revision(self.db, conv.id, dict(LISTING), "user_form")
        conv.stock_location_id = location.id
        listing = self.db.query(Listing).filter(Listing.conversation_id == conv.id).one()
        listing.scheduled_status = "scheduled"
        listing.scheduled_publish_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=2)
        self.db.commit()
        return conv, listing

    def still_scheduled(self, listing) -> bool:
        self.db.commit()
        self.db.refresh(listing)
        return listing.scheduled_status == "scheduled"

    def test_moving_the_item_unschedules_it(self):
        city_a, city_b = self.location("City A", "71101"), self.location("City B", "70112")
        conv, listing = self.scheduled(city_a)
        stock_locations.assign_location(self.db, conv, city_a.id)
        self.assertTrue(self.still_scheduled(listing))
        stock_locations.assign_location(self.db, conv, city_b.id)
        self.assertFalse(self.still_scheduled(listing))

    def test_changing_the_locations_zip_unschedules_its_items_but_a_rename_does_not(self):
        city_a = self.location("City A", "71101")
        _conv, listing = self.scheduled(city_a)
        stock_locations.update_location(self.db, city_a, city_a.name + " shop", "71101")
        self.assertTrue(self.still_scheduled(listing))
        stock_locations.update_location(self.db, city_a, city_a.name, "71105")
        self.assertFalse(self.still_scheduled(listing))

    def test_removing_the_location_unschedules_its_items(self):
        city_a = self.location("City A", "71101")
        _conv, listing = self.scheduled(city_a)
        self.made.remove(city_a.id)
        stock_locations.delete_location(self.db, city_a)
        self.assertFalse(self.still_scheduled(listing))


class EbayItemLocationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("anteroom.services.photo_store._store", LocalPhotoStore(self.temp)))
        Path(self.temp, "tee.jpg").write_bytes(b"image")
        self.photo = SimpleNamespace(id="p1", stored_filename="tee.jpg", mime_type="image/jpeg")
        self.binding: dict = {}
        self.enterContext(patch("anteroom.services.marketplace_schemas.load_rows", return_value=None))
        self.enterContext(patch("anteroom.services.marketplace_schemas.save_rows"))
        # The seller's saved default is City B; the item is in City A.
        self.defaults = {"merchant_location_key": "city-b"}
        self.enterContext(patch.object(ebay_listings, "get_ebay_listing_defaults", lambda: dict(self.defaults)))
        self.enterContext(patch.object(ebay_listings, "_ship_from_postal_code", return_value="70112"))
        self.listing = {**LISTING, "stock_location": dict(CITY_A)}

    def record(self, values):
        self.binding.update(values)

    def active(self):
        return True

    async def list(self, client, listing=None, action="list"):
        with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
            return await ebay_listings.execute(action, listing or self.listing, [self.photo], self.binding, self.record,
                                               self.active, confirm=True, conversation_id="abc123")

    async def test_the_account_location_at_the_items_zip_is_used_over_the_default(self):
        client = Client(locations=[_location("city-b", "70112"), _location("city-a", "71101")])
        result = await self.list(client)
        self.assertEqual(result["state"], "published", result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "city-a")

    async def test_a_location_is_made_at_the_items_zip_when_the_account_has_none(self):
        client = Client(locations=[_location("city-b", "70112")])
        result = await self.list(client)
        self.assertEqual(result["state"], "published", result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "zip-71101")
        created = [call for call in client.calls if call[0] == "POST" and call[1].startswith("/sell/inventory/v1/location/")]
        self.assertEqual(created[0][2]["body"]["location"]["address"], {"postalCode": "71101", "country": "US"})

    async def test_a_location_chosen_on_the_listing_in_another_city_stops_the_list(self):
        client = Client(locations=[_location("city-b", "70112"), _location("city-a", "71101")])
        listing = {**self.listing, "ebay_specifics": {**LISTING["ebay_specifics"], "merchantLocationKey": "city-b"}}
        result = await self.list(client, listing)
        self.assertFalse(result["ok"])
        self.assertIn("City A", result["error"])
        self.assertFalse(client.offers)
        self.assertFalse(any(call[1].endswith("/publish") for call in client.calls))

    async def test_nothing_is_published_when_ebay_saved_another_location(self):
        class Drifting(Client):
            async def request(self, method, path, **kwargs):
                answer = await super().request(method, path, **kwargs)
                if method == "GET" and path == "/sell/inventory/v1/offer/offer-1":
                    return {**answer, "merchantLocationKey": "city-b"}
                return answer

        client = Drifting(locations=[_location("city-b", "70112"), _location("city-a", "71101")])
        result = await self.list(client)
        self.assertFalse(result["ok"])
        self.assertIn("item location", result["error"])
        self.assertFalse(any(call[1].endswith("/publish") for call in client.calls))

    async def test_an_update_moves_the_live_offer_to_the_items_location(self):
        self.binding.update(ebay_offer_id="offer-1", ebay_listing_id="123456789012", listing_id="123456789012",
                            ebay_images=[{"photo_id": "p1", "checksum": ebay_listings._photo_checksum(self.photo),
                                          "url": "https://i.ebayimg.com/images/g/test/s-l1600.jpg"}])
        client = Client(locations=[_location("city-b", "70112"), _location("city-a", "71101")])
        client.offers["offer-1"] = {"offerId": "offer-1", "sku": "sku", "status": "PUBLISHED",
                                    "merchantLocationKey": "city-b", "listing": {"listingId": "123456789012"}}
        result = await self.list(client, action="update")
        self.assertEqual(result["state"], "published", result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "city-a")

    async def test_an_item_without_a_location_keeps_the_sellers_default(self):
        client = Client(locations=[_location("city-b", "70112"), _location("city-a", "71101")])
        result = await self.list(client, dict(LISTING))
        self.assertEqual(result["state"], "published", result)
        self.assertEqual(client.offers["offer-1"]["merchantLocationKey"], "city-b")


class StockLocationRoutesTest(_Locations):
    def setUp(self):
        super().setUp()
        self.client = TestClient(app)

    def test_locations_are_kept_and_an_item_is_placed_in_one(self):
        name = f"City A {uuid.uuid4().hex[:6]}"
        created = self.client.post("/api/stock-locations", json={"name": name, "postal_code": "71101"})
        self.assertEqual(created.status_code, 200, created.text)
        location = next(row for row in created.json()["locations"] if row["name"] == name)
        self.made.append(location["id"])
        self.assertEqual((location["postal_code"], location["items"]), ("71101", 0))

        born_there = self.client.post("/api/conversations", json={"title": "Hat", "stock_location_id": location["id"]})
        self.assertEqual(born_there.json()["stock_location_id"], location["id"])
        self.client.delete(f"/api/conversations/{born_there.json()['id']}")
        self.assertEqual(self.client.post("/api/conversations",
                                          json={"title": "Hat", "stock_location_id": "missing"}).status_code, 404)

        conv = self.client.post("/api/conversations", json={"title": "Tee"}).json()
        placed = self.client.patch(f"/api/conversations/{conv['id']}", json={"stock_location_id": location["id"]})
        self.assertEqual(placed.status_code, 200, placed.text)
        self.assertEqual(placed.json()["stock_location_id"], location["id"])
        listed = self.client.get("/api/stock-locations").json()["locations"]
        self.assertEqual(next(row for row in listed if row["id"] == location["id"])["items"], 1)

        self.assertEqual(self.client.patch(f"/api/conversations/{conv['id']}",
                                           json={"stock_location_id": "missing"}).status_code, 404)
        cleared = self.client.patch(f"/api/conversations/{conv['id']}", json={"stock_location_id": None})
        self.assertIsNone(cleared.json()["stock_location_id"])

    def test_a_bad_zip_is_refused_in_words(self):
        answer = self.client.post("/api/stock-locations", json={"name": "City A", "postal_code": "711"})
        self.assertEqual(answer.status_code, 422)
        self.assertIn("five digits", answer.text)
