"""Exercise outbound media payloads with the single-listing and variation clients."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from anteroom.services import ebay_listings
from tests import test_ebay_listings as single
from tests.test_ebay_listings import LISTING, Client


class PhotoLimitTests(unittest.IsolatedAsyncioTestCase):
    setUp = single.EbayListingsTest.setUp
    record = single.EbayListingsTest.record
    active = single.EbayListingsTest.active

    async def test_only_first_24_selected_photos_reach_inventory(self):
        from anteroom.services.marketplace_media import photos_for

        photos = [SimpleNamespace(**{**vars(self.photo), "id": f"p{i}", "marketplace": None}) for i in range(25)]
        for count in (24, 25):
            with self.subTest(count=count):
                selected, warning = photos_for(LISTING, photos[:count], "ebay")
                self.assertEqual(selected, photos[:24])
                self.assertEqual(bool(warning), count > 24)
                client = Client()
                self.binding.clear()
                with patch.object(ebay_listings.EbayClient, "connect", return_value=client):
                    result = await ebay_listings.execute("list", LISTING, selected, self.binding, self.record,
                                                         self.active, confirm=True, conversation_id="abc123")
                self.assertTrue(result["ok"], result)
                self.assertEqual(client.items["ar-abc123"]["product"]["imageUrls"], [
                    f"https://i.ebayimg.com/images/g/test{i}/s-l1600.jpg" for i in range(1, 25)
                ])


class VariationMediaTests(unittest.IsolatedAsyncioTestCase):
    setUp = single.EbayVideoTest.setUp
    record = single.EbayVideoTest.record
    run_action = single.EbayVideoTest.run_action
    media = single.EbayVideoTest.media

    async def test_variation_draft_does_not_upload_or_attach_a_video(self):
        from tests.test_ebay_variations import GroupClient

        varied = {**self.listing, "ebay_specifics": {**self.listing["ebay_specifics"], "variations": {
            "aspects": ["Size"], "rows": [{"values": {"Size": "M"}, "quantity": 1}, {"values": {"Size": "L"}, "quantity": 1}]}}}
        client = GroupClient()
        result = await self.run_action(client, listing=varied)
        self.assertEqual(result, {"ok": True, "state": "draft"})
        self.assertFalse(self.media(client))
        self.assertNotIn("videoIds", client.groups["ar-abc123"])
        self.assertEqual(len(client.items), 2)
        for item in client.items.values():
            self.assertNotIn("videoIds", item["product"])
