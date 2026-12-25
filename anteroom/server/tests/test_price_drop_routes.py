from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from anteroom.services import listing_persistence
from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo
from anteroom.services import live_trace
from anteroom.services.comp_research import CompsEvent
from anteroom.services.price_drop import PRICE_DROP_SOURCE


class PriceDropRouteTest(unittest.TestCase):
    def setUp(self):
        # Sold items are read from the whole database, which parallel tests
        # share. Matching sales written by another test would turn the default
        # percent suggestion into a sell-through price, so start from none.
        outcomes = patch("anteroom.services.sell_through.collect_outcomes", return_value=[])
        outcomes.start()
        self.addCleanup(outcomes.stop)
        self.db = SessionLocal()
        self.client = TestClient(app)
        self.conv = ConversationRepo(self.db).create(title="Price drop")
        listing_persistence.save_revision(self.db,
            self.conv.id,
            {
                "title": "Nike Tee",
                "description": "Soft tee.",
                "price": 48,
                "brand": "Nike",
                "category_path": "Tops > T-Shirts",
                "condition": "Pre-Owned - Good",
                "quantity": 1,
            },
            source="generation",
        )

    def tearDown(self):
        self.db.close()

    def test_preview_and_apply(self):
        with patch("anteroom.services.price_drop.comps_search_available", return_value=False):
            preview = self.client.post(f"/api/conversations/{self.conv.id}/price-drop/preview")
        self.assertEqual(preview.status_code, 200, preview.text)
        body = preview.json()
        self.assertEqual(body["current_price"], 48)
        self.assertEqual(body["suggested_price"], 43)

        apply = self.client.post(
            f"/api/conversations/{self.conv.id}/price-drop",
            json={"price": 41, "percent": 15, "mode": "percent", "expected_revision_id": body["revision_id"]},
        )
        self.assertEqual(apply.status_code, 200, apply.text)
        payload = apply.json()
        self.assertEqual(payload["price"], 41)
        self.assertEqual(payload["previous_price"], 48)

        revisions = ListingRepo(self.db).get_revisions(self.conv.id)
        self.assertEqual(revisions[0].source, PRICE_DROP_SOURCE)
        self.assertEqual(revisions[0].listing_json["price"], 41)

        listing = self.client.get(f"/api/conversations/{self.conv.id}/listing")
        self.assertEqual(listing.json()["listing"]["price"], 41)

    def test_price_changes_keep_a_direct_actions_sent_revision_and_video(self):
        revision = ListingRepo(self.db).get_revisions(self.conv.id)[0]
        snapshot = {**revision.listing_json, "_native_video": {"id": "clip", "checksum": "original"}}
        job = JobRepo(self.db).create(self.conv.id, revision.id, snapshot, status="failed", current_step="native_poshmark_save_draft")
        response = self.client.post(f"/api/conversations/{self.conv.id}/price-drop", json={"price": 41, "mode": "percent", "percent": 15, "expected_revision_id": revision.id})
        self.assertEqual(response.status_code, 200, response.text)
        self.db.refresh(job)
        self.assertEqual(job.listing_snapshot, snapshot)
        self.assertEqual(ListingRepo(self.db).get_revisions(self.conv.id)[0].listing_json["price"], 41)

    def test_stale_price_drop_preserves_a_newer_edit(self):
        old = ListingRepo(self.db).get_revisions(self.conv.id)[0]
        listing_persistence.save_revision(self.db, self.conv.id,
            {**old.listing_json, "price": 60}, source="edit")
        response = self.client.post(f"/api/conversations/{self.conv.id}/price-drop",
            json={"price": 43, "percent": 10, "mode": "percent", "expected_revision_id": old.id})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]["price"], 60)

    def test_every_price_drop_requires_a_nonempty_review_revision(self):
        for revision in (None, ""):
            body = {"price": 5}
            if revision is not None:
                body["expected_revision_id"] = revision
            single = self.client.post(f"/api/conversations/{self.conv.id}/price-drop", json=body)
            batch = self.client.post("/api/price-drop/batch", json={"drops": [
                {**body, "conversation_id": self.conv.id}]})
            self.assertEqual(single.status_code, 422, single.text)
            self.assertEqual(batch.status_code, 422, batch.text)
        self.assertEqual(self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]["price"], 48)

    def test_price_drop_fences_the_final_save_not_only_the_initial_read(self):
        old = ListingRepo(self.db).get_revisions(self.conv.id)[0]
        save = listing_persistence.save_revision

        def another_edit_before_save(db, **kwargs):
            save(db, self.conv.id, {**old.listing_json, "price": 60}, source="edit")
            return save(db, **kwargs)

        with patch.object(listing_persistence, "save_revision", side_effect=another_edit_before_save):
            response = self.client.post(f"/api/conversations/{self.conv.id}/price-drop",
                json={"price": 43, "expected_revision_id": old.id})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]["price"], 60)
        self.assertFalse(any(row.source == PRICE_DROP_SOURCE for row in ListingRepo(self.db).get_revisions(self.conv.id)))

    def test_comps_stream_reports_sources_then_the_preview(self):
        comps = (
            "Sold comps:\n"
            "Query: Nike T-Shirts sold comps\n"
            "Source: ChatGPT + Cursor\n"
            "\n"
            "- $20 · eBay · Nike Tee\n"
            "  https://www.ebay.com/itm/1\n"
            "- $18 · Poshmark · Nike Tee\n"
            "  https://poshmark.com/listing/2\n"
            "- $22 · Mercari · Nike Tee\n"
            "  https://www.mercari.com/item/3\n"
        )

        async def fake_stream(_analysis, evidence):
            self.assertEqual(evidence["brand"], "Nike")
            live_trace.emit("step", "Cursor searched: nike tee sold")
            yield CompsEvent("source", source="Cursor", state="searching")
            yield CompsEvent("source", source="Cursor", state="done", sold=3, live=0)
            yield CompsEvent("done", text=comps)

        with (
            patch("anteroom.services.price_drop.comps_search_available", return_value=True),
            patch("anteroom.services.comp_research.stream_sold_comps", new=fake_stream),
        ):
            res = self.client.post(f"/api/conversations/{self.conv.id}/price-drop/comps")
        self.assertEqual(res.status_code, 200, res.text)
        events = [
            (block.split("\n", 1)[0].removeprefix("event: "), block.split("data: ", 1)[1])
            for block in res.text.strip().split("\n\n")
            if block.startswith("event:")
        ]
        self.assertEqual(events[0], ("step", "Cursor searched: nike tee sold"))
        self.assertEqual(json.loads(events[1][1])["state"], "searching")
        self.assertEqual(json.loads(events[2][1])["sold"], 3)
        preview = json.loads(events[-1][1])
        self.assertEqual(preview["revision_id"], ListingRepo(self.db).get_revisions(self.conv.id)[0].id)
        self.assertEqual(events[-1][0], "preview")
        self.assertEqual(preview["comps"]["target_price"], 27)
        self.assertEqual(preview["suggested_mode"], "comps")
        self.assertTrue(res.text.rstrip().endswith("data: [DONE]"))

    def test_comps_stream_shows_agent_progress_and_results_as_steps(self):
        async def fake_stream(_analysis, evidence):
            async with live_trace.agent("comps-sold", "Sold comps") as agent:
                live_trace.emit("step", "Claude searched: nike tee sold")
                agent.result("Found 8 sold comps")
            try:
                async with live_trace.agent("comps-brave", "Brave search"):
                    raise RuntimeError("Brave HTTP 402")
            except RuntimeError:
                pass
            yield CompsEvent("done", text="Sold comps:\nQuery: Nike tee sold comps\n")

        with (
            patch("anteroom.services.price_drop.comps_search_available", return_value=True),
            patch("anteroom.services.comp_research.stream_sold_comps", new=fake_stream),
        ):
            res = self.client.post(f"/api/conversations/{self.conv.id}/price-drop/comps")
        self.assertEqual(res.status_code, 200, res.text)
        steps = [
            block.split("data: ", 1)[1]
            for block in res.text.strip().split("\n\n")
            if block.startswith("event: step")
        ]
        # Progress, the done result and the failure reason, each once.
        self.assertEqual(steps, ["Claude searched: nike tee sold", "Found 8 sold comps", "Brave HTTP 402"])

    def test_rejects_raise_or_missing_price(self):
        bad = self.client.post(
            f"/api/conversations/{self.conv.id}/price-drop",
            json={"price": 60, "mode": "custom", "expected_revision_id": ListingRepo(self.db).get_revisions(self.conv.id)[0].id},
        )
        self.assertEqual(bad.status_code, 400)

        empty = ConversationRepo(self.db).create(title="Empty")
        missing = self.client.post(f"/api/conversations/{empty.id}/price-drop/preview")
        self.assertEqual(missing.status_code, 400)


