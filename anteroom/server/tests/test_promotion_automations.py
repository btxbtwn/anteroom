from __future__ import annotations

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text, update
from sqlalchemy import exc as sqlalchemy_exc
from sqlalchemy.sql.dml import Update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, get_db
from anteroom.main import app
from anteroom.models.listing_promotion import ListingPromotion, MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.promotion_automation import PromotionAutomation, PromotionRun
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, JobRepo
from anteroom.services import browser_bridge, listing_promotions, promotion_automations
from anteroom.services.vendoo_import import merge_notes

DISCOUNT = "c" * 24
SHARE = {"marketplace": "poshmark", "action": "share", "share_order": "newest", "speed": "slow", "daily_cap": 2,
         "times": ["09:00", "20:00"], "timezone": "America/Chicago"}
OFFER = {"marketplace": "poshmark", "action": "offer", "discount_percent": 20, "min_likes": 2, "shipping_label": "-$1.50"}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class PromotionAutomationsTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        app.dependency_overrides[get_db] = lambda: self.db
        # Promotion sends and reviews open their own short sessions on worker threads.
        self.enterContext(patch("anteroom.database.SessionLocal", sessionmaker(bind=engine)))
        self.client = TestClient(app)
        self.items = []
        for index, days in enumerate((30, 5, 90)):
            conv = ConversationRepo(self.db).create(title=f"Item {index}")
            post = f"{index:024x}"
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Item-{post}"},
                                                  "vendooDates": {"listed": (_now() - timedelta(days=days)).isoformat()}})
            self.items.append((conv, post))
        self.db.commit()
        self.bridge = self.enterContext(patch("anteroom.services.listing_promotions.browser_bridge.request", new_callable=AsyncMock))
        self.bridge.side_effect = self.answer
        self.enterContext(patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=True)))
        self.likes = {post: 3 for _conv, post in self.items}
        self.sent = {}
        self.on_check = None

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()

    async def answer(self, _job, message_type, payload, timeout=0):
        if message_type == "marketplace.promotion_check":
            if self.on_check:
                self.on_check()
            facts = {"ok": True, "price_cents": 5000, "like_count": self.likes[payload["listing_id"]]}
            if payload["action"] == "offer":
                facts.update(minimum_discount_percent=10, maximum_discount_percent=79,
                             offer_price_cents=5000 * (100 - payload["discount_percent"]) // 100,
                             shipping_discounts=[{"id": DISCOUNT, "label": "-$1.50", "min_offer_cents": None}])
            return facts
        if message_type == "marketplace.promote":
            answer = self.sent.get(payload["listing_id"], {"ok": True, "state": "done"})
            if isinstance(answer, Exception):
                raise answer
            return answer
        return {"finished": False, "known": False}

    def promoted(self):
        return [call.args[2] for call in self.bridge.call_args_list if call.args[1] == "marketplace.promote"]

    def like_feed(self, events):
        async def answer(job, message_type, payload, timeout=0):
            if message_type == "marketplace.like_events":
                return {"ok": True, "events": events}
            return await self.answer(job, message_type, payload, timeout)
        self.bridge.side_effect = answer

    def check_likes(self):
        count = asyncio.run(promotion_automations.check_new_likes(sleep=AsyncMock()))
        self.db.expire_all()
        return count

    def test_recent_like_sends_before_round_due_and_repeated_feed_never_resends(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        due = row.next_run_at
        at = _now() - timedelta(seconds=10)
        row.like_events_since = at - timedelta(seconds=10)
        self.db.commit()
        self.like_feed([{"listing_id": self.items[0][1], "at": at.isoformat() + "Z"}])
        self.assertEqual(self.check_likes(), 1)
        self.assertEqual(len(self.promoted()), 1)
        self.assertEqual(row.next_run_at, due)
        # Durable journal also prevents replay after a new service/session load.
        self.db.expire_all()
        self.assertEqual(self.check_likes(), 0)
        self.assertEqual(len(self.promoted()), 1)

    def test_draft_deleted_while_reading_like_feed_is_skipped(self):
        kept, gone = self.items[0], self.items[1]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [kept[0].id, gone[0].id]})
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        at = _now() - timedelta(seconds=10)
        row.like_events_since = at - timedelta(seconds=10)
        self.db.commit()
        feed = [{"listing_id": post, "at": at.isoformat() + "Z"} for _conv, post in (kept, gone)]

        async def answer(job, message_type, payload, timeout=0):
            if message_type == "marketplace.like_events":
                # The seller deletes a draft in another request while Chrome reads the feed.
                self.db.connection().execute(text("DELETE FROM conversations WHERE id = :id"), {"id": gone[0].id})
                return {"ok": True, "events": feed}
            return await self.answer(job, message_type, payload, timeout)
        self.bridge.side_effect = answer
        self.assertEqual(self.check_likes(), 1)
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [kept[1]])

    def test_verified_new_like_can_follow_previous_offer_with_same_total_likes(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        self.due(row.id)
        self.tick()
        self.assertEqual(len(self.promoted()), 3)
        first = self.db.query(ListingPromotion).filter_by(listing_id=self.items[0][1], state="done").one()
        first.created_at = first.sent_at = _now() - timedelta(minutes=2)
        row.like_events_since = _now() - timedelta(minutes=3)
        self.db.commit()
        self.like_feed([{"listing_id": self.items[0][1], "at": (_now() - timedelta(minutes=1)).isoformat() + "Z"}])
        self.assertEqual(self.check_likes(), 1)
        self.assertEqual(len(self.promoted()), 4)
        self.assertEqual(self.check_likes(), 0)
        self.assertIsNotNone(listing_promotions.blocking(self.db, "poshmark", self.items[0][1], "offer"))

    def test_recent_like_respects_approval_exclusions_and_minimum(self):
        saved = self.create({**OFFER, "excluded_ids": [self.items[0][0].id], "minimum_price": "45"})
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.like_events_since = _now() - timedelta(minutes=2)
        self.db.commit()
        self.like_feed([{"listing_id": post, "at": (_now() - timedelta(minutes=1)).isoformat() + "Z"}
                        for _conv, post in self.items])
        self.check_likes()
        self.assertEqual(self.promoted(), [])
        checked = [call.args[2]["listing_id"] for call in self.bridge.call_args_list if call.args[1] == "marketplace.promotion_check"]
        self.assertNotIn(self.items[0][1], checked)
        promotion_automations.pause(self.db, row.id)
        self.bridge.reset_mock()
        self.check_likes()
        self.bridge.assert_not_awaited()

    def test_old_future_malformed_and_unknown_likes_cannot_trigger(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        self.like_feed([
            {"listing_id": self.items[0][1], "at": (_now() - timedelta(days=1)).isoformat() + "Z"},
            {"listing_id": self.items[1][1], "at": (_now() + timedelta(days=1)).isoformat() + "Z"},
            {"listing_id": "not-ours", "at": _now().isoformat() + "Z"},
        ])
        self.assertEqual(self.check_likes(), 0)
        self.assertEqual(self.promoted(), [])
        self.like_feed([{"listing_id": self.items[0][1], "at": "bad"}])
        self.assertEqual(self.check_likes(), 0)
        self.assertFalse(row.enabled)

    def test_pause_during_like_check_prevents_send(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.like_events_since = _now() - timedelta(minutes=2)
        self.db.commit()
        self.like_feed([{"listing_id": self.items[0][1], "at": (_now() - timedelta(minutes=1)).isoformat() + "Z"}])
        self.on_check = lambda: promotion_automations.pause(self.db, row.id)
        self.check_likes()
        self.assertEqual(self.promoted(), [])

    def test_depop_recent_like_uses_the_same_approved_offer_path(self):
        conv, _post = self.items[0]
        slug = "seller-classic-blue-coat"
        conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"depop": f"https://www.depop.com/products/{slug}/"}})
        self.db.commit()
        self.likes[slug] = 3
        saved = self.create({**OFFER, "marketplace": "depop", "shipping_label": None})
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.like_events_since = _now() - timedelta(minutes=2)
        self.db.commit()
        self.like_feed([{"listing_id": slug, "at": (_now() - timedelta(minutes=1)).isoformat() + "Z"}])
        self.assertEqual(self.check_likes(), 1)
        self.assertEqual(self.promoted()[0]["marketplace"], "depop")
        self.assertEqual(self.check_likes(), 0)

    def test_a_like_already_checked_does_not_read_the_listing_again_on_every_tick(self):
        # Seen 2026-11-17: a liked Poshmark listing sold; its like stayed in the recent feed, and each
        # one-minute tick read the listing again until Anteroom recorded the sale.
        conv, post = self.items[0]
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        at = _now() - timedelta(seconds=10)
        row.like_events_since = at - timedelta(seconds=10)
        self.db.commit()
        events = [{"listing_id": post, "at": at.isoformat() + "Z"}]

        async def sold(job, message_type, payload, timeout=0):
            if message_type == "marketplace.like_events":
                return {"ok": True, "events": events}
            if message_type == "marketplace.promotion_check":
                return {"ok": False, "error": "This Poshmark listing has sold or is not available.", "error_code": "rejected",
                        "safe_to_retry": True}
            return {"finished": False, "known": False}

        self.bridge.side_effect = sold
        self.check_likes()
        self.assertEqual(self.checked(), [post])
        for _ in range(2):
            self.bridge.reset_mock()
            self.assertEqual(self.check_likes(), 0)
            self.assertEqual(self.checked(), [])
        self.assertEqual(self.db.query(ListingPromotion).filter_by(listing_id=post).count(), 1)
        # A like after that check is read.
        self.db.query(ListingPromotion).update({"created_at": _now() - timedelta(minutes=1)})
        self.db.commit()
        events.append({"listing_id": post, "at": (_now() - timedelta(seconds=5)).isoformat() + "Z"})
        self.bridge.reset_mock()
        self.check_likes()
        self.assertEqual(self.checked(), [post])
        self.assertEqual(self.promoted(), [])

    def test_new_like_never_bypasses_an_unconfirmed_offer(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.like_events_since = _now() - timedelta(minutes=3)
        conv, post = self.items[0]
        send = listing_promotions.new_row(conv, "poshmark", "offer", "earlier", 20, row.id)
        send.listing_id, send.state = post, "unknown"
        send.created_at = send.sent_at = _now() - timedelta(minutes=2)
        self.db.add(send)
        self.db.commit()
        at = _now() - timedelta(minutes=1)
        self.like_feed([{"listing_id": post, "at": at.isoformat() + "Z"}])
        with patch.object(listing_promotions, "blocking_many", wraps=listing_promotions.blocking_many) as blocking_many:
            self.assertEqual(self.check_likes(), 0)
        blocking_many.assert_called_once_with(ANY, "poshmark", [post], "offer", new_like_ats={post: at})
        self.assertEqual(self.checked(), [])
        self.assertEqual(self.promoted(), [])

    def create(self, body):
        response = self.client.post("/api/promotion-automations", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def enable(self, automation_id):
        response = self.client.post(f"/api/promotion-automations/{automation_id}/enable", json={"confirm": True})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def due(self, automation_id):
        row = self.db.get(PromotionAutomation, automation_id)
        row.next_run_at = _now() - timedelta(minutes=1)
        self.db.commit()

    def tick(self):
        ran = asyncio.run(promotion_automations.tick(sleep=AsyncMock()))
        self.db.expire_all()
        return ran

    def test_saved_off_and_enabling_or_editing_sends_nothing(self):
        saved = self.create(SHARE)
        self.assertFalse(saved["enabled"])
        self.assertEqual((saved["times"], saved["daily_cap"]), (["09:00", "20:00"], 2))
        self.assertEqual(self.client.post(f"/api/promotion-automations/{saved['id']}/enable", json={}).status_code, 422)
        self.assertEqual(self.tick(), 0)
        on = self.enable(saved["id"])
        self.assertTrue(on["enabled"])
        self.assertGreater(datetime.fromisoformat(on["next_run_at"].rstrip("Z")), _now())
        self.assertEqual(self.tick(), 0)
        edited = self.client.put(f"/api/promotion-automations/{saved['id']}", json={**SHARE, "daily_cap": 5}).json()
        self.assertEqual((edited["enabled"], edited["daily_cap"]), (False, 5))
        self.bridge.assert_not_called()

    def test_invalid_settings_are_refused(self):
        for body in ({**SHARE, "times": []}, {**SHARE, "times": ["25:00"]}, {**SHARE, "daily_cap": 8001},
                     {**SHARE, "timezone": "Mars/Base"}, {**OFFER, "discount_percent": None},
                     {**OFFER, "marketplace": "mercari", "shipping_label": "-$1"}, {"marketplace": "depop", "action": "share"},
                     {**SHARE, "scope": "items", "conversation_ids": []}):
            self.assertIn(self.client.post("/api/promotion-automations", json=body).status_code, (400, 422), body)

    def test_depop_rules_save_off_and_turn_on_only_when_asked(self):
        saved = self.create({**OFFER, "marketplace": "depop", "shipping_label": None})
        self.assertTrue(saved["available"])
        self.assertFalse(saved["enabled"])
        self.assertEqual(self.tick(), 0)
        self.assertTrue(self.enable(saved["id"])["enabled"])
        self.bridge.assert_not_called()

    def mercari_items(self, count):
        items = []
        for index in range(count):
            conv = ConversationRepo(self.db).create(title=f"Mercari {index}")
            item = f"m{index + 1:011d}"
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"mercari": f"https://www.mercari.com/us/item/{item}/"}})
            self.db.add(MarketplaceOfferFloor(marketplace="mercari", listing_id=item, conversation_id=conv.id, floor_cents=3000))
            self.likes[item] = 3
            items.append((conv, item))
        self.db.commit()
        return items

    def test_mercari_cooldown_skips_later_rounds_without_likes_and_other_items_continue(self):
        (first, item), (second, other) = self.mercari_items(2)
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items",
                             "conversation_ids": [first.id, second.id]})
        self.enable(saved["id"])
        original = self.answer

        async def refuse(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check" and payload["listing_id"] == item:
                return {"ok": False, "error": "Mercari refused the request.", "error_code": "rejected", "safe_to_retry": True,
                        "marketplace_message": "You can make an offer again in 47 hours. (once every 3 days)"}
            return await original(job, message_type, payload, timeout)

        self.bridge.side_effect = refuse
        self.due(saved["id"])
        self.tick()
        self.assertEqual(sorted(self.checked()), sorted([item, other]))
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [other])
        refusal = self.db.query(ListingPromotion).filter_by(listing_id=item).one()
        self.assertIsNone(refusal.like_count)
        self.assertIsNone(refusal.sent_at)
        self.assertIn("47 hours", refusal.marketplace_message)
        self.db.expire_all()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [])
        self.assertEqual(self.promoted(), [])
        self.assertTrue(self.db.get(PromotionAutomation, saved["id"]).enabled)

    def test_mercari_minimum_offer_refusal_waits_a_day_before_the_scan_reads_it_again(self):
        (first, item), (second, other) = self.mercari_items(2)
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items",
                             "conversation_ids": [first.id, second.id]})
        self.enable(saved["id"])
        original = self.answer

        async def refuse(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check" and payload["listing_id"] == item:
                # The reply recorded on the seller's account, 2026-11-17 (release 0.1.1006).
                return {"ok": False, "error": "Mercari refused the request.", "error_code": "rejected", "safe_to_retry": True,
                        "marketplace_message": "Oops! Your offer can't be less than $1.00.", "preview_step": "mercari-eligibility",
                        "price_cents": 150}
            return await original(job, message_type, payload, timeout)

        self.bridge.side_effect = refuse
        self.due(saved["id"])
        self.tick()
        self.assertEqual(sorted(self.checked()), sorted([item, other]))
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [other])
        refusal = self.db.query(ListingPromotion).filter_by(listing_id=item).one()
        # The price Mercari's item read returned just before it refused.
        self.assertEqual((refusal.state, refusal.sent_at, refusal.price_cents), ("skipped", None, 150))
        self.assertEqual(refusal.note, "Mercari would not allow an offer to likers on this listing: Oops! Your offer can't be less than $1.00.")
        # The next scans do not read it again, and journal nothing new for it.
        for _ in range(2):
            self.db.expire_all()
            self.bridge.reset_mock()
            self.due(saved["id"])
            self.tick()
            self.assertEqual(self.checked(), [])
        self.assertEqual(self.db.query(ListingPromotion).filter_by(listing_id=item).count(), 1)
        self.assertIn(f"{promotion_automations.HELD_AFTER_REFUSAL} (1)",
                      self.db.query(PromotionRun).order_by(PromotionRun.started_at.desc()).first().note)
        self.assertTrue(self.db.get(PromotionAutomation, saved["id"]).enabled)
        # A day later the scan reads it again.
        refusal.created_at = _now() - timedelta(hours=24, minutes=1)
        self.db.commit()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [item])
        self.assertEqual(self.promoted(), [])

    def poshmark_refusal(self, types):
        """Chrome's reply when Poshmark answers the post read with an error body of this type, per listing."""
        original = self.answer

        async def refuse(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check" and payload["listing_id"] in types:
                return {"ok": False, "error": "Poshmark refused the read.", "error_code": "rejected", "safe_to_retry": True,
                        "marketplace_message": types[payload["listing_id"]]}
            return await original(job, message_type, payload, timeout)
        return refuse

    def test_poshmark_removed_listing_is_reported_once_then_waits_a_day_and_changes_nothing(self):
        (first, removed), (second, live), (third, unclear) = self.items
        for conv, post in self.items:
            MarketplaceListingRepo(self.db).save(conv.id, "poshmark", {"listing_id": post, "state": "published"})
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [first.id, second.id, third.id]})
        self.enable(saved["id"])
        # Another refusal on the same read says nothing about the listing being removed.
        self.bridge.side_effect = self.poshmark_refusal({removed: "PostRemovedError", unclear: "InternalServerError"})

        def round_logs():
            self.db.expire_all()
            self.bridge.reset_mock()
            self.due(saved["id"])
            with self.assertLogs("anteroom.listing_promotions", level="INFO") as logs:
                self.tick()
            return [(record.levelname, record.getMessage()) for record in logs.records]

        entries = round_logs()
        self.assertEqual(sorted(self.checked()), sorted([removed, live, unclear]))
        self.assertEqual([lvl for lvl, line in entries if "PostRemovedError" in line], ["INFO"], entries)
        self.assertEqual([lvl for lvl, line in entries if "InternalServerError" in line], ["ERROR"], entries)
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [live])
        refusal = self.db.query(ListingPromotion).filter_by(listing_id=removed).one()
        self.assertEqual((refusal.state, refusal.sent_at), ("skipped", None))
        # Poshmark's own word, without who removed it and never as a sale.
        self.assertEqual(refusal.note, "Poshmark reports this listing was removed: PostRemovedError")
        self.assertEqual(self.db.query(ListingPromotion).filter_by(listing_id=unclear).one().note,
                         "Poshmark refused the read: InternalServerError")
        # The next rounds read the unclear one again and report it at ERROR; the removed one is neither read nor reported.
        for _ in range(2):
            entries = round_logs()
            self.assertEqual(self.checked(), [unclear])
            self.assertEqual([line for _, line in entries if "PostRemovedError" in line], [])
            self.assertEqual([lvl for lvl, _ in entries], ["ERROR"], entries)
            self.assertIn(f"{promotion_automations.HELD_AFTER_REFUSAL} (1)",
                          self.db.query(PromotionRun).order_by(PromotionRun.started_at.desc()).first().note)
        self.assertEqual(self.db.query(ListingPromotion).filter_by(listing_id=removed).count(), 1)
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [])
        # Nothing was sent for it and its recorded status is untouched.
        listing = self.db.query(MarketplaceListing).filter_by(conversation_id=first.id, marketplace="poshmark").one()
        self.assertEqual((listing.state, listing.listing_id), ("published", removed))
        self.assertTrue(self.db.get(PromotionAutomation, saved["id"]).enabled)
        # The hold is bounded: a day later the scan reads it again (still at INFO, not ERROR).
        self.db.query(ListingPromotion).filter_by(listing_id=removed).one().created_at = _now() - timedelta(hours=24, minutes=1)
        self.db.commit()
        entries = round_logs()
        self.assertEqual(sorted(self.checked()), sorted([removed, unclear]))
        self.assertEqual([lvl for lvl, line in entries if "PostRemovedError" in line], ["INFO"], entries)

    def test_depop_product_not_found_waits_a_day_unless_a_like_arrives_and_unrecognized_404s_do_not(self):
        (first, _p0), (second, _p1) = self.items[:2]
        missing, older = "seller-missing-cami-top", "seller-older-bridge-top"
        for conv, slug in ((first, missing), (second, older)):
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"depop": f"https://www.depop.com/products/{slug}/"}})
            self.likes[slug] = 3
        self.db.commit()
        saved = self.create({**OFFER, "marketplace": "depop", "shipping_label": None, "scope": "items",
                             "conversation_ids": [first.id, second.id]})
        self.enable(saved["id"])

        async def not_found(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check":
                facts = {"ok": False, "error": "Depop refused the request (HTTP 404).", "error_code": "rejected",
                         "safe_to_retry": True, "marketplace_message": "Product not found"}
                # A Bridge from before preview steps were reported is not recognized.
                return facts if payload["listing_id"] == older else {**facts, "preview_step": "depop-product"}
            return {"finished": False, "known": False}

        self.bridge.side_effect = not_found
        self.due(saved["id"])
        self.tick()
        self.assertEqual(sorted(self.checked()), sorted([missing, older]))
        self.assertEqual(self.db.query(ListingPromotion).filter_by(listing_id=missing).one().note,
                         "Depop could not find a listing at this item's saved Depop link: Product not found")
        self.assertEqual(self.db.query(ListingPromotion).filter_by(listing_id=older).one().note,
                         "Depop refused the request (HTTP 404): Product not found")
        self.db.expire_all()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [older])
        # A like newer than the refusal is read at once: Depop knows the listing by that link after all.
        self.db.query(ListingPromotion).update({"created_at": _now() - timedelta(minutes=1)})
        row = self.db.get(PromotionAutomation, saved["id"])
        at = _now() - timedelta(seconds=10)
        row.like_events_since = at - timedelta(seconds=10)
        self.db.commit()
        events = [{"listing_id": missing, "at": at.isoformat() + "Z"}]

        async def liked(job, message_type, payload, timeout=0):
            if message_type == "marketplace.like_events":
                return {"ok": True, "events": events}
            return await not_found(job, message_type, payload, timeout)

        self.bridge.side_effect = liked
        self.bridge.reset_mock()
        self.check_likes()
        self.assertEqual(self.checked(), [missing])
        self.assertEqual(self.promoted(), [])
        # The feed keeps showing that like on the next ticks; it is older than the new refusal, so nothing is read.
        for _ in range(2):
            self.bridge.reset_mock()
            self.assertEqual(self.check_likes(), 0)
            self.assertEqual(self.checked(), [])
        # A newer like is read again.
        self.db.query(ListingPromotion).update({"created_at": _now() - timedelta(minutes=1)})
        self.db.commit()
        events.append({"listing_id": missing, "at": (_now() - timedelta(seconds=5)).isoformat() + "Z"})
        self.bridge.reset_mock()
        self.check_likes()
        self.assertEqual(self.checked(), [missing])
        self.assertFalse(self.db.query(ListingPromotion).filter(ListingPromotion.sent_at.is_not(None)).count())

    def test_a_new_recorded_mercari_price_releases_the_hold(self):
        (conv, item), = self.mercari_items(1)
        listing = MarketplaceListing(conversation_id=conv.id, marketplace="mercari", state="published", listing_id=item,
                                     listing_url=f"https://www.mercari.com/us/item/{item}/", listed_price=25.0)
        self.db.add(listing)
        self.db.commit()
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.bridge.side_effect = self.mercari_refusal(price_cents=150)
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [item])
        # Anteroom's older record of $25 is not a change since the refusal; the same price recorded again is not either.
        for price in (None, 1.5):
            MarketplaceListingRepo(self.db).save(conv.id, "mercari", {"inventory_observation": {"price": None}})
            if price is not None:
                MarketplaceListingRepo(self.db).save(conv.id, "mercari", {"listed_price": price, "state": "published", "action": "update"})
            self.db.expire_all()
            self.bridge.reset_mock()
            self.due(saved["id"])
            self.tick()
            self.assertEqual(self.checked(), [], price)
        # A new price recorded after the refusal (an Update, or a verified read) is read at once.
        listing = self.db.get(MarketplaceListing, listing.id)
        MarketplaceListingRepo(self.db).save(conv.id, "mercari", {"listed_price": 30.0})
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [item])

    def test_an_older_bridge_mercari_refusal_without_a_price_is_held_for_the_day(self):
        # Bridges before 0.2.74 send no price with the refusal; installed Bridges lag the server.
        (conv, item), = self.mercari_items(1)
        listing = MarketplaceListing(conversation_id=conv.id, marketplace="mercari", state="published", listing_id=item,
                                     listing_url=f"https://www.mercari.com/us/item/{item}/", listed_price=25.0)
        self.db.add(listing)
        self.db.commit()
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.bridge.side_effect = self.mercari_refusal()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [item])
        refusal = self.db.query(ListingPromotion).filter_by(listing_id=item).one()
        self.assertEqual((refusal.state, refusal.price_cents), ("skipped", None))
        # With no refusal price to compare, a new recorded price does not release it; the day does.
        listing = self.db.get(MarketplaceListing, listing.id)
        MarketplaceListingRepo(self.db).save(conv.id, "mercari", {"listed_price": 30.0})
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [])
        self.assertTrue(self.db.get(PromotionAutomation, saved["id"]).enabled)
        self.db.query(ListingPromotion).update({"created_at": _now() - timedelta(hours=24, minutes=1)})
        self.db.commit()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [item])

    def test_refusals_on_most_of_a_rules_listings_are_not_held(self):
        items = self.mercari_items(5)
        refused = {item for _conv, item in items[:4]}
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items",
                             "conversation_ids": [conv.id for conv, _item in items]})
        self.enable(saved["id"])
        self.bridge.side_effect = self.mercari_refusal(refused=refused)
        self.due(saved["id"])
        self.tick()
        self.assertEqual(len(self.checked()), 5)
        # Four of five refused alike looks like a broad change at Mercari, not four listings: keep reading them, loudly.
        self.db.expire_all()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(sorted(self.checked()), sorted(refused))

    def test_excluded_refusals_do_not_release_a_covered_hold(self):
        items = self.mercari_items(8)
        refused = {item for _conv, item in items[:4]}
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items",
                             "conversation_ids": [conv.id for conv, _item in items]})
        self.enable(saved["id"])
        self.bridge.side_effect = self.mercari_refusal(refused=refused)
        self.due(saved["id"])
        self.tick()
        row = self.db.get(PromotionAutomation, saved["id"])
        row.excluded_ids = [conv.id for conv, _item in items[:3]]
        self.db.commit()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertNotIn(items[3][1], self.checked())

    def test_like_arriving_during_read_is_checked_on_next_feed_tick(self):
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.likes[post] = 0
        started = (_now() + timedelta(seconds=1)).replace(microsecond=123100)
        arrived = started + timedelta(microseconds=500)
        with patch.object(promotion_automations, "_now", return_value=started):
            self.due(saved["id"])
            self.tick()
        check = self.db.query(ListingPromotion).filter_by(listing_id=post).one()
        self.assertEqual(check.created_at, started)
        self.assertLess(check.created_at, arrived)
        # Match the Bridge's Date.toISOString(): the later like loses microseconds.
        self.like_feed([{"listing_id": post, "at": arrived.isoformat(timespec="milliseconds") + "Z"}])
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=started + timedelta(seconds=1)):
            self.assertEqual(self.check_likes(), 1)
        self.assertEqual(self.checked(), [post])
        # The later completed check suppresses that like on subsequent feed ticks.
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=started + timedelta(seconds=2)):
            self.assertEqual(self.check_likes(), 0)
        self.assertEqual(self.checked(), [])

    def test_like_from_an_earlier_millisecond_is_already_checked(self):
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.likes[post] = 0
        started = (_now() + timedelta(seconds=1)).replace(microsecond=123100)
        with patch.object(promotion_automations, "_now", return_value=started):
            self.due(saved["id"])
            self.tick()
        self.like_feed([{"listing_id": post, "at": (started - timedelta(milliseconds=1)).isoformat(timespec="milliseconds") + "Z"}])
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=started + timedelta(seconds=1)):
            self.assertEqual(self.check_likes(), 0)
        self.assertEqual(self.checked(), [])

    def test_count_only_scan_skip_keeps_an_unseen_liker_eligible(self):
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        original = self.db.query(ListingPromotion).filter_by(listing_id=post).one()
        original.created_at = original.sent_at = _now() - timedelta(days=2)
        at = _now() + timedelta(seconds=1)
        rule = self.db.get(PromotionAutomation, saved["id"])
        rule.like_events_since = at - timedelta(seconds=1)
        self.db.commit()
        # A replacement liker leaves the aggregate count unchanged.
        with patch.object(promotion_automations, "_now", return_value=at + timedelta(seconds=1)):
            self.due(saved["id"])
            self.tick()
        skipped = self.db.query(ListingPromotion).filter_by(listing_id=post, state="skipped").one()
        self.assertIn("no new likers since the last offer", skipped.note)
        self.like_feed([{"listing_id": post, "at": at.isoformat() + "Z"}])
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=at + timedelta(seconds=2)):
            self.assertEqual(self.check_likes(), 1)
        self.assertEqual(self.checked(), [post])
        self.assertEqual(len(self.promoted()), 1)
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=at + timedelta(seconds=3)):
            self.assertEqual(self.check_likes(), 0)
        self.assertEqual(self.checked(), [])

    def test_like_is_retried_after_chrome_disconnects_before_preview(self):
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.likes[post] = 0
        at = _now() + timedelta(seconds=1)
        events = [{"listing_id": post, "at": at.isoformat(timespec="milliseconds") + "Z"}]

        async def disconnected(job, message_type, payload, timeout=0):
            if message_type == "marketplace.like_events":
                return {"ok": True, "events": events}
            raise browser_bridge.BrowserBridgeError("Chrome disconnected")

        self.bridge.side_effect = disconnected
        with patch.object(promotion_automations, "_now", return_value=at + timedelta(seconds=1)):
            self.check_likes()
        self.assertEqual(self.checked(), [post])
        failure = self.db.query(ListingPromotion).filter_by(listing_id=post).one()
        self.assertEqual(failure.state, "failed")
        self.assertIsNone(failure.sent_at)
        self.assertIn("Chrome disconnected", failure.note)
        run = self.db.query(PromotionRun).filter_by(automation_id=saved["id"]).one()
        self.assertEqual((run.sent, run.skipped, run.failed), (0, 0, 1))
        self.assertIn("Chrome disconnected", run.note)
        self.assertEqual(self.promoted(), [])
        self.like_feed(events)
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=at + timedelta(seconds=2)):
            self.assertEqual(self.check_likes(), 1)
        self.assertEqual(self.checked(), [post])
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=at + timedelta(seconds=3)):
            self.assertEqual(self.check_likes(), 0)
        self.assertEqual(self.checked(), [])
        self.assertEqual(self.promoted(), [])
        self.assertFalse(self.db.query(ListingPromotion).filter(ListingPromotion.sent_at.is_not(None)).count())

    def test_chrome_preview_refusal_is_counted_as_failed_without_sending(self):
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.bridge.return_value = {"ok": False, "error": "Connect Chrome first.", "error_code": "chrome"}
        self.bridge.side_effect = None
        self.due(saved["id"])
        self.tick()
        failure = self.db.query(ListingPromotion).filter_by(listing_id=post).one()
        self.assertEqual(failure.state, "failed")
        self.assertIsNone(failure.sent_at)
        self.assertIn("Connect Chrome first", failure.note)
        run = self.db.query(PromotionRun).filter_by(automation_id=saved["id"]).one()
        self.assertEqual((run.sent, run.skipped, run.failed), (0, 0, 1))
        self.assertIn("Connect Chrome first", run.note)
        self.assertEqual(self.promoted(), [])

    def test_sent_rows_including_failed_are_not_retried_for_an_already_checked_like(self):
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        now = _now()
        at = now - timedelta(seconds=1)
        rule = self.db.get(PromotionAutomation, saved["id"])
        rule.like_events_since = at - timedelta(seconds=1)
        send = listing_promotions.new_row(conv, "poshmark", "offer", "already-sent", 20, rule.id)
        send.listing_id, send.created_at, send.sent_at = post, now, now
        self.db.add(send)
        self.like_feed([{"listing_id": post, "at": at.isoformat(timespec="milliseconds") + "Z"}])
        for state in ("failed", "sending", "unknown", "done"):
            with self.subTest(state=state):
                send.state = state
                self.db.commit()
                self.bridge.reset_mock()
                self.assertEqual(self.check_likes(), 0)
                self.assertEqual(self.checked(), [])
                self.assertEqual(self.promoted(), [])
                self.assertEqual(send.sent_at, now)
        self.assertEqual(self.db.query(ListingPromotion).filter_by(listing_id=post).count(), 1)

    def test_held_refusal_reads_a_same_millisecond_like_once(self):
        conv, _post = self.items[0]
        slug = "seller-missing-cami-top"
        conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"depop": f"https://www.depop.com/products/{slug}/"}})
        self.db.commit()
        saved = self.create({**OFFER, "marketplace": "depop", "shipping_label": None,
                             "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        started = (_now() + timedelta(seconds=1)).replace(microsecond=123100)
        arrived = started + timedelta(microseconds=500)

        async def not_found(job, message_type, payload, timeout=0):
            if message_type == "marketplace.like_events":
                return {"ok": True, "events": [{"listing_id": slug, "at": arrived.isoformat(timespec="milliseconds") + "Z"}]}
            return {"ok": False, "error": "Depop refused the request (HTTP 404).", "error_code": "rejected",
                    "safe_to_retry": True, "marketplace_message": "Product not found", "preview_step": "depop-product"}

        self.bridge.side_effect = not_found
        with patch.object(promotion_automations, "_now", return_value=started):
            self.due(saved["id"])
            self.tick()
        refusal = self.db.query(ListingPromotion).filter_by(listing_id=slug).one()
        self.assertEqual(refusal.state, "skipped")
        self.assertEqual(refusal.created_at, started)
        self.assertIn("saved Depop link", refusal.note)
        self.assertIsNone(refusal.sent_at)
        self.bridge.reset_mock()
        with patch.object(promotion_automations, "_now", return_value=started + timedelta(seconds=1)):
            self.assertEqual(self.check_likes(), 1)
        self.assertEqual(self.checked(), [slug])
        self.assertEqual(self.promoted(), [])
        for seconds in (2, 3):
            self.bridge.reset_mock()
            with patch.object(promotion_automations, "_now", return_value=started + timedelta(seconds=seconds)):
                self.assertEqual(self.check_likes(), 0)
            self.assertEqual(self.checked(), [])
            self.assertEqual(self.promoted(), [])
        refusals = self.db.query(ListingPromotion).filter_by(listing_id=slug).all()
        self.assertEqual(len(refusals), 2)
        self.assertTrue(all(row.state == "skipped" and row.sent_at is None for row in refusals))

    def test_price_recorded_during_preview_does_not_release_later_refusal(self):
        (conv, item), = self.mercari_items(1)
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        refuse = self.mercari_refusal(price_cents=150)

        async def record_then_refuse(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check":
                MarketplaceListingRepo(self.db).save(conv.id, "mercari", {"listed_price": 25.0})
            return await refuse(job, message_type, payload, timeout)

        self.bridge.side_effect = record_then_refuse
        self.due(saved["id"])
        self.tick()
        refusal = self.db.query(ListingPromotion).filter_by(listing_id=item).one()
        listing = self.db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="mercari").one()
        self.assertLess(refusal.created_at, listing.price_recorded_at)
        self.assertLess(listing.price_recorded_at, refusal.finished_at)
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [])

    def mercari_refusal(self, *, refused=None, price_cents=None):
        original = self.answer

        async def refuse(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check" and (refused is None or payload["listing_id"] in refused):
                return {"ok": False, "error": "Mercari refused the request.", "error_code": "rejected", "safe_to_retry": True,
                        "marketplace_message": "Oops! Your offer can't be less than $1.00.", "preview_step": "mercari-eligibility",
                        **({"price_cents": price_cents} if price_cents is not None else {})}
            return await original(job, message_type, payload, timeout)
        return refuse

    def test_a_mercari_offer_rule_starts_off_and_pauses_on_an_unknown_result(self):
        (first, first_item), (second, second_item) = self.mercari_items(2)
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items",
                             "conversation_ids": [first.id, second.id]})
        self.assertEqual((saved["enabled"], saved["available"]), (False, True))
        self.due(saved["id"])
        self.assertEqual(self.tick(), 0)
        self.bridge.assert_not_called()
        self.enable(saved["id"])
        self.due(saved["id"])
        for item in (first_item, second_item):
            self.sent[item] = browser_bridge.BrowserBridgeError("Chrome did not answer in time.")
        self.tick()
        sent = self.promoted()
        self.assertEqual(len(sent), 1)
        unknown = sent[0]["listing_id"]
        automation = self.db.get(PromotionAutomation, saved["id"])
        self.assertFalse(automation.enabled)
        self.assertIn("not confirmed", automation.paused_reason)
        # Back on, the unconfirmed listing stays blocked; the other one is offered once.
        self.sent.clear()
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        sent = self.promoted()
        self.assertEqual([payload["listing_id"] for payload in sent], [unknown, ({first_item, second_item} - {unknown}).pop()])
        self.assertEqual((sent[1]["marketplace"], sent[1]["offer_price_cents"], sent[1]["shipping_discount_id"]), ("mercari", 4000, None))

    def test_a_mercari_sign_out_stops_the_round_and_pauses(self):
        items = self.mercari_items(2)
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items",
                             "conversation_ids": [conv.id for conv, _item in items]})
        self.enable(saved["id"])
        self.due(saved["id"])
        for _conv, item in items:
            self.sent[item] = {"ok": False, "safe_to_retry": True, "error_code": "signed_out", "error": "Mercari asked to sign in again."}
        self.tick()
        self.assertEqual(len(self.promoted()), 1)
        automation = self.db.get(PromotionAutomation, saved["id"])
        self.assertFalse(automation.enabled)
        self.assertIn("sign in", automation.paused_reason)

    def test_cancellation_during_share_claim_closes_the_run_and_restores_its_slot(self):
        automation_id = self.create(SHARE)["id"]
        self.enable(automation_id)
        self.due(automation_id)
        due = self.db.get(PromotionAutomation, automation_id).next_run_at
        begin = promotion_automations._begin_round

        async def cancel_during_claim():
            entered = asyncio.Event()
            resume = Event()
            loop = asyncio.get_running_loop()

            def delayed_begin(db, *args):
                loop.call_soon_threadsafe(entered.set)
                assert resume.wait(5)
                return begin(db, *args)

            with patch.object(promotion_automations, "_begin_round", delayed_begin):
                task = asyncio.create_task(promotion_automations.run_round(automation_id, expected_next_run_at=due))
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    task.cancel()
                    await asyncio.sleep(0)
                finally:
                    resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        asyncio.run(cancel_during_claim())
        self.db.expire_all()
        run = self.db.query(PromotionRun).filter_by(automation_id=automation_id).one()
        self.assertIsNotNone(run.finished_at)
        self.assertIn("Stopped", run.note)
        self.assertEqual(self.db.get(PromotionAutomation, automation_id).next_run_at, due)
        self.bridge.assert_not_called()

    def test_a_share_round_follows_order_exclusions_cap_and_speed(self):
        newest, _middle, oldest = self.items[1], self.items[0], self.items[2]
        saved = self.create({**SHARE, "excluded_ids": [newest[0].id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.assertEqual(self.tick(), 1)
        sent = self.promoted()
        self.assertEqual([payload["listing_id"] for payload in sent], [self.items[0][1], oldest[1]])
        self.assertTrue(all(payload["gap_ms"] == 15000 and payload["action"] == "share" for payload in sent))
        rows = self.db.query(ListingPromotion).all()
        self.assertTrue(all(row.automation_id == saved["id"] and row.state == "done" for row in rows))
        run = self.db.query(PromotionRun).one()
        self.assertEqual(run.sent, 2)
        automation = self.db.get(PromotionAutomation, saved["id"])
        self.assertTrue(automation.enabled)
        self.assertGreater(automation.next_run_at, _now())
        # The daily cap counts the last 24 hours, so the next round shares nothing.
        self.client.put(f"/api/promotion-automations/{saved['id']}", json=SHARE)
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(len(self.promoted()), 2)
        self.assertIn("daily cap", self.db.query(PromotionRun).order_by(PromotionRun.started_at.desc()).first().note)

    def test_a_due_round_another_machine_already_started_does_not_run_again(self):
        saved = self.create(SHARE)
        self.enable(saved["id"])
        self.due(saved["id"])
        # Machine B read the same due rule, in its own session, before A claimed it.
        machine_b = sessionmaker(bind=self.db.get_bind())()
        self.addCleanup(machine_b.close)
        stale = machine_b.get(PromotionAutomation, saved["id"])
        self.assertEqual(self.tick(), 1)
        sent = len(self.promoted())
        self.assertGreater(sent, 0)
        due_at = self.db.get(PromotionAutomation, saved["id"]).next_run_at
        self.assertNotEqual(stale.next_run_at, due_at)
        self.assertIsNone(asyncio.run(promotion_automations.run_round(stale.id, expected_next_run_at=stale.next_run_at,
                                                                      sleep=AsyncMock())))
        self.db.expire_all()
        self.assertEqual(len(self.promoted()), sent)
        self.assertEqual(self.db.query(PromotionRun).count(), 1)
        self.assertEqual(self.db.get(PromotionAutomation, saved["id"]).next_run_at, due_at)

    def test_first_rate_limit_stops_and_pauses(self):
        saved = self.create({**SHARE, "daily_cap": 10, "share_order": "oldest"})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.sent[self.items[2][1]] = {"ok": False, "safe_to_retry": True, "error_code": "rate_limited",
                                       "error": "Poshmark is limiting shares."}
        self.tick()
        self.assertEqual(len(self.promoted()), 1)
        automation = self.db.get(PromotionAutomation, saved["id"])
        self.assertFalse(automation.enabled)
        self.assertIn("limiting", automation.paused_reason)

    def test_unconfirmed_send_pauses_and_blocks_that_listing(self):
        saved = self.create({**SHARE, "daily_cap": 10, "share_order": "oldest"})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.sent[self.items[2][1]] = browser_bridge.BrowserBridgeError("Chrome did not answer in time.")
        self.tick()
        self.assertEqual(len(self.promoted()), 1)
        automation = self.db.get(PromotionAutomation, saved["id"])
        self.assertFalse(automation.enabled)
        self.assertIn("not confirmed", automation.paused_reason)
        self.enable(saved["id"])
        self.due(saved["id"])
        self.sent.clear()
        self.tick()
        shared = [payload["listing_id"] for payload in self.promoted()]
        self.assertEqual(shared.count(self.items[2][1]), 1)
        self.assertEqual(len(shared), 3)

    def test_pausing_mid_round_stops_before_the_next_send(self):
        saved = self.create({**SHARE, "daily_cap": 10})
        self.enable(saved["id"])
        self.due(saved["id"])
        calls = []

        def pause_after_first():
            calls.append(1)
            if len(calls) == 2:
                self.db.query(PromotionAutomation).update({"enabled": False})
                self.db.commit()
        self.on_check = pause_after_first
        self.tick()
        self.assertEqual(len(self.promoted()), 1)
        run = self.db.query(PromotionRun).one()
        self.assertIn("turned off", run.note.lower())

    def test_busy_slot_waits_for_the_next_tick(self):
        saved = self.create(SHARE)
        self.enable(saved["id"])
        self.due(saved["id"])
        JobRepo(self.db).create(self.items[0][0].id, "", {}, status="dispatched", current_step="native_delist")
        self.assertEqual(self.tick(), 0)
        self.bridge.assert_not_called()

    def test_coverage_reads_the_same_number_of_queries_however_many_items_there_are(self):
        saved = self.create(OFFER)

        def queries() -> tuple[int, dict]:
            count = [0]

            def counted(*_args, **_kwargs):
                count[0] += 1
            engine = self.db.get_bind()
            event.listen(engine, "before_cursor_execute", counted)
            try:
                self.db.expire_all()
                body = self.client.get(f"/api/promotion-automations/{saved['id']}/coverage").json()
            finally:
                event.remove(engine, "before_cursor_execute", counted)
            return count[0], body

        few, _body = queries()
        for index in range(200):
            conv = ConversationRepo(self.db).create(title=f"More {index}")
            conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/More-{index + 100:024x}"}})
        self.db.commit()
        many, body = queries()
        self.assertEqual(len(body["items"]), 203)
        self.assertEqual(many, few)

    def test_waterfall_shipping_takes_precedence_at_send(self):
        saved = self.create({**OFFER, "minimum_price": "30", "shipping_label": None,
                             "waterfall_steps": [{"discount_percent": 20, "delay_minutes": 0, "shipping_label": "-$1.50"}]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual([payload["shipping_discount_id"] for payload in self.promoted()], [DISCOUNT] * len(self.items))

    def test_changed_waterfall_shipping_blocks_the_reviewed_offer(self):
        step = {"discount_percent": 20, "delay_minutes": 0, "shipping_label": "-$1.50"}
        saved = self.create({**OFFER, "minimum_price": "30", "waterfall_steps": [step]})
        self.enable(saved["id"])
        self.due(saved["id"])

        def change_step():
            self.db.query(PromotionAutomation).filter_by(id=saved["id"]).update({
                "waterfall_steps": [{**step, "step": 1, "shipping_label": "Free"}],
            })
            self.db.commit()

        self.on_check = change_step
        self.tick()
        self.assertEqual(self.promoted(), [])
        self.assertIn("changed", self.db.query(PromotionRun).one().note)

    def test_offers_go_only_above_the_floor_to_new_likers_with_the_chosen_shipping(self):
        (first, first_post), (second, second_post), (third, _post) = self.items
        for conv, post, cents in ((first, first_post, 3000), (second, second_post, 4500)):
            self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id, floor_cents=cents))
        self.db.commit()
        saved = self.create({**OFFER, "excluded_ids": [third.id]})
        coverage = self.client.get(f"/api/promotion-automations/{saved['id']}/coverage").json()
        self.assertEqual((coverage["included"], len(coverage["items"])), (2, 3))
        self.assertEqual({item["conversation_id"]: item["included"] for item in coverage["items"]}[third.id], False)
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        sent = self.promoted()
        # 20% off $50 is $40: above the $30 floor, below the $45 one.
        self.assertEqual([(payload["listing_id"], payload["offer_price_cents"], payload["shipping_discount_id"]) for payload in sent],
                         [(first_post, 4000, DISCOUNT)])
        run = self.db.query(PromotionRun).one()
        self.assertEqual((run.sent, run.skipped), (1, 1))
        self.assertIn("below your floor", run.note)
        # No new likers since the last offer, and the 24-hour cooldown: nothing more.
        self.db.query(ListingPromotion).update({"sent_at": _now() - timedelta(days=2)})
        self.db.commit()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(len(self.promoted()), 1)
        # A new like reaches the rule through the recent-like feed.
        self.likes[first_post] = 5
        row = self.db.get(PromotionAutomation, saved["id"])
        self.db.query(ListingPromotion).update({"created_at": _now() - timedelta(minutes=1)})
        at = _now() - timedelta(seconds=10)
        row.like_events_since = at - timedelta(seconds=10)
        self.db.commit()
        self.like_feed([{"listing_id": first_post, "at": at.isoformat() + "Z"}])
        self.check_likes()
        self.assertEqual(len(self.promoted()), 2)

    def test_offers_need_enough_likes_and_the_named_shipping_discount(self):
        conv, post = self.items[0]
        self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id, floor_cents=1000))
        self.db.commit()
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id], "shipping_label": "Free"})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.promoted(), [])
        self.assertIn("Free", self.db.query(PromotionRun).one().note)
        self.likes[post] = 1
        self.client.put(f"/api/promotion-automations/{saved['id']}", json={**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.promoted(), [])

    def test_bounded_offer_scans_rotate_skipped_listings_across_sessions(self):
        saved = self.create(OFFER)
        # Skipped for a price floor, which a new like does not change, so every round checks again.
        for conv, post in self.items:
            self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id, floor_cents=4900))
        self.db.commit()
        self.enable(saved["id"])
        checked = []
        # An unlucky random order used to revisit the same two listings forever.
        with patch.object(promotion_automations, "OFFER_READS", 2), patch.object(
                promotion_automations.random, "sample", side_effect=lambda targets, _count: targets):
            for _ in range(3):
                self.due(saved["id"])
                self.bridge.reset_mock()
                self.tick()
                checked.append([call.args[2]["listing_id"] for call in self.bridge.call_args_list
                                if call.args[1] == "marketplace.promotion_check"])
                engine = self.db.get_bind()
                self.db.close()
                self.db = sessionmaker(bind=engine)()
        posts = sorted(post for _conv, post in self.items)
        self.assertEqual(checked, [posts[:2], [posts[2], posts[0]], posts[1:]])
        self.assertEqual(self.db.query(ListingPromotion).filter_by(state="skipped").count(), 6)
        self.assertEqual(self.db.query(ListingPromotion).filter(ListingPromotion.sent_at.is_not(None)).count(), 0)

    def checked(self):
        return [call.args[2]["listing_id"] for call in self.bridge.call_args_list if call.args[1] == "marketplace.promotion_check"]

    def test_scan_waits_for_a_new_like_on_listings_with_nobody_to_offer_to(self):
        (_c0, none), (_c1, few), (_c2, liked) = self.items
        self.likes.update({none: 0, few: 1})
        saved = self.create(OFFER)
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(sorted(self.checked()), sorted([none, few, liked]))
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [liked])
        # Nothing new was liked: the next scans ask the marketplace nothing and journal nothing.
        journaled = self.db.query(ListingPromotion).count()
        for _ in range(2):
            self.bridge.reset_mock()
            self.due(saved["id"])
            self.tick()
            self.assertEqual(self.checked(), [])
        self.assertEqual(self.db.query(ListingPromotion).count(), journaled)
        self.assertIn("no new likes since the last check (2)", self.db.query(PromotionRun).order_by(PromotionRun.started_at.desc()).first().note)
        # A like from the feed is checked and offered at once.
        self.likes[none] = 3
        row = self.db.get(PromotionAutomation, saved["id"])
        # That like came after the scans' checks.
        self.db.query(ListingPromotion).update({"created_at": _now() - timedelta(minutes=1)})
        at = _now() - timedelta(seconds=10)
        row.like_events_since = at - timedelta(seconds=10)
        self.db.commit()
        self.like_feed([{"listing_id": none, "at": at.isoformat() + "Z"}])
        self.bridge.reset_mock()
        self.assertEqual(self.check_likes(), 1)
        self.assertEqual(self.checked(), [none])
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [none])
        # A like the feed missed is still found by the weekly re-check.
        self.db.query(ListingPromotion).filter_by(listing_id=few).update(
            {"created_at": _now() - promotion_automations.LIKE_RECHECK["poshmark"] - timedelta(minutes=1)})
        self.db.commit()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [few])

    def test_mercari_waits_a_day_before_re_checking_listings_nobody_liked(self):
        items = self.mercari_items(3)
        (_c0, none), (_c1, few), (_c2, liked) = items
        self.likes.update({none: 0, few: 1})
        saved = self.create({**OFFER, "marketplace": "mercari", "shipping_label": None, "scope": "items",
                             "conversation_ids": [conv.id for conv, _item in items]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(sorted(self.checked()), sorted([none, few, liked]))
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [liked])
        # Within the day, the 15-minute scans ask Mercari nothing about them.
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [])
        # A day later Mercari has no like feed to report new likes, so they are read again.
        self.likes[none] = 3
        self.db.query(ListingPromotion).filter(ListingPromotion.listing_id.in_([none, few])).update(
            {"created_at": _now() - promotion_automations.LIKE_RECHECK["mercari"] - timedelta(minutes=1)},
            synchronize_session=False)
        self.db.commit()
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(sorted(self.checked()), sorted([none, few]))
        self.assertEqual([sent["listing_id"] for sent in self.promoted()], [none])

    def test_nobody_to_offer_to_refusal_waits_for_a_new_like(self):
        conv, post = self.items[0]

        async def refuse(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check":
                return {"ok": False, "error": "Depop has nobody to send an offer to on this listing.", "error_code": "rejected",
                        "like_count": 0}
            return await self.answer(job, message_type, payload, timeout)
        self.bridge.side_effect = refuse
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [post])
        self.assertEqual(self.db.query(ListingPromotion).one().like_count, 0)
        self.bridge.reset_mock()
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.checked(), [])

    def test_offer_scan_uses_latest_check_for_this_rule_and_marketplace_only(self):
        saved = self.create(OFFER)
        other = self.create(OFFER)
        now = _now()
        first, second, unseen = [post for _conv, post in self.items]
        for post, days, rule, marketplace, action in (
            (first, 4, saved["id"], "poshmark", "offer"),
            (first, 1, saved["id"], "poshmark", "offer"),
            (second, 2, saved["id"], "poshmark", "offer"),
            (unseen, 0, other["id"], "poshmark", "offer"),
            (unseen, 0, saved["id"], "depop", "offer"),
            (unseen, 0, saved["id"], "poshmark", "share"),
        ):
            self.db.add(ListingPromotion(batch_id="test", listing_id=post, marketplace=marketplace,
                                         action=action, automation_id=rule, state="skipped",
                                         created_at=now - timedelta(days=days), expires_at=now))
        self.db.commit()
        row = self.db.get(PromotionAutomation, saved["id"])
        targets = promotion_automations._live_targets(self.db, row, everything=False)
        ordered = promotion_automations._order(self.db, row, targets)
        self.assertEqual([target[1] for target in ordered], [unseen, second, first])

    def test_a_skip_names_the_marketplaces_own_reason(self):
        conv, post = self.items[0]

        async def refuse(job, message_type, payload, timeout=0):
            if message_type == "marketplace.promotion_check":
                return {"ok": False, "error": "Poshmark refused the request.", "error_code": "rejected",
                        "marketplace_message": "This item is reserved for a buyer."}
            return await self.answer(job, message_type, payload, timeout)
        self.bridge.side_effect = refuse
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.promoted(), [])
        self.assertIn("Poshmark refused the request: This item is reserved for a buyer. (1)", self.db.query(PromotionRun).one().note)

    def test_overdue_enabled_round_is_logged_without_sending(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.next_run_at = _now() - timedelta(hours=1)
        self.db.commit()
        with self.assertLogs("anteroom.promotion_automations", level="INFO") as logs:
            promotion_automations.report_overdue(self.db, history=promotion_automations.PromotionTickHistory(), reason="chrome_disconnected")

        self.assertEqual([r.levelname for r in logs.records], ["INFO"])
        self.assertNotIn(row.id, " ".join(logs.output))
        self.assertIn("overdue", " ".join(logs.output))
        self.assertTrue(row.enabled)
        self.assertEqual(self.promoted(), [])
        row.enabled = False
        self.db.commit()
        with self.assertNoLogs("anteroom.promotion_automations", level="INFO"):
            promotion_automations.report_overdue(self.db, history=promotion_automations.PromotionTickHistory(), reason="chrome_disconnected")

    def test_overdue_blocker_reports_transitions_without_private_ids(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.next_run_at = _now() - timedelta(hours=1)
        self.db.commit()
        previous_tick = _now() - timedelta(minutes=1)
        history = promotion_automations.PromotionTickHistory(last_success=previous_tick)
        for reason, expected_level in (
            ("chrome_disconnected", "INFO"),
            ("active_job", "INFO"),
            ("started_late", "INFO"),
            ("round_not_claimed", "INFO"),
            ("scheduler_not_observed_here", "INFO"),
            ("scheduler_pass_failed", "ERROR"),
        ):
            with self.assertLogs("anteroom.promotion_automations", level="INFO") as logs:
                promotion_automations.report_overdue(self.db, reason=reason, history=history)
            self.assertEqual([r.levelname for r in logs.records], [expected_level])
            line = " ".join(logs.output)
            self.assertIn(reason, line)
            self.assertIn(previous_tick.isoformat(), line)
            self.assertNotIn(row.id, line)
            with self.assertNoLogs("anteroom.promotion_automations", level="INFO"):
                promotion_automations.report_overdue(self.db, reason=reason, history=history)
        self.assertEqual(self.promoted(), [])

    def test_busy_tick_reports_overdue_without_sending_or_repeating(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.next_run_at = _now() - timedelta(hours=1)
        self.db.commit()
        with patch.object(promotion_automations, "_has_active_job", return_value=True):
            with self.assertLogs("anteroom.promotion_automations", level="INFO") as logs:
                self.assertEqual(self.tick(), 0)
            self.assertEqual([r.levelname for r in logs.records], ["INFO"])
            self.assertIn("blocker=active_job", " ".join(logs.output))
            with self.assertNoLogs("anteroom.promotion_automations", level="INFO"):
                self.assertEqual(self.tick(), 0)
        self.assertEqual(self.promoted(), [])

    def test_recent_like_feed_transient_network_warns_without_error_while_schema_drift_errors(self):
        saved = self.create({**OFFER, "marketplace": "depop", "shipping_label": None})
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.like_events_since = _now() - timedelta(minutes=2)
        self.db.commit()

        self.bridge.side_effect = AsyncMock(return_value={
            "ok": False, "error": "Depop did not answer.", "error_code": "network", "safe_to_retry": True,
        })
        with self.assertLogs("anteroom.promotion_automations", level="WARNING") as logs:
            self.assertEqual(self.check_likes(), 0)
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])
        self.assertIn("recent-like feed failed: Depop did not answer.", logs.output[0])
        self.db.expire_all()
        self.assertTrue(self.db.get(PromotionAutomation, saved["id"]).enabled)

        self.bridge.side_effect = AsyncMock(return_value={
            "ok": False, "error": "Depop's recent-like feed changed.", "error_code": "schema_drift", "safe_to_retry": True,
        })
        with self.assertLogs("anteroom.promotion_automations", level="ERROR") as errors:
            self.assertEqual(self.check_likes(), 0)
        self.assertEqual([r.levelname for r in errors.records], ["ERROR"])
        self.db.expire_all()
        self.assertFalse(self.db.get(PromotionAutomation, saved["id"]).enabled)

    def test_failed_job_reports_once_even_when_error_was_handled(self):
        job = JobRepo(self.db).create(self.items[0][0].id, "", {})
        with self.assertLogs("anteroom.jobs", level="ERROR") as errors:
            JobRepo(self.db).update_status(job.id, "failed", error="Chrome refused the action")
        self.assertIn("Chrome refused the action", " ".join(errors.output))
        with self.assertNoLogs("anteroom.jobs", level="ERROR"):
            JobRepo(self.db).update_status(job.id, "failed", error="Chrome refused the action")

    def test_review_refusal_keeps_listing_and_sanitized_reason_in_activity(self):
        conv, post = self.items[0]
        detail = "HTTP 400, code 1003: " + "No recipient was returned. " * 8
        self.bridge.side_effect = AsyncMock(return_value={
            "ok": False, "error": "Depop refused the preview. token=private-value",
            "error_code": "rejected", "marketplace_message": detail + " Bearer private-token",
        })
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        with self.assertLogs("anteroom.listing_promotions", level="ERROR") as errors:
            self.tick()
        self.assertIn("1003", " ".join(errors.output))
        self.assertNotIn("private-token", " ".join(errors.output))
        activity = self.client.get(f"/api/promotion-automations/{saved['id']}/activity").json()
        self.assertEqual(len(activity["sends"]), 1)
        skipped = activity["sends"][0]
        self.assertEqual((skipped["state"], skipped["listing_id"], skipped["title"]), ("skipped", post, conv.title))
        self.assertIn(detail.strip(), skipped["note"])
        self.assertIn("HTTP 400, code 1003", skipped["marketplace_message"])
        self.assertNotIn("private-value", skipped["note"])
        self.assertNotIn("private-token", str(activity))
        self.assertIsNotNone(skipped["finished_at"])
        self.assertIsNone(listing_promotions.blocking(self.db, "poshmark", post, "offer"))
        self.assertEqual(self.promoted(), [])
        self.assertEqual(activity["runs"][0]["skipped"], 1)

    def test_review_stop_is_journaled_with_known_listing_even_before_remote_check(self):
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        with patch.object(listing_promotions, "review", new_callable=AsyncMock) as review:
            review.side_effect = listing_promotions.PromotionError(409, "Reconnect Depop.", "signed_out")
            self.tick()
        activity = self.client.get(f"/api/promotion-automations/{saved['id']}/activity").json()
        self.assertEqual(len(activity["sends"]), 1)
        skipped = activity["sends"][0]
        self.assertEqual((skipped["state"], skipped["listing_id"], skipped["title"]), ("skipped", post, conv.title))
        self.assertEqual(skipped["note"], "Reconnect Depop.")
        self.assertIsNone(skipped["marketplace_message"])
        self.assertEqual(activity["runs"][0]["skipped"], 1)
        self.assertFalse(self.db.get(PromotionAutomation, saved["id"]).enabled)
        self.assertEqual(self.promoted(), [])

    def test_failed_commit_during_round_still_closes_the_round_without_pending_rollback(self):
        # Production 4605eb294eb3: saving a review skip failed (pool timeout during
        # flush), then the round's closing commit hit PendingRollbackError.
        conv, post = self.items[0]
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        engine = self.db.get_bind()
        failures = []

        def fail_skip_insert(_conn, _cursor, statement, _params, _context, _many):
            if not failures and statement.lstrip().upper().startswith("INSERT INTO LISTING_PROMOTIONS"):
                failures.append(statement)
                raise sqlalchemy_exc.TimeoutError("QueuePool limit of size 8 overflow 4 reached")

        event.listen(engine, "before_cursor_execute", fail_skip_insert)
        self.addCleanup(event.remove, engine, "before_cursor_execute", fail_skip_insert)
        with patch.object(listing_promotions, "review", new_callable=AsyncMock) as review:
            review.side_effect = listing_promotions.PromotionError(409, "Nobody has liked this listing yet.")
            with self.assertRaises(sqlalchemy_exc.TimeoutError):
                self.tick()
        self.assertEqual(len(failures), 1)
        self.db.expire_all()
        run = self.db.query(PromotionRun).one()
        self.assertIsNotNone(run.finished_at)
        self.assertEqual(run.skipped, 1)
        self.assertEqual(self.db.query(ListingPromotion).count(), 0)
        self.assertEqual(self.promoted(), [])
        self.assertIsNone(listing_promotions.blocking(self.db, "poshmark", post, "offer"))
        self.assertTrue(self.db.get(PromotionAutomation, saved["id"]).enabled)

    def test_deleted_draft_during_review_keeps_skip_without_a_dangling_reference(self):
        conv, post = self.items[0]
        conv_id, title = conv.id, conv.title
        saved = self.create({**OFFER, "scope": "items", "conversation_ids": [conv_id]})
        self.enable(saved["id"])
        self.due(saved["id"])

        async def refuse_after_delete(_job, message_type, payload, timeout=0):
            self.assertEqual(message_type, "marketplace.promotion_check")
            self.db.execute(text("DELETE FROM conversations WHERE id = :id"), {"id": conv_id})
            self.db.commit()
            return {"ok": False, "error": "Depop refused the preview.", "error_code": "rejected"}

        self.bridge.side_effect = refuse_after_delete
        self.tick()
        skipped = self.client.get(f"/api/promotion-automations/{saved['id']}/activity").json()["sends"][0]
        self.assertIsNone(skipped["conversation_id"])
        self.assertEqual((skipped["listing_id"], skipped["title"], skipped["state"]), (post, title, "skipped"))
        self.assertEqual(self.promoted(), [])

    def test_minimum_days_listed_and_activity_log(self):
        saved = self.create({**SHARE, "min_days_listed": 20, "daily_cap": 10})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        shared = {payload["listing_id"] for payload in self.promoted()}
        self.assertEqual(shared, {self.items[0][1], self.items[2][1]})
        log = self.client.get(f"/api/promotion-automations/{saved['id']}/activity").json()
        self.assertEqual(len(log["runs"]), 1)
        self.assertEqual({send["state"] for send in log["sends"]}, {"done"})

    def test_optional_minimum_includes_current_and_future_listings_on_every_marketplace(self):
        for marketplace in ("poshmark", "mercari", "depop"):
            with self.subTest(marketplace=marketplace):
                for index, (conv, _post) in enumerate(self.items):
                    item = f"m{index + 1:011d}" if marketplace == "mercari" else f"{index:024x}" if marketplace == "poshmark" else f"item-{index}"
                    url = (f"https://www.mercari.com/us/item/{item}/" if marketplace == "mercari" else
                           f"https://poshmark.com/listing/Item-{item}" if marketplace == "poshmark" else
                           f"https://www.depop.com/products/{item}/")
                    conv.notes = merge_notes(conv.notes, {"vendooListingUrls": {marketplace: url}})
                    self.likes[item] = 3
                self.db.commit()
                before = len(self.promoted())
                saved = self.create({**OFFER, "marketplace": marketplace, "shipping_label": None})
                self.assertIsNone(saved["minimum_price"])
                self.enable(saved["id"])
                self.due(saved["id"])
                self.tick()
                self.assertEqual(len(self.promoted()) - before, 3)
                self.assertEqual({send["floor_cents"] for send in self.promoted()[before:]}, {1})
                future = ConversationRepo(self.db).create(title="Future item")
                item = "m99999999999" if marketplace == "mercari" else "f" * 24 if marketplace == "poshmark" else "future-item"
                url = (f"https://www.mercari.com/us/item/{item}/" if marketplace == "mercari" else
                       f"https://poshmark.com/listing/Item-{item}" if marketplace == "poshmark" else
                       f"https://www.depop.com/products/{item}/")
                future.notes = merge_notes(future.notes, {"vendooListingUrls": {marketplace: url}})
                self.likes[item] = 3
                self.db.commit()
                self.due(saved["id"])
                self.tick()
                self.assertEqual(len(self.promoted()) - before, 4)
                self.assertEqual(self.db.query(MarketplaceOfferFloor).count(), 0)

    def test_shared_minimum_and_saved_individual_minimum_are_both_enforced(self):
        conv, post = self.items[0]
        self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id, floor_cents=4500))
        self.db.commit()
        saved = self.create({**OFFER, "minimum_price": "35.00"})
        self.assertEqual(saved["minimum_price"], "35.00")
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(len(self.promoted()), 2)
        self.assertEqual({send["floor_cents"] for send in self.promoted()}, {3500})
        self.assertNotIn(post, {send["listing_id"] for send in self.promoted()})

    def test_optional_shared_minimum_validation_and_edits_stay_off(self):
        for minimum in ("0", "-1", "NaN", "Infinity", "1.001", "10000000"):
            self.assertEqual(self.client.post("/api/promotion-automations", json={**OFFER, "minimum_price": minimum}).status_code, 400)
        saved = self.create({**OFFER, "minimum_price": "45"})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.promoted(), [])
        edited = self.client.put(f"/api/promotion-automations/{saved['id']}", json={**OFFER, "minimum_price": None}).json()
        self.assertFalse(edited["enabled"])
        self.assertIsNone(edited["minimum_price"])

    def test_shared_minimum_is_rechecked_after_reading_marketplace(self):
        saved = self.create({**OFFER, "minimum_price": "30"})
        def raise_minimum():
            automation = self.db.get(PromotionAutomation, saved["id"])
            automation.minimum_price_cents = 4500
            self.db.commit()
        self.on_check = raise_minimum
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual(self.promoted(), [])

    def _offer_rule_changes_during_review(self, changes):
        saved = self.create({**OFFER, "minimum_price": "30"})
        self.enable(saved["id"])
        self.due(saved["id"])

        def change_rule():
            self.db.query(PromotionAutomation).filter_by(id=saved["id"]).update(changes)
            self.db.commit()

        self.on_check = change_rule
        self.tick()
        self.assertEqual(self.promoted(), [])
        self.assertIn("changed", self.db.query(PromotionRun).one().note)

    def test_new_like_threshold_blocks_a_stale_offer(self):
        self._offer_rule_changes_during_review({"min_likes": 10})

    def test_new_shipping_label_blocks_a_stale_offer(self):
        self._offer_rule_changes_during_review({"shipping_label": None})

    def test_changed_minimum_blocks_the_final_send_reservation(self):
        saved = self.create({**OFFER, "minimum_price": "30"})
        self.enable(saved["id"])
        self.due(saved["id"])
        orig_execute = Session.execute
        changed = False

        def intercept(session, statement, *args, **kwargs):
            nonlocal changed
            if (isinstance(statement, Update) and statement.table.name == "promotion_automations"
                    and "minimum_price_cents" in str(statement) and not changed):
                changed = True
                orig_execute(
                    session,
                    update(PromotionAutomation).where(PromotionAutomation.id == saved["id"]).values(minimum_price_cents=4500),
                )
            return orig_execute(session, statement, *args, **kwargs)

        with patch.object(Session, "execute", intercept):
            self.tick()
        self.assertTrue(changed)
        self.assertEqual(self.promoted(), [])

    def test_clearing_an_individual_minimum_uses_the_rule_minimum(self):
        conv, post = self.items[0]
        self.db.add(MarketplaceOfferFloor(marketplace="poshmark", listing_id=post, conversation_id=conv.id, floor_cents=4500))
        self.db.commit()
        response = self.client.put("/api/promotions/floors", json={"marketplace": "poshmark", "floors": {conv.id: ""}})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()[conv.id]["floor"])
        saved = self.create({**OFFER, "minimum_price": "35", "scope": "items", "conversation_ids": [conv.id]})
        self.enable(saved["id"])
        self.due(saved["id"])
        self.tick()
        self.assertEqual([send["floor_cents"] for send in self.promoted()], [3500])

    def test_pause_all_and_interrupted_sends_pause_their_automation(self):
        saved = self.create(SHARE)
        self.enable(saved["id"])
        self.assertEqual(self.client.post("/api/promotion-automations/pause").json(), {"paused": 1})
        self.enable(saved["id"])
        conv, post = self.items[0]
        self.db.add(ListingPromotion(batch_id="b", conversation_id=conv.id, marketplace="poshmark", action="share", listing_id=post,
                                     state="sending", job_id="job-1", automation_id=saved["id"], expires_at=_now()))
        self.db.add(PromotionRun(automation_id=saved["id"]))
        self.db.commit()
        listing_promotions.mark_interrupted(self.db, "job-1")
        promotion_automations.recover(self.db)
        automation = self.db.get(PromotionAutomation, saved["id"])
        self.assertFalse(automation.enabled)
        self.assertIn("not confirmed", automation.paused_reason)
        self.assertEqual(self.db.query(PromotionRun).one().note, promotion_automations.INTERRUPTED)

    def test_a_round_waits_quietly_while_chrome_reconnects(self):
        # After a restart Chrome takes a moment to reconnect: no empty round, and the slot is kept.
        saved = self.create(SHARE)
        self.enable(saved["id"])
        self.due(saved["id"])
        due_at = self.db.get(PromotionAutomation, saved["id"]).next_run_at
        with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
            self.tick()
        self.assertEqual(self.db.query(PromotionRun).count(), 0)
        self.assertEqual(self.db.get(PromotionAutomation, saved["id"]).next_run_at, due_at)
        self.bridge.assert_not_called()
        self.tick()
        self.assertEqual(self.db.query(PromotionRun).count(), 1)

    def test_chrome_disconnected_for_long_records_the_round_and_sends_nothing(self):
        saved = self.create(SHARE)
        self.enable(saved["id"])
        row = self.db.get(PromotionAutomation, saved["id"])
        row.next_run_at = _now() - promotion_automations.CHROME_GRACE - timedelta(minutes=1)
        self.db.commit()
        with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
            self.tick()
        self.assertIn("Connect Chrome", self.db.query(PromotionRun).one().note)
        self.bridge.assert_not_called()
        self.assertTrue(self.db.get(PromotionAutomation, saved["id"]).enabled)

    def test_offers_wait_fifteen_minutes_then_schedule_the_next_check(self):
        moment = _now()
        with patch.object(promotion_automations, "_now", return_value=moment):
            saved = self.create({**OFFER, "scope": "items", "conversation_ids": [self.items[0][0].id]})
            enabled = self.enable(saved["id"])
        self.assertEqual(datetime.fromisoformat(enabled["next_run_at"].rstrip("Z")), moment + timedelta(minutes=15))
        self.assertEqual(asyncio.run(promotion_automations.tick(now=moment + timedelta(minutes=14), sleep=AsyncMock())), 0)
        self.assertEqual(self.promoted(), [])
        with patch.object(promotion_automations, "_now", return_value=moment + timedelta(minutes=15)):
            self.assertEqual(asyncio.run(promotion_automations.tick(now=moment + timedelta(minutes=15), sleep=AsyncMock())), 1)
        self.db.expire_all()
        self.assertEqual(len(self.promoted()), 1)
        self.assertEqual(self.db.get(PromotionAutomation, saved["id"]).next_run_at, moment + timedelta(minutes=30))

    def test_restart_shortens_existing_offer_schedules_without_changing_shares_or_pauses(self):
        moment = _now()
        old_due = moment + timedelta(hours=1)
        offers = []
        for marketplace in ("poshmark", "mercari", "depop"):
            saved = self.create({**OFFER, "marketplace": marketplace, "shipping_label": None})
            self.enable(saved["id"])
            row = self.db.get(PromotionAutomation, saved["id"])
            row.next_run_at = old_due
            offers.append(row)
        paused = self.create(OFFER)
        share = self.create(SHARE)
        self.enable(share["id"])
        share_row = self.db.get(PromotionAutomation, share["id"])
        share_row.next_run_at = old_due
        self.db.commit()
        with patch.object(promotion_automations, "_now", return_value=moment):
            promotion_automations.recover(self.db)
        self.assertEqual({row.next_run_at for row in offers}, {moment + timedelta(minutes=15)})
        self.assertEqual(share_row.next_run_at, old_due)
        self.assertFalse(self.db.get(PromotionAutomation, paused["id"]).enabled)
        self.bridge.assert_not_called()

    def test_filter_like_events_batches_blocking_queries_in_constant_sql(self):
        saved = self.create(OFFER)
        self.enable(saved["id"])
        now = _now()
        posts = [post for _, post in self.items]
        for index in range(len(posts), 25):
            conv = ConversationRepo(self.db).create(title=f"Extra {index}")
            post = f"{index:024x}"
            conv.notes = merge_notes(
                conv.notes,
                {"vendooListingUrls": {"poshmark": f"https://poshmark.com/listing/Extra-{post}"}},
            )
            posts.append(post)
        # Mark one listing unconfirmed so the batched filter must exclude it.
        blocked_post = posts[0]
        send = listing_promotions.new_row(self.items[0][0], "poshmark", "offer", "batch", 20, saved["id"])
        send.listing_id, send.state = blocked_post, "unknown"
        send.created_at = now - timedelta(minutes=5)
        self.db.add(send)
        self.db.commit()

        engine = self.db.get_bind()
        counts = {}
        for size in (5, 25):
            events = {post: now - timedelta(seconds=10) for post in posts[:size]}
            self.db.expire_all()
            sql_queries = 0

            def count_sql(*_args):
                nonlocal sql_queries
                sql_queries += 1

            event.listen(engine, "before_cursor_execute", count_sql)
            try:
                filtered = promotion_automations._filter_like_events(self.db, saved["id"], "poshmark", events)
            finally:
                event.remove(engine, "before_cursor_execute", count_sql)
            counts[size] = sql_queries
            self.assertNotIn(blocked_post, filtered)
            self.assertEqual(len(filtered), size - 1)

        self.assertEqual(counts[5], counts[25])

        # When no candidate survives covered/checked, blocking_many is skipped entirely.
        with patch.object(listing_promotions, "blocking_many", wraps=listing_promotions.blocking_many) as blocking_many:
            self.assertEqual(
                promotion_automations._filter_like_events(self.db, saved["id"], "poshmark", {"not-ours": now}),
                {},
            )
        blocking_many.assert_not_called()

