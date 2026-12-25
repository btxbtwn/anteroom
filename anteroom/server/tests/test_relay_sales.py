from __future__ import annotations

import asyncio
import json
import time
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

import websockets
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, get_db
from anteroom.main import app
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.queries import ConversationRepo
from anteroom import config
from anteroom.services import keychain, marketplace_accounts, order_recovery, relay_client, relay_sales, user_settings
from anteroom.services.marketplace_delist import DelistError


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return engine


def _listing(db, title, urls):
    conv = ConversationRepo(db).create(title=title)
    conv.notes = json.dumps({"vooItemId": "v-" + title, "vendooItemId": "v-" + title, "vendooListingUrls": urls})
    db.commit()
    return conv


def _ebay_event(order="12-345", lines=(("li-1", "1234567890"),), user="seller-a"):
    return {
        "seq": 1,
        "source": "ebay",
        "eventType": "ORDER_CONFIRMATION",
        "ids": {
            "orderId": [order],
            "orderLineItemId": [line for line, _ in lines],
            "listingId": [listing for _, listing in lines],
            "userId": [user],
        },
        "occurredAt": "2026-10-24T01:00:00.000Z",
    }


def ebay_notification_client(order, lines):
    """A read-only order lookup whose verified IDs need not match the notification."""
    client = mock.Mock(seller=("seller-a", "1"))

    async def request(method, path, *, xml=None, call=None):
        if method == "GET":
            assert path == f"/sell/fulfillment/v1/order/{order}"
            return {"orderId": order, "orderPaymentStatus": "PAID"}
        assert (method, path, call) == ("POST", "/ws/api.dll", "GetOrders")
        payload = ET.fromstring(xml)
        assert payload.findtext("e:OrderIDArray/e:OrderID", namespaces=order_recovery.NS) == order
        root = ET.Element("GetOrdersResponse", xmlns=order_recovery.NS["e"])
        row = ET.SubElement(ET.SubElement(root, "OrderArray"), "Order")
        for key, value in {"OrderID": order, "OrderStatus": "Completed", "PaidTime": "2026-10-24T01:00:00Z"}.items():
            ET.SubElement(row, key).text = value
        checkout = ET.SubElement(row, "CheckoutStatus")
        ET.SubElement(checkout, "Status").text = "Complete"
        ET.SubElement(checkout, "eBayPaymentStatus").text = "NoPaymentFailure"
        transactions = ET.SubElement(row, "TransactionArray")
        for line, listing in lines:
            transaction = ET.SubElement(transactions, "Transaction")
            ET.SubElement(transaction, "OrderLineItemID").text = line
            ET.SubElement(transaction, "QuantityPurchased").text = "1"
            ET.SubElement(ET.SubElement(transaction, "Item"), "ItemID").text = listing
        return {"xml": ET.fromstring(ET.tostring(root))}

    client.request = request
    return client


class ListingUrlTest(unittest.TestCase):
    def test_reads_listing_ids_from_vendoo_urls(self):
        self.assertEqual(relay_sales.listing_id_from_url("ebay", "https://www.ebay.com/itm/1234567890"), "1234567890")
        self.assertEqual(relay_sales.listing_id_from_url("ebay", "https://www.ebay.com/itm/nike-tee/1234567890?x=1"), "1234567890")
        self.assertEqual(relay_sales.listing_id_from_url("etsy", "https://www.etsy.com/listing/987654/vintage-tee"), "987654")
        self.assertEqual(relay_sales.listing_id_from_url("etsy", "https://www.etsy.com/uk/listing/987654"), "987654")
        self.assertIsNone(relay_sales.listing_id_from_url("ebay", ""))
        self.assertIsNone(relay_sales.listing_id_from_url("poshmark", "https://poshmark.com/listing/x"))
        self.assertEqual(
            relay_sales.listing_id_from_url("poshmark", "https://poshmark.com/listing/Vintage-Tee-66F0AABBCCDDEEFF00112233"),
            "66f0aabbccddeeff00112233",
        )


