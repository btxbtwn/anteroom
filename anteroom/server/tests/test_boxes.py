from __future__ import annotations

import json
import unittest
import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import event

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import boxes, listing_persistence
from anteroom.services.inventory_analytics import load_rows
from anteroom.services.job_snapshot import prepare_listing_snapshot
from anteroom.services.sales_ledger import order_basis


def _sold(price: float, *, fees: float = 0, shipping_cost: float = 0, days: int = 10) -> str:
    return json.dumps({
        "vendooStatus": "sold",
        "vendooSale": {"price": price, "fees": fees, "shippingCost": shipping_cost, "marketplace": "ebay"},
        "vendooDates": {
            "listed": "2026-09-01T00:00:00+00:00",
            "sold": f"2026-09-{1 + days:02d}T00:00:00+00:00",
        },
    })


class BoxResultsTest(unittest.TestCase):
    def setUp(self):
        self.db = SessionLocal()
        # Each test gets its own store name, since the database is shared.
        self.store = f"Raghouse {uuid.uuid4().hex[:6]}"
        self.box = boxes.create_box(
            self.db, store=self.store, title="Carhartt mix 25 pcs", price=180, shipping=34, pieces=20,
        )
        repo = ConversationRepo(self.db)
        self.sold_a = repo.create(title="Jacket", notes=_sold(80, fees=10, shipping_cost=8, days=6), box_id=self.box.id)
        self.sold_b = repo.create(title="Vest", notes=_sold(50, fees=6, days=20), box_id=self.box.id)
        self.active = repo.create(title="Pants", notes=json.dumps({"vendooStatus": "active"}), box_id=self.box.id)
        self.loose = repo.create(title="Not from a box", notes=_sold(30))

    def tearDown(self):
        self.db.close()

    def _row(self, payload, box_id):
        return next(row for row in payload["boxes"] if row["id"] == box_id)

    def test_a_box_reports_money_in_against_what_its_sales_brought_back(self):
        row = self._row(boxes.results(self.db), self.box.id)
        self.assertEqual(row["spent"], 214)
        self.assertEqual(row["cost_per_piece"], 10.7)
        self.assertEqual(row["listings"], 3)
        self.assertEqual(row["listed"], 3)
        self.assertEqual(row["sold"], 2)
        # (80 - 10 - 8) + (50 - 6)
        self.assertEqual(row["returned"], 106)
        self.assertEqual(row["profit"], -108)
        self.assertEqual(row["sell_through"], 0.1)
        self.assertEqual(row["median_days"], 13)

    def test_stores_add_up_their_boxes(self):
        boxes.create_box(self.db, store=self.store, title="Second box", price=100, shipping=0, pieces=10)
        store = next(row for row in boxes.results(self.db)["stores"] if row["store"] == self.store)
        self.assertEqual(store["boxes"], 2)
        self.assertEqual(store["spent"], 314)
        self.assertEqual(store["sold"], 2)
        self.assertEqual(store["sell_through"], round(2 / 30, 3))

    def test_an_item_with_no_cost_carries_its_share_of_the_box(self):
        rows = {row.conversation_id: row for row in load_rows(self.db)}
        self.assertEqual(rows[self.sold_a.id].cost, 10.7)
        self.assertIsNone(rows[self.loose.id].cost)

    def test_the_vendoo_form_gets_the_box_share_unless_cog_was_typed(self):
        snapshot = prepare_listing_snapshot(self.db, self.active, {"title": "Pants", "price": 40})
        self.assertEqual(snapshot["cost"], 10.7)
        self.active.notes = json.dumps({"cog": "4"})
        self.db.commit()
        snapshot = prepare_listing_snapshot(self.db, self.active, {"title": "Pants", "price": 40})
        self.assertEqual(snapshot["cost"], 4)

    def test_unsellable_pieces_raise_the_cost_of_the_rest(self):
        boxes.update_box(self.db, self.box, {"unsellable": 4})
        row = self._row(boxes.results(self.db), self.box.id)
        self.assertEqual(row["sellable"], 16)
        # 214 over 16 sellable pieces, not 20
        self.assertEqual(row["cost_per_piece"], 13.38)
        self.assertEqual(row["unsellable"], 4)
        self.assertEqual(row["unsellable_rate"], 0.2)
        self.assertEqual(row["sell_through"], 0.125)
        rows = {item.conversation_id: item for item in load_rows(self.db)}
        self.assertEqual(rows[self.active.id].cost, 13.38)

    def test_zero_unsellable_counts_toward_the_rate(self):
        boxes.update_box(self.db, self.box, {"unsellable": 0})
        row = self._row(boxes.results(self.db), self.box.id)
        self.assertEqual((row["unsellable"], row["unsellable_rate"]), (0, 0))

    def test_more_unsellable_than_pieces_is_refused(self):
        with self.assertRaises(boxes.BoxCountError):
            boxes.update_box(self.db, self.box, {"unsellable": 21})
        self.db.refresh(self.box)
        self.assertIsNone(self.box.unsellable)

    def test_a_box_reports_its_average_sale_and_premium_sales(self):
        row = self._row(boxes.results(self.db), self.box.id)
        self.assertEqual(row["asp"], 65)
        self.assertEqual(row["sold_premium"], 2)
        self.assertIsNone(row["unsellable_rate"])

    def test_sell_through_by_age_waits_until_the_box_is_that_old(self):
        bought = datetime(2026, 8, 25, tzinfo=UTC)
        boxes.update_box(self.db, self.box, {"bought_at": bought})
        # The jacket sold 2026-09-07 (13 days in), the vest 2026-09-21 (27 days in).
        row = self._row(boxes.results(self.db, now=bought + timedelta(days=45)), self.box.id)
        self.assertEqual(row["sell_through_by_age"], [{"days": 30, "sold": 2, "of": 20, "rate": 0.1}])
        late = self._row(boxes.results(self.db, now=bought + timedelta(days=95)), self.box.id)
        self.assertEqual([entry["days"] for entry in late["sell_through_by_age"]], [30, 60, 90])
        early = self._row(boxes.results(self.db, now=bought + timedelta(days=10)), self.box.id)
        self.assertEqual(early["sell_through_by_age"], [])

    def test_sales_after_the_window_do_not_count_toward_it(self):
        # The jacket sold 2026-09-07, inside 30 days; the vest 2026-09-21, after it.
        boxes.update_box(self.db, self.box, {"bought_at": datetime(2026, 8, 15, tzinfo=UTC)})
        row = self._row(boxes.results(self.db, now=datetime(2026, 10, 20, tzinfo=UTC)), self.box.id)
        thirty = row["sell_through_by_age"][0]
        self.assertEqual((thirty["days"], thirty["sold"]), (30, 1))

    def test_deleting_a_box_keeps_its_listings(self):
        boxes.delete_box(self.db, self.box)
        self.db.expire_all()
        self.assertIsNone(self.db.get(Conversation, self.sold_a.id).box_id)


class BoxRoutesTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_create_assign_and_clear_a_box(self):
        store = f"Thrift Vintage Fashion {uuid.uuid4().hex[:6]}"
        created = self.client.post("/api/boxes", json={
            "store": store, "title": "Y2K 50 lb", "price": 250, "shipping": 0, "pieces": 100,
        })
        self.assertEqual(created.status_code, 200, created.text)
        box = next(row for row in created.json()["boxes"] if row["store"] == store)

        conv = self.client.post("/api/conversations", json={"title": "Tee", "box_id": box["id"]}).json()
        self.assertEqual(conv["box_id"], box["id"])

        renamed = self.client.patch(f"/api/conversations/{conv['id']}", json={"title": "Band tee"}).json()
        self.assertEqual(renamed["box_id"], box["id"])

        cleared = self.client.patch(f"/api/conversations/{conv['id']}", json={"box_id": None}).json()
        self.assertIsNone(cleared["box_id"])

        missing = self.client.patch(f"/api/conversations/{conv['id']}", json={"box_id": "nope"})
        self.assertEqual(missing.status_code, 404)

        edited = self.client.patch(f"/api/boxes/{box['id']}", json={"shipping": 40}).json()
        self.assertEqual(next(row for row in edited["boxes"] if row["id"] == box["id"])["spent"], 290)

        gone = self.client.delete(f"/api/boxes/{box['id']}").json()
        self.assertFalse(any(row["id"] == box["id"] for row in gone["boxes"]))

    def test_unsellable_count_is_saved_and_checked(self):
        store = f"PaperCrane {uuid.uuid4().hex[:6]}"
        created = self.client.post("/api/boxes", json={
            "store": store, "title": "Denim 20", "price": 100, "pieces": 20, "unsellable": 2,
        }).json()
        box = next(row for row in created["boxes"] if row["store"] == store)
        self.assertEqual((box["sellable"], box["cost_per_piece"]), (18, 5.56))
        refused = self.client.patch(f"/api/boxes/{box['id']}", json={"unsellable": 30})
        self.assertEqual(refused.status_code, 422)
        too_many = self.client.post("/api/boxes", json={
            "store": store, "title": "Denim 5", "price": 10, "pieces": 5, "unsellable": 6,
        })
        self.assertEqual(too_many.status_code, 422)

    def test_unknown_box_on_create_is_refused(self):
        response = self.client.post("/api/conversations", json={"title": "Tee", "box_id": "nope"})
        self.assertEqual(response.status_code, 404)


