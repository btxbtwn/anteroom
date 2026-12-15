from __future__ import annotations

import asyncio
import json
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from anteroom.database import get_db
from anteroom.main import app
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo
from anteroom.services.marketplace_delist import _delete_ebay as REAL_DELETE_EBAY
from anteroom.services.marketplace_delist import _delete_etsy as REAL_DELETE_ETSY
from anteroom.services.marketplace_delist import listing_id
from anteroom.services.sale_delist_followup import still_listed
from anteroom.services.vendoo_import import merge_notes, parse_notes

URLS = {
    "ebay": "https://www.ebay.com/itm/377507697747",
    "etsy": "https://www.etsy.com/listing/4578284433/vintage-tee",
    "poshmark": "https://poshmark.com/listing/Vintage-Tee-6aae234280cb08338a8cb591",
    "mercari": "https://www.mercari.com/us/item/m70565754838",
    "depop": "https://www.depop.com/products/shop-classic-tee-136d/",
}


class MarketplaceDelistTest(unittest.TestCase):
    @pytest.fixture(autouse=True)
    def _inject_migrated_engine(self, migrated_engine):
        self._migrated_engine = migrated_engine

    def setUp(self):
        engine = self._migrated_engine
        if os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
            self.assertEqual(engine.dialect.name, "postgresql")
        self.db = sessionmaker(bind=engine)()
        app.dependency_overrides[get_db] = lambda: self.db
        # Delist and Check sales open their own sessions on worker threads.
        self.enterContext(patch("anteroom.database.SessionLocal", sessionmaker(bind=engine)))
        self.client = TestClient(app)
        self.conv = ConversationRepo(self.db).create(title="Vintage tee")
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": URLS})
        self.db.commit()
        self.base = f"/api/conversations/{self.conv.id}/marketplace-listings"
        self.bridge = self.enterContext(patch("anteroom.services.marketplace_delist.browser_bridge.request", new_callable=AsyncMock))
        self.bridge.return_value = {"ok": True, "state": "deleted"}
        self.enterContext(patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=True)))
        self.ebay = self.enterContext(patch("anteroom.services.marketplace_delist._delete_ebay", new_callable=AsyncMock))
        self.ebay.return_value = {"ok": True, "state": "deleted"}
        self.etsy = self.enterContext(patch("anteroom.services.marketplace_delist._delete_etsy", new_callable=AsyncMock))
        self.etsy.return_value = {"ok": True, "state": "deleted"}

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()

    def test_listing_ids_come_from_each_marketplace_link(self):
        self.assertEqual({m: listing_id(m, u) for m, u in URLS.items()}, {
            "ebay": "377507697747", "etsy": "4578284433", "poshmark": "6aae234280cb08338a8cb591",
            "mercari": "m70565754838", "depop": "shop-classic-tee-136d"})
        self.assertIsNone(listing_id("ebay", "https://evil.example/itm/377507697747"))
        self.assertIsNone(listing_id("mercari", "https://www.mercari.com/us/item/m1/../x"))

    def test_lists_every_live_marketplace(self):
        result = self.client.get(self.base).json()
        self.assertEqual(set(result), set(URLS))
        self.assertTrue(all(entry["state"] == "live" and not entry["sold_here"] for entry in result.values()))

    def test_delist_needs_confirmation_and_named_marketplaces(self):
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["poshmark"]}).status_code, 400)
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": [], "confirm": True}).status_code, 422)
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["whatnot"], "confirm": True}).status_code, 400)
        self.bridge.assert_not_called()
        self.ebay.assert_not_called()

    def test_delist_deletes_only_the_named_marketplaces(self):
        result = self.client.post(f"{self.base}/delist", json={"marketplaces": ["poshmark", "ebay"], "confirm": True})
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json()
        self.assertEqual((body["poshmark"]["state"], body["ebay"]["state"], body["mercari"]["state"]), ("deleted", "deleted", "live"))
        self.assertEqual(self.bridge.call_count, 1)
        args = self.bridge.call_args.args
        self.assertEqual(args[1], "marketplace.delete")
        self.assertEqual(args[2], {"marketplace": "poshmark", "listing_id": "6aae234280cb08338a8cb591", "confirm": True})
        self.ebay.assert_awaited_once()
        # The listing ID, and the eBay record that says whether it is a group with variations.
        self.assertEqual(self.ebay.await_args.args[0], "377507697747")
        self.assertIsInstance(self.ebay.await_args.args[1], dict)
        self.etsy.assert_not_called()

    def test_poshmark_delist_keeps_the_site_of_the_saved_listing(self):
        canadian = URLS["poshmark"].replace("poshmark.com", "poshmark.ca")
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {**URLS, "poshmark": canadian}})
        self.db.commit()
        result = self.client.post(f"{self.base}/delist", json={"marketplaces": ["poshmark"], "confirm": True})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.bridge.await_args.args[2], {
            "marketplace": "poshmark", "listing_id": "6aae234280cb08338a8cb591",
            "seller_region": "CA", "confirm": True,
        })

    def test_the_marketplace_it_sold_on_is_never_deleted(self):
        self.db.add(MarketplaceSale(marketplace="ebay", order_id="o1", line_id="l1", conversation_id=self.conv.id))
        self.db.commit()
        self.assertTrue(self.client.get(self.base).json()["ebay"]["sold_here"])
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["ebay"], "confirm": True}).status_code, 409)
        self.conv.notes = merge_notes(self.conv.notes, {"vendooSale": {"marketplace": "depop"}})
        self.db.commit()
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari", "depop"], "confirm": True}).status_code, 409)
        self.ebay.assert_not_called()
        self.bridge.assert_not_called()

    def _store_vendoo_dates(self, dates: dict) -> None:
        """Write the dates straight into the notes, the way an older import left them."""
        notes = json.loads(self.conv.notes)
        notes["vendooDates"] = dates
        self.conv.notes = json.dumps(notes)
        self.db.commit()

    def test_a_zero_sold_date_from_vendoo_is_not_a_sale(self):
        """Vendoo's "never sold" zero must not read as a Poshmark sale in 1970."""
        self._store_vendoo_dates({
            "listed": "2026-09-27T18:59:11+00:00",
            "sold": "1970-01-01T00:00:00+00:00",
            "soldByMarketplace": {"poshmark": "1970-01-01T00:00:00+00:00"},
        })
        entry = self.client.get(self.base).json()["poshmark"]
        self.assertFalse(entry["sold_here"])
        self.assertEqual(entry["state"], "live")
        gone = self.client.post(f"{self.base}/delist", json={"marketplaces": ["poshmark"], "confirm": True})
        self.assertEqual(gone.status_code, 200, gone.text)

    def test_a_real_sold_date_from_vendoo_still_blocks_that_marketplace(self):
        self._store_vendoo_dates({
            "sold": "2026-08-02T00:00:00+00:00",
            "soldByMarketplace": {"poshmark": "2026-08-02T00:00:00+00:00"},
        })
        self.assertTrue(self.client.get(self.base).json()["poshmark"]["sold_here"])
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["poshmark"], "confirm": True}).status_code, 409)
        self.bridge.assert_not_called()

    def test_lost_delist_reply_is_verified_later_without_another_delete(self):
        from datetime import datetime

        from anteroom.models.marketplace_listing import MarketplaceListing
        from anteroom.services import marketplace_delist
        from anteroom.services.browser_bridge import BrowserBridgeError

        item = listing_id("depop", URLS["depop"])
        self.bridge.side_effect = [BrowserBridgeError("Disconnected"), {"finished": True, "result": {
            "ok": True, "listing_id": item, "state": "deleted"}}]
        reply = self.client.post(f"{self.base}/delist", json={"marketplaces": ["depop"], "confirm": True})
        self.assertEqual(reply.json()["depop"]["verification"], "checking")
        row = self.db.query(MarketplaceListing).filter_by(conversation_id=self.conv.id, marketplace="depop").one()
        row.removal_check_at = datetime(2020, 1, 1)
        self.db.commit()
        asyncio.run(marketplace_delist.reconcile_removals())
        self.db.expire_all()
        verified = self.client.get(self.base).json()["depop"]
        self.assertTrue(verified["already_gone"])
        self.assertEqual(verified["state"], "deleted")
        self.assertEqual([call.args[1] for call in self.bridge.await_args_list],
                         ["marketplace.delete", "marketplace.result"])
        self.assertNotIn("confirm", self.bridge.await_args.args[2])

    def test_a_failure_is_recorded_and_others_still_run(self):
        self.bridge.side_effect = [{"ok": False, "error": "Poshmark rejected the delete (HTTP 500)."}, {"ok": True, "state": "deleted"}]
        body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["poshmark", "mercari"], "confirm": True}).json()
        self.assertEqual(body["poshmark"]["state"], "failed")
        self.assertIn("HTTP 500", body["poshmark"]["error"])
        self.assertEqual(body["mercari"]["state"], "deleted")

    def test_a_newer_listing_after_a_delete_is_live_again(self):
        self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True})
        self.db.expire_all()  # the delist wrote through its own session
        self.assertEqual(self.client.get(self.base).json()["mercari"]["state"], "deleted")
        MarketplaceListingRepo(self.db).save(self.conv.id, "mercari", {
            "state": "published", "listing_url": "https://www.mercari.com/us/item/m99999999999",
        })
        self.db.commit()
        self.assertEqual(self.client.get(self.base).json()["mercari"]["state"], "live")

    def test_delist_does_not_revive_an_older_imported_link(self):
        current_url = "https://www.depop.com/products/shop-classic-tee-relisted/"
        MarketplaceListingRepo(self.db).save(self.conv.id, "depop", {
            "state": "published", "listing_url": current_url,
        })
        self.db.add(MarketplaceSale(marketplace="ebay", order_id="sold", line_id="sold-line",
                                    conversation_id=self.conv.id, listing_id=listing_id("ebay", URLS["ebay"])))
        self.db.add(MarketplaceSale(marketplace="depop", order_id="old-sale", line_id="old-line",
                                    conversation_id=self.conv.id, listing_id="shop-classic-tee-previous",
                                    received_at=datetime(2020, 1, 1)))
        self.db.commit()
        self.assertIn("depop", {entry["marketplace"] for entry in still_listed(self.db)[0]["stillListed"]})

        response = self.client.post(f"{self.base}/delist", json={"marketplaces": ["depop"], "confirm": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.bridge.await_args.args[2]["listing_id"], listing_id("depop", current_url))
        self.db.expire_all()
        entry = self.client.get(self.base).json()["depop"]
        self.assertEqual((entry["state"], entry["url"]), ("deleted", current_url))
        self.assertFalse(entry["sold_here"])
        self.assertIn("depop", self._row()["removed_marketplaces"])
        self.assertNotIn("depop", {entry["marketplace"] for entry in still_listed(self.db)[0]["stillListed"]})

    def test_marking_listed_links_the_pasted_listing_without_touching_the_marketplace(self):
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {"ebay": URLS["ebay"]}})
        self.db.commit()
        bad = self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": "https://evil.example/us/item/m1"})
        self.assertEqual(bad.status_code, 400)
        body = self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": URLS["mercari"]}).json()
        self.assertEqual((body["mercari"]["listing_id"], body["mercari"]["source"], body["mercari"]["state"]), ("m70565754838", "seller", "live"))
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()["mercari"]["state"], "deleted")
        # The seller looked and the deleted listing is still there: linking it again needs that confirmation.
        self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": URLS["mercari"], "relink_deleted": True})
        self.assertEqual(self.client.get(self.base).json()["mercari"]["state"], "live")
        self.ebay.assert_not_called()

    def test_depop_app_share_page_links_to_the_canonical_product(self):
        share = "https://depop.app.link/example"
        def answer(request):
            self.assertEqual(str(request.url), share)
            return httpx.Response(200, text='<meta property="og:url" content="https://www.depop.com/products/shop-jeans/?utm_source=share">')

        client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        with patch("anteroom.services.depop_share_link.httpx.AsyncClient", return_value=client):
            result = self.client.post(f"{self.base}/depop/mark", json={"state": "listed", "url": share})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["depop"]["url"], "https://www.depop.com/products/shop-jeans/")
        self.assertEqual(result.json()["depop"]["listing_id"], "shop-jeans")

    def test_marking_listed_with_the_link_anteroom_deleted_needs_confirmation(self):
        self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": URLS["mercari"]})
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()["mercari"]["state"], "deleted")
        refused = self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": URLS["mercari"] + "?ref=share"})
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.headers.get("X-Anteroom-Reason"), "deleted_listing")
        self.assertIn("Anteroom delisted this Mercari listing", refused.json()["detail"])
        self.assertEqual(self.client.get(self.base).json()["mercari"]["state"], "deleted")
        # The seller looked and it is still there: an explicit confirmation links it.
        relinked = self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": URLS["mercari"], "relink_deleted": True})
        self.assertEqual(relinked.status_code, 200, relinked.text)
        self.assertEqual(relinked.json()["mercari"]["state"], "live")
        self.ebay.assert_not_called()

    def test_a_new_link_replaces_a_deleted_listing_without_confirmation(self):
        self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": URLS["mercari"]})
        self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True})
        replaced = self.client.post(f"{self.base}/mercari/mark", json={"state": "listed", "url": "https://www.mercari.com/us/item/m11111111111"})
        self.assertEqual(replaced.status_code, 200, replaced.text)
        entry = replaced.json()["mercari"]
        self.assertEqual((entry["listing_id"], entry["state"]), ("m11111111111", "live"))
        self.db.expire_all()
        self.assertNotIn("mercari", parse_notes(self.conv.notes).get("marketplaceDelists", {}))

    def test_a_seller_linked_listing_matches_relay_sales(self):
        from anteroom.services.relay_sales import find_listing

        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {}})
        self.db.commit()
        self.assertIsNone(find_listing(self.db, "ebay", "377507697747"))
        self.client.post(f"{self.base}/ebay/mark", json={"state": "listed", "url": URLS["ebay"]})
        self.assertEqual(find_listing(self.db, "ebay", "377507697747").id, self.conv.id)

    def test_linking_a_listing_already_attached_to_another_item_is_refused(self):
        other = ConversationRepo(self.db).create(title="Duplicate import")
        response = self.client.post(f"/api/conversations/{other.id}/marketplace-listings/ebay/mark",
                                    json={"state": "listed", "url": "https://ebay.co.uk/itm/377507697747?tracking=private"})
        self.assertEqual(response.status_code, 409)
        self.db.refresh(other)
        self.assertNotIn("marketplaceMarks", parse_notes(other.notes))
        self.ebay.assert_not_called()
        self.bridge.assert_not_called()

    def test_seller_link_is_normalized_and_can_be_saved_again_for_the_same_item(self):
        response = self.client.post(f"{self.base}/ebay/mark",
                                    json={"state": "listed", "url": "https://ebay.com/itm/377507697747?tracking=private#details"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["ebay"]["url"], URLS["ebay"])
        self.assertEqual(self.client.post(f"{self.base}/ebay/mark", json={"state": "listed", "url": URLS["ebay"]}).status_code, 200)

    def test_a_direct_listing_matches_relay_sales(self):
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
        from anteroom.services.relay_sales import find_listing

        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {}})
        self.db.commit()
        self.assertIsNone(find_listing(self.db, "ebay", "377507697747"))
        MarketplaceListingRepo(self.db).save(self.conv.id, "ebay", {"state": "published", "listing_url": URLS["ebay"]})
        self.assertEqual(find_listing(self.db, "ebay", "377507697747").id, self.conv.id)

    def test_marking_sold_blocks_delist_and_marking_listed_clears_an_older_sale(self):
        body = self.client.post(f"{self.base}/depop/mark", json={"state": "sold"}).json()
        self.assertTrue(body["depop"]["sold_here"])
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["depop"], "confirm": True}).status_code, 409)
        self.db.add(MarketplaceSale(marketplace="ebay", order_id="o1", line_id="l1", conversation_id=self.conv.id))
        self.db.commit()
        self.assertFalse(self.client.post(f"{self.base}/ebay/mark", json={"state": "listed", "url": URLS["ebay"]}).json()["ebay"]["sold_here"])

    def test_marking_not_listed_hides_the_link_until_a_different_listing_appears(self):
        self.assertNotIn("poshmark", self.client.post(f"{self.base}/poshmark/mark", json={"state": "not_listed"}).json())
        notes = parse_notes(self.conv.notes)
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {
            **notes["vendooListingUrls"], "poshmark": "https://poshmark.com/listing/Tee-7aae234280cb08338a8cb592"}})
        self.db.commit()
        self.assertEqual(self.client.get(self.base).json()["poshmark"]["listing_id"], "7aae234280cb08338a8cb592")
        self.assertEqual(self.client.post(f"{self.base}/whatnot/mark", json={"state": "sold"}).status_code, 400)
        self.assertEqual(self.client.post(f"{self.base}/ebay/mark", json={"state": "gone"}).status_code, 400)

    def test_marks_settle_unconfirmed_records_and_wait_only_for_a_running_one(self):
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
        from anteroom.services.api_job_lock import claim_api_job, release_api_job

        records = MarketplaceListingRepo(self.db)
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {}})
        self.db.commit()
        records.save(self.conv.id, "depop", {"state": "published", "listing_url": URLS["depop"]})
        records.save(self.conv.id, "mercari", {"state": "unknown", "job_id": "j1", "draft_url": "https://www.mercari.com/sell/draft/x/"})
        records.save(self.conv.id, "poshmark", {"state": "publishing", "job_id": "j2"})
        self.assertNotIn("depop", self.client.post(f"{self.base}/depop/mark", json={"state": "not_listed"}).json())
        self.assertEqual(records.get(self.conv.id, "depop")["state"], "not_saved")
        # The seller looked: an unconfirmed Mercari listing that is not there goes back to its draft.
        self.assertEqual(self.client.post(f"{self.base}/mercari/mark", json={"state": "not_listed"}).status_code, 200)
        self.assertEqual(records.get(self.conv.id, "mercari")["state"], "draft")
        claim_api_job(self.db, "j2")
        try:
            self.assertEqual(self.client.post(f"{self.base}/poshmark/mark", json={"state": "sold"}).status_code, 409)
        finally:
            release_api_job("j2")
        listed = self.client.post(f"{self.base}/poshmark/mark", json={"state": "listed", "url": URLS["poshmark"]})
        self.assertEqual(listed.json()["poshmark"]["listing_id"], "6aae234280cb08338a8cb591")
        self.assertEqual(records.get(self.conv.id, "poshmark")["state"], "published")

    def test_marking_listed_revives_a_record_reset_to_draft(self):
        """A publish Anteroom could not confirm is reset to draft; the seller's Looked mark still makes it live."""
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
        from anteroom.services.native_marketplaces import reset

        records = MarketplaceListingRepo(self.db)
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {}})
        self.db.commit()
        records.save(self.conv.id, "depop", {"state": "unknown", "job_id": "j3", "action": "publish",
                                              "draft_url": "https://www.depop.com/sellinghub/drafts/edit/abc/"})
        # What the seller's "I checked it myself" does: the draft is all that is left.
        self.assertEqual(reset(self.conv.id, "depop", self.db)["state"], "draft")
        body = self.client.post(f"{self.base}/depop/mark", json={"state": "listed", "url": URLS["depop"]}).json()
        self.assertIn("depop", body)
        self.assertEqual(records.get(self.conv.id, "depop")["state"], "published")
        self.assertEqual(body["depop"]["listing_id"], "shop-classic-tee-136d")
        self.assertIn("depop", self.client.get(f"{self.base}").json())

    def test_marking_sold_does_not_revive_a_settled_draft(self):
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        records = MarketplaceListingRepo(self.db)
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {}})
        self.db.commit()
        records.save(self.conv.id, "depop", {"state": "draft", "draft_url": "https://www.depop.com/sellinghub/drafts/edit/abc/"})
        self.client.post(f"{self.base}/depop/mark", json={"state": "sold"})
        self.assertEqual(records.get(self.conv.id, "depop")["state"], "draft")

    def test_delist_holds_the_automation_slot_and_keeps_the_marketplace_message(self):
        from anteroom.repositories.queries import JobRepo

        seen = []

        async def delete(job, kind, payload, timeout):
            seen.append([j.current_step for j in JobRepo(self.db).get_running()])
            return {"ok": False, "error": "Mercari did not delete it.", "marketplace_message": "Item is in a transaction. token=abc"}

        self.bridge.side_effect = delete
        result = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()
        self.assertEqual(seen, [["native_delist"]])
        self.assertEqual(result["mercari"]["state"], "failed")
        self.assertEqual(result["mercari"]["marketplace_message"], "Item is in a transaction. token=[redacted]")
        self.assertFalse(JobRepo(self.db).get_running())
        JobRepo(self.db).create(self.conv.id, "r", {}, status="dispatched", current_step="vendoo_api_create")
        self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["ebay"], "confirm": True}).status_code, 409)


    def test_browser_marketplaces_need_chrome(self):
        with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
            self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["depop"], "confirm": True}).status_code, 409)
            self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["facebook"], "confirm": True}).status_code, 400)
            self.assertEqual(self.client.post(f"{self.base}/delist", json={"marketplaces": ["etsy"], "confirm": True}).status_code, 200)


    def _status(self):
        from anteroom.services.item_status import status_for

        self.db.expire_all()
        conv = ConversationRepo(self.db).get(self.conv.id)
        return status_for(self.db, conv.id, parse_notes(conv.notes)).status

    def _delist_everywhere(self):
        result = self.client.post(f"{self.base}/delist", json={"marketplaces": list(URLS), "confirm": True})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(all(entry["state"] == "deleted" for entry in result.json().values()), result.text)

    def test_delist_everywhere_moves_vendoo_active_item_to_draft(self):
        self.conv.notes = merge_notes(self.conv.notes, {"vendooStatus": "active", "vendooMarketplaces": list(URLS)})
        self.db.commit()
        self.assertEqual(self._status(), "active")
        self._delist_everywhere()
        self.assertEqual(self._status(), "draft")

    def test_delist_everywhere_moves_item_marked_listed_to_draft(self):
        for marketplace in ("ebay", "poshmark"):
            response = self.client.post(f"{self.base}/{marketplace}/mark", json={"state": "listed", "url": URLS[marketplace]})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._status(), "active")
        self._delist_everywhere()
        self.assertEqual(self._status(), "draft")

    def test_delist_everywhere_moves_directly_listed_item_to_draft(self):
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        for marketplace, url in URLS.items():
            MarketplaceListingRepo(self.db).save(self.conv.id, marketplace, {
                "state": "published", "listing_url": url, "listing_id": listing_id(marketplace, url)})
        self.assertEqual(self._status(), "active")
        self._delist_everywhere()
        self.assertEqual(self._status(), "draft")

    # Another cross-lister (or the seller, on the marketplace itself) can remove
    # the other listings first. Delist then finds them gone: each reads Delisted,
    # while the sale, the Sold status and every other marketplace stand.
    ALREADY = {"ok": True, "state": "deleted", "already": True}

    def _sold_on_depop_with_imported_snapshot(self) -> str:
        """Sold on Depop; the frozen Vendoo snapshot still calls it listed everywhere."""
        self.conv.notes = merge_notes(self.conv.notes, {"vendooStatus": "active", "vendooMarketplaces": list(URLS)})
        sale = MarketplaceSale(marketplace="depop", order_id="d1", line_id="d1-line", listing_id="shop-classic-tee-136d",
                               quantity=1, conversation_id=self.conv.id)
        self.db.add(sale)
        self.db.commit()
        return sale.id

    def _answer_by_marketplace(self, answers: dict) -> None:
        self.bridge.side_effect = lambda _job, _kind, payload, **_: answers[payload["marketplace"]]

    def _sales(self) -> list[tuple]:
        self.db.expire_all()
        return sorted((sale.id, sale.marketplace, sale.order_status, sale.state, sale.quantity)
                      for sale in self.db.query(MarketplaceSale).filter_by(conversation_id=self.conv.id))

    def _row(self) -> dict:
        """The item's inventory row, as the sidebar reads it (that read also brings its stored label up to date)."""
        self.db.expire_all()
        response = self.client.get("/api/conversations")
        self.assertEqual(response.status_code, 200, response.text)
        return next(row for row in response.json() if row["id"] == self.conv.id)

    def _states(self) -> dict:
        self.db.expire_all()
        return {name: entry["state"] for name, entry in self.client.get(self.base).json().items()}

    def test_listings_already_removed_elsewhere_read_delisted_and_the_sale_stands(self):
        self._sold_on_depop_with_imported_snapshot()
        sales = self._sales()
        self.assertEqual(self._status(), "sold")
        self.ebay.return_value = self.ALREADY
        self.etsy.return_value = self.ALREADY
        self._answer_by_marketplace({
            "poshmark": self.ALREADY,
            "mercari": {"ok": False, "error": "Mercari asked to sign in again. Reconnect Mercari in Anteroom.", "error_code": "signed_out"},
        })
        body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["ebay", "etsy", "poshmark", "mercari"], "confirm": True})
        self.assertEqual(body.status_code, 200, body.text)
        states = {name: entry["state"] for name, entry in body.json().items()}
        self.assertEqual(states, {"ebay": "deleted", "etsy": "deleted", "poshmark": "deleted", "mercari": "failed", "depop": "live"})
        # A sign-in failure is never taken for "already gone": Mercari is still on the item, with the reason.
        self.assertIn("sign in again", body.json()["mercari"]["error"])
        self.assertTrue(body.json()["depop"]["sold_here"])
        self.assertNotIn("depop", [call.args[2]["marketplace"] for call in self.bridge.call_args_list])
        self.assertEqual(self._status(), "sold")
        self.assertEqual(self._sales(), sales)
        row = self._row()
        self.assertEqual(row["status"], "sold")
        self.assertEqual(set(row["removed_marketplaces"]), {"ebay", "etsy", "poshmark"})

        # Repeating it is safe: the same listings stay Delisted, and nothing about the sale changes.
        again = self.client.post(f"{self.base}/delist", json={"marketplaces": ["ebay", "poshmark"], "confirm": True})
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual((again.json()["ebay"]["state"], again.json()["poshmark"]["state"], again.json()["mercari"]["state"]),
                         ("deleted", "deleted", "failed"))
        # Once the seller reconnects Mercari, it finds that listing gone too.
        self._answer_by_marketplace({"mercari": self.ALREADY})
        last = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True})
        self.assertEqual(last.json()["mercari"]["state"], "deleted")
        self.assertEqual(self._status(), "sold")
        self.assertEqual(self._sales(), sales)
        self.assertEqual(set(self._row()["removed_marketplaces"]), {"ebay", "etsy", "poshmark", "mercari"})

    def test_the_delist_after_a_sale_records_listings_already_gone_as_delisted(self):
        from anteroom.services import marketplace_accounts

        sale_id = self._sold_on_depop_with_imported_snapshot()
        sales = self._sales()
        self.ebay.return_value = self.ALREADY
        # The connected Etsy shop doesn't own this listing: refused, never counted as gone.
        self.etsy.side_effect = ValueError("This Etsy listing belongs to another shop. Connect the shop that owns it.")
        self._answer_by_marketplace({"poshmark": self.ALREADY, "mercari": self.ALREADY})
        with patch("anteroom.services.user_settings.autodelist_enabled", return_value=True), \
                patch("anteroom.services.mac_workspace.account_shown", return_value=False):
            notes = asyncio.run(marketplace_accounts.autodelist_for_sales(
                [sale_id], session_factory=sessionmaker(bind=self.db.get_bind())))
        self.assertIn("Etsy could not be delisted", notes[sale_id])
        self.assertEqual(sorted(call.args[2]["marketplace"] for call in self.bridge.call_args_list), ["mercari", "poshmark"])
        self.assertEqual(self._states(), {"ebay": "deleted", "etsy": "failed", "poshmark": "deleted", "mercari": "deleted", "depop": "live"})
        self.assertEqual(self._status(), "sold")
        self.assertEqual(self._sales(), sales)
        self.assertEqual(set(self._row()["removed_marketplaces"]), {"ebay", "poshmark", "mercari"})
        from anteroom.repositories.queries import JobRepo

        jobs = [job for job in JobRepo(self.db).list_by_conversation(self.conv.id) if job.current_step == "native_delist"]
        self.assertTrue(jobs)
        self.assertTrue(all((job.listing_snapshot or {}).get("_started_by") == "automation" for job in jobs))

    def _delist_with_real_ebay_and_etsy(self, ebay_client, etsy_api):
        """Delist eBay and Etsy through their real steps; only eBay's and Etsy's own APIs are faked."""
        from anteroom.services import marketplace_delist as d

        self.ebay.side_effect = REAL_DELETE_EBAY
        self.etsy.side_effect = REAL_DELETE_ETSY
        with patch("anteroom.services.ebay_client.EbayClient.connect", ebay_client), \
                patch("anteroom.services.etsy_listings.connected_shop_id", return_value="42"), \
                patch.object(d.marketplace_accounts, "etsy_api", etsy_api):
            response = self.client.post(f"{self.base}/delist", json={"marketplaces": ["ebay", "etsy"], "confirm": True})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_the_real_ebay_and_etsy_steps_record_listings_already_gone_without_deleting(self):
        from anteroom.services.ebay_client import EbayFailure

        self._sold_on_depop_with_imported_snapshot()
        sales = self._sales()
        # eBay has no read: ending an ended listing answers 1047. Etsy reads first and finds nothing.
        client = SimpleNamespace(trading=AsyncMock(side_effect=EbayFailure("eBay rejected the listing request. Error code: 1047.")))
        etsy_api = AsyncMock(side_effect=_etsy_status(404))
        body = self._delist_with_real_ebay_and_etsy(AsyncMock(return_value=client), etsy_api)
        self.assertEqual((body["ebay"]["state"], body["etsy"]["state"]), ("deleted", "deleted"))
        self.assertEqual([call.args for call in etsy_api.await_args_list], [("GET", "listings/4578284433")])
        client.trading.assert_awaited_once()
        self.assertEqual(self._status(), "sold")
        self.assertEqual(self._sales(), sales)
        self.assertEqual(set(self._row()["removed_marketplaces"]), {"ebay", "etsy"})

    def test_the_real_ebay_and_etsy_steps_keep_a_sign_in_failure_on_the_item(self):
        from anteroom.services.marketplace_accounts import SignInRequired

        self._sold_on_depop_with_imported_snapshot()
        sales = self._sales()
        etsy_api = AsyncMock(side_effect=SignInRequired("Etsy isn't connected."))
        body = self._delist_with_real_ebay_and_etsy(
            AsyncMock(side_effect=SignInRequired("Connect eBay to use this workspace.")), etsy_api)
        self.assertEqual((body["ebay"]["state"], body["etsy"]["state"]), ("failed", "failed"))
        self.assertTrue(body["ebay"]["error"] and body["etsy"]["error"])
        self.assertEqual(etsy_api.await_count, 1)
        self.assertEqual(self._status(), "sold")
        self.assertEqual(self._sales(), sales)
        self.assertEqual(self._row()["removed_marketplaces"], [])


    # Mercari refuses the read of a deleted item with "Item is no longer available"
    # (hosted 0.1.1075). That reconciles the listing as absent; it is never a sale.
    MERCARI_GONE = {"ok": False, "error": "Mercari refused the request.", "error_code": "rejected",
                    "safe_to_retry": True, "marketplace_message": "Item is no longer available"}

    def test_mercari_no_longer_available_reads_already_gone_and_never_a_sale(self):
        self._sold_on_depop_with_imported_snapshot()
        sales = self._sales()
        self._answer_by_marketplace({"mercari": self.MERCARI_GONE})
        body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()
        self.assertEqual(body["mercari"]["state"], "deleted")
        self.assertTrue(body["mercari"]["already_gone"])
        # The record keeps Mercari's words; it does not say who removed the listing.
        self.assertEqual(body["mercari"]["marketplace_message"], "Item is no longer available")
        self.assertFalse(body["mercari"]["sold_here"])
        self.assertTrue(body["depop"]["sold_here"])
        # The Depop sale stands and nothing records a Mercari sale or order.
        self.assertEqual(self._sales(), sales)
        self.assertEqual(self._status(), "sold")

    def test_a_delete_refused_because_the_listing_sold_there_is_ended_by_the_sale(self):
        from anteroom.repositories.queries import JobRepo

        sold = {"ok": True, "state": "sold", "already": True,
                "marketplace_message": "This listing has sold. It was not deleted."}
        self._answer_by_marketplace({"poshmark": sold, "mercari": sold, "depop": sold})
        self.etsy.return_value = {
            "ok": True, "state": "sold", "already": True,
            "marketplace_message": "This Etsy listing has sold out. It was not deleted.",
        }
        body = self.client.post(
            f"{self.base}/delist",
            json={"marketplaces": ["poshmark", "mercari", "depop", "etsy"], "confirm": True},
        ).json()
        for name in ("poshmark", "mercari", "depop", "etsy"):
            self.assertEqual(
                (body[name]["state"], body[name]["already_gone"], body[name]["ended_by_sale"], body[name]["error"]),
                ("deleted", True, True, None), name,
            )
        job = JobRepo(self.db).list_by_conversation(self.conv.id)[0]
        self.assertEqual((job.current_step, job.status, job.last_error), ("native_delist", "completed", None))
        # Neither the delists nor the marketplaces' words count as a recorded sale.
        self.assertEqual(self._sales(), [])
        self.assertNotEqual(self._status(), "sold")

    def test_a_delist_pinned_to_a_listing_that_changed_deletes_nothing(self):
        from anteroom.services import marketplace_delist

        with self.assertRaises(marketplace_delist.DelistError) as caught:
            asyncio.run(marketplace_delist.delist(self.conv.id, ["mercari", "ebay"], confirm=True,
                                                  expected={"mercari": "m11111111111", "ebay": "377507697747"}))
        self.assertEqual((caught.exception.status_code, caught.exception.reason), (409, "listing_changed"))
        self.assertEqual(self.bridge.await_count, 0)
        self.ebay.assert_not_awaited()
        self.assertEqual(set(self._states().values()), {"live"})

    def test_mercari_no_longer_available_on_an_unsold_item_creates_no_sale(self):
        self._answer_by_marketplace({"mercari": self.MERCARI_GONE})
        body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()
        self.assertEqual(body["mercari"]["state"], "deleted")
        self.assertFalse(body["mercari"]["sold_here"])
        self.assertEqual(self._sales(), [])
        self.assertNotEqual(self._status(), "sold")

    def test_only_mercaris_exact_refusal_reads_already_gone(self):
        from anteroom.services.browser_bridge import BrowserBridgeError

        cases = {
            # Active: the delete reached Mercari and it did not confirm.
            "active, unconfirmed": {"ok": False, "error": "Mercari did not confirm the delete.", "error_code": "rejected",
                                    "marketplace_message": "status trading"},
            "sold": {"ok": False, "error": "This Mercari listing is not on sale (sold_out). It was not deleted.",
                     "error_code": "rejected"},
            "wrong account": {"ok": False, "error": "This Mercari listing belongs to another account. It was not deleted.",
                              "error_code": "rejected"},
            "signed out, same words": {**self.MERCARI_GONE, "error_code": "signed_out"},
            "uncertain, same words": {**self.MERCARI_GONE, "error_code": "uncertain"},
            "unknown refusal": {**self.MERCARI_GONE, "marketplace_message": "Item is no longer available for offers"},
            "no message": {**self.MERCARI_GONE, "marketplace_message": None},
        }
        for label, answer in cases.items():
            self._answer_by_marketplace({"mercari": answer})
            body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()
            self.assertEqual(body["mercari"]["state"], "failed", label)
            self.assertFalse(body["mercari"]["already_gone"], label)
        # A timeout or lost reply from Chrome is never "already gone".
        self.bridge.side_effect = BrowserBridgeError("Chrome did not answer.")
        body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()
        self.assertEqual(body["mercari"]["state"], "failed")
        # The same words from another marketplace are that marketplace's to explain.
        self._answer_by_marketplace({"poshmark": self.MERCARI_GONE})
        body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["poshmark"], "confirm": True}).json()
        self.assertEqual(body["poshmark"]["state"], "failed")
        self.assertEqual(self._sales(), [])

    def test_each_failed_try_counts_and_a_confirmed_one_settles(self):
        self._answer_by_marketplace({"mercari": {"ok": False, "error": "Mercari could not reach its own service.", "error_code": "network"}})
        for attempt in (1, 2, 3):
            body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()
            self.assertEqual((body["mercari"]["state"], body["mercari"]["attempts"]), ("failed", attempt))
        self._answer_by_marketplace({"mercari": {"ok": True, "state": "deleted"}})
        body = self.client.post(f"{self.base}/delist", json={"marketplaces": ["mercari"], "confirm": True}).json()
        self.assertEqual(body["mercari"]["state"], "deleted")
        self.assertFalse(body["mercari"]["already_gone"])

    def test_a_sale_reports_why_each_other_delist_failed(self):
        self._sold_on_depop_with_imported_snapshot()
        self.ebay.side_effect = RuntimeError("Sign in to eBay again.")
        self.client.post(f"{self.base}/delist", json={"marketplaces": ["ebay", "etsy"], "confirm": True})
        sale = self.client.get("/api/marketplace-sales", params={"conversation_id": self.conv.id}).json()["sales"][0]
        self.assertEqual(sale["delistErrors"], {"ebay": "Sign in to eBay again."})
        self.assertIn("ebay", sale["listedElsewhere"])
        self.assertNotIn("etsy", sale["listedElsewhere"])