class RecordSalesTest(unittest.TestCase):
    def setUp(self):
        self.Session = sessionmaker(bind=_engine())
        with self.Session() as db:
            self.tee = _listing(db, "tee", {
                "ebay": "https://www.ebay.com/itm/1234567890",
                "poshmark": "https://poshmark.com/listing/abc",
                "etsy": "https://www.etsy.com/listing/555",
            }).id
            # Same digits inside another listing's notes must not match.
            _listing(db, "decoy", {"ebay": "https://www.ebay.com/itm/91234567890"})

    def handle(self, event, receipt=None, verified_lines=None):
        async def read_receipt(shop_id, receipt_id):
            self.assertEqual((shop_id, receipt_id), ("42", "9001"))
            return receipt

        ids = event.get("ids") or {}
        client = ebay_notification_client((ids.get("orderId") or ["none"])[0],
            verified_lines if verified_lines is not None else zip(ids.get("orderLineItemId") or [], ids.get("listingId") or [], strict=True))
        with mock.patch.object(order_recovery.EbayClient, "connect", mock.AsyncMock(return_value=client)), \
                mock.patch.object(order_recovery, "assert_identity"):
            return asyncio.run(relay_sales.handle_event(event, session_factory=self.Session, read_etsy_receipt=read_receipt))

    def test_notification_and_recovery_use_one_verified_identity_without_overwriting_amounts(self):
        financials = {"currency": "USD", "item_revenue": "19.50", "item_cost": "3.25", "source": "seller"}
        with self.Session() as db:
            db.add(MarketplaceSale(marketplace="ebay", order_id="12-345", line_id="1234567890-777",
                listing_id="1234567890", quantity=1, financials=financials, financial_revision=4, state="dismissed"))
            db.commit()
        event = _ebay_event(lines=(("different-modern-id", "1234567890"),))
        self.assertEqual(self.handle(event, verified_lines=[("1234567890-777", "1234567890")]), [])
        with self.Session() as db:
            sale = db.query(MarketplaceSale).one()
            self.assertEqual(sale.financials, financials)
            self.assertEqual((sale.financial_revision, sale.state), (4, "dismissed"))

    def test_verified_lines_do_not_depend_on_flattened_notification_listing_positions(self):
        event = _ebay_event(lines=(("modern-a", "1234567890"), ("modern-b", "1234567890")))
        event["ids"]["listingId"] = ["1234567890"]  # The relay deduplicates flat ID lists.
        verified = [("1234567890-700", "1234567890"), ("1234567890-701", "1234567890")]
        self.assertEqual(len(self.handle(event, verified_lines=verified)), 2)
        self.assertEqual(self.handle(event, verified_lines=verified), [])
        with self.Session() as db:
            self.assertEqual({(sale.line_id, sale.listing_id, sale.quantity) for sale in db.query(MarketplaceSale)},
                {("1234567890-700", "1234567890", 1), ("1234567890-701", "1234567890", 1)})

    def test_a_different_order_response_is_not_saved(self):
        client = ebay_notification_client("12-345", [("verified-line", "1234567890")])
        request = client.request

        async def wrong_order(*args, **kwargs):
            result = await request(*args, **kwargs)
            result["xml"].find("e:OrderArray/e:Order/e:OrderID", order_recovery.NS).text = "another-order"
            return result

        client.request = wrong_order
        with mock.patch.object(order_recovery.EbayClient, "connect", mock.AsyncMock(return_value=client)):
            with self.assertRaises(order_recovery.RecoveryError):
                asyncio.run(relay_sales.handle_event(_ebay_event(), session_factory=self.Session, read_etsy_receipt=mock.AsyncMock()))
        with self.Session() as db:
            self.assertEqual(db.query(MarketplaceSale).count(), 0)

    def test_ebay_order_matches_the_listing_once(self):
        created = self.handle(_ebay_event())
        self.assertEqual(len(created), 1)
        self.assertEqual(self.handle(_ebay_event()), [], "a repeated notification is not a second sale")
        with self.Session() as db:
            sale = db.query(MarketplaceSale).one()
            self.assertEqual((sale.marketplace, sale.order_id, sale.line_id, sale.listing_id), ("ebay", "12-345", "li-1", "1234567890"))
            self.assertEqual(sale.conversation_id, self.tee)
            self.assertEqual(sale.state, "new")
            self.assertEqual(sale.sold_at.isoformat(), "2026-10-24T01:00:00")

    def test_unmatched_sales_are_still_recorded(self):
        self.handle(_ebay_event(order="99-1", lines=(("li-9", "5550001111"),)))
        with self.Session() as db:
            self.assertIsNone(db.query(MarketplaceSale).one().conversation_id)

    def test_duplicate_imports_leave_sales_unmatched_instead_of_picking_an_item(self):
        with self.Session() as db:
            _listing(db, "duplicate tee", {"ebay": "https://www.ebay.co.uk/itm/1234567890"})
        self.handle(_ebay_event())
        with self.Session() as db:
            self.assertIsNone(db.query(MarketplaceSale).one().conversation_id)

    def test_direct_and_imported_reference_to_the_same_item_are_one_match(self):
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        with self.Session() as db:
            MarketplaceListingRepo(db).save(self.tee, "ebay", {"state": "published", "listing_url": "https://www.ebay.com/itm/1234567890"})
            self.assertEqual(relay_sales.find_listing(db, "ebay", "1234567890").id, self.tee)

    def test_direct_and_imported_reference_to_different_items_is_ambiguous(self):
        from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

        with self.Session() as db:
            other = _listing(db, "other tee", {})
            MarketplaceListingRepo(db).save(other.id, "ebay", {"state": "published", "listing_url": "https://www.ebay.com/itm/1234567890"})
            self.assertIsNone(relay_sales.find_listing(db, "ebay", "1234567890"))

    def test_multi_line_orders_become_one_sale_per_line(self):
        created = self.handle(_ebay_event(order="77-1", lines=(("li-a", "1234567890"), ("li-b", "5550001111"))))
        self.assertEqual(len(created), 2)

    def test_etsy_receipt_lines_come_from_the_receipt(self):
        event = {"seq": 2, "source": "etsy", "eventType": "order.paid", "ids": {"shop_id": ["42"], "receipt_id": ["9001"]}}
        receipt = {"receipt_id": 9001, "created_timestamp": 1792806707,
                   "transactions": [{"transaction_id": 31, "listing_id": 555, "quantity": 1}]}
        self.assertEqual(len(self.handle(event, receipt)), 1)
        with self.Session() as db:
            sale = db.query(MarketplaceSale).one()
            self.assertEqual((sale.marketplace, sale.order_id, sale.line_id, sale.listing_id), ("etsy", "9001", "31", "555"))
            self.assertEqual(sale.conversation_id, self.tee)

    def test_other_events_are_acknowledged_without_a_sale(self):
        self.assertEqual(self.handle({"source": "etsy", "eventType": "listing.updated", "ids": {}}), [])
        self.assertEqual(self.handle({"source": "ebay", "eventType": "MARKETPLACE_ACCOUNT_DELETION", "ids": {"userId": ["x"]}}), [])

    def test_sale_detection_off_skips_the_sale(self):
        from anteroom.services import user_settings

        user_settings.set_sale_detection("ebay", False)
        try:
            self.assertEqual(self.handle(_ebay_event()), [])
        finally:
            user_settings.set_sale_detection("ebay", True)


