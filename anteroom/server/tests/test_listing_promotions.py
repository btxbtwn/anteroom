from __future__ import annotations

import unittest
import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, get_db
from anteroom.main import app
from anteroom.models.job import Job
from anteroom.models.listing_promotion import ListingPromotion, MarketplaceOfferFloor
from anteroom.repositories.queries import ConversationRepo, JobRepo
from anteroom.services import browser_bridge, listing_promotions
from anteroom.services.vendoo_import import merge_notes

POST = "6aae234280cb08338a8cb591"
DISCOUNT = "c" * 24
URL = f"https://poshmark.com/listing/Vintage-Tee-{POST}"


class OfferConfirmationTest(unittest.TestCase):
    def settle(self, marketplace, **result):
        row = ListingPromotion(marketplace=marketplace, action="offer", offer_price_cents=4000, like_count=99)
        listing_promotions._settle(row, {"ok": True, "state": "done", **result})
        return row

    def test_marketplace_evidence_is_distinct_from_preview_likes(self):
        cases = [
            ("poshmark", "request_accepted", None, "Recipient delivery was not verified."),
            ("depop", "job_completed", None, "The recipient count was not provided."),
            ("mercari", "recipients_created", 2, "2 recipient offers created"),
        ]
        for marketplace, confirmation, count, note in cases:
            with self.subTest(marketplace=marketplace):
                row = self.settle(marketplace, confirmation=confirmation, recipient_count=2)
                self.assertEqual((row.state, row.confirmation, row.recipient_count), ("done", confirmation, count))
                self.assertIn(note, row.note)

    def test_legacy_or_wrong_marketplace_evidence_never_claims_delivery(self):
        for evidence in ({}, {"recipient_count": 99}, {"confirmation": "recipients_created", "recipient_count": 99}):
            row = self.settle("poshmark", **evidence)
            self.assertEqual((row.state, row.confirmation, row.recipient_count), ("done", "legacy_unverified", None))
            self.assertIn("not verified", row.note)

    def test_invalid_mercari_receipt_stays_unknown(self):
        for count in (None, 0, -1, True, "2", 1.5):
            row = self.settle("mercari", confirmation="recipients_created", recipient_count=count)
            self.assertEqual((row.state, row.recipient_count), ("unknown", None))


class ListingPromotionsTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        app.dependency_overrides[get_db] = lambda: self.db
        # Promotion sends and reviews open their own short sessions on worker threads.
        self.enterContext(patch("anteroom.database.SessionLocal", sessionmaker(bind=engine)))
        self.client = TestClient(app)
        self.conv = ConversationRepo(self.db).create(title="Vintage tee")
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {"poshmark": URL}})
        self.db.commit()
        self.bridge = self.enterContext(patch("anteroom.services.listing_promotions.browser_bridge.request", new_callable=AsyncMock))
        self.bridge.side_effect = self.answer
        self.enterContext(patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=True)))
        self.check = {"ok": True, "price_cents": 5000, "like_count": 3, "minimum_discount_percent": 10,
                      "maximum_discount_percent": 79, "offer_price_cents": 4000,
                      "shipping_discounts": [{"id": DISCOUNT, "label": "-$1.50", "min_offer_cents": 500}]}
        self.sent = {"ok": True, "state": "done"}

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()

    async def answer(self, _job, message_type, payload, timeout=0):
        if message_type == "marketplace.promotion_check":
            return self.check
        if message_type == "marketplace.promote":
            if isinstance(self.sent, Exception):
                raise self.sent
            return self.sent
        return {"finished": False, "known": False}

    def calls(self, kind):
        return [call for call in self.bridge.call_args_list if call.args[1] == kind]

    def preview(self, **body):
        response = self.client.post("/api/promotions/preview", json={"conversation_ids": [self.conv.id], "marketplace": "poshmark", **body})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["rows"][0]

    def test_depop_multisize_preview_stays_skipped_and_rechecks_after_size_changes(self):
        message = "Depop does not send offers on listings with several sizes."
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {"depop": "https://www.depop.com/products/fixture-tee/"}})
        self.db.commit()
        self.check = {"ok": False, "error": message, "error_code": "rejected", "safe_to_retry": True}
        first = self.preview(marketplace="depop", action="offer", discount_percent=10,
                             floors={self.conv.id: "10"})
        self.assertEqual((first["state"], first["note"]), ("skipped", message))
        self.assertIsNone(first["like_count"])
        self.assertEqual(self.client.post(f"/api/promotions/{first['id']}/perform", json={"confirm": True}).status_code, 409)
        # A fresh marketplace read can observe sizes changed by the seller.
        self.check = {"ok": True, "price_cents": 5000, "like_count": 3, "minimum_discount_percent": 5,
                      "maximum_discount_percent": 80, "offer_price_cents": 4500}
        second = self.preview(marketplace="depop", action="offer", discount_percent=10)
        self.assertEqual(second["state"], "preview")
        self.assertEqual(len(self.calls("marketplace.promotion_check")), 2)
        self.assertEqual(self.calls("marketplace.promote"), [])

    def test_share_is_reviewed_then_sent_once(self):
        row = self.preview(action="share")
        self.assertEqual((row["state"], row["listing_id"], row["price"]), ("preview", POST, "50.00"))
        self.assertEqual(self.calls("marketplace.promote"), [])
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={}).status_code, 422)
        done = self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()["state"], "done")
        payload = self.calls("marketplace.promote")[0].args[2]
        self.assertEqual((payload["action_id"], payload["action"], payload["listing_id"], payload["confirm"]), (row["id"], "share", POST, True))
        # The same reviewed row is never sent twice.
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).status_code, 409)
        self.assertEqual(len(self.calls("marketplace.promote")), 1)
        job = self.db.query(Job).one()
        self.assertEqual((job.current_step, job.status), ("native_promote", "completed"))

    def test_only_named_supported_marketplaces_and_actions(self):
        for body in ({"marketplace": "facebook", "action": "share"}, {"marketplace": "poshmark", "action": "refresh"}, {"action": "share"}):
            response = self.client.post("/api/promotions/preview", json={"conversation_ids": [self.conv.id], **body})
            self.assertEqual(response.status_code, 422, body)
        self.assertEqual(self.client.post("/api/promotions/preview", json={"conversation_ids": [self.conv.id], "marketplace": "mercari",
                                                                           "action": "share"}).status_code, 400)
        self.bridge.assert_not_called()

    def test_floors_reads_a_fixed_number_of_queries_for_many_items(self):
        ids = [self.conv.id]
        for index in range(20):
            post = f"{index + 1:024x}"
            conv = ConversationRepo(self.db).create(title=f"Floor {index}")
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Floor-{post}"}})
            self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id,
                                              floor_cents=1000 + index))
            ids.append(conv.id)
        self.db.commit()
        engine = self.db.get_bind()

        def queries(items: list[str]) -> tuple[int, dict]:
            count = [0]

            def counted(*_args, **_kwargs):
                count[0] += 1

            event.listen(engine, "before_cursor_execute", counted)
            try:
                self.db.expire_all()
                response = self.client.post("/api/promotions/floors",
                                            json={"conversation_ids": items, "marketplace": "poshmark"})
            finally:
                event.remove(engine, "before_cursor_execute", counted)
            self.assertEqual(response.status_code, 200, response.text)
            return count[0], response.json()

        few, _body = queries(ids[:2])
        many, body = queries(ids)
        self.assertEqual(many, few)
        self.assertEqual(len(body), len(ids))
        self.assertEqual(body[ids[1]]["floor"], "10.00")
        self.assertEqual(body[ids[2]]["floor"], "10.01")

    def test_save_floors_uses_fixed_queries_and_single_commit_for_many_items(self):
        ids = []
        for index in range(25):
            post = f"{index + 1:024x}"
            conv = ConversationRepo(self.db).create(title=f"Save Floor {index}")
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Save-{post}"}})
            if index % 3 == 0 or index % 5 == 4:
                self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id,
                                                  floor_cents=1500))
            ids.append(conv.id)
        self.db.commit()
        engine = self.db.get_bind()

        def save(items: list[str], offset: int) -> tuple[int, int, dict]:
            queries = [0]
            commits = [0]

            def on_exec(*_args, **_kwargs):
                queries[0] += 1

            def on_commit(_session):
                commits[0] += 1

            event.listen(engine, "before_cursor_execute", on_exec)
            event.listen(self.db, "after_commit", on_commit)
            try:
                self.db.expire_all()
                payload = {
                    conv_id: ("" if idx % 5 == 4 else f"{20 + offset + idx}.00")
                    for idx, conv_id in enumerate(items)
                }
                response = self.client.put("/api/promotions/floors",
                                           json={"marketplace": "poshmark", "floors": payload})
            finally:
                event.remove(engine, "before_cursor_execute", on_exec)
                event.remove(self.db, "after_commit", on_commit)
            self.assertEqual(response.status_code, 200, response.text)
            return queries[0], commits[0], response.json()

        # First save 5 items (updates, inserts, and a delete), then 25 items (with a fresh delete target).
        few_q, few_c, few_body = save(ids[:5], offset=0)
        # Re-seed index 4 so the 25-item save also exercises DELETE alongside UPDATE and INSERT.
        self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=f"{5:024x}", conversation_id=ids[4],
                                          floor_cents=1500))
        self.db.commit()
        many_q, many_c, many_body = save(ids, offset=10)

        self.assertEqual(few_c, 1)
        self.assertEqual(many_c, 1)
        self.assertEqual(many_q, few_q)
        self.assertEqual(len(few_body), 5)
        self.assertEqual(len(many_body), 25)
        self.assertEqual(many_body[ids[0]]["floor"], "30.00")
        self.assertEqual(many_body[ids[1]]["floor"], "31.00")
        self.assertIsNone(many_body[ids[4]]["floor"])
        # Verify 100% response parity with POST /api/promotions/floors.
        self.db.expire_all()
        reloaded = self.client.post("/api/promotions/floors",
                                    json={"conversation_ids": ids, "marketplace": "poshmark"}).json()
        self.assertEqual(many_body, reloaded)

    def test_save_floors_handles_duplicate_listing_ids_with_last_write_wins(self):
        shared_post = "a" * 24
        shared_url = f"https://poshmark.com/listing/Shared-{shared_post}"
        conv_a = ConversationRepo(self.db).create(title="Shared A")
        conv_b = ConversationRepo(self.db).create(title="Shared B")
        conv_a.notes = merge_notes(conv_a.notes, {"vendooListingUrls": {"poshmark": shared_url}})
        conv_b.notes = merge_notes(conv_b.notes, {"vendooListingUrls": {"poshmark": shared_url}})
        self.db.commit()

        # Two inserts for the same listing_id: last write wins without UNIQUE IntegrityError.
        res1 = self.client.put("/api/promotions/floors",
                               json={"marketplace": "poshmark", "floors": {conv_a.id: "20.00", conv_b.id: "30.00"}})
        self.assertEqual(res1.status_code, 200, res1.text)
        body1 = res1.json()
        self.assertEqual((body1[conv_a.id]["floor"], body1[conv_b.id]["floor"]), ("30.00", "30.00"))
        rows = self.db.query(MarketplaceOfferFloor).filter_by(marketplace="poshmark", listing_id=shared_post).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].floor_cents, rows[0].conversation_id), (3000, conv_b.id))

        # Delete then re-set on the same existing listing_id: updates cleanly without IntegrityError.
        res2 = self.client.put("/api/promotions/floors",
                               json={"marketplace": "poshmark", "floors": {conv_a.id: "", conv_b.id: "27.50"}})
        self.assertEqual(res2.status_code, 200, res2.text)
        body2 = res2.json()
        self.assertEqual((body2[conv_a.id]["floor"], body2[conv_b.id]["floor"]), ("27.50", "27.50"))

        # Set then clear on the same listing_id: floor is removed.
        res3 = self.client.put("/api/promotions/floors",
                               json={"marketplace": "poshmark", "floors": {conv_a.id: "25.00", conv_b.id: ""}})
        self.assertEqual(res3.status_code, 200, res3.text)
        body3 = res3.json()
        self.assertEqual((body3[conv_a.id]["floor"], body3[conv_b.id]["floor"]), (None, None))
        self.assertEqual(
            self.db.query(MarketplaceOfferFloor).filter_by(marketplace="poshmark", listing_id=shared_post).count(),
            0,
        )

    def test_save_floors_validates_all_prices_atomically_and_skips_unlisted_items(self):
        post_b = "b" * 24
        conv_b = ConversationRepo(self.db).create(title="Live B")
        conv_b.notes = merge_notes(conv_b.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/B-{post_b}"}})
        sold = ConversationRepo(self.db).create(title="Sold item")
        sold.status = "sold"
        sold.notes = merge_notes(sold.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Sold-{'c' * 24}"}})
        self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=POST, conversation_id=self.conv.id, floor_cents=1800))
        self.db.commit()

        # Invalid price on a later live item returns 400 and leaves earlier valid item untouched.
        bad = self.client.put("/api/promotions/floors",
                              json={"marketplace": "poshmark", "floors": {self.conv.id: "25.00", conv_b.id: "not-a-price"}})
        self.assertEqual(bad.status_code, 400, bad.text)
        self.db.expire_all()
        existing = self.db.query(MarketplaceOfferFloor).filter_by(marketplace="poshmark", listing_id=POST).one()
        self.assertEqual(existing.floor_cents, 1800)

        # Invalid prices on sold or missing items are ignored (validation parity), while live items save.
        ok = self.client.put("/api/promotions/floors", json={
            "marketplace": "poshmark",
            "floors": {sold.id: "not-a-price", "missing-id": "also-bad", self.conv.id: "22.00", conv_b.id: "19.50"},
        })
        self.assertEqual(ok.status_code, 200, ok.text)
        body = ok.json()
        self.assertNotIn("missing-id", body)
        self.assertIsNone(body[sold.id]["listing_id"])
        self.assertIsNone(body[sold.id]["floor"])
        self.assertEqual((body[self.conv.id]["floor"], body[conv_b.id]["floor"]), ("22.00", "19.50"))

    def test_depop_offer_finishes_without_claiming_the_preview_count_was_delivered(self):
        self.enterContext(patch("anteroom.services.cloud_sessions.has_active_session", return_value=True))
        conv = ConversationRepo(self.db).create(title="Depop tee")
        conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"depop": "https://www.depop.com/products/seller-vintage-tee/"}})
        self.db.commit()
        self.check = {"ok": True, "price_cents": 5000, "like_count": 4, "minimum_discount_percent": 5,
                      "maximum_discount_percent": 90, "offer_price_cents": 4250, "shipping_discounts": []}
        self.sent = {"ok": True, "state": "done"}
        response = self.client.post("/api/promotions/preview", json={"conversation_ids": [conv.id], "marketplace": "depop",
                                                                     "action": "offer", "discount_percent": 15, "floors": {conv.id: "40"}})
        row = response.json()["rows"][0]
        self.assertEqual((row["state"], row["listing_id"], row["offer_price"], row["like_count"]), ("preview", "seller-vintage-tee", "42.50", 4))
        done = self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).json()
        self.assertEqual(done["state"], "done")
        self.assertEqual(done["note"], "Chrome reported completion of the $42.50 offer. Recipient delivery was not verified.")
        self.assertEqual(done["confirmation"], "legacy_unverified")
        self.assertIsNone(done["recipient_count"])
        payload = self.calls("marketplace.promote")[0].args[2]
        self.assertEqual((payload["marketplace"], payload["offer_price_cents"], payload["floor_cents"]), ("depop", 4250, 4000))
        self.assertEqual(len(self.calls("marketplace.promote")), 1)

    def test_mercari_cooldown_survives_session_reload_and_only_expires_to_preview(self):
        item = "m82647727742"
        self.conv.notes = merge_notes(self.conv.notes, {"vendooListingUrls": {"mercari": f"https://www.mercari.com/us/item/{item}/"}})
        self.db.commit()
        body = {"conversation_ids": [self.conv.id], "marketplace": "mercari", "action": "offer",
                "discount_percent": 12, "floors": {self.conv.id: "1"}}
        self.check = {"ok": False, "error": "Mercari refused the request.", "error_code": "rejected", "safe_to_retry": True,
                      "marketplace_message": "You can make an offer again in 47 hours. (once every 3 days)"}
        with self.assertLogs(listing_promotions.log, level="INFO") as logs:
            first = self.client.post("/api/promotions/preview", json=body).json()["rows"][0]
        self.assertTrue(all(entry.levelname == "INFO" for entry in logs.records))
        self.assertEqual(first["marketplace_message"], self.check["marketplace_message"])
        self.assertEqual(first["state"], "skipped")
        refused_send = self.client.post(f"/api/promotions/{first['id']}/perform", json={"confirm": True})
        self.assertEqual(refused_send.status_code, 409)
        saved = self.db.get(ListingPromotion, first["id"])
        self.assertIsNone(saved.sent_at)
        self.assertIsNone(saved.offer_price_cents)
        self.assertIsNone(saved.confirmation)
        created = saved.finished_at
        self.db.expunge_all()  # Force the next request to use durable journal evidence.
        self.check = {"ok": True, "price_cents": 1000, "like_count": 2, "offer_price_cents": 800}
        with patch.object(listing_promotions, "_now", return_value=created + timedelta(hours=47, minutes=59)):
            again = self.client.post("/api/promotions/preview", json=body).json()["rows"][0]
        self.assertEqual(again["state"], "skipped")
        self.assertEqual(len(self.calls("marketplace.promotion_check")), 1)
        with patch.object(listing_promotions, "_now", return_value=created + timedelta(hours=48)):
            expired = self.client.post("/api/promotions/preview", json=body).json()["rows"][0]
        self.assertEqual(expired["state"], "preview")
        self.assertEqual(len(self.calls("marketplace.promotion_check")), 2)
        self.assertEqual(self.calls("marketplace.promote"), [])

    def test_cooldown_recognition_is_narrow_and_other_refusals_stay_errors(self):
        valid = "You can make an offer again in 47 hours. (once every 3 days)"
        base = {"ok": False, "error": "Mercari refused the request.", "error_code": "rejected",
                "safe_to_retry": True, "marketplace_message": valid}
        variants = [
            {"marketplace_message": message} for message in (
                "You can make an offer again", valid + " extra", valid.replace("47", "0"),
                valid.replace("47", "73"), valid.replace("47", "-1"), valid.replace("47", "1.5"),
                valid.replace("47", "999999999"), valid.replace("3 days", "2 days"),
                "You must lower your offer price.", None,
            )
        ] + [{"error_code": code} for code in ("signed_out", "challenge", "rate_limited", "uncertain", "network")] + [
            {"safe_to_retry": False}, {"safe_to_retry": None}, {"error": "Other refusal"}]
        for variant in variants:
            with self.subTest(variant=variant):
                row = listing_promotions.new_row(self.conv, "mercari", "offer", "test", 12)
                self.check = {**base, **variant}
                with self.assertLogs(listing_promotions.log, level="ERROR"):
                    with self.assertRaises(listing_promotions.PromotionError) as error:
                        asyncio.run(listing_promotions._review_remote(row, "m12345678901"))
                self.assertNotEqual(error.exception.code, "eligibility_cooldown")
        for marketplace, action in (("poshmark", "offer"), ("depop", "offer"), ("mercari", "share")):
            row = listing_promotions.new_row(self.conv, marketplace, action, "test", 12)
            self.check = base
            with self.assertLogs(listing_promotions.log, level="ERROR"):
                with self.assertRaises(listing_promotions.PromotionError):
                    asyncio.run(listing_promotions._review_remote(row, "m12345678901"))

    def test_cooldown_timestamps_cannot_create_an_indefinite_wait(self):
        now = listing_promotions._now()
        row = listing_promotions.new_row(self.conv, "mercari", "offer", "test", 12)
        row.listing_id, row.state = "m12345678901", "skipped"
        row.note = listing_promotions.MERCARI_COOLDOWN_NOTE
        row.marketplace_message = "You can make an offer again in 47 hours. (once every 3 days)"
        # Exercise validation independently of the ORM's DateTime decoder: an
        # invalid legacy value must never become an indefinite eligibility gate.
        db = Mock()
        db.query.return_value.filter.return_value.all.return_value = [row]
        for timestamp in (None, "tomorrow", float("nan"), now.replace(tzinfo=UTC),
                          now + timedelta(seconds=1), datetime.max, now - timedelta(hours=48)):
            with self.subTest(timestamp=timestamp):
                row.finished_at = timestamp
                self.assertIsNone(listing_promotions.blocking(db, "mercari", row.listing_id, "offer"))
        row.finished_at = now
        self.assertIsNotNone(listing_promotions.blocking(db, "mercari", row.listing_id, "offer"))

    def test_cooldown_scope_and_unconfirmed_send_precedence(self):
        now = listing_promotions._now()
        row = listing_promotions.new_row(self.conv, "mercari", "offer", "test", 12)
        row.listing_id, row.state = "m12345678901", "skipped"
        row.note = listing_promotions.MERCARI_COOLDOWN_NOTE
        row.marketplace_message = "You can make an offer again in 47 hours. (once every 3 days)"
        row.finished_at = now
        self.db.add(row)
        self.db.commit()
        self.assertIsNotNone(listing_promotions.blocking(self.db, "mercari", row.listing_id, "offer", new_like_at=now))
        for marketplace, item, action in (("mercari", "m99999999999", "offer"), ("poshmark", row.listing_id, "offer"),
                                          ("depop", row.listing_id, "offer"), ("mercari", row.listing_id, "share")):
            self.assertIsNone(listing_promotions.blocking(self.db, marketplace, item, action))
        for state in ("sending", "unknown"):
            uncertain = listing_promotions.new_row(self.conv, "mercari", "offer", state, 12)
            uncertain.listing_id, uncertain.state = row.listing_id, state
            self.db.add(uncertain)
            self.db.commit()
            self.assertIn("unconfirmed", listing_promotions.blocking(self.db, "mercari", row.listing_id, "offer"))
            self.db.delete(uncertain)
            self.db.commit()

    def test_mercari_offer_has_no_shipping_choice(self):
        item = "m12345678901"
        conv = ConversationRepo(self.db).create(title="Mercari jacket")
        conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"mercari": f"https://www.mercari.com/us/item/{item}/"}})
        self.db.commit()
        self.check = {"ok": True, "price_cents": 5000, "like_count": 4, "minimum_discount_percent": 20,
                      "maximum_discount_percent": 48, "offer_price_cents": 4000, "shipping_discounts": []}
        response = self.client.post("/api/promotions/preview", json={"conversation_ids": [conv.id], "marketplace": "mercari",
                                                                     "action": "offer", "discount_percent": 20, "floors": {conv.id: "30"}})
        row = response.json()["rows"][0]
        self.assertEqual((row["state"], row["listing_id"], row["offer_price"]), ("preview", item, "40.00"))
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True, "shipping_discount_id": DISCOUNT}).status_code, 400)
        done = self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).json()
        self.assertEqual(done["state"], "done")
        payload = self.calls("marketplace.promote")[0].args[2]
        self.assertEqual((payload["marketplace"], payload["offer_price_cents"], payload["shipping_discount_id"]), ("mercari", 4000, None))

    def test_an_unconfirmed_share_blocks_sharing_that_listing(self):
        row = self.preview(action="share")
        self.sent = browser_bridge.BrowserBridgeError("Chrome did not answer in time.")
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).json()["state"], "unknown")
        again = self.preview(action="share")
        self.assertEqual(again["state"], "skipped")
        self.assertIn("unconfirmed", again["note"])
        self.assertEqual(len(self.calls("marketplace.promote")), 1)

    def test_offer_needs_a_floor_and_never_goes_below_it(self):
        row = self.preview(action="offer", discount_percent=20)
        self.assertEqual(row["state"], "skipped")
        self.assertIn("lowest price you accept", row["note"])
        self.assertEqual(self.calls("marketplace.promotion_check"), [])
        low = self.preview(action="offer", discount_percent=20, floors={self.conv.id: "45"})
        self.assertEqual(low["state"], "skipped")
        self.assertIn("below your floor", low["note"])
        ok = self.preview(action="offer", discount_percent=20, floors={self.conv.id: "35.00"})
        self.assertEqual((ok["state"], ok["offer_price"], ok["floor"]), ("preview", "40.00", "35.00"))
        # A later, higher floor blocks the reviewed offer.
        self.db.query(MarketplaceOfferFloor).one().floor_cents = 4500
        self.db.commit()
        refused = self.client.post(f"/api/promotions/{ok['id']}/perform", json={"confirm": True, "shipping_discount_id": DISCOUNT})
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(self.calls("marketplace.promote"), [])

    def test_offer_needs_an_explicit_reviewed_shipping_choice(self):
        row = self.preview(action="offer", discount_percent=20, floors={self.conv.id: "30"})
        for choice in (None, "d" * 24):
            body = {"confirm": True, **({"shipping_discount_id": choice} if choice else {})}
            self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json=body).status_code, 400)
        self.assertEqual(self.calls("marketplace.promote"), [])
        done = self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True, "shipping_discount_id": DISCOUNT}).json()
        self.assertEqual((done["state"], done["shipping_discount_label"]), ("done", "-$1.50"))
        payload = self.calls("marketplace.promote")[0].args[2]
        self.assertEqual((payload["offer_price_cents"], payload["floor_cents"], payload["shipping_discount_id"]), (4000, 3000, DISCOUNT))
        # One offer per listing per day.
        again = self.preview(action="offer", discount_percent=20)
        self.assertEqual(again["state"], "skipped")
        self.assertIn("last 24 hours", again["note"])

    def test_no_likers_or_a_discount_poshmark_refuses_is_skipped(self):
        self.check = {**self.check, "like_count": 0}
        self.assertIn("Nobody has liked", self.preview(action="offer", discount_percent=20, floors={self.conv.id: "1"})["note"])
        self.check = {**self.check, "like_count": 3, "offer_price_cents": None}
        self.assertIn("between 10% and 79%", self.preview(action="offer", discount_percent=5)["note"])
        # A marketplace whose limits leave no valid discount says so instead of "None%".
        self.check = {**self.check, "minimum_discount_percent": None, "maximum_discount_percent": None}
        note = self.preview(action="offer", discount_percent=5)["note"]
        self.assertIn("leave no discount", note)
        self.assertNotIn("None", note)

    def test_lost_reply_is_unknown_blocks_offers_and_check_only_reads(self):
        row = self.preview(action="offer", discount_percent=20, floors={self.conv.id: "30"})
        self.sent = browser_bridge.BrowserBridgeError("Chrome did not answer in time.")
        result = self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True, "shipping_discount_id": "none"}).json()
        self.assertEqual(result["state"], "unknown")
        self.assertIn("unconfirmed", self.preview(action="offer", discount_percent=20)["note"])
        checked = self.client.post(f"/api/promotions/{row['id']}/check").json()
        self.assertEqual(checked["state"], "unknown")
        self.assertEqual(len(self.calls("marketplace.promote")), 1)
        self.assertEqual(self.calls("marketplace.promotion_result")[0].args[2], {"action_id": row["id"]})
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/checked", json={"confirm": True}).json()["state"], "checked")

    def test_check_settles_from_the_extension_journal(self):
        row = self.preview(action="share")
        self.sent = {"ok": False, "safe_to_retry": False, "error_code": "uncertain"}
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).json()["state"], "unknown")
        self.bridge.side_effect = None
        self.bridge.return_value = {"finished": True, "result": {"ok": True, "state": "done"}}
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/check").json()["state"], "done")
        stale = {"finished": True, "result": {"ok": False, "safe_to_retry": False, "error_code": "uncertain"}}
        self.assertEqual(listing_promotions._record_check(self.db, row["id"], stale)["state"], "done")

    def test_account_check_recovers_cloud_receipt_without_a_listing_job(self):
        row = ListingPromotion(batch_id="batch", marketplace="poshmark", listing_id="__account__",
                               action="follow", state="unknown", title="Follow", expires_at=datetime.now(UTC))
        self.db.add(row)
        self.db.commit()
        receipt = {"finished": True, "result": {"ok": True, "state": "done", "followed_count": 3}}
        with patch("anteroom.services.cloud_sessions.load_journals", return_value={f"promotion_{row.id}": receipt}):
            checked = self.client.post(f"/api/promotions/{row.id}/check").json()
        self.assertEqual((checked["state"], checked["recipient_count"]), ("done", 3))
        self.bridge.assert_not_awaited()

    def test_late_check_reply_does_not_overwrite_manual_acknowledgment(self):
        row = self.preview(action="share")
        self.sent = {"ok": False, "safe_to_retry": False, "error_code": "uncertain"}
        self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True})
        self.client.post(f"/api/promotions/{row['id']}/checked", json={"confirm": True})
        stale = {"finished": True, "result": {"ok": False, "safe_to_retry": False}}
        self.assertEqual(listing_promotions._record_check(self.db, row["id"], stale)["state"], "checked")

    def test_a_refusal_is_failed_and_a_rate_limit_stops_the_batch(self):
        row = self.preview(action="share")
        self.sent = {"ok": False, "safe_to_retry": True, "error_code": "rate_limited", "error": "Poshmark is limiting requests"}
        result = self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).json()
        self.assertEqual((result["state"], result["stop"]), ("failed", True))

    def _mercari_batch(self, count):
        conversations = []
        for index in range(count):
            conv = ConversationRepo(self.db).create(title=f"Jacket {index}")
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"mercari": f"https://www.mercari.com/us/item/m8264772774{index}/"}})
            conversations.append(conv.id)
        self.db.commit()
        return conversations

    def test_a_blocked_marketplace_stops_a_several_item_review(self):
        for code in sorted(listing_promotions.STOP_CODES):
            with self.subTest(code=code):
                self.bridge.reset_mock()
                ids = self._mercari_batch(3)
                self.check = {"ok": False, "safe_to_retry": True, "error_code": code,
                              "error": "Mercari asked for a browser check. Open Mercari in Chrome, finish the check, then try again."}
                response = self.client.post("/api/promotions/preview", json={
                    "conversation_ids": ids, "marketplace": "mercari", "action": "offer", "discount_percent": 12,
                    "floors": {conv_id: "1" for conv_id in ids}})
                self.assertEqual(response.status_code, 200, response.text)
                rows = response.json()["rows"]
                # Mercari is asked about the first item only.
                self.assertEqual(len(self.calls("marketplace.promotion_check")), 1)
                self.assertEqual([row["conversation_id"] for row in rows], ids)
                self.assertEqual([row["state"] for row in rows], ["skipped"] * 3)
                self.assertEqual(rows[0]["note"], self.check["error"])
                for row in rows[1:]:
                    self.assertIn("Not checked", row["note"])
                    self.assertIn(self.check["error"], row["note"])
                # No row of the stopped review can be sent.
                for row in rows:
                    self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).status_code, 409)
                self.assertEqual(self.calls("marketplace.promote"), [])

    def test_one_refused_item_does_not_stop_a_several_item_review(self):
        ids = self._mercari_batch(2)
        answers = iter([{"ok": False, "safe_to_retry": True, "error_code": "rejected", "error": "Item is no longer available"},
                        {**self.check, "offer_price_cents": 4400, "minimum_discount_percent": 1}])

        async def answer(_job, message_type, payload, timeout=0):
            return next(answers) if message_type == "marketplace.promotion_check" else self.sent

        self.bridge.side_effect = answer
        rows = self.client.post("/api/promotions/preview", json={
            "conversation_ids": ids, "marketplace": "mercari", "action": "offer", "discount_percent": 12,
            "floors": {conv_id: "1" for conv_id in ids}}).json()["rows"]
        self.assertEqual([row["state"] for row in rows], ["skipped", "preview"])
        self.assertEqual(len(self.calls("marketplace.promotion_check")), 2)

    def test_sold_items_and_busy_slot_send_nothing(self):
        row = self.preview(action="share")
        JobRepo(self.db).create(self.conv.id, "", {}, status="dispatched", current_step="native_delist")
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).status_code, 409)
        self.conv.status = "sold"
        self.db.commit()
        self.assertIn("sold", self.preview(action="share")["note"])
        self.assertEqual(self.calls("marketplace.promote"), [])

    def test_expired_review_is_refused(self):
        row = self.preview(action="share")
        self.db.get(ListingPromotion, row["id"]).expires_at -= timedelta(hours=1)
        self.db.commit()
        self.assertEqual(self.client.post(f"/api/promotions/{row['id']}/perform", json={"confirm": True}).status_code, 409)
        self.assertEqual(self.calls("marketplace.promote"), [])

    def test_interrupted_sends_become_unknown(self):
        row = self.preview(action="share")
        stored = self.db.get(ListingPromotion, row["id"])
        stored.state, stored.job_id = "sending", "job-1"
        self.db.commit()
        self.assertEqual(listing_promotions.mark_interrupted(self.db, "other-job"), 0)
        self.assertEqual(listing_promotions.mark_interrupted(self.db, "job-1"), 1)
        self.assertEqual(self.db.get(ListingPromotion, row["id"]).state, "unknown")
        history = self.client.get("/api/promotions").json()
        self.assertEqual(
            history["supported"],
            {"poshmark": ["bundle_offer", "follow", "offer", "share"], "mercari": ["offer"], "depop": ["offer"]},
        )
        self.assertEqual(history["awaiting_capture"], {})
        self.assertEqual(history["history"][0]["state"], "unknown")

    def test_blocking_many_matches_blocking_and_chunks_large_batches(self):
        now = datetime.now(UTC).replace(tzinfo=None)
        posts = [f"{i:024x}" for i in range(5)]
        # posts[0]: unconfirmed (blocked even with a newer like)
        # posts[1]: done 1h ago (blocked unless new_like_at > sent_at)
        # posts[2]: done 1h ago (unblocked when new_like_at > sent_at)
        # posts[3]: done 25h ago (unblocked)
        # posts[4]: no history (unblocked)
        self.db.add_all([
            ListingPromotion(batch_id="b1", conversation_id=self.conv.id, marketplace="poshmark", action="offer",
                             listing_id=posts[0], title="t", state="unknown", created_at=now - timedelta(hours=1),
                             expires_at=now),
            ListingPromotion(batch_id="b2", conversation_id=self.conv.id, marketplace="poshmark", action="offer",
                             listing_id=posts[1], title="t", state="done", created_at=now - timedelta(hours=1),
                             sent_at=now - timedelta(hours=1), expires_at=now),
            ListingPromotion(batch_id="b3", conversation_id=self.conv.id, marketplace="poshmark", action="offer",
                             listing_id=posts[2], title="t", state="done", created_at=now - timedelta(hours=1),
                             sent_at=now - timedelta(hours=1), expires_at=now),
            ListingPromotion(batch_id="b4", conversation_id=self.conv.id, marketplace="poshmark", action="offer",
                             listing_id=posts[3], title="t", state="done", created_at=now - timedelta(hours=25),
                             sent_at=now - timedelta(hours=25), expires_at=now),
        ])
        self.db.commit()
        like_ats = {
            posts[0]: now - timedelta(minutes=1),
            posts[1]: now - timedelta(hours=2),
            posts[2]: now - timedelta(minutes=1),
            posts[3]: now - timedelta(minutes=1),
            posts[4]: now - timedelta(minutes=1),
        }

        self.assertEqual(listing_promotions.blocking_many(self.db, "poshmark", [], "offer"), {})

        engine = self.db.get_bind()
        queries = 0

        def count_sql(*_args):
            nonlocal queries
            queries += 1

        with patch.object(listing_promotions, "_BLOCKING_QUERY_CHUNK_SIZE", 2):
            event.listen(engine, "before_cursor_execute", count_sql)
            try:
                batched = listing_promotions.blocking_many(
                    self.db, "poshmark", posts + [posts[0]], "offer", new_like_ats=like_ats,
                )
            finally:
                event.remove(engine, "before_cursor_execute", count_sql)

        self.assertEqual(queries, 3)
        expected = {
            post: reason
            for post in posts
            if (reason := listing_promotions.blocking(self.db, "poshmark", post, "offer", new_like_at=like_ats[post]))
        }
        self.assertEqual(batched, expected)
        self.assertEqual(set(batched), {posts[0], posts[1]})

    def test_preview_uses_fixed_sessions_and_queries_for_many_items(self):
        ids = []
        for index in range(25):
            post = f"{index + 1:024x}"
            conv = ConversationRepo(self.db).create(title=f"Preview Batch {index}")
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Batch-{post}"}})
            if index % 2 == 0:
                self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id,
                                                  floor_cents=1500))
            ids.append(conv.id)
        self.db.commit()
        engine = self.db.get_bind()
        base_session_maker = sessionmaker(bind=engine)

        def run_preview(items: list[str], action: str, floor_offset: int) -> tuple[int, int, int, dict]:
            sessions = [0]
            queries = [0]
            cloud_checks = [0]
            in_remote = [False]
            remote_sessions = [0]

            def counted_session():
                sessions[0] += 1
                if in_remote[0]:
                    remote_sessions[0] += 1
                return base_session_maker()

            def on_exec(*_args, **_kwargs):
                queries[0] += 1

            def counted_cloud_check(marketplace, db=None):
                cloud_checks[0] += 1
                return False

            async def wrapped_answer(job, message_type, payload, timeout=0):
                in_remote[0] = True
                try:
                    return await self.answer(job, message_type, payload, timeout=timeout)
                finally:
                    in_remote[0] = False

            body = {"conversation_ids": items, "marketplace": "poshmark", "action": action}
            if action == "offer":
                body["discount_percent"] = 20
                body["floors"] = {conv_id: f"{10 + floor_offset + (idx % 10)}.00" for idx, conv_id in enumerate(items)}

            event.listen(engine, "before_cursor_execute", on_exec)
            try:
                with patch("anteroom.database.SessionLocal", counted_session), \
                     patch("anteroom.services.cloud_sessions.has_active_write_session", side_effect=counted_cloud_check):
                    self.bridge.side_effect = wrapped_answer
                    response = self.client.post("/api/promotions/preview", json=body)
            finally:
                self.bridge.side_effect = self.answer
                event.remove(engine, "before_cursor_execute", on_exec)

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(remote_sessions[0], 0)
            return sessions[0], queries[0], cloud_checks[0], response.json()

        # Re-seed index 1..3 as fresh inserts between 5-item and 25-item runs so both exercise UPDATE + INSERT.
        few_s, few_q, few_cloud, few_body = run_preview(ids[:5], "offer", floor_offset=0)
        self.db.query(MarketplaceOfferFloor).filter(
            MarketplaceOfferFloor.marketplace == "poshmark",
            MarketplaceOfferFloor.listing_id.in_([f"{i + 1:024x}" for i in range(5) if i % 2 == 1]),
        ).delete(synchronize_session=False)
        self.db.commit()
        many_s, many_q, many_cloud, many_body = run_preview(ids, "offer", floor_offset=10)

        self.assertLessEqual(few_s, 3)
        self.assertLessEqual(many_s, 3)
        self.assertEqual(many_s, few_s)
        self.assertEqual(many_q, few_q)
        self.assertEqual(few_cloud, 1)
        self.assertEqual(many_cloud, 1)
        self.assertEqual([r["conversation_id"] for r in few_body["rows"]], ids[:5])
        self.assertEqual([r["conversation_id"] for r in many_body["rows"]], ids)
        self.assertTrue(all(r["state"] == "preview" for r in many_body["rows"]))
        self.assertEqual(many_body["rows"][0]["floor"], "20.00")
        self.assertEqual(many_body["rows"][1]["floor"], "21.00")

        share_few_s, share_few_q, share_few_cloud, _ = run_preview(ids[:5], "share", floor_offset=0)
        share_many_s, share_many_q, share_many_cloud, share_many_body = run_preview(ids, "share", floor_offset=0)
        self.assertLessEqual(share_many_s, 3)
        self.assertEqual(share_many_s, share_few_s)
        self.assertEqual(share_many_q, share_few_q)
        self.assertEqual((share_few_cloud, share_many_cloud), (1, 1))
        self.assertEqual(len(share_many_body["rows"]), 25)

        # All-missing conversation IDs skip Phase 3 persistence.
        empty_s, _empty_q, _empty_cloud, empty_body = run_preview(["missing-a", "missing-b"], "share", floor_offset=0)
        self.assertLessEqual(empty_s, 1)
        self.assertEqual(empty_body["rows"], [])

    def test_preview_handles_duplicate_listing_ids_and_isolates_bad_floor(self):
        shared_post = "e" * 24
        shared_url = f"https://poshmark.com/listing/Shared-{shared_post}"
        conv_a = ConversationRepo(self.db).create(title="Shared A")
        conv_b = ConversationRepo(self.db).create(title="Shared B")
        conv_bad = ConversationRepo(self.db).create(title="Bad Floor")
        conv_ok = ConversationRepo(self.db).create(title="Good Floor")
        conv_a.notes = merge_notes(conv_a.notes, {"vendooListingUrls": {"poshmark": shared_url}})
        conv_b.notes = merge_notes(conv_b.notes, {"vendooListingUrls": {"poshmark": shared_url}})
        conv_bad.notes = merge_notes(conv_bad.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Bad-{'f' * 24}"}})
        conv_ok.notes = merge_notes(conv_ok.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Ok-{'d' * 24}"}})
        self.db.commit()

        # Duplicate listing_id in the same batch must not hit uq_marketplace_offer_floor_listing;
        # a bad floor string on one item skips only that item without rolling back valid sibling floors.
        response = self.client.post("/api/promotions/preview", json={
            "conversation_ids": [conv_a.id, conv_bad.id, conv_b.id, conv_ok.id],
            "marketplace": "poshmark",
            "action": "offer",
            "discount_percent": 20,
            "floors": {
                conv_a.id: "20.00",
                conv_bad.id: "not-a-price",
                conv_b.id: "30.00",
                conv_ok.id: "25.00",
            },
        })
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()["rows"]
        self.assertEqual([r["conversation_id"] for r in rows], [conv_a.id, conv_bad.id, conv_b.id, conv_ok.id])
        self.assertEqual([r["state"] for r in rows], ["preview", "skipped", "preview", "preview"])
        self.assertEqual((rows[0]["floor"], rows[2]["floor"], rows[3]["floor"]), ("20.00", "30.00", "25.00"))
        self.assertIn("Enter the floor as a price", rows[1]["note"])
        self.assertEqual(len(self.calls("marketplace.promotion_check")), 3)

        self.db.expire_all()
        shared_rows = self.db.query(MarketplaceOfferFloor).filter_by(marketplace="poshmark", listing_id=shared_post).all()
        self.assertEqual(len(shared_rows), 1)
        self.assertEqual((shared_rows[0].floor_cents, shared_rows[0].conversation_id), (3000, conv_b.id))
        ok_floor = self.db.query(MarketplaceOfferFloor).filter_by(marketplace="poshmark", listing_id="d" * 24).one()
        self.assertEqual(ok_floor.floor_cents, 2500)
        self.assertIsNone(self.db.query(MarketplaceOfferFloor).filter_by(marketplace="poshmark", listing_id="f" * 24).first())

    def test_preview_preserves_blocking_precedence_and_input_order(self):
        now = listing_promotions._now()
        sold = ConversationRepo(self.db).create(title="Sold")
        sold.status = "sold"
        sold.notes = merge_notes(sold.notes, {"vendooListingUrls": {"mercari": "https://www.mercari.com/us/item/m00000000001/"}})

        unconfirmed = ConversationRepo(self.db).create(title="Unconfirmed")
        unconfirmed.notes = merge_notes(unconfirmed.notes, {"vendooListingUrls": {"mercari": "https://www.mercari.com/us/item/m00000000002/"}})

        cooldown = ConversationRepo(self.db).create(title="Cooldown")
        cooldown.notes = merge_notes(cooldown.notes, {"vendooListingUrls": {"mercari": "https://www.mercari.com/us/item/m00000000003/"}})

        recent_offer = ConversationRepo(self.db).create(title="Recent Offer")
        recent_offer.notes = merge_notes(recent_offer.notes, {"vendooListingUrls": {"mercari": "https://www.mercari.com/us/item/m00000000004/"}})

        ready = ConversationRepo(self.db).create(title="Ready")
        ready.notes = merge_notes(ready.notes, {"vendooListingUrls": {"mercari": "https://www.mercari.com/us/item/m00000000005/"}})
        self.db.commit()

        # Both unknown AND Mercari cooldown on m00000000002 -> unconfirmed must take precedence.
        self.db.add_all([
            ListingPromotion(batch_id="b1", conversation_id=unconfirmed.id, marketplace="mercari", action="offer",
                             listing_id="m00000000002", state="unknown", expires_at=now),
            ListingPromotion(batch_id="b1", conversation_id=unconfirmed.id, marketplace="mercari", action="offer",
                             listing_id="m00000000002", state="skipped", note=listing_promotions.MERCARI_COOLDOWN_NOTE,
                             marketplace_message="You can make an offer again in 47 hours. (once every 3 days)",
                             finished_at=now - timedelta(hours=1), expires_at=now),
            # Both Mercari cooldown AND 24h done offer on m00000000003 -> Mercari cooldown takes precedence.
            ListingPromotion(batch_id="b2", conversation_id=cooldown.id, marketplace="mercari", action="offer",
                             listing_id="m00000000003", state="skipped", note=listing_promotions.MERCARI_COOLDOWN_NOTE,
                             marketplace_message="You can make an offer again in 47 hours. (once every 3 days)",
                             finished_at=now - timedelta(hours=1), expires_at=now),
            ListingPromotion(batch_id="b2", conversation_id=cooldown.id, marketplace="mercari", action="offer",
                             listing_id="m00000000003", state="done", sent_at=now - timedelta(hours=1), expires_at=now),
            ListingPromotion(batch_id="b3", conversation_id=recent_offer.id, marketplace="mercari", action="offer",
                             listing_id="m00000000004", state="done", sent_at=now - timedelta(hours=2), expires_at=now),
        ])
        self.db.commit()

        self.check = {"ok": True, "price_cents": 5000, "like_count": 2, "minimum_discount_percent": 10,
                      "maximum_discount_percent": 48, "offer_price_cents": 4000, "shipping_discounts": []}
        response = self.client.post("/api/promotions/preview", json={
            "conversation_ids": ["missing", sold.id, unconfirmed.id, cooldown.id, recent_offer.id, ready.id],
            "marketplace": "mercari",
            "action": "offer",
            "discount_percent": 20,
            "floors": {c.id: "10.00" for c in (sold, unconfirmed, cooldown, recent_offer, ready)},
        })
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()["rows"]
        self.assertEqual([r["conversation_id"] for r in rows],
                         [sold.id, unconfirmed.id, cooldown.id, recent_offer.id, ready.id])
        self.assertEqual([r["state"] for r in rows], ["skipped", "skipped", "skipped", "skipped", "preview"])
        self.assertIn("sold", rows[0]["note"])
        self.assertIn("unconfirmed", rows[1]["note"])
        self.assertEqual(rows[2]["note"], listing_promotions.MERCARI_COOLDOWN_NOTE)
        self.assertIn("last 24 hours", rows[3]["note"])
        self.assertEqual(len(self.calls("marketplace.promotion_check")), 1)

    def test_preview_stamps_per_item_expiry_during_remote_loop(self):
        ids = []
        for index in range(4):
            post = f"{index + 0x10:024x}"
            conv = ConversationRepo(self.db).create(title=f"Timed Item {index}")
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Timed-{post}"}})
            ids.append(conv.id)
        self.db.commit()

        base = datetime(2026, 12, 25, 12, 0, 0)
        clock = [base]
        sessions = [0]
        remote_sessions = [0]
        in_remote = [False]
        base_session_maker = sessionmaker(bind=self.db.get_bind())

        def counted_session():
            sessions[0] += 1
            if in_remote[0]:
                remote_sessions[0] += 1
            return base_session_maker()

        remote_calls = [0]

        async def stub_review_remote(row, listing_id, *, use_cloud=None):
            in_remote[0] = True
            try:
                call_index = remote_calls[0]
                remote_calls[0] += 1
                clock[0] = clock[0] + timedelta(seconds=60)
                if call_index == 2:
                    raise listing_promotions.PromotionError(429, "Slow down", "rate_limited")
                row.price_cents = 5000
                row.like_count = 3
            finally:
                in_remote[0] = False

        with patch("anteroom.database.SessionLocal", counted_session), \
             patch.object(listing_promotions, "_now", side_effect=lambda: clock[0]), \
             patch.object(listing_promotions, "_review_remote", side_effect=stub_review_remote):
            response = self.client.post("/api/promotions/preview", json={
                "conversation_ids": ids,
                "marketplace": "poshmark",
                "action": "share",
            })

        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()["rows"]
        self.assertEqual(len(rows), 4)
        self.assertLessEqual(sessions[0], 3)
        self.assertEqual(remote_sessions[0], 0)
        self.assertEqual([r["state"] for r in rows], ["preview", "preview", "skipped", "skipped"])
        self.assertIn("Not checked: Slow down", rows[3]["note"])

        expected_starts = [base + timedelta(seconds=60 * i) for i in range(4)]
        for row_data, expected_start in zip(rows, expected_starts, strict=True):
            self.assertEqual(row_data["created_at"], expected_start.isoformat() + "Z")
            self.assertEqual(row_data["expires_at"], (expected_start + listing_promotions.PREVIEW_TTL).isoformat() + "Z")
            # Confirm persisted DB row matches response timestamps as well.
            saved = self.db.get(ListingPromotion, row_data["id"])
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved.created_at, expected_start)
            self.assertEqual(saved.expires_at, expected_start + listing_promotions.PREVIEW_TTL)