def _param_values(parameters) -> set[str]:
    if parameters is None:
        return set()
    if isinstance(parameters, dict):
        return {str(value) for value in parameters.values() if value is not None}
    if isinstance(parameters, (list, tuple)):
        values: set[str] = set()
        for item in parameters:
            if isinstance(item, (dict, list, tuple)):
                values |= _param_values(item)
            elif item is not None:
                values.add(str(item))
        return values
    return {str(parameters)}


class BoxQueryScopingTest(unittest.TestCase):
    def setUp(self):
        self.db = SessionLocal()
        self.client = TestClient(app)
        self.tag = uuid.uuid4().hex[:6]
        self.store = f"Scoped Raghouse {self.tag}"
        bought = datetime(2026, 8, 25, tzinfo=UTC)
        self.box_a = boxes.create_box(
            self.db, store=self.store, title="Box A", price=120, shipping=20, pieces=10, unsellable=2, bought_at=bought,
        )
        self.box_b = boxes.create_box(
            self.db, store=self.store, title="Box B", price=60, shipping=10, pieces=5, bought_at=bought,
        )
        self.box_empty = boxes.create_box(
            self.db, store=self.store, title="Empty Box", price=40, shipping=0, pieces=4, bought_at=bought,
        )
        repo = ConversationRepo(self.db)
        listed_at = datetime(2026, 9, 1, tzinfo=UTC)
        sold_at = datetime(2026, 9, 10, tzinfo=UTC)

        # Box A: 1 direct-ledger sold item, 1 Vendoo-sold item, 1 active direct-listed item.
        self.box_a_sold = repo.create(title="Box A Jacket", box_id=self.box_a.id)
        listing_persistence.save_revision(
            self.db, self.box_a_sold.id, {"title": "Box A Jacket", "price": 75, "brand": "Carhartt"}, source="import",
        )
        self.db.add(MarketplaceListing(
            conversation_id=self.box_a_sold.id, marketplace="ebay", state="draft", listed_at=listed_at,
        ))
        direct_sale = MarketplaceSale(
            marketplace="ebay",
            order_id=f"ord-a-{self.tag}",
            line_id=f"line-a-{self.tag}",
            conversation_id=self.box_a_sold.id,
            quantity=1,
            order_status="paid",
            sold_at=sold_at,
            received_at=sold_at,
        )
        self.db.add(direct_sale)
        self.db.flush()
        direct_sale.financials = {
            "currency": "USD",
            "item_revenue": "70",
            "fees": "9",
            "shipping_cost": "6",
            "shipping_credit": "5",
            "order_basis": order_basis(direct_sale),
        }
        self.box_a_vendoo = repo.create(
            title="Box A Shirt", notes=_sold(45, fees=5, days=15), box_id=self.box_a.id,
        )
        self.box_a_active = repo.create(title="Box A Pants", box_id=self.box_a.id)
        listing_persistence.save_revision(
            self.db, self.box_a_active.id, {"title": "Box A Pants", "price": 52}, source="import",
        )
        self.db.add(MarketplaceListing(
            conversation_id=self.box_a_active.id,
            marketplace="ebay",
            state="published",
            listing_url="https://ebay.example/box-a-pants",
            listed_at=listed_at,
        ))

        # Box B: 1 sold item.
        self.box_b_sold = repo.create(title="Box B Hoodie", notes=_sold(60, fees=8, days=8), box_id=self.box_b.id)

        # Many unboxed items with full listings, marketplace listings, and sales.
        self.unboxed_ids: set[str] = set()
        for index in range(50):
            conv = repo.create(title=f"Unboxed {self.tag}-{index}")
            self.unboxed_ids.add(conv.id)
            listing_persistence.save_revision(
                self.db, conv.id, {"title": f"Unboxed {index}", "price": 30 + index}, source="import", commit=False,
            )
            self.db.add(MarketplaceListing(
                conversation_id=conv.id,
                marketplace="ebay",
                state="published",
                listing_url=f"https://ebay.example/unboxed-{self.tag}-{index}",
                listed_at=listed_at,
            ))
            self.db.add(MarketplaceSale(
                marketplace="ebay",
                order_id=f"ord-unboxed-{self.tag}-{index}",
                line_id=f"line-unboxed-{self.tag}-{index}",
                conversation_id=conv.id,
                quantity=1,
                order_status="paid",
                sold_at=sold_at,
                received_at=sold_at,
                financials={"currency": "USD", "item_revenue": 25.0, "fees": 3.0},
            ))
        self.db.commit()

        self.box_a_ids = {self.box_a_sold.id, self.box_a_vendoo.id, self.box_a_active.id}
        self.box_b_ids = {self.box_b_sold.id}

    def tearDown(self):
        self.db.close()

    def _record_queries(self, fn):
        recorded: list[tuple[str, set[str]]] = []

        def on_execute(_conn, _cursor, statement, parameters, _context, _executemany):
            recorded.append((statement, _param_values(parameters)))

        engine = self.db.get_bind()
        event.listen(engine, "before_cursor_execute", on_execute)
        try:
            result = fn()
        finally:
            event.remove(engine, "before_cursor_execute", on_execute)
        return result, recorded

    def _assert_scoped_queries(self, recorded: list[tuple[str, set[str]]], *, forbidden_ids: set[str],
                               box_filter: str):
        selects = [
            (" ".join(sql.lower().split()), params)
            for sql, params in recorded
            if sql.lstrip().lower().startswith("select")
        ]
        conv_selects = [sql for sql, _params in selects if " from conversations" in sql]
        self.assertTrue(conv_selects, "expected conversations query")
        for sql in conv_selects:
            self.assertIn(box_filter, sql, f"conversations query was not scoped to boxes: {sql}")

        for table in ("listings", "listing_revisions", "marketplace_listings", "marketplace_sales"):
            for sql, params in selects:
                if f" from {table}" not in sql and f" join {table}" not in sql:
                    continue
                self.assertIn("where ", sql, f"unscoped read on {table}: {sql}")
                self.assertIn("conversation_id", sql, f"{table} read not scoped by conversation_id: {sql}")
                leaked = forbidden_ids & params
                self.assertFalse(leaked, f"{table} query included non-box conversation IDs: {leaked}")

    def test_api_boxes_matches_whole_shop_totals_while_reading_only_boxed_items(self):
        now = datetime(2026, 10, 15, tzinfo=UTC)
        # Compute reference totals from whole-shop rows (also completes one-time Vendoo archive).
        whole_shop_rows = load_rows(self.db)
        expected = boxes.results(self.db, now=now, rows=whole_shop_rows)

        scoped_rows = load_rows(self.db, boxed_only=True)
        expected_boxed_rows = [item for item in whole_shop_rows if item.box_id]
        key = lambda item: (item.conversation_id, item.status, item.sale_id or "")  # noqa: E731
        self.assertEqual(sorted(scoped_rows, key=key), sorted(expected_boxed_rows, key=key))

        # Service call with exact timestamp matches whole-shop totals and only queries boxed items.
        actual, service_queries = self._record_queries(lambda: boxes.results(self.db, now=now))
        self.assertEqual(actual, expected)
        self._assert_scoped_queries(service_queries, forbidden_ids=self.unboxed_ids, box_filter="box_id is not null")

        # HTTP /api/boxes endpoint only queries boxed items and returns exact box and store totals.
        response, http_queries = self._record_queries(lambda: self.client.get("/api/boxes"))
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        by_id = {row["id"]: row for row in payload["boxes"]}
        self.assertEqual(by_id[self.box_a.id]["listings"], 3)
        self.assertEqual(by_id[self.box_a.id]["listed"], 3)
        self.assertEqual(by_id[self.box_a.id]["sold"], 2)
        # (70 + (5 - 6) - 9) + (45 - 5) = 60 + 40 = 100
        self.assertEqual(by_id[self.box_a.id]["returned"], 100.0)
        self.assertEqual(by_id[self.box_a.id]["spent"], 140.0)
        self.assertEqual(by_id[self.box_a.id]["profit"], -40.0)
        self.assertEqual(by_id[self.box_a.id]["roi"], round(-40.0 / 140.0, 3))
        self.assertEqual(by_id[self.box_a.id]["unsold_asking"], 52.0)
        self.assertEqual(by_id[self.box_b.id]["sold"], 1)
        self.assertEqual(by_id[self.box_b.id]["returned"], 52.0)
        self.assertEqual(by_id[self.box_empty.id]["listings"], 0)
        store = next(row for row in payload["stores"] if row["store"] == self.store)
        self.assertEqual(store["boxes"], 3)
        self.assertEqual(store["listings"], 4)
        self.assertEqual(store["sold"], 3)
        self.assertEqual(store["returned"], 152.0)
        self._assert_scoped_queries(http_queries, forbidden_ids=self.unboxed_ids, box_filter="box_id is not null")

    def test_single_box_read_scopes_queries_to_that_box_only(self):
        now = datetime(2026, 10, 15, tzinfo=UTC)
        whole_shop_expected = next(
            row for row in boxes.results(self.db, now=now, rows=load_rows(self.db))["boxes"]
            if row["id"] == self.box_a.id
        )

        single, queries = self._record_queries(lambda: boxes.results(self.db, now=now, box_id=self.box_a.id))
        self.assertEqual(single["boxes"], [whole_shop_expected])
        self._assert_scoped_queries(
            queries, forbidden_ids=self.unboxed_ids | self.box_b_ids, box_filter="box_id =",
        )

        # An empty box stops after checking conversations for that box.
        empty_result, empty_queries = self._record_queries(
            lambda: boxes.results(self.db, now=now, box_id=self.box_empty.id),
        )
        self.assertEqual(len(empty_result["boxes"]), 1)
        self.assertEqual(empty_result["boxes"][0]["listings"], 0)
        empty_sql = [" ".join(sql.lower().split()) for sql, _ in empty_queries if sql.lstrip().lower().startswith("select")]
        for table in ("listings", "listing_revisions", "marketplace_listings", "marketplace_sales"):
            self.assertFalse(any(table in sql for sql in empty_sql), f"empty box queried {table}: {empty_sql}")

        # A nonexistent box returns empty without touching conversations or analytics tables.
        missing_result, missing_queries = self._record_queries(
            lambda: boxes.results(self.db, now=now, box_id="missing-box-id"),
        )
        self.assertEqual(missing_result, {"boxes": [], "stores": []})
        missing_sql = [" ".join(sql.lower().split()) for sql, _ in missing_queries if sql.lstrip().lower().startswith("select")]
        for table in ("conversations", "listings", "listing_revisions", "marketplace_listings", "marketplace_sales"):
            self.assertFalse(any(table in sql for sql in missing_sql), f"missing box queried {table}: {missing_sql}")