class SalesRoutesTest(unittest.TestCase):
    def setUp(self):
        self.Session = sessionmaker(bind=_engine())
        self.db = self.Session()
        self.conv = _listing(self.db, "tee", {
            "ebay": "https://www.ebay.com/itm/1234567890",
            "poshmark": "https://poshmark.com/listing/Coat-abcdef012345678901234567",
            "mercari": "https://www.mercari.com/us/item/m12345678",
        })
        sale = MarketplaceSale(marketplace="ebay", order_id="12-345", line_id="li-1", listing_id="1234567890",
                               conversation_id=self.conv.id)
        self.db.add(sale)
        self.db.commit()
        self.sale_id = sale.id

        def override_get_db():
            yield self.db

        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()

    def test_new_sales_list_where_else_the_item_is_listed(self):
        body = self.client.get("/api/marketplace-sales").json()
        self.assertEqual(len(body["sales"]), 1)
        sale = body["sales"][0]
        self.assertEqual(sale["title"], "tee")
        self.assertEqual(sale["listedElsewhere"], ["mercari", "poshmark"])

    def test_dismiss_takes_it_off_the_new_list(self):
        self.assertEqual(self.client.post(f"/api/marketplace-sales/{self.sale_id}/dismiss").status_code, 200)
        self.assertEqual(self.client.get("/api/marketplace-sales").json()["sales"], [])
        self.assertEqual(len(self.client.get("/api/marketplace-sales?state=dismissed").json()["sales"]), 1)

    def test_there_is_no_delist_from_a_sale(self):
        """Vendoo's server delist leaves Poshmark, Mercari and Depop up, so none is offered."""
        response = self.client.post(f"/api/marketplace-sales/{self.sale_id}/delist", json={"marketplaces": ["poshmark"], "confirm": True})
        self.assertIn(response.status_code, (404, 405))

    def test_a_sale_links_to_its_vendoo_item(self):
        sale = self.client.get("/api/marketplace-sales").json()["sales"][0]
        self.assertEqual(sale["vendooUrl"], "https://web.vendoo.co/app/item/v-tee")


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class SignInTest(unittest.TestCase):
    def tearDown(self):
        from test_marketplace_accounts import clear_sign_ins

        clear_sign_ins()

    def test_sign_in_finishes_only_with_the_claim_its_browser_brought_back(self):
        calls = []

        async def fake_request(method, path, **kwargs):
            calls.append((method, path, kwargs.get("params")))
            if path.endswith("/start"):
                self.assertEqual(kwargs.get("params"), {
                    "features": "listings",
                    "returnTo": f"http://127.0.0.1:{config.PORT}/api/marketplace-accounts/ebay/finish",
                })
                return FakeResponse(200, {"state": "s1", "authorizeUrl": "https://auth.ebay.com/x"})
            if (kwargs.get("params") or {}).get("claim") == "c1":
                return FakeResponse(200, {
                    "status": "done", "marketplace": "ebay", "accountId": "seller-a", "username": "cris",
                    "tokens": {"accessToken": "at", "refreshToken": "rt", "expiresIn": 7200, "refreshTokenExpiresIn": 100},
                    "warnings": [],
                })
            return FakeResponse(202)

        async def scenario():
            with mock.patch.object(marketplace_accounts, "relay_request", fake_request), \
                 mock.patch.object(marketplace_accounts, "POLL_INTERVAL_S", 0), \
                 mock.patch.object(marketplace_accounts.webbrowser, "open") as opened, \
                 mock.patch.object(marketplace_accounts, "start_listening") as listen:
                out = await marketplace_accounts.start_sign_in("ebay")
                self.assertEqual(out["authorizeUrl"], "https://auth.ebay.com/x")
                opened.assert_called_once_with("https://auth.ebay.com/x")
                await asyncio.sleep(0.01)
                # Waiting on the relay alone never connects the account.
                self.assertTrue(marketplace_accounts.status()["accounts"]["ebay"]["pending"])
                self.assertNotIn("ebay", keychain.get_marketplace_accounts())
                # A link carrying another sign-in's state is refused without asking the relay.
                with self.assertRaises(marketplace_accounts.SignInNotFound):
                    await marketplace_accounts.finish_sign_in("ebay", "someone-elses", "c1")
                self.assertNotIn(("GET", "/studio/oauth/result", {"state": "someone-elses", "claim": "c1"}), calls)
                done = await marketplace_accounts.finish_sign_in("ebay", "s1", "c1")
                self.assertEqual(done, {"marketplace": "ebay", "label": "cris"})
                # The finish stops the watcher; it does not wait out the relay's 15 minutes.
                self.assertNotIn(("", "ebay"), marketplace_accounts._watchers)
                listen.assert_called_once()

        asyncio.run(scenario())
        account = keychain.get_marketplace_accounts()["ebay"]
        self.assertEqual((account["accountId"], account["label"], account["accessToken"]), ("seller-a", "cris", "at"))
        status = marketplace_accounts.status()["accounts"]["ebay"]
        self.assertTrue(status["connected"])
        self.assertFalse(status["pending"])
        self.assertIsNone(status["error"])
        self.assertIn(("GET", "/studio/oauth/result", {"state": "s1", "claim": "c1"}), calls)

    def test_a_claim_the_relay_refuses_saves_nothing(self):
        async def fake_request(method, path, **kwargs):
            if path.endswith("/start"):
                return FakeResponse(200, {"state": "s3", "authorizeUrl": "https://auth.ebay.com/x"})
            if (kwargs.get("params") or {}).get("claim"):
                return FakeResponse(403, {"error": "this sign-in was not confirmed"})
            return FakeResponse(202)

        async def scenario():
            with mock.patch.object(marketplace_accounts, "relay_request", fake_request), \
                 mock.patch.object(marketplace_accounts, "POLL_INTERVAL_S", 0), \
                 mock.patch.object(marketplace_accounts.webbrowser, "open"):
                await marketplace_accounts.start_sign_in("ebay")
                with self.assertRaises(marketplace_accounts.RelayError):
                    await marketplace_accounts.finish_sign_in("ebay", "s3", "forged")
                self.assertNotIn(("", "ebay"), marketplace_accounts._watchers)

        asyncio.run(scenario())
        self.assertNotIn("ebay", keychain.get_marketplace_accounts())
        status = marketplace_accounts.status()["accounts"]["ebay"]
        self.assertFalse(status["connected"])
        self.assertEqual(status["error"], "eBay sign-in could not be confirmed. Try again.")

    def test_a_failed_sign_in_is_reported(self):
        async def fake_request(method, path, **kwargs):
            if path.endswith("/start"):
                return FakeResponse(200, {"state": "s2", "authorizeUrl": "https://www.etsy.com/x"})
            return FakeResponse(200, {"status": "done", "marketplace": "etsy", "error": "Etsy sign-in failed. Try again."})

        async def scenario():
            with mock.patch.object(marketplace_accounts, "relay_request", fake_request), \
                 mock.patch.object(marketplace_accounts, "POLL_INTERVAL_S", 0), \
                 mock.patch.object(marketplace_accounts.webbrowser, "open"):
                await marketplace_accounts.start_sign_in("etsy")
                await marketplace_accounts._watchers[("", "etsy")]

        asyncio.run(scenario())
        status = marketplace_accounts.status()["accounts"]["etsy"]
        self.assertFalse(status["connected"])
        self.assertEqual(status["error"], "Etsy sign-in failed. Try again.")

    def test_expired_tokens_refresh_through_the_relay(self):
        keychain.set_marketplace_account("etsy", {"accountId": "42", "accessToken": "old", "refreshToken": "r1",
                                                  "expiresAt": time.time() - 10})

        async def fake_request(method, path, **kwargs):
            self.assertEqual((method, path, kwargs["json_body"]), ("POST", "/studio/oauth/etsy/refresh", {"refreshToken": "r1"}))
            return FakeResponse(200, {"tokens": {"accessToken": "new", "refreshToken": "r2", "expiresIn": 3600}})

        with mock.patch.object(marketplace_accounts, "relay_request", fake_request):
            self.assertEqual(asyncio.run(marketplace_accounts.access_token("etsy")), "new")
        self.assertEqual(keychain.get_marketplace_accounts()["etsy"]["refreshToken"], "r2")

    def test_a_dead_refresh_token_asks_for_sign_in(self):
        keychain.set_marketplace_account("ebay", {"accessToken": "old", "refreshToken": "dead", "expiresAt": 0})

        async def fake_request(method, path, **kwargs):
            return FakeResponse(401, {"error": "sign in again"})

        with mock.patch.object(marketplace_accounts, "relay_request", fake_request), \
             self.assertRaises(marketplace_accounts.SignInRequired):
            asyncio.run(marketplace_accounts.access_token("ebay"))