class MarketplaceStepsTest(unittest.IsolatedAsyncioTestCase):
    async def test_etsy_checks_the_shop_then_deletes(self):
        from anteroom.services import marketplace_delist as d

        calls = []

        async def api(method, path, **_):
            calls.append((method, path))
            return {"shop_id": 42, "state": "active"} if method == "GET" else {}

        with patch("anteroom.services.etsy_listings.connected_shop_id", return_value="42"), \
                patch.object(d.marketplace_accounts, "etsy_api", side_effect=api):
            self.assertEqual((await d._delete_etsy("4578284433"))["state"], "deleted")
        self.assertEqual(calls, [("GET", "listings/4578284433"), ("DELETE", "listings/4578284433")])

    async def test_etsy_refuses_another_shop(self):
        from anteroom.services import marketplace_delist as d

        api = AsyncMock(return_value={"shop_id": 7, "state": "active"})
        with patch("anteroom.services.etsy_listings.connected_shop_id", return_value="42"), \
                patch.object(d.marketplace_accounts, "etsy_api", api):
            with self.assertRaises(ValueError):
                await d._delete_etsy("4578284433")
        self.assertEqual(api.await_count, 1)

    async def test_etsy_reports_a_listing_already_gone_as_deleted_without_a_delete(self):
        from anteroom.services import marketplace_delist as d

        api = AsyncMock(side_effect=_etsy_status(404))
        with patch("anteroom.services.etsy_listings.connected_shop_id", return_value="42"), \
                patch.object(d.marketplace_accounts, "etsy_api", api):
            for _ in range(2):
                self.assertEqual(await d._delete_etsy("4578284433"), {"ok": True, "state": "deleted", "already": True})
        self.assertEqual([call.args for call in api.await_args_list], [("GET", "listings/4578284433")] * 2)

    async def test_etsy_never_counts_a_sign_in_server_error_timeout_or_sale_as_gone(self):
        from anteroom.services import marketplace_delist as d

        request = httpx.Request("GET", "https://openapi.etsy.com/v3/application/listings/4578284433")
        failures = [_etsy_status(401), _etsy_status(403), _etsy_status(500), _etsy_status(429),
                    httpx.ReadTimeout("timed out", request=request)]
        for failure in failures:
            api = AsyncMock(side_effect=failure)
            with patch("anteroom.services.etsy_listings.connected_shop_id", return_value="42"), \
                    patch.object(d.marketplace_accounts, "etsy_api", api):
                with self.assertRaises(httpx.HTTPError, msg=repr(failure)):
                    await d._delete_etsy("4578284433")
            self.assertEqual(api.await_count, 1, repr(failure))
        api = AsyncMock(return_value={"shop_id": 42, "state": "sold_out"})
        with patch("anteroom.services.etsy_listings.connected_shop_id", return_value="42"), \
                patch.object(d.marketplace_accounts, "etsy_api", api):
            self.assertEqual(await d._delete_etsy("4578284433"), {
                "ok": True, "state": "sold", "already": True,
                "marketplace_message": "This Etsy listing has sold out. It was not deleted.",
            })
        self.assertEqual(api.await_count, 1)

    async def test_etsy_never_counts_a_sign_in_or_relay_refusal_as_gone(self):
        from anteroom.services import marketplace_delist as d
        from anteroom.services.marketplace_accounts import SignInRequired
        from anteroom.services.relay_client import RelayError

        for failure in (SignInRequired("Etsy isn't connected."), RelayError("Anteroom's relay refused this Mac.", 401)):
            api = AsyncMock(side_effect=failure)
            with patch("anteroom.services.etsy_listings.connected_shop_id", return_value="42"), \
                    patch.object(d.marketplace_accounts, "etsy_api", api):
                with self.assertRaises(type(failure)):
                    await d._delete_etsy("4578284433")
            self.assertEqual(api.await_count, 1, repr(failure))

    async def test_ebay_never_counts_a_sign_in_timeout_or_server_error_as_ended(self):
        from anteroom.services import marketplace_delist as d
        from anteroom.services.ebay_client import EbayFailure
        from anteroom.services.marketplace_accounts import SignInRequired

        with patch("anteroom.services.ebay_client.EbayClient.connect",
                   AsyncMock(side_effect=SignInRequired("Connect eBay to use this workspace."))):
            with self.assertRaises(SignInRequired):
                await d._delete_ebay("377507697747")
        request = httpx.Request("POST", "https://api.ebay.com/ws/api.dll")
        for failure in (EbayFailure("eBay asked to sign in again.", 401, code="signed_out"),
                        EbayFailure("eBay had a problem answering.", 503), httpx.ReadTimeout("timed out", request=request)):
            client = SimpleNamespace(trading=AsyncMock(side_effect=failure))
            with patch("anteroom.services.ebay_client.EbayClient.connect", AsyncMock(return_value=client)):
                with self.assertRaises(type(failure), msg=repr(failure)):
                    await d._delete_ebay("377507697747")

    async def test_ebay_ends_the_item_and_treats_already_ended_as_done(self):
        from anteroom.services import marketplace_delist as d
        from anteroom.services.ebay_client import EbayFailure

        client = SimpleNamespace(trading=AsyncMock(return_value={}))
        with patch("anteroom.services.ebay_client.EbayClient.connect", AsyncMock(return_value=client)):
            self.assertEqual((await d._delete_ebay("377507697747"))["state"], "deleted")
            client.trading.assert_awaited_once_with("EndFixedPriceItem", {"ItemID": "377507697747", "EndingReason": "NotAvailable"})
            client.trading.side_effect = EbayFailure("eBay rejected the listing request. Error code: 1047.")
            self.assertTrue((await d._delete_ebay("377507697747"))["already"])
            client.trading.side_effect = EbayFailure("eBay rejected the listing request.", marketplace_message="1047: Listing has ended.")
            self.assertTrue((await d._delete_ebay("377507697747"))["already"])
            client.trading.side_effect = EbayFailure("eBay rejected the listing request.", marketplace_message="17: Notice | 1047: Listing has ended.")
            self.assertTrue((await d._delete_ebay("377507697747"))["already"])
            client.trading.side_effect = EbayFailure("eBay rejected the listing request.",
                                                     marketplace_message="21047: Item 123410475512 cannot be ended right now.")
            with self.assertRaises(EbayFailure):
                await d._delete_ebay("123410475512")
            client.trading.side_effect = EbayFailure("eBay rejected the listing request. Error code: 17.")
            with self.assertRaises(EbayFailure):
                await d._delete_ebay("377507697747")

    async def test_the_end_request_declares_xml_so_ebay_parses_it(self):
        from anteroom.services.ebay_client import EbayClient

        client = EbayClient("token", ("seller", "connected"))
        sent = {}

        async def request(_method, _path, **kwargs):
            sent["xml"] = kwargs.get("xml")
            return {"xml": None}

        with patch.object(client, "request", request):
            await client.trading("EndFixedPriceItem", {"ItemID": "377507697747", "EndingReason": "NotAvailable"})
        self.assertTrue(sent["xml"].startswith('<?xml version="1.0" encoding="utf-8"?>'))
        self.assertIn("<ItemID>377507697747</ItemID>", sent["xml"])
        self.assertIn("<EndingReason>NotAvailable</EndingReason>", sent["xml"])


def _etsy_status(code: int) -> httpx.HTTPStatusError:
    """The error Etsy's API client raises for an HTTP status."""
    request = httpx.Request("GET", "https://openapi.etsy.com/v3/application/listings/4578284433")
    return httpx.HTTPStatusError(f"HTTP {code}", request=request, response=httpx.Response(code, request=request))