class BatchMarkdownRouteTest(unittest.TestCase):
    def setUp(self):
        self.db = SessionLocal()
        self.client = TestClient(app)
        self.convs = ConversationRepo(self.db)
        self.listings = ListingRepo(self.db)
        self.tee = self._listing("Stale tee", 48)
        self.coat = self._listing("Stale coat", 120)

    def tearDown(self):
        self.db.close()

    def _listing(self, title: str, price, *, synced: bool = True):
        conv = self.convs.create(title=title)
        listing = {"title": title, "description": "Soft.", "condition": "Pre-Owned - Good", "quantity": 1}
        if price is not None:
            listing["price"] = price
        revision = listing_persistence.save_revision(self.listings.db, conv.id, listing, source="generation")
        if synced:
            conv.notes = json.dumps({"vendooSyncedRevision": revision.id})
            self.db.commit()
        return conv

    def _preview(self, *ids):
        with patch("anteroom.services.price_drop.comps_search_available", return_value=False):
            res = self.client.post("/api/price-drop/batch/preview", json={"conversation_ids": list(ids)})
        self.assertEqual(res.status_code, 200, res.text)
        return {row["conversation_id"]: row for row in res.json()["rows"]}

    def test_preview_suggests_each_listing_and_reports_the_ones_it_cannot_drop(self):
        empty = self._listing("No price", None)
        busy = self._listing("Sending", 30)
        revision = self.listings.get_revisions(busy.id)[0]
        JobRepo(self.db).create(busy.id, revision.id, revision.listing_json, status="dispatched")

        with patch("anteroom.services.sell_through.collect_outcomes", return_value=[]) as outcomes:
            rows = self._preview(self.tee.id, self.coat.id, empty.id, busy.id, "missing")
        outcomes.assert_called_once()

        tee = rows[self.tee.id]
        self.assertEqual(tee["title"], "Stale tee")
        self.assertEqual(tee["current_price"], 48)
        self.assertEqual(tee["suggested_price"], 43)
        self.assertTrue(tee["suggested_reason"])
        self.assertIsNone(tee["skip_reason"])
        self.assertEqual(tee["revision_id"], self.listings.get_revisions(self.tee.id)[0].id)
        self.assertEqual(rows[self.coat.id]["suggested_price"], 108)
        self.assertEqual(rows[empty.id]["skip_reason"], "Listing has no price to drop")
        self.assertEqual(rows[busy.id]["skip_reason"], "Anteroom is generating or sending this listing")
        self.assertEqual(rows["missing"]["skip_reason"], "It is no longer in Anteroom")
        self.assertEqual(self.listings.get_revisions(self.tee.id)[0].source, "generation")

    def test_apply_saves_price_drop_revisions_and_never_queues_a_send(self):
        rows = self._preview(self.tee.id, self.coat.id)
        res = self.client.post("/api/price-drop/batch", json={"drops": [
            {"conversation_id": self.tee.id, "price": 40, "expected_revision_id": rows[self.tee.id]["revision_id"]},
            {"conversation_id": self.coat.id, "price": 99.6, "expected_revision_id": rows[self.coat.id]["revision_id"]},
        ]})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["skipped"], [])
        applied = {row["conversation_id"]: row for row in body["applied"]}
        self.assertEqual(applied[self.tee.id]["price"], 40)
        self.assertEqual(applied[self.tee.id]["previous_price"], 48)
        self.assertEqual(applied[self.coat.id]["price"], 100)

        self.db.expire_all()
        for conv, price in ((self.tee, 40), (self.coat, 100)):
            latest = self.listings.get_revisions(conv.id)[0]
            self.assertEqual(latest.source, PRICE_DROP_SOURCE)
            self.assertEqual(latest.listing_json["price"], price)
            self.assertEqual(JobRepo(self.db).list_by_conversation(conv.id), [])

        listed = {row["id"]: row for row in self.client.get("/api/conversations").json()}
        self.assertEqual(listed[self.tee.id]["price"], 40)
        self.assertEqual(listed[self.coat.id]["price"], 100)

    def test_apply_skips_what_cannot_drop_and_saves_the_rest(self):
        rows = self._preview(self.tee.id, self.coat.id)
        stale_revision = rows[self.coat.id]["revision_id"]
        self.client.post(f"/api/conversations/{self.coat.id}/price-drop", json={"price": 110, "expected_revision_id": stale_revision})
        empty = self._listing("No price", None)

        res = self.client.post("/api/price-drop/batch", json={"drops": [
            {"conversation_id": self.tee.id, "price": 48, "expected_revision_id": rows[self.tee.id]["revision_id"]},
            {"conversation_id": self.coat.id, "price": 90, "expected_revision_id": stale_revision},
            {"conversation_id": empty.id, "price": 5, "expected_revision_id": self.listings.get_revisions(empty.id)[0].id},
            {"conversation_id": "missing", "price": 5, "expected_revision_id": "missing"},
        ]})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["applied"], [])
        self.assertEqual({row["conversation_id"]: row["reason"] for row in body["skipped"]}, {
            self.tee.id: "New price must be lower than the current price",
            self.coat.id: "This listing changed since you reviewed it",
            empty.id: "Listing has no price to drop",
            "missing": "Conversation not found",
        })
        self.db.expire_all()
        self.assertEqual(self.listings.get_revisions(self.coat.id)[0].listing_json["price"], 110)

    def test_apply_skips_a_listing_studio_is_sending(self):
        revision = self.listings.get_revisions(self.tee.id)[0]
        JobRepo(self.db).create(self.tee.id, revision.id, revision.listing_json, status="queued")
        res = self.client.post("/api/price-drop/batch", json={"drops": [
            {"conversation_id": self.tee.id, "price": 40, "expected_revision_id": revision.id},
            {"conversation_id": self.coat.id, "price": 100, "expected_revision_id": self.listings.get_revisions(self.coat.id)[0].id},
        ]})
        body = res.json()
        self.assertEqual([row["conversation_id"] for row in body["applied"]], [self.coat.id])
        self.assertEqual(body["skipped"], [
            {"conversation_id": self.tee.id, "reason": "Anteroom is generating or sending this listing"},
        ])

    def test_preview_reads_a_fixed_number_of_small_rows(self):
        """On the hosted database every query is a network round trip, and a
        listing's full marketplace forms can be hundreds of KB. The review sheet
        reads a fixed number of queries for any batch and never the full forms."""
        from sqlalchemy import event

        from anteroom.database import engine

        def statements(*ids):
            seen: list[str] = []

            def record(_conn, _cursor, statement, *_args):
                seen.append(statement)

            event.listen(engine, "before_cursor_execute", record)
            try:
                rows = self._preview(*ids)
            finally:
                event.remove(engine, "before_cursor_execute", record)
            return rows, seen

        more = [self._listing(f"Stale {n}", 20 + n) for n in range(6)]
        for conv in more:
            listing_persistence.save_revision(self.db, conv.id, {"title": conv.title, "price": 18},
                                              source=PRICE_DROP_SOURCE)
        with patch("anteroom.services.sell_through.collect_outcomes", return_value=[]):
            _rows, two = statements(self.tee.id, self.coat.id)
            rows, eight = statements(self.tee.id, self.coat.id, *(conv.id for conv in more))

        self.assertEqual(len(eight), len(two))
        self.assertFalse([sql for sql in eight if "listing_revisions.listing_json" in sql])
        # A prior drop is still read from the small fields: 18 after 20 is a 10% cut.
        self.assertEqual(rows[more[0].id]["current_price"], 18)
        self.assertEqual(rows[self.tee.id]["suggested_price"], 43)

    def test_empty_batches_are_rejected(self):
        self.assertEqual(self.client.post("/api/price-drop/batch/preview", json={"conversation_ids": []}).status_code, 422)
        self.assertEqual(self.client.post("/api/price-drop/batch", json={"drops": []}).status_code, 422)

    def test_apply_uses_single_commit_sorted_locks_no_history_scans_and_zero_extra_queries_for_skipped(self):
        from sqlalchemy import event

        from anteroom.database import engine
        from anteroom.services import price_markdown

        def make_items(count: int, prefix: str):
            drops = []
            for i in range(count):
                conv = self._listing(f"{prefix} {i}", 60, synced=False)
                listing_persistence.save_revision(
                    self.db, conv.id, {"title": f"{prefix} {i}", "description": "Soft.", "price": 55, "quantity": 1},
                    source="edit",
                )
                rev = listing_persistence.save_revision(
                    self.db, conv.id, {"title": f"{prefix} {i}", "description": "Soft.", "price": 50, "quantity": 1},
                    source="edit",
                )
                drops.append({"conversation_id": conv.id, "price": 40, "expected_revision_id": rev.id})
            return drops

        def run_counted(drops: list[dict]):
            stmts: list[str] = []
            commits = [0]

            def on_exec(_conn, _cursor, stmt, *_args):
                stmts.append(stmt)

            def on_commit(_conn):
                commits[0] += 1

            event.listen(engine, "before_cursor_execute", on_exec)
            event.listen(engine, "commit", on_commit)
            try:
                result = price_markdown.batch_apply(drops, self.db)
            finally:
                event.remove(engine, "before_cursor_execute", on_exec)
                event.remove(engine, "commit", on_commit)
            return result, stmts, commits[0]

        # 5 valid items vs 5 valid + 4 skipped items (missing, busy, stale, not-lower)
        five_valid = make_items(5, "Valid5")
        # Pass in reverse ID order to verify lock query sorts by conversations.id.
        five_valid_reversed = sorted(five_valid, key=lambda d: d["conversation_id"], reverse=True)
        res5, stmts5, commits5 = run_counted(five_valid_reversed)
        self.assertEqual(len(res5["applied"]), 5)
        self.assertEqual(res5["skipped"], [])
        self.assertEqual(commits5, 1)
        self.assertFalse(
            [s for s in stmts5 if "FROM listing_revisions" in s and "ORDER BY listing_revisions.created_at DESC" in s]
        )
        lock_queries = [
            s for s in stmts5
            if "SELECT conversations.id" in s and "ORDER BY conversations.id" in s
        ]
        self.assertEqual(len(lock_queries), 1)

        five_plus_skipped = make_items(5, "Valid5b")
        busy_conv = self._listing("Busy item", 50, synced=False)
        busy_rev = self.listings.get_revisions(busy_conv.id)[0]
        JobRepo(self.db).create(busy_conv.id, busy_rev.id, busy_rev.listing_json, status="queued")
        stale_conv = self._listing("Stale item", 60, synced=False)
        stale_old = self.listings.get_revisions(stale_conv.id)[0]
        listing_persistence.save_revision(self.db, stale_conv.id, {"title": "Stale item", "price": 50}, source="edit")
        not_lower_conv = self._listing("NotLower", 50, synced=False)
        not_lower_rev = self.listings.get_revisions(not_lower_conv.id)[0]
        five_plus_skipped.extend([
            {"conversation_id": "missing-conv-id", "price": 10, "expected_revision_id": "rev-1"},
            {"conversation_id": busy_conv.id, "price": 40, "expected_revision_id": busy_rev.id},
            {"conversation_id": stale_conv.id, "price": 40, "expected_revision_id": stale_old.id},
            {"conversation_id": not_lower_conv.id, "price": 50, "expected_revision_id": not_lower_rev.id},
        ])
        res_mixed, stmts_mixed, commits_mixed = run_counted(five_plus_skipped)
        self.assertEqual(len(res_mixed["applied"]), 5)
        self.assertEqual(len(res_mixed["skipped"]), 4)
        self.assertEqual(commits_mixed, 1)
        # Skipped items are validated in memory and add zero extra SQL statements.
        self.assertEqual(len(stmts_mixed), len(stmts5))

        # 25 valid items still commit once with zero full revision history scans.
        twenty_five = make_items(25, "Valid25")
        res25, stmts25, commits25 = run_counted(twenty_five)
        self.assertEqual(len(res25["applied"]), 25)
        self.assertEqual(commits25, 1)
        self.assertFalse(
            [s for s in stmts25 if "FROM listing_revisions" in s and "ORDER BY listing_revisions.created_at DESC" in s]
        )
        # Preload queries are fixed overhead, so per-item SQL is strictly lower at 25 than at 5.
        self.assertLess(len(stmts25) / 25, len(stmts5) / 5)

    def test_apply_isolates_savepoint_revision_conflict_from_sibling_items(self):
        from sqlalchemy import event, update

        from anteroom.database import engine
        from anteroom.models.listing import Listing

        third = self._listing("Stale boots", 90, synced=False)
        # Keep an earlier valid revision ID on coat so we can simulate a concurrent
        # revision pointer change right before ListingRepo.set_current_revision runs.
        earlier_coat_rev = self.listings.get_revisions(self.coat.id)[0]
        listing_persistence.save_revision(
            self.db,
            self.coat.id,
            {**earlier_coat_rev.listing_json, "description": "Updated coat description", "price": 120},
            source="edit",
        )
        coat_rev_count_before = len(self.listings.get_revisions(self.coat.id))
        rows = self._preview(self.tee.id, self.coat.id, third.id)
        self.assertNotEqual(earlier_coat_rev.id, rows[self.coat.id]["revision_id"])

        real_set_current = ListingRepo.set_current_revision
        outer_rollbacks = [0]

        def on_rollback(_conn):
            outer_rollbacks[0] += 1

        def simulate_concurrent_edit_on_coat(repo_self, conv_id, revision_id, *, expected_revision_id=None):
            if conv_id == self.coat.id:
                repo_self.db.execute(
                    update(Listing)
                    .where(Listing.conversation_id == conv_id)
                    .values(current_revision_id=earlier_coat_rev.id)
                )
            return real_set_current(repo_self, conv_id, revision_id, expected_revision_id=expected_revision_id)

        event.listen(engine, "rollback", on_rollback)
        try:
            with patch.object(ListingRepo, "set_current_revision", autospec=True, side_effect=simulate_concurrent_edit_on_coat):
                res = self.client.post("/api/price-drop/batch", json={"drops": [
                    {"conversation_id": self.tee.id, "price": 40, "expected_revision_id": rows[self.tee.id]["revision_id"]},
                    {"conversation_id": self.coat.id, "price": 100, "expected_revision_id": rows[self.coat.id]["revision_id"]},
                    {"conversation_id": third.id, "price": 75, "expected_revision_id": rows[third.id]["revision_id"]},
                ]})
        finally:
            event.remove(engine, "rollback", on_rollback)

        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual([row["conversation_id"] for row in body["applied"]], [self.tee.id, third.id])
        self.assertEqual(body["skipped"], [
            {"conversation_id": self.coat.id, "reason": "This listing changed since you reviewed it"},
        ])
        self.assertEqual(outer_rollbacks[0], 0)
        self.db.expire_all()
        self.assertEqual(self.listings.get_revisions(self.tee.id)[0].listing_json["price"], 40)
        self.assertEqual(self.listings.get_revisions(self.coat.id)[0].listing_json["price"], 120)
        self.assertEqual(len(self.listings.get_revisions(self.coat.id)), coat_rev_count_before)
        self.assertEqual(self.listings.get_revisions(third.id)[0].listing_json["price"], 75)

    def test_batch_apply_unschedules_scheduled_draft(self):
        from datetime import UTC, datetime, timedelta

        rows = self._preview(self.tee.id)
        listing_row = self.listings.get_current(self.tee.id)
        self.assertIsNotNone(listing_row)
        assert listing_row is not None
        listing_row.scheduled_status = "scheduled"
        listing_row.scheduled_revision_id = rows[self.tee.id]["revision_id"]
        listing_row.scheduled_publish_at = datetime.now(UTC) + timedelta(hours=2)
        listing_row.scheduled_marketplaces = ["ebay"]
        self.db.commit()

        res = self.client.post("/api/price-drop/batch", json={"drops": [
            {"conversation_id": self.tee.id, "price": 40, "expected_revision_id": rows[self.tee.id]["revision_id"]},
        ]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(len(res.json()["applied"]), 1)
        self.db.expire_all()
        refreshed = self.listings.get_current(self.tee.id)
        assert refreshed is not None
        self.assertNotEqual(refreshed.scheduled_status, "scheduled")
        self.assertEqual(self.listings.get_revisions(self.tee.id)[0].listing_json["price"], 40)

    def test_single_apply_price_drop_commits_once_without_history_scan(self):
        from sqlalchemy import event

        from anteroom.database import engine
        from anteroom.services import price_markdown

        listing_persistence.save_revision(self.db, self.tee.id, {"title": "Stale tee", "price": 46}, source="edit")
        latest = listing_persistence.save_revision(self.db, self.tee.id, {"title": "Stale tee", "price": 44}, source="edit")
        stmts: list[str] = []
        commits = [0]

        def on_exec(_conn, _cursor, stmt, *_args):
            stmts.append(stmt)

        def on_commit(_conn):
            commits[0] += 1

        event.listen(engine, "before_cursor_execute", on_exec)
        event.listen(engine, "commit", on_commit)
        try:
            result = price_markdown.apply_price_drop(
                self.tee.id, 38, self.db, expected_revision_id=latest.id,
            )
        finally:
            event.remove(engine, "before_cursor_execute", on_exec)
            event.remove(engine, "commit", on_commit)

        self.assertEqual(result["price"], 38)
        self.assertEqual(commits[0], 1)
        self.assertFalse(
            [s for s in stmts if "FROM listing_revisions" in s and "ORDER BY listing_revisions.created_at DESC" in s]
        )


if __name__ == "__main__":
    unittest.main()