class StreamTest(unittest.TestCase):
    def test_events_are_recorded_then_acknowledged(self):
        """A real WebSocket round trip against a stand-in relay."""
        keychain.set_relay_device({"deviceId": "d1", "token": "device-token"})
        handled, acks, auth = [], [], []

        async def scenario():
            done = asyncio.Event()

            async def relay(socket):
                auth.append(socket.request.headers.get("Authorization"))
                await socket.send(json.dumps({"type": "events", "events": [{"seq": 1}, {"seq": 2}]}))
                async for raw in socket:
                    acks.append(json.loads(raw))
                    done.set()

            async def handle(event):
                handled.append(event["seq"])

            async with websockets.serve(relay, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                with mock.patch.object(relay_client, "RELAY_URL", f"http://127.0.0.1:{port}"):
                    task = relay_client.start_stream(handle)
                    await asyncio.wait_for(done.wait(), 5)
                    self.assertTrue(relay_client.stream_state()["connected"])
                    relay_client.stop_stream()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

        asyncio.run(scenario())
        self.assertEqual(auth, ["Bearer device-token"])
        self.assertEqual(handled, [1, 2])
        self.assertEqual(acks, [{"type": "ack", "through": 2}])

    def test_a_failing_event_is_not_acknowledged(self):
        async def handle(event):
            if event["seq"] == 2:
                raise RuntimeError("database busy")

        result = asyncio.run(relay_client._process([{"seq": 1}, {"seq": 2}, {"seq": 3}], handle))
        self.assertEqual(result, (1, True))


class AutodelistOptionTest(unittest.TestCase):
    def setUp(self):
        self.Session = sessionmaker(bind=_engine())
        with self.Session() as db:
            self.tee = _listing(db, "tee", {
                "ebay": "https://www.ebay.com/itm/1234567890",
                "etsy": "https://www.etsy.com/listing/555",
                "poshmark": "https://poshmark.com/listing/abc",
            }).id
        user_settings.set_autodelist(False)

    def tearDown(self):
        user_settings.set_autodelist(False)

    def handle(self, event):
        async def read_receipt(shop_id, receipt_id):
            return {}

        ids = event["ids"]
        client = ebay_notification_client(ids["orderId"][0], zip(ids["orderLineItemId"], ids["listingId"], strict=True))
        with mock.patch.object(order_recovery.EbayClient, "connect", mock.AsyncMock(return_value=client)), \
                mock.patch.object(order_recovery, "assert_identity"):
            return asyncio.run(relay_sales.handle_event(event, session_factory=self.Session, read_etsy_receipt=read_receipt))

    def test_off_does_not_delist(self):
        created = self.handle(_ebay_event())
        called = []

        async def fake_delist(*args, **kwargs):
            called.append(args)

        with mock.patch("anteroom.services.marketplace_delist.delist", fake_delist):
            notes = asyncio.run(marketplace_accounts.autodelist_for_sales(created, session_factory=self.Session))
        self.assertEqual(notes, {})
        self.assertEqual(called, [])

    def test_on_delists_the_other_live_marketplaces_and_not_the_one_that_sold(self):
        user_settings.set_autodelist(True)
        created = self.handle(_ebay_event())
        seen = {}

        async def fake_delist(conv_id, markets, confirm, *, expected, sale_id):
            seen["call"] = (conv_id, list(markets), confirm, expected, sale_id)
            return {name: {"state": "deleted"} for name in markets}

        with mock.patch("anteroom.services.marketplace_delist.delist", fake_delist):
            notes = asyncio.run(marketplace_accounts.autodelist_for_sales(created, session_factory=self.Session))
        # The first delist names the listing pinned for the sale, so it runs the same guards as its retries.
        self.assertEqual(seen["call"], (self.tee, ["etsy"], True, {"etsy": "555"}, created[0]))
        self.assertEqual(notes[created[0]], "Delisted from Etsy.")


    def test_a_delist_that_cannot_start_is_reported_once(self):
        user_settings.set_autodelist(True)
        created = self.handle(_ebay_event())

        calls = []

        async def fake_delist(conv_id, markets, confirm, **_guards):
            calls.append(markets)
            raise DelistError(409, "Connect Chrome first.")

        with mock.patch("anteroom.services.marketplace_delist.delist", fake_delist):
            notes = asyncio.run(marketplace_accounts.autodelist_for_sales(created, session_factory=self.Session))
        self.assertEqual(len(calls), 1)
        self.assertIn("Connect Chrome first.", notes[created[0]])


class BatchFindListingIdsTest(unittest.TestCase):
    def _count_queries(self, engine, fn):
        from sqlalchemy import event

        queries: list[str] = []

        def listener(_conn, _cursor, statement, _parameters, _context, _executemany):
            queries.append(statement)

        event.listen(engine, "before_cursor_execute", listener)
        try:
            result = fn()
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return result, queries

    def test_reconcile_unmatched_query_count_is_constant_for_5_vs_25_sales(self):
        counts = {}
        for n in (5, 25):
            engine = _engine()
            Session = sessionmaker(bind=engine)
            with Session() as db:
                for i in range(n):
                    db.add(MarketplaceSale(
                        marketplace="ebay",
                        order_id=f"ord-{i}",
                        line_id=f"line-{i}",
                        listing_id=f"100000000{i:03d}",
                        state="new",
                    ))
                db.commit()
                linked, queries = self._count_queries(
                    engine, lambda: relay_sales.reconcile_unmatched(db, marketplace="ebay")
                )
                self.assertEqual(linked, 0)
                counts[n] = len(queries)
        self.assertEqual(counts[5], counts[25])
        self.assertLessEqual(counts[25], 6)

    def test_find_listing_ids_multi_marketplace_and_connection_filtering(self):
        from anteroom.models.marketplace_connection import MarketplaceListingHistory
        from anteroom.models.marketplace_listing import MarketplaceListing

        engine = _engine()
        Session = sessionmaker(bind=engine)
        with Session() as db:
            conv_ebay_a = ConversationRepo(db).create(title="eBay A")
            conv_ebay_b = ConversationRepo(db).create(title="eBay B")
            conv_hist = ConversationRepo(db).create(title="Etsy Hist")
            conv_notes = _listing(db, "Depop Notes", {"depop": "https://www.depop.com/products/seller-tee-99/"})

            db.add_all([
                MarketplaceListing(
                    conversation_id=conv_ebay_a.id, marketplace="ebay", listing_id="1111111111", connection_id="conn-a"
                ),
                MarketplaceListing(
                    conversation_id=conv_ebay_b.id, marketplace="ebay", listing_id="1111111111", connection_id="conn-b"
                ),
                MarketplaceListingHistory(
                    conversation_id=conv_hist.id, marketplace="etsy", listing_id="222222", connection_id="conn-e"
                ),
            ])
            db.commit()

            keys = [
                ("ebay", "1111111111", "conn-a"),
                ("ebay", "1111111111", "conn-b"),
                ("ebay", "1111111111", None),  # ambiguous across conn-a and conn-b
                ("etsy", "222222", "conn-e"),
                ("etsy", "222222", "conn-other"),
                # Conversation.notes is NOT filtered by connection_id
                ("depop", "seller-tee-99", "conn-any"),
                ("ebay", None, None),
            ]
            with self.assertLogs("anteroom.relay_sales", level="WARNING") as logs:
                resolved = relay_sales.find_listing_ids(db, keys)

            self.assertEqual(resolved[("ebay", "1111111111", "conn-a")], conv_ebay_a.id)
            self.assertEqual(resolved[("ebay", "1111111111", "conn-b")], conv_ebay_b.id)
            self.assertIsNone(resolved[("ebay", "1111111111", None)])
            self.assertTrue(any("ambiguous listing ownership" in msg for msg in logs.output))
            self.assertEqual(resolved[("etsy", "222222", "conn-e")], conv_hist.id)
            self.assertIsNone(resolved[("etsy", "222222", "conn-other")])
            self.assertEqual(resolved[("depop", "seller-tee-99", "conn-any")], conv_notes.id)
            self.assertIsNone(resolved[("ebay", None, None)])

    def test_find_listing_ids_poshmark_case_insensitivity(self):
        from anteroom.models.marketplace_listing import MarketplaceListing

        engine = _engine()
        Session = sessionmaker(bind=engine)
        with Session() as db:
            conv_direct = ConversationRepo(db).create(title="Posh Direct")
            conv_notes = _listing(
                db, "Posh Notes", {"poshmark": "https://poshmark.com/listing/Tee-66f0aabbccddeeff00112233"}
            )
            db.add(MarketplaceListing(
                conversation_id=conv_direct.id,
                marketplace="poshmark",
                listing_id="55aabbccddeeff0011223344",
            ))
            db.commit()

            resolved = relay_sales.find_listing_ids(db, [
                ("poshmark", "55AABBCCDDEEFF0011223344", None),
                ("poshmark", "66F0AABBCCDDEEFF00112233", None),
            ])
            self.assertEqual(resolved[("poshmark", "55AABBCCDDEEFF0011223344", None)], conv_direct.id)
            self.assertEqual(resolved[("poshmark", "66F0AABBCCDDEEFF00112233", None)], conv_notes.id)

    def test_find_listing_ids_ignores_orphaned_marketplace_rows(self):
        from sqlalchemy import text
        from anteroom.models.marketplace_connection import MarketplaceListingHistory
        from anteroom.models.marketplace_listing import MarketplaceListing

        engine = _engine()
        Session = sessionmaker(bind=engine)
        with Session() as db:
            db.execute(text("PRAGMA foreign_keys=OFF"))
            db.add(MarketplaceListing(
                conversation_id="missing-conv-1", marketplace="ebay", listing_id="9999999991"
            ))
            db.add(MarketplaceListingHistory(
                conversation_id="missing-conv-2", marketplace="ebay", listing_id="9999999992"
            ))
            db.commit()

            resolved = relay_sales.find_listing_ids(db, [
                ("ebay", "9999999991", None),
                ("ebay", "9999999992", None),
            ])
            self.assertIsNone(resolved[("ebay", "9999999991", None)])
            self.assertIsNone(resolved[("ebay", "9999999992", None)])

    def test_reconcile_unmatched_ambiguity_leaves_unmatched_even_with_conversation_id(self):
        from anteroom.models.marketplace_listing import MarketplaceListing

        engine = _engine()
        Session = sessionmaker(bind=engine)
        with Session() as db:
            conv_a = ConversationRepo(db).create(title="Dup A")
            conv_b = ConversationRepo(db).create(title="Dup B")
            db.add_all([
                MarketplaceListing(conversation_id=conv_a.id, marketplace="ebay", listing_id="7777777777"),
                MarketplaceListing(conversation_id=conv_b.id, marketplace="ebay", listing_id="7777777777"),
                MarketplaceSale(
                    marketplace="ebay", order_id="ord-dup", line_id="line-dup", listing_id="7777777777", state="new"
                ),
            ])
            db.commit()

            with self.assertLogs("anteroom.relay_sales", level="WARNING") as logs:
                linked = relay_sales.reconcile_unmatched(db, conversation_id=conv_a.id, marketplace="ebay")
            self.assertEqual(linked, 0)
            self.assertTrue(any("ambiguous listing ownership" in msg for msg in logs.output))
            sale = db.query(MarketplaceSale).filter_by(order_id="ord-dup").one()
            self.assertIsNone(sale.conversation_id)

    def test_find_listing_ids_chunks_large_batches(self):
        from anteroom.models.marketplace_listing import MarketplaceListing

        engine = _engine()
        Session = sessionmaker(bind=engine)
        with Session() as db:
            expected = {}
            for i in range(7):
                conv = ConversationRepo(db).create(title=f"Item {i}")
                lid = f"300000000{i:02d}"
                db.add(MarketplaceListing(conversation_id=conv.id, marketplace="ebay", listing_id=lid))
                expected[("ebay", lid, None)] = conv.id
            db.commit()

            with mock.patch.object(relay_sales, "_FIND_BATCH_CHUNK_SIZE", 3):
                resolved = relay_sales.find_listing_ids(db, list(expected.keys()))
            self.assertEqual(resolved, expected)


if __name__ == "__main__":
    unittest.main()
