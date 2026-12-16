from __future__ import annotations

import asyncio
import copy
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anteroom.services import listing_persistence
from anteroom.services.photo_store import LocalPhotoStore
from anteroom.database import Base, get_db
from anteroom.main import app
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, JobRepo
from anteroom.services import etsy_listings, keychain, marketplace_connections, native_marketplaces, relay_client, service_context

LISTING = {"title": "Private api check - do not publish", "description": "Private draft check.", "price": 12,
           "direct_category_ids": {"etsy": "482"}, "etsy_specifics": {
               "who_made": "Another company or person", "what_is": "A finished product", "when_made": "1990s (Vintage)",
               "shipping_profile_id": "99", "readiness_state_id": "88", "return_policy_id": "77"}}
URL = "https://www.etsy.com/your/shops/me/listing-editor/edit/123456"


class EtsyListingsTest(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        engine = create_engine(f"sqlite:///{self.temp}/test.db", connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        self.db = self.sessions()
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)
        self.conv = ConversationRepo(self.db).create(title=LISTING["title"])
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, copy.deepcopy(LISTING), "model")
        self.enterContext(patch("anteroom.services.photo_store._store", LocalPhotoStore(self.temp)))
        for index in range(2):
            name = f"test-{index}.jpg"
            Path(self.temp, name).write_bytes(b"image")
            listing_persistence.add_photo(self.db, self.conv.id, name, name, "image/jpeg", 5)
        etsy_accounts = {"etsy": {"accountId": "123", "accessToken": "never-expose"}}
        self.enterContext(patch.object(keychain, "get_marketplace_accounts", return_value=etsy_accounts))
        self.enterContext(patch.object(keychain, "get_connection_tokens", side_effect=lambda _cid: keychain.get_marketplace_accounts().get("etsy")))
        self.enterContext(patch.object(keychain, "set_connection_tokens", return_value=True))
        marketplace_connections.sync_from_credentials(self.db, accounts=etsy_accounts)
        self.enterContext(patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)))
        self.bridge = self.enterContext(patch("anteroom.services.native_marketplaces.browser_bridge.request", new_callable=AsyncMock))
        self.calls = []
        self.remote = None
        self.inventory = None
        self.failure = None
        self.calculated = False
        self.uploaded = 0
        self.other_drafts = []
        self.properties = []
        self.listing_properties = {}
        self.drop_properties = False
        # Each test answers Etsy's schema itself; nothing is kept between tests.
        self.enterContext(patch("anteroom.services.marketplace_schemas.load_rows", return_value=None))
        self.enterContext(patch("anteroom.services.marketplace_schemas.save_rows"))
        self.enterContext(patch.dict("anteroom.services.marketplace_schemas._etsy_taxonomy", {"at": 0.0, "leaves": ()}))
        self.api = self.enterContext(patch.object(etsy_listings.marketplace_accounts, "etsy_api", side_effect=self.request))
        self.enterContext(patch("anteroom.database.SessionLocal", self.sessions))
        self.enterContext(patch("anteroom.services.user_settings.get_etsy_listing_defaults", return_value={}))
        self.launched = []
        self.enterContext(patch.object(native_marketplaces, "_launch", self.launched.append))
        self.base = f"/api/conversations/{self.conv.id}/native-marketplaces/etsy"

    def tearDown(self):
        for coro in self.launched:
            coro.close()
        app.dependency_overrides.clear()
        self.db.close()

    async def request(self, method, path, **kwargs):
        data = copy.deepcopy(kwargs.get("data") or kwargs.get("json_body") or {})
        self.calls.append((method, path, data, bool(kwargs.get("files"))))
        if self.failure:
            result = self.failure(method, path)
            if result:
                raise result
        if "/videos" in path:
            return self.video_request(method, path, kwargs)
        if path.endswith("/shipping-profiles"):
            return {"results": [{"shipping_profile_id": 99, "title": "Buyer pays", "origin_postal_code": "never-expose",
                                 "profile_type": "calculated" if self.calculated else "manual"}]}
        if path.endswith("/policies/return"):
            return {"results": [{"return_policy_id": 77, "accepts_returns": True, "accepts_exchanges": False, "return_deadline": 30}]}
        if path == "seller-taxonomy/nodes":
            return {"results": [{"id": 1, "children": [{"id": 482, "children": []}, {"id": 600, "children": [{"id": 601}]}]}]}
        if path.startswith("seller-taxonomy/nodes/"):
            return {"results": copy.deepcopy(self.properties)}
        if method == "PUT" and "/properties/" in path:
            if not self.drop_properties:
                self.listing_properties[path.rsplit("/", 1)[-1]] = data
            return {}
        if method == "GET" and path.endswith("/properties"):
            expected_id = str(self.remote.get("listing_id")) if self.remote else "123456"
            if path != f"shops/123/listings/{expected_id}/properties":
                raise httpx.HTTPStatusError("Resource not found", request=httpx.Request(method, "https://example.test/" + path),
                                            response=httpx.Response(404, json={"error": "Resource not found"}))
            return {"results": [{"property_id": int(pid), "value_ids": [int(v) for v in d["value_ids"].split(",") if v],
                                 "values": d["values"].split(",")} for pid, d in self.listing_properties.items()]}
        if path.endswith("/readiness-state-definitions"):
            return {"results": [{"readiness_state_id": 88, "readiness_state": "ready_to_ship", "processing_days_display_label": "1-2 days"}]}
        if method == "GET" and path == "shops/123/listings":
            drafts = [self.remote] if self.remote and self.remote["state"] == "draft" else []
            return {"results": copy.deepcopy(drafts + self.other_drafts)}
        if method == "GET":
            deleted = getattr(self, "deleted_ids", set())
            if path.startswith("listings/"):
                requested_id = path.split("/", 2)[1]
                if requested_id in deleted:
                    raise httpx.HTTPStatusError(
                        "Not Found",
                        request=httpx.Request(method, "https://example.test/" + path),
                        response=httpx.Response(404, json={"error": f"Could not find a Listing with listing_id = {requested_id}."}),
                    )
            return copy.deepcopy(self.inventory if path.endswith("/inventory") else self.remote)
        if method == "DELETE":
            image_id = int(path.rsplit("/", 1)[-1])
            self.remote["images"] = [image for image in self.remote["images"] if image["listing_image_id"] != image_id]
            return {}
        if method == "PUT":
            self.inventory = copy.deepcopy(data)
            for product in self.inventory["products"]:
                for offering in product["offerings"]:
                    offering["price"] = {"amount": int(Decimal(str(offering["price"])) * 100), "divisor": 100, "currency_code": "USD"}
            self.remote["price"] = self.inventory["products"][0]["offerings"][0]["price"]
            return copy.deepcopy(self.inventory)
        if path.endswith("/images"):
            self.uploaded += 1
            image = {"listing_image_id": 1000 + self.uploaded, "rank": int(data["rank"])}
            self.remote["images"].append(image)
            return image
        if method == "POST":
            new_id = getattr(self, "next_listing_id", 123456)
            self.remote = {**data, "listing_id": new_id, "shop_id": 123, "state": "draft", "images": []}
        else:
            self.remote.update(data)
        if "price" in data:
            self.remote["price"] = {"amount": int(Decimal(data["price"]) * 100), "divisor": 100, "currency_code": "USD"}
        if "should_auto_renew" in data:
            self.remote["should_auto_renew"] = data["should_auto_renew"] == "true"
        if method == "POST":
            self.inventory = {"products": [{"sku": "keep-sku", "property_values": [], "offerings": [{
                "price": copy.deepcopy(self.remote["price"]), "quantity": 1, "is_enabled": True, "readiness_state_id": 88}]}]}
        return copy.deepcopy(self.remote)

    def video_request(self, method, path, kwargs):
        videos = self.__dict__.setdefault("videos", [])
        if method == "GET":
            return {"count": len(videos), "results": copy.deepcopy(videos)}
        if method == "DELETE":
            video_id = int(path.rsplit("/", 1)[-1])
            for video in videos:
                if video["video_id"] == video_id:
                    video["video_state"] = "deleted"
            return {}
        data = kwargs.get("data") or {}
        if "video_id" in data:
            video = next(video for video in videos if video["video_id"] == int(data["video_id"]))
            video["video_state"] = "active"
            return copy.deepcopy(video)
        self.video_uploads = getattr(self, "video_uploads", 0) + 1
        video = {"video_id": 5000 + self.video_uploads, "video_state": "active"}
        videos.append(video)
        return copy.deepcopy(video)

    # --- helpers -----------------------------------------------------------------

    def list(self, **extra):
        """List on Etsy through the route, running its background job to the end."""
        response = self.client.post(self.base + "/list", json={"revision_id": self.rev.id, "confirm": True, **extra})
        self.assertEqual(response.status_code, 200, response.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()
        return self.record()

    def record(self):
        return MarketplaceListingRepo(self.db).get(self.conv.id, "etsy")

    def execute(self, action, binding, photos=None, **kwargs):
        """One Etsy step straight through the service, the way a List job runs it."""
        def record(values):
            binding.update(values)

        photos = photos if photos is not None else ConversationRepo(self.db).get_photos(self.conv.id)
        return asyncio.run(etsy_listings.execute(action, copy.deepcopy(LISTING) if "snapshot" not in kwargs else kwargs.pop("snapshot"),
                                                 photos, binding, record, lambda: True, confirm=True,
                                                 shipping_profile_id="99", readiness_state_id="88", return_policy_id="77", **kwargs))

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def test_property_readback_uses_shop_endpoint(self):
        assignments = [{"property_id": 200, "name": "Color", "value_ids": [1], "values": ["White"]}]
        self.listing_properties["200"] = {"value_ids": "1", "values": "White"}
        self.assertEqual(asyncio.run(etsy_listings.unkept_properties("123", "123456", assignments)), [])
        self.assertEqual(self.calls[-1][1], "shops/123/listings/123456/properties")

    def test_category_property_readback_allows_photos_and_same_draft_retry(self):
        assignments = [{"property_id": 200, "name": "Color", "value_ids": [1], "values": ["White"]}]
        binding = {}
        with patch.object(etsy_listings, "property_values", return_value=assignments):
            first = self.execute("save_draft", binding)
            self.assertEqual(first["state"], "draft", first)
            self.assertEqual(len(self.remote["images"]), 2)
            second = self.execute("save_draft", binding)
        self.assertEqual(second["state"], "draft", second)
        self.assertEqual(sum(method == "POST" and path == "shops/123/listings" for method, path, *_ in self.calls), 1)

    def test_profile_ids_survive_vendoo_camel_case(self):
        details = {key: value for key, value in LISTING["etsy_specifics"].items()
                   if key not in {"shipping_profile_id", "return_policy_id", "readiness_state_id"}}
        details.update(shippingProfileId="99", returnPolicyId="77", readinessStateId="88")
        fields = etsy_listings.draft_fields({**LISTING, "etsy_specifics": details}, creating=True)
        self.assertEqual(fields["shipping_profile_id"], "99")
        self.assertEqual(fields["return_policy_id"], "77")
        self.assertEqual(fields["readiness_state_id"], "88")

    def test_editor_camel_case_answers_are_read(self):
        # The Etsy tab saves whoMade, whatIsIt and whenMade.
        details = {key: value for key, value in LISTING["etsy_specifics"].items()
                   if key not in {"who_made", "what_is", "when_made"}}
        details.update(whoMade="Another company or person", whatIsIt="A finished product", whenMade="Before 2007 (Vintage)")
        fields = etsy_listings.draft_fields({**LISTING, "etsy_specifics": details}, creating=True)
        self.assertEqual((fields["who_made"], fields["when_made"], fields["is_supply"]), ("someone_else", "before_2007", "false"))

    def test_non_vintage_when_made_is_a_year_range(self):
        made = {**LISTING, "etsy_specifics": {**LISTING["etsy_specifics"], "who_made": "I did", "when_made": "Made To Order (Not Yet Made)"}}
        self.assertEqual(etsy_listings.draft_fields(made, creating=True)["when_made"], "2010_2019")
        recent = {**LISTING, "etsy_specifics": {**LISTING["etsy_specifics"], "who_made": "I did", "when_made": "non-vintage"}}
        self.assertEqual(etsy_listings.draft_fields(recent, creating=True)["when_made"], "2010_2019")
        vintage = {**LISTING, "etsy_specifics": {**LISTING["etsy_specifics"], "when_made": "1990s (Vintage)"}}
        self.assertEqual(etsy_listings.draft_fields(vintage, creating=True)["when_made"], "1990s")

    def test_when_made_follows_etsys_ranges_for_the_year(self):
        from datetime import date, datetime

        from anteroom.services import etsy_fields

        self.assertEqual(etsy_fields.etsy_when_made_codes(date(2026, 10, 25)), (
            "made_to_order", "2020_2026", "2010_2019", "2007_2009", "before_2007", "2000_2006", "1990s", "1980s",
            "1970s", "1960s", "1950s", "1940s", "1930s", "1920s", "1910s", "1900s", "1800s", "1700s", "before_1700"))
        new_year = date(2027, 1, 1)
        for label, code in {"2020 - 2026 (Recently)": "2020_2027", "2007 - 2009 (Recently)": "2008_2009",
                            "Before 2007 (Vintage)": "before_2008", "2000 - 2006 (Vintage)": "2000_2007",
                            "2020_2026": "2020_2027", "1900 - 1909 (Vintage)": "1900s", "Before 1700 (Vintage)": "before_1700",
                            "1990s (Vintage)": "1990s", "2010 - 2019 (Recently)": "2010_2019", "Sometime": ""}.items():
            self.assertEqual(etsy_fields.etsy_when_made_code(label, new_year), code, label)
        turned = date(2029, 1, 1)
        self.assertEqual(etsy_fields.etsy_when_made_codes(turned)[:6], (
            "made_to_order", "2020_2029", "2010_2019", "before_2010", "2000_2009", "1990s"))
        self.assertNotIn("2010_2009", etsy_fields.etsy_when_made_codes(turned))
        for label, code in {"2020 - 2026 (Recently)": "2020_2029", "2007 - 2009 (Recently)": "before_2010",
                            "Before 2007 (Vintage)": "before_2010", "2000 - 2006 (Vintage)": "2000_2009",
                            "2010 - 2019 (Recently)": "2010_2019"}.items():
            self.assertEqual(etsy_fields.etsy_when_made_code(label, turned), code, label)
        aged = date(2030, 6, 1)
        self.assertIn("2011_2019", etsy_fields.etsy_when_made_codes(aged))
        self.assertIn("2000_2010", etsy_fields.etsy_when_made_codes(aged))
        self.assertNotIn("2010_2019", etsy_fields.etsy_when_made_codes(aged))
        self.assertEqual(etsy_fields.etsy_when_made_code("2010 - 2019 (Recently)", aged), "2011_2019")

        class NewYear(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(new_year.year, new_year.month, new_year.day, tzinfo=tz)

        vintage = {**LISTING, "etsy_specifics": {**LISTING["etsy_specifics"], "when_made": "Before 2007 (Vintage)"}}
        with patch.object(etsy_fields, "datetime", NewYear):
            self.assertEqual(etsy_listings.draft_fields(vintage, creating=True)["when_made"], "before_2008")

    def test_list_creates_uploads_and_activates_in_one_job_without_chrome(self):
        record = self.list()
        self.assertEqual(record["state"], "published", record)
        self.assertEqual(record["listing_url"], "https://www.etsy.com/listing/123456")
        self.assertEqual(record["draft_url"], URL)
        self.assertEqual(len(record["etsy_image_ids"]), 2)
        created = next(c[2] for c in self.calls if c[0] == "POST" and c[1].endswith("/listings"))
        self.assertEqual(created["price"], "12.00")
        self.assertEqual(created["who_made"], "someone_else")
        self.assertEqual(created["when_made"], "1990s")
        self.assertEqual(created["should_auto_renew"], "false")
        self.assertEqual(sum(c[3] for c in self.calls), 2)
        self.assertEqual(self.calls[-1], ("PATCH", "shops/123/listings/123456", {"state": "active"}, False))
        self.assertNotIn("never-expose", str(record))
        self.bridge.assert_not_called()
        job = JobRepo(self.db).get(record["job_id"])
        self.assertEqual((job.status, job.current_step), ("completed", "native_etsy_publish"))
        count = len(self.calls)
        self.assertEqual(self.client.post(self.base + "/list", json={"revision_id": self.rev.id, "confirm": True}).status_code, 409)
        self.assertEqual(len(self.calls), count)

    def test_an_ineligible_item_reaches_etsy(self):
        modern = {**LISTING, "etsy_specifics": {**LISTING["etsy_specifics"], "when_made": "2020 - 2026"}}
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, modern, "user")
        def refused(method, path):
            if method == "POST" and path == "shops/123/listings":
                response = httpx.Response(400, json={"error": "Please correct the listing fields."}, request=httpx.Request(method, "https://api.etsy.com/"))
                return httpx.HTTPStatusError("refused", request=response.request, response=response)
        self.failure = refused
        record = self.list()
        self.assertEqual(record["marketplace_message"], "Please correct the listing fields.")
        self.assertTrue(any(c[:2] == ("POST", "shops/123/listings") for c in self.calls))

    def test_saving_an_existing_draft_keeps_native_photos_and_checks_new_price(self):
        binding = {}
        self.assertEqual(self.execute("save_draft", binding)["state"], "draft")
        self.calls.clear()
        result = self.execute("save_draft", binding, snapshot={**LISTING, "price": 13})
        self.assertEqual(result["state"], "draft", result)
        # The category-property schema is read before the draft is touched.
        self.assertEqual([c[0] for c in self.calls], ["GET", "GET", "GET", "PUT", "PATCH", "GET", "GET"])
        self.assertTrue(self.calls[0][1].startswith("seller-taxonomy/nodes/"))
        self.assertNotIn("price", next(c[2] for c in self.calls if c[0] == "PATCH"))
        inventory = next(c[2] for c in self.calls if c[0] == "PUT")
        self.assertEqual(inventory["products"][0]["sku"], "keep-sku")
        self.assertEqual(inventory["products"][0]["offerings"][0], {"price": 13.0, "quantity": 1, "is_enabled": True, "readiness_state_id": 88})
        self.assertEqual(len(self.remote["images"]), 2)

    def test_changed_photos_are_resynced_on_the_same_draft(self):
        binding = {}
        self.execute("save_draft", binding)
        photos = ConversationRepo(self.db).get_photos(self.conv.id)
        Path(self.temp, "test-2.jpg").write_bytes(b"new image")
        added = listing_persistence.add_photo(self.db, self.conv.id, "test-2.jpg", "test-2.jpg", "image/jpeg", 9)
        kept = [photos[1], added]
        self.calls.clear()
        result = self.execute("save_draft", binding, photos=kept)
        self.assertEqual(result["state"], "draft", result)
        self.assertEqual([c[:2] for c in self.writes()], [("PATCH", "shops/123/listings/123456"),
                                                           ("DELETE", "shops/123/listings/123456/images/1001"),
                                                           ("POST", "shops/123/listings/123456/images")])
        self.assertEqual(set(binding["etsy_image_ids"]), {photos[1].id, added.id})
        self.assertEqual(binding["etsy_photo_ids"], [photos[1].id, added.id])
        self.assertTrue(binding["etsy_photos_complete"])
        self.calls.clear()
        self.execute("save_draft", binding, photos=kept)
        self.assertFalse(any(c[3] for c in self.calls))

    def test_an_edited_photo_is_uploaded_again_in_its_place(self):
        binding = {}
        self.execute("save_draft", binding)
        photos = ConversationRepo(self.db).get_photos(self.conv.id)
        Path(self.temp, "edited.jpg").write_bytes(b"edited image")
        ConversationRepo(self.db).replace_photo_file(
            photos[0], {"stored_filename": "edited.jpg", "size_bytes": 12, "checksum": "e" * 64, "width": 1, "height": 1},
            source_filename=photos[0].stored_filename, edits={"rotate": 90})
        self.calls.clear()
        result = self.execute("save_draft", binding, photos=photos)
        self.assertEqual(result["state"], "draft", result)
        self.assertEqual([c[:2] for c in self.writes()], [("PATCH", "shops/123/listings/123456"),
                                                           ("DELETE", "shops/123/listings/123456/images/1001"),
                                                           ("POST", "shops/123/listings/123456/images")])
        self.assertEqual(binding["etsy_image_checksums"][photos[0].id], "e" * 64)
        self.calls.clear()
        self.execute("save_draft", binding, photos=photos)
        self.assertFalse(any(c[3] for c in self.calls))

    def test_update_changes_the_live_listing_and_does_not_create_another(self):
        self.assertEqual(self.list()["state"], "published")
        self.calls.clear()
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, {**LISTING, "title": "Updated tee", "price": 13}, "user")
        response = self.client.post(self.base + "/update", json={"revision_id": self.rev.id, "confirm": True})
        self.assertEqual(response.status_code, 200, response.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()
        updated = self.record()
        self.assertEqual(updated["state"], "published", updated)
        self.assertEqual(updated["listing_url"], "https://www.etsy.com/listing/123456")
        self.assertNotIn(("POST", "shops/123/listings"), [(c[0], c[1]) for c in self.calls])
        self.assertFalse(any(c[2].get("state") for c in self.calls))
        self.assertEqual(self.remote["title"], "Updated tee")

    def test_changed_remote_fields_or_shop_cannot_be_published(self):
        binding = {}
        self.execute("save_draft", binding)
        for changes in [{"title": "Changed"}, {"shop_id": 999}]:
            previous = copy.deepcopy(self.remote)
            self.remote.update(changes)
            self.calls.clear()
            self.assertFalse(self.execute("publish", dict(binding))["ok"])
            self.assertFalse(self.writes())
            self.remote = previous

    def test_a_lost_activation_is_checked_in_the_same_job_and_never_replayed(self):
        def lost(method, path):
            if method == "PATCH" and self.remote["state"] == "draft" and len(self.remote["images"]) == 2:
                self.remote["state"] = "active"
                return httpx.ReadTimeout("lost response")
        self.failure = lost
        record = self.list()
        # The lost reply was read back while the job still held the slot.
        self.assertEqual(record["state"], "published", record)
        self.assertEqual(sum(c[2] == {"state": "active"} for c in self.calls), 1)

    def test_a_timed_out_activation_that_reads_back_as_a_draft_can_be_listed_again(self):
        self.failure = lambda method, path: httpx.ReadTimeout("lost activation") if method == "PATCH" and self.remote["images"] else None
        record = self.list()
        self.assertEqual(record["state"], "draft", record)
        self.assertIn("List again to publish it", record["error"])
        self.failure = None
        self.assertEqual(self.list()["state"], "published")

    def test_a_lost_create_reply_is_found_among_the_shop_drafts(self):
        def lost(method, path):
            if method == "POST" and path == "shops/123/listings":
                self.failure = None
                self.remote = {**self.calls[-1][2], "listing_id": 123456, "shop_id": 123, "state": "draft", "images": []}
                self.inventory = {"products": [{"sku": "", "property_values": [], "offerings": [{
                    "price": {"amount": 1200, "divisor": 100, "currency_code": "USD"}, "quantity": 1, "is_enabled": True}]}]}
                self.remote["price"] = {"amount": 1200, "divisor": 100, "currency_code": "USD"}
                return httpx.ReadTimeout("lost create")
        self.failure = lost
        record = self.list()
        # Check found the draft by its title: the record has its link, nothing was created twice.
        self.assertEqual(record["draft_url"], URL)
        self.assertEqual(record["state"], "draft", record)
        self.assertEqual(sum(c[0] == "POST" and c[1] == "shops/123/listings" for c in self.calls), 1)
        self.assertEqual(self.list()["state"], "published")
        self.assertEqual(sum(c[0] == "POST" and c[1] == "shops/123/listings" for c in self.calls), 1)

    def test_a_create_that_never_landed_is_safe_to_list_again(self):
        self.failure = lambda method, path: httpx.ReadTimeout("lost create") if method == "POST" and path == "shops/123/listings" else None
        record = self.list()
        self.assertEqual(record["state"], "not_saved", record)
        self.assertIn("no draft from this listing", record["error"])

    def test_several_matching_drafts_stay_unconfirmed(self):
        self.other_drafts = [{"listing_id": 1, "shop_id": 123, "title": LISTING["title"], "state": "draft"},
                             {"listing_id": 2, "shop_id": 123, "title": LISTING["title"], "state": "draft"}]
        self.failure = lambda method, path: httpx.ReadTimeout("lost create") if method == "POST" and path == "shops/123/listings" else None
        record = self.list()
        self.assertEqual((record["state"], record["error_code"]), ("unknown", "uncertain"))
        self.assertIn("2 drafts", record["error"])

    def test_rejected_authorization_is_signed_out_without_an_unknown_create(self):
        self.failure = lambda method, path: etsy_listings.marketplace_accounts.SignInRequired("Sign in to Etsy again.") if method == "POST" else None
        record = self.list()
        self.assertEqual((record["state"], record["error_code"]), ("not_saved", "signed_out"))
        self.failure = None
        self.assertEqual(self.list()["state"], "published")

    def test_rate_limits_say_when_to_try_again_and_keep_etsys_words(self):
        def limited(method, path):
            if method == "POST":
                response = httpx.Response(429, headers={"retry-after": "30"}, json={"error": "Too many requests"},
                                          request=httpx.Request(method, "https://api.etsy.com/"))
                return httpx.HTTPStatusError("limited", request=response.request, response=response)
        self.failure = limited
        record = self.list()
        self.assertEqual((record["state"], record["error_code"]), ("not_saved", "rate_limited"))
        self.assertEqual(record["marketplace_message"], "Too many requests")
        self.assertTrue(record["retry_after"])

    def test_a_refused_listing_keeps_etsys_message_verbatim(self):
        def refused(method, path):
            if method == "POST" and path == "shops/123/listings":
                response = httpx.Response(400, json={"error": "Oh dear, you cannot sell this item on Etsy"},
                                          request=httpx.Request(method, "https://api.etsy.com/"))
                return httpx.HTTPStatusError("refused", request=response.request, response=response)
        self.failure = refused
        record = self.list()
        self.assertEqual((record["state"], record["error_code"]), ("not_saved", "rejected"))
        self.assertEqual(record["marketplace_message"], "Oh dear, you cannot sell this item on Etsy")
        self.assertNotIn("Oh dear", record["error"])

    def test_rejected_photo_resumes_same_draft_without_duplicate_images(self):
        def reject(method, path):
            if path.endswith("/images") and len(self.remote["images"]) == 1:
                response = httpx.Response(400, request=httpx.Request(method, "https://api.etsy.com/"))
                return httpx.HTTPStatusError("rejected", request=response.request, response=response)
        self.failure = reject
        record = self.list()
        self.assertEqual(record["state"], "draft")
        self.assertIsNone(record.get("revision_id"))
        self.assertEqual(len(self.remote["images"]), 1)
        self.failure = None
        self.assertEqual(self.list()["state"], "published")
        self.assertEqual(len(self.remote["images"]), 2)
        self.assertEqual(sum(c[0] == "POST" and c[1] == "shops/123/listings" for c in self.calls), 1)

    def test_lost_last_photo_receipt_can_be_verified_without_reuploading(self):
        binding = {"action": "save_draft"}

        def lost(method, path):
            if path.endswith("/images") and len(self.remote["images"]) == 1:
                self.remote["images"].append({"listing_image_id": 1002, "rank": 2})
                return httpx.ReadTimeout("lost photo receipt")
        self.failure = lost
        result = self.execute("save_draft", binding)
        self.assertEqual(result["error_code"], "uncertain")
        self.failure = None
        self.calls.clear()
        checked = asyncio.run(etsy_listings.check(LISTING, binding, binding["draft_url"]))
        self.assertEqual(checked["state"], "draft", checked)
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_disconnected_account_fails_before_a_job_or_write(self):
        with patch.object(keychain, "get_marketplace_accounts", return_value={}):
            r = self.client.post(self.base + "/list", json={"revision_id": self.rev.id, "confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(self.calls)
        self.assertFalse(JobRepo(self.db).list_all())

    def test_listing_profiles_expose_only_ids_and_titles(self):
        r = self.client.get("/api/etsy/listing-profiles")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"shipping": [{"id": "99", "title": "Buyer pays", "is_calculated": False}],
                                    "processing": [{"id": "88", "title": "Ready to ship · 1-2 days"}],
                                    "returns": [{"id": "77", "title": "Returns within 30 days"}]})
        self.assertNotIn("never-expose", r.text)

    def test_listing_profile_rate_limit_is_reported_as_throttling(self):
        def throttled(method, path):
            request = httpx.Request(method, "https://example.invalid/")
            response = httpx.Response(429, request=request, headers={"Retry-After": "17"})
            return httpx.HTTPStatusError("Rate limit", request=request, response=response)

        self.failure = throttled
        with patch("anteroom.services.user_settings.set_etsy_listing_defaults") as save:
            for method, path, options in (
                ("GET", "/api/etsy/listing-profiles", {}),
                ("PUT", "/api/etsy/listing-defaults", {"json": {
                    "shipping_profile_id": "99", "readiness_state_id": "88", "return_policy_id": "77",
                }}),
            ):
                with self.subTest(method=method):
                    response = self.client.request(method, path, **options)
                    self.assertEqual(response.status_code, 429)
                    self.assertEqual(response.headers["retry-after"], "17")
                    self.assertIn("Wait", response.json()["detail"])
            save.assert_not_called()

    def test_listing_profiles_share_reads_only_within_one_seller_connection(self):
        from sqlalchemy import insert as sa_insert
        from anteroom.models.marketplace_connection import MarketplaceConnection

        account = {"etsy": {"accountId": "123", "accessToken": "test", "connectedAt": 1.0}}
        for seller_id in ("a", "b"):
            self.db.execute(
                sa_insert(MarketplaceConnection).values(
                    user_id=seller_id, marketplace="etsy", account_id="123", status="active",
                )
            )
        self.db.commit()
        callers = []

        async def request(method, path, **kwargs):
            context = service_context.current()
            assert context is not None
            callers.append(context.seller_id)
            return await self.request(method, path, **kwargs)

        async def check():
            async def seller_read(seller_id, *, fresh=False):
                context = service_context.ServiceContext(
                    seller_id=seller_id, session_factory=self.sessions,
                    settings=MagicMock(), secrets=MagicMock(), photos=None,
                )
                with service_context.use(context):
                    return await etsy_listings.listing_profiles(fresh=fresh)

            seller_a, duplicate, seller_b = await asyncio.gather(
                seller_read("a"), seller_read("a"), seller_read("b"),
            )
            self.assertEqual(seller_a, duplicate)
            self.assertEqual(seller_a, seller_b)
            self.assertCountEqual(callers, ["a"] * 3 + ["b"] * 3)
            await seller_read("a")
            self.assertEqual(self.api.await_count, 6)
            await seller_read("a", fresh=True)
            self.assertEqual(self.api.await_count, 9)
            account["etsy"]["connectedAt"] = 2.0
            await seller_read("a")
            self.assertEqual(self.api.await_count, 12)
            with patch.object(etsy_listings, "_PROFILE_TTL_SECONDS", 0):
                await seller_read("a")
            self.assertEqual(self.api.await_count, 15)

        self.api.side_effect = request
        with patch.object(keychain, "get_marketplace_accounts", return_value=account):
            asyncio.run(check())

    def test_failed_profile_fetch_is_not_cached(self):
        account = {"etsy": {"accountId": "123", "accessToken": "test", "connectedAt": 1.0}}

        async def check():
            self.failure = lambda _method, _path: httpx.ConnectError("Etsy unavailable")
            with self.assertRaises(httpx.ConnectError):
                await etsy_listings.listing_profiles()
            self.failure = None
            profiles = await etsy_listings.listing_profiles()
            self.assertEqual(profiles["shipping"][0]["id"], "99")
            self.assertEqual(self.api.await_count, 6)

        with patch.object(keychain, "get_marketplace_accounts", return_value=account):
            asyncio.run(check())

    def test_reconnecting_during_profile_load_rejects_old_connection(self):
        account = {"etsy": {"accountId": "123", "accessToken": "test", "connectedAt": 1.0}}

        async def request(method, path, **kwargs):
            account["etsy"]["connectedAt"] = 2.0
            return await self.request(method, path, **kwargs)

        async def check():
            with self.assertRaisesRegex(ValueError, "connected Etsy shop changed"):
                await etsy_listings.listing_profiles()
            await etsy_listings.listing_profiles()
            self.assertEqual(self.api.await_count, 6)

        self.api.side_effect = request
        with patch.object(keychain, "get_marketplace_accounts", return_value=account):
            asyncio.run(check())

    def test_cancelling_a_profile_reader_does_not_cancel_shared_fetch(self):
        account = {"etsy": {"accountId": "123", "accessToken": "test", "connectedAt": 1.0}}

        async def check():
            started = asyncio.Event()
            release = asyncio.Event()

            async def request(method, path, **kwargs):
                started.set()
                await release.wait()
                return await self.request(method, path, **kwargs)

            self.api.side_effect = request
            reader = asyncio.create_task(etsy_listings.listing_profiles())
            await asyncio.wait_for(started.wait(), timeout=5)
            reader.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await reader
            release.set()
            profiles = await asyncio.wait_for(etsy_listings.listing_profiles(), timeout=5)
            self.assertEqual(profiles["shipping"][0]["id"], "99")
            self.assertEqual(self.api.await_count, 3)

        with patch.object(keychain, "get_marketplace_accounts", return_value=account):
            asyncio.run(check())

    def test_another_shops_shipping_profile_is_validated_by_etsy(self):

        def refused(method, path):
            if method == "POST" and path == "shops/123/listings":
                response = httpx.Response(400, json={"error": "Please correct the listing fields."}, request=httpx.Request(method, "https://api.etsy.com/"))
                return httpx.HTTPStatusError("refused", request=response.request, response=response)
        self.failure = refused
        record = self.list(shipping_profile_id="999")
        self.assertEqual(record["marketplace_message"], "Please correct the listing fields.")
        self.assertTrue(any(c[:2] == ("POST", "shops/123/listings") for c in self.calls))

    def test_new_draft_sends_missing_profiles_to_etsy(self):
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, {**LISTING, "etsy_specifics": {}}, "user")
        def refused(method, path):
            if method == "POST" and path == "shops/123/listings":
                response = httpx.Response(400, json={"error": "Please correct the listing fields."}, request=httpx.Request(method, "https://api.etsy.com/"))
                return httpx.HTTPStatusError("refused", request=response.request, response=response)
        self.failure = refused
        record = self.list()
        self.assertEqual(record["marketplace_message"], "Please correct the listing fields.")
        self.assertTrue(any(c[:2] == ("POST", "shops/123/listings") for c in self.calls))

    def test_calculated_shipping_values_are_submitted_to_etsy(self):
        self.calculated = True
        package = {"item_weight": 0, "item_weight_unit": "oz", "item_length": 12, "item_width": 9, "item_height": 1, "item_dimensions_unit": "in"}
        self.assertEqual(self.list(etsy_package=package)["state"], "published")
        created = next(c[2] for c in self.calls if c[0] == "POST" and c[1].endswith("/listings"))
        self.assertEqual(created["item_weight"], "0.0")
        self.assertEqual(created["item_dimensions_unit"], "in")

    def test_variation_prices_are_preserved_instead_of_flattened(self):
        binding = {}
        self.execute("save_draft", binding)
        self.inventory["products"].append(copy.deepcopy(self.inventory["products"][0]))
        self.calls.clear()
        result = self.execute("save_draft", binding, snapshot={**LISTING, "price": 13})
        self.assertFalse(result["ok"])
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_price_recovery_uses_inventory_when_listing_summary_is_stale(self):
        binding = {"action": "save_draft"}
        self.execute("save_draft", binding)

        def lost(method, path):
            if method == "PUT":
                self.inventory["products"][0]["offerings"][0]["price"]["amount"] = 1300
                return httpx.ReadTimeout("lost price receipt")
        self.failure = lost
        changed = {**LISTING, "price": 13}
        self.assertEqual(self.execute("save_draft", binding, snapshot=changed)["error_code"], "uncertain")
        self.assertEqual(self.remote["price"]["amount"], 1200)
        self.failure = None
        self.calls.clear()
        checked = asyncio.run(etsy_listings.check(changed, binding, URL))
        self.assertEqual(checked["state"], "draft", checked)
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_field_serialization_leaves_validation_to_etsy(self):
        for changes in [{"direct_category_ids": {}}, {"etsy_specifics": {}}, {"price": "NaN"}, {"price": "0.001"}]:
            self.assertIsInstance(etsy_listings.draft_fields({**LISTING, **changes}, creating=True), dict)

    def test_missing_details_reach_etsy(self):
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, {**LISTING, "direct_category_ids": {}}, "user")
        def refused(method, path):
            if method == "POST" and path == "shops/123/listings":
                response = httpx.Response(400, json={"error": "Please correct the listing fields."}, request=httpx.Request(method, "https://api.etsy.com/"))
                return httpx.HTTPStatusError("refused", request=response.request, response=response)
        self.failure = refused
        record = self.list()
        self.assertEqual(record["marketplace_message"], "Please correct the listing fields.")
        self.assertTrue(any(c[:2] == ("POST", "shops/123/listings") for c in self.calls))

    def test_a_recent_item_can_still_be_prepared_for_etsy(self):
        fields = etsy_listings.draft_fields({**LISTING, "etsy_specifics": {**LISTING["etsy_specifics"], "when_made": "2010 - 2019 (Recently)"}}, creating=True)
        self.assertEqual(fields["when_made"], "2010_2019")

    def test_validation_errors_name_fields_in_our_words_and_keep_etsys_scrubbed(self):
        response = httpx.Response(400, json={"error": "shipping_profile_id is required; token=never-expose"},
                                  request=httpx.Request("POST", "https://api.etsy.com/"))
        error = httpx.HTTPStatusError("never-expose", request=response.request, response=response)
        message = etsy_listings._error_text(error)
        self.assertIn("shipping profile", message)
        self.assertNotIn("never-expose", message)
        result = etsy_listings._failure(error, safe=True)
        self.assertEqual(result["error_code"], "missing_fields")
        self.assertEqual(result["fields"][0]["field"], "etsy_specifics.shipping_profile_id")
        self.assertEqual(result["marketplace_message"], "shipping_profile_id is required; token=[redacted]")


    def refusal(self, status, body):
        response = httpx.Response(status, json=body, request=httpx.Request("POST", "https://api.etsy.com/"))
        return httpx.HTTPStatusError("refused", request=response.request, response=response)

    def test_an_empty_choice_is_explained_in_plain_words_and_names_its_field(self):
        error = self.refusal(400, {"error": "Invalid value () for enum(i_did, someone_else, collective)"})
        result = etsy_listings._failure(error, safe=True)
        self.assertTrue(result["error"].startswith("Etsy needs to know who made this item."), result["error"])
        self.assertEqual(result["error_code"], "missing_fields")
        self.assertEqual([item["field"] for item in result["fields"]], ["etsy_specifics.who_made"])
        self.assertEqual(result["marketplace_message"], "Invalid value () for enum(i_did, someone_else, collective)")

    def test_refusals_never_show_status_codes(self):
        for status, body in ((400, {"error": "Something odd"}), (404, {"error": "Not found"}), (503, {"error": "Down"})):
            self.assertNotIn("HTTP", etsy_listings._failure(self.refusal(status, body), safe=True)["error"])

    def test_an_etsy_outage_is_not_a_listing_problem(self):
        result = etsy_listings._failure(self.refusal(503, {"error": "Down"}), safe=True)
        self.assertEqual(result["error_code"], "network")
        self.assertIn("try again", result["error"].lower())

    def test_codes_and_other_spellings_of_who_made_reach_etsy(self):
        for details in ({"who_made": "someone_else"}, {"Who Made It?": "Another company or person"}, {"whoMadeIt": "I did"}):
            spec = {key: value for key, value in LISTING["etsy_specifics"].items() if key not in ("who_made", "whoMade")}
            self.assertTrue(etsy_listings.draft_fields({**LISTING, "etsy_specifics": {**spec, **details}}, creating=True)["who_made"], details)

    def test_a_missing_who_made_is_flagged_before_listing(self):
        details = {key: value for key, value in LISTING["etsy_specifics"].items() if key not in ("who_made", "whoMade")}
        fields = [item["field"] for item in etsy_listings.requirements({**LISTING, "etsy_specifics": details}, etsy_listings.Context(self.db))]
        self.assertIn("etsy_specifics.who_made", fields)

    def test_renewal_option_reaches_etsy_on_create_draft_update_and_live_update(self):
        auto = {**copy.deepcopy(LISTING), "etsy_specifics": {**LISTING["etsy_specifics"], "renewalOption": "Automatic"}}
        self.assertEqual(etsy_listings.draft_fields(auto, creating=True)["should_auto_renew"], "true")
        self.assertEqual(etsy_listings.draft_fields(auto, creating=False)["should_auto_renew"], "true")

        manual = {**copy.deepcopy(LISTING), "etsy_specifics": {**LISTING["etsy_specifics"], "renewalOption": "Manual"}}
        self.assertEqual(etsy_listings.draft_fields(manual, creating=True)["should_auto_renew"], "false")
        self.assertEqual(etsy_listings.draft_fields(manual, creating=False)["should_auto_renew"], "false")

        # An unset renewal option defaults to Manual on create and stays untouched on update.
        self.assertEqual(etsy_listings.draft_fields(LISTING, creating=True)["should_auto_renew"], "false")
        self.assertNotIn("should_auto_renew", etsy_listings.draft_fields(LISTING, creating=False))

        # A saved default applies on create when the listing has no explicit choice, and loses to Manual.
        self.assertEqual(etsy_listings.draft_fields(LISTING, creating=True, default_renewal="Automatic")["should_auto_renew"], "true")
        self.assertEqual(etsy_listings.draft_fields(manual, creating=True, default_renewal="Automatic")["should_auto_renew"], "false")

        # End-to-end: create draft with Automatic, switch to Manual on draft update, then update live listing back to Automatic.
        binding = {}
        self.assertEqual(self.execute("save_draft", binding, snapshot=auto)["state"], "draft")
        created = next(c[2] for c in self.calls if c[0] == "POST" and c[1].endswith("/listings"))
        self.assertEqual(created["should_auto_renew"], "true")

        self.calls.clear()
        self.assertEqual(self.execute("save_draft", binding, snapshot=manual)["state"], "draft")
        patched = next(c[2] for c in self.calls if c[0] == "PATCH")
        self.assertEqual(patched["should_auto_renew"], "false")

        self.assertEqual(self.execute("publish", binding, snapshot=manual)["state"], "published")
        self.calls.clear()
        self.assertEqual(self.execute("update", binding, snapshot=auto)["state"], "published")
        live_patch = next(c[2] for c in self.calls if c[0] == "PATCH")
        self.assertEqual(live_patch["should_auto_renew"], "true")

    def test_saved_renewal_default_is_sent_when_listing_on_etsy(self):
        with patch("anteroom.services.user_settings.get_listing_field_defaults",
                   return_value={"etsy_specifics.renewalOption": {"value": "Automatic", "label": "Automatic"}}):
            record = self.list()
        self.assertEqual(record["state"], "published", record)
        created = next(c[2] for c in self.calls if c[0] == "POST" and c[1].endswith("/listings"))
        self.assertEqual(created["should_auto_renew"], "true")

    def test_live_update_check_verifies_renewal_option_when_specified(self):
        manual = {**copy.deepcopy(LISTING), "etsy_specifics": {**LISTING["etsy_specifics"], "renewalOption": "Manual"}}
        auto = {**copy.deepcopy(LISTING), "etsy_specifics": {**LISTING["etsy_specifics"], "renewalOption": "Automatic"}}
        binding = {}
        self.assertEqual(self.execute("save_draft", binding, snapshot=manual)["state"], "draft")
        self.assertEqual(self.execute("publish", binding, snapshot=manual)["state"], "published")
        self.assertIs(self.remote["should_auto_renew"], False)

        # If a renewal-only live update PATCH timed out and Etsy kept Manual, check must not report success.
        check_binding = {**binding, "action": "update"}
        missed = asyncio.run(etsy_listings.check(auto, check_binding, URL))
        self.assertFalse(missed["ok"])

        # Once Etsy reflects Automatic, check confirms the update.
        self.remote["should_auto_renew"] = True
        confirmed = asyncio.run(etsy_listings.check(auto, check_binding, URL))
        self.assertTrue(confirmed["ok"])
        self.assertEqual(confirmed["state"], "published")

        # When the snapshot does not specify a renewal option, check still succeeds regardless of remote value.
        self.remote["should_auto_renew"] = False
        unspecified = asyncio.run(etsy_listings.check(LISTING, check_binding, URL))
        self.assertTrue(unspecified["ok"])

    def test_save_draft_replaces_deleted_etsy_draft(self):
        saved = self.client.post(self.base + "/draft", json={"revision_id": self.rev.id})
        self.assertEqual(saved.status_code, 200, saved.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()
        self.assertEqual(self.record()["draft_url"], URL)

        # Seller deletes the draft in Etsy.
        self.deleted_ids = {"123456"}
        self.next_listing_id = 654321
        self.calls.clear()

        replaced = self.client.post(self.base + "/draft", json={"revision_id": self.rev.id})
        self.assertEqual(replaced.status_code, 200, replaced.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()
        record = self.record()
        self.assertEqual(record["state"], "draft", record)
        self.assertEqual(record["draft_url"], etsy_listings.edit_url("654321"))
        self.assertIsNone(record.get("error"))
        self.assertEqual([c[0] for c in self.writes()], ["POST", "POST", "POST"])

    def test_list_replaces_deleted_etsy_draft_in_same_job(self):
        saved = self.client.post(self.base + "/draft", json={"revision_id": self.rev.id})
        self.assertEqual(saved.status_code, 200, saved.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()
        self.assertEqual(self.record()["draft_url"], URL)

        # Seller deletes the draft in Etsy, then clicks List on the unchanged revision.
        self.deleted_ids = {"123456"}
        self.next_listing_id = 654321
        self.calls.clear()

        record = self.list()
        self.assertEqual(record["state"], "published", record)
        self.assertEqual(record["draft_url"], etsy_listings.edit_url("654321"))
        self.assertEqual(record["listing_url"], "https://www.etsy.com/listing/654321")
        self.assertIsNone(record.get("error"))
        self.assertEqual(
            [(m, p) for m, p, *_ in self.writes()],
            [
                ("POST", "shops/123/listings"),
                ("POST", "shops/123/listings/654321/images"),
                ("POST", "shops/123/listings/654321/images"),
                ("PATCH", "shops/123/listings/654321"),
            ],
        )

    def test_list_replaces_removed_etsy_draft_after_revision_edit(self):
        saved = self.client.post(self.base + "/draft", json={"revision_id": self.rev.id})
        self.assertEqual(saved.status_code, 200, saved.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()

        # Draft is marked removed on Etsy and listing has a new revision (so List plans save_draft + publish).
        self.remote["state"] = "removed"
        self.next_listing_id = 777888
        updated = {**copy.deepcopy(LISTING), "price": 55}
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, updated, "seller")
        self.calls.clear()

        record = self.list()
        self.assertEqual(record["state"], "published", record)
        self.assertEqual(record["draft_url"], etsy_listings.edit_url("777888"))
        self.assertEqual(record["listing_url"], "https://www.etsy.com/listing/777888")

    def test_update_on_deleted_live_etsy_listing_never_creates_replacement(self):
        record = self.list()
        self.assertEqual(record["state"], "published", record)
        self.deleted_ids = {"123456"}
        self.next_listing_id = 999111
        self.calls.clear()

        response = self.client.post(self.base + "/update", json={"revision_id": self.rev.id, "confirm": True})
        self.assertEqual(response.status_code, 200, response.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()
        after = self.record()
        self.assertEqual(after["state"], "published")
        self.assertIn("deleted in Etsy", after.get("error") or "")
        self.assertFalse(self.writes())

    def test_check_settles_deleted_etsy_draft_to_not_saved(self):
        saved = self.client.post(self.base + "/draft", json={"revision_id": self.rev.id})
        self.assertEqual(saved.status_code, 200, saved.text)
        while self.launched:
            asyncio.run(self.launched.pop(0))
        self.db.expire_all()

        # Mark the record unsettled as if a reply was lost, and delete the draft in Etsy.
        MarketplaceListingRepo(self.db).save(self.conv.id, "etsy", {"state": "unknown", "action": "publish"})
        self.deleted_ids = {"123456"}
        self.calls.clear()

        checked = self.client.post(self.base + "/check", json={})
        self.assertEqual(checked.status_code, 200, checked.text)
        self.db.expire_all()
        record = self.record()
        self.assertEqual(record["state"], "not_saved", record)
        self.assertIsNone(record.get("draft_url"))
        self.assertFalse(self.writes())


class RelayMultipartTest(unittest.IsolatedAsyncioTestCase):
    async def test_form_and_photo_bytes_reach_the_relay_without_json_wrapping(self):
        requests = []
        async def handle(request):
            requests.append(request)
            return httpx.Response(201, json={"listing_image_id": 1})
        real_client = httpx.AsyncClient
        with patch.object(relay_client, "ensure_device", new_callable=AsyncMock, return_value={"token": "test-only"}), \
             patch.object(relay_client.httpx, "AsyncClient", side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs)):
            await relay_client.relay_request("POST", "/studio/etsy/v3/application/shops/123/listings/456/images",
                                             data={"rank": "1"}, files={"image": ("test.jpg", io.BytesIO(b"photo-bytes"), "image/jpeg")})
        self.assertIn("multipart/form-data; boundary=", requests[0].headers["content-type"])
        self.assertIn(b"photo-bytes", requests[0].content)
        self.assertIn(b'name="rank"', requests[0].content)


class EtsyVideoTest(EtsyListingsTest):
    """Listing videos on Etsy, through the same fake shop. Only the video tests run here."""

    def setUp(self):
        import hashlib

        from anteroom.services import listing_videos

        super().setUp()
        self.videos = []
        self.enterContext(patch.object(listing_videos, "VIDEOS_DIR", Path(self.temp)))
        Path(self.temp, "clip.video").write_bytes(b"clip-bytes")
        self.video = {"id": "vid1", "stored_filename": "clip.video", "size_bytes": 10, "mime_type": "video/mp4",
                      "duration_seconds": 8, "checksum": hashlib.sha256(b"clip-bytes").hexdigest()}
        self.snapshot = {**copy.deepcopy(LISTING), "_native_video": self.video}
        self.snapshot["etsy_specifics"]["videoId"] = "vid1"

    def video_writes(self):
        return [call for call in self.calls if "/videos" in call[1] and call[0] != "GET"]

    def save(self, binding, snapshot=None):
        return self.execute("save_draft", binding, snapshot=copy.deepcopy(snapshot or self.snapshot))

    def test_save_draft_uploads_the_video_once_and_reads_it_back(self):
        binding = {}
        result = self.save(binding)
        self.assertTrue(result["ok"], result)
        uploads = [call for call in self.video_writes() if call[0] == "POST"]
        self.assertEqual(len(uploads), 1)
        self.assertTrue(uploads[0][3], "the file goes as multipart")
        self.assertEqual(uploads[0][2]["name"], "vid1.mp4")
        self.assertEqual(binding["etsy_video"], {"checksum": self.video["checksum"], "video_id": "5001"})
        self.calls.clear()
        self.assertTrue(self.save(binding)["ok"])
        self.assertFalse(self.video_writes(), "saving the same revision again uploads nothing")

    def test_a_lost_upload_reply_is_adopted_not_repeated(self):
        binding = {}
        self.assertTrue(self.save(binding)["ok"])
        self.calls.clear()
        binding["etsy_video"] = {"checksum": self.video["checksum"], "pending": True}
        self.assertTrue(self.save(binding)["ok"])
        self.assertFalse(self.video_writes())
        self.assertEqual(binding["etsy_video"]["video_id"], "5001")
        self.videos.append({"video_id": 7000, "video_state": "active"})
        binding["etsy_video"] = {"checksum": self.video["checksum"], "pending": True}
        result = self.save(binding)
        self.assertFalse(result["ok"])
        self.assertIn("more than one video", result["error"])

    def test_a_removed_video_is_attached_again_without_uploading(self):
        binding = {}
        self.assertTrue(self.save(binding)["ok"])
        self.videos[0]["video_state"] = "inactive"
        self.calls.clear()
        self.assertTrue(self.save(binding)["ok"])
        self.assertEqual([call[2] for call in self.video_writes()], [{"video_id": "5001"}])

    def test_clearing_deletes_the_video_and_a_new_file_replaces_it(self):
        binding = {}
        self.assertTrue(self.save(binding)["ok"])
        cleared = copy.deepcopy(self.snapshot)
        cleared["etsy_specifics"]["videoId"] = ""
        cleared["_native_video"] = None
        self.calls.clear()
        self.assertTrue(self.save(binding, cleared)["ok"])
        self.assertEqual([call[:2] for call in self.video_writes()], [("DELETE", "shops/123/listings/123456/videos/5001")])
        self.assertIsNone(binding["etsy_video"])
        Path(self.temp, "clip.video").write_bytes(b"clip-bytes")
        self.assertTrue(self.save(binding)["ok"])
        self.assertEqual([video["video_state"] for video in self.videos], ["deleted", "active"])

    def test_publish_refuses_a_flagged_or_missing_video(self):
        binding = {}
        self.assertTrue(self.save(binding)["ok"])
        self.videos[0]["video_state"] = "flagged"
        self.calls.clear()
        result = self.execute("publish", binding, snapshot=copy.deepcopy(self.snapshot))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "missing_fields")
        self.assertEqual(result["fields"][0]["field"], "etsy_specifics.videoId")
        self.assertFalse(self.writes())
        result = self.save(binding)
        self.assertFalse(result["ok"])
        self.assertIn("flagged", result["error"])

    def test_publish_lists_with_the_active_video(self):
        binding = {}
        self.assertTrue(self.save(binding)["ok"])
        result = self.execute("publish", binding, snapshot=copy.deepcopy(self.snapshot))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "published")

    def test_check_matches_the_video_without_writing(self):
        binding = {}
        self.assertTrue(self.save(binding)["ok"])
        binding["action"] = "save_draft"
        self.calls.clear()
        self.assertTrue(asyncio.run(etsy_listings.check(self.snapshot, binding, URL))["ok"])
        self.videos[0]["video_state"] = "deleted"
        self.assertFalse(asyncio.run(etsy_listings.check(self.snapshot, binding, URL))["ok"])
        self.assertFalse(self.writes())

    def test_a_changed_file_never_reaches_etsy(self):
        Path(self.temp, "clip.video").write_bytes(b"other-byte")
        binding = {}
        result = self.save(binding)
        self.assertFalse(result["ok"])
        self.assertIn("changed", result["error"])
        self.assertFalse([call for call in self.video_writes() if call[0] == "POST"])


# Only the video tests run in the subclass; the inherited ones already ran above.
for _name in [name for name in vars(EtsyListingsTest) if name.startswith("test_")]:
    setattr(EtsyVideoTest, _name, None)
