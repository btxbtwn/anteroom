from __future__ import annotations

import asyncio
import time
import unittest
from unittest.mock import patch

import httpx
import pytest

from anteroom.database import in_worker_session
from anteroom.services import marketplace_accounts as accounts
from anteroom.services.relay_client import RelayError


def clear_sign_ins():
    """Sign-ins in progress and connections are rows now, so they outlive the test that started them."""
    from anteroom.database import SessionLocal
    from anteroom.models.marketplace_connection import MarketplaceConnection
    from anteroom.models.marketplace_sign_in import MarketplaceSignIn

    with SessionLocal() as db:
        db.query(MarketplaceSignIn).delete()
        db.query(MarketplaceConnection).delete()
        db.commit()


class TokenRefreshTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = {"etsy": {"accountId": "1", "connectedAt": 1, "accessToken": "old", "refreshToken": "r1",
                               "expiresAt": time.time() - 10}}
        self.enterContext(patch.object(accounts, "get_marketplace_accounts", side_effect=lambda: {k: dict(v) for k, v in self.store.items()}))
        self.enterContext(patch.object(accounts, "set_marketplace_account", side_effect=lambda m, a: self.store.__setitem__(m, dict(a))))
        self.enterContext(patch.object(accounts, "update_marketplace_accounts", side_effect=lambda mutate: mutate(self.store)))
        self.refreshes = []

    async def relay(self, method, path, json_body=None, **kwargs):
        if path.endswith("/refresh"):
            self.refreshes.append(json_body["refreshToken"])
            await asyncio.sleep(0.01)
            if json_body["refreshToken"] != self.store["etsy"]["refreshToken"]:
                # Etsy rotates the refresh token: the old one no longer works.
                return httpx.Response(401, json={"error": "sign in again"})
            n = len(self.refreshes)
            return httpx.Response(200, json={"tokens": {"accessToken": f"a{n}", "refreshToken": f"r{n + 1}", "expiresIn": 3600}})
        raise AssertionError(path)

    async def test_concurrent_calls_share_one_refresh(self):
        with patch.object(accounts, "relay_request", side_effect=self.relay):
            tokens = await asyncio.gather(accounts.access_token("etsy"), accounts.access_token("etsy"))
        self.assertEqual(tokens, ["a1", "a1"])
        self.assertEqual(self.refreshes, ["r1"])
        self.assertEqual(self.store["etsy"]["refreshToken"], "r2")

    async def test_a_rejected_token_is_refreshed_once_even_before_it_expires(self):
        self.store["etsy"]["expiresAt"] = time.time() + 3600
        with patch.object(accounts, "relay_request", side_effect=self.relay):
            self.assertEqual(await accounts.access_token("etsy"), "old")
            self.assertEqual(await accounts.access_token("etsy", rejected="old"), "a1")
            # Another caller already replaced the refused token.
            self.assertEqual(await accounts.access_token("etsy", rejected="old"), "a1")
        self.assertEqual(self.refreshes, ["r1"])

    async def test_etsy_401_retries_once_with_a_fresh_token(self):
        self.store["etsy"]["expiresAt"] = time.time() + 3600
        seen = []

        async def relay(method, path, headers=None, **kwargs):
            if path.endswith("/refresh"):
                return await self.relay(method, path, **kwargs)
            seen.append(headers["X-Etsy-Authorization"])
            return httpx.Response(401 if len(seen) == 1 else 200, json={"error": "invalid_token"} if len(seen) == 1 else {"ok": 1},
                                  request=httpx.Request(method, "https://relay/"))

        with patch.object(accounts, "relay_request", side_effect=relay):
            self.assertEqual(await accounts.etsy_api("GET", "shops/1"), {"ok": 1})
        self.assertEqual(seen, ["Bearer old", "Bearer a1"])

    async def test_the_relay_refusing_this_mac_is_not_a_marketplace_sign_in(self):
        self.store["etsy"]["expiresAt"] = time.time() + 3600

        async def relay(method, path, **kwargs):
            return httpx.Response(401, json={"error": "unauthorized"}, request=httpx.Request(method, "https://relay/"))

        with patch.object(accounts, "relay_request", side_effect=relay):
            with self.assertRaises(RelayError) as raised:
                await accounts.etsy_api("GET", "shops/1")
            self.assertNotIsInstance(raised.exception, accounts.SignInRequired)
            self.store["etsy"]["expiresAt"] = time.time() - 10
            with self.assertRaises(RelayError):
                await accounts.access_token("etsy")


def test_refreshes_on_separate_event_loops_send_the_rotating_token_once(monkeypatch):
    """Request and scheduler loops (and other Machines) each refresh; Etsy accepts a refresh token once."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from anteroom.services import keychain

    keychain.set_marketplace_account("etsy", {"accountId": "1", "connectedAt": 1, "accessToken": "old",
                                              "refreshToken": "r1", "expiresAt": time.time() - 10})
    sent, valid, lock = [], {"refreshToken": "r1"}, threading.Lock()
    both_waiting = threading.Barrier(2, timeout=5)

    async def relay(method, path, json_body=None, **kwargs):
        with lock:
            sent.append(json_body["refreshToken"])
        await asyncio.sleep(0.2)
        with lock:
            if json_body["refreshToken"] != valid["refreshToken"]:
                return httpx.Response(401, json={"error": "invalid_grant"})
            valid["refreshToken"] = f"r{len(sent) + 1}"
            return httpx.Response(200, json={"tokens": {"accessToken": f"a{len(sent)}",
                                                        "refreshToken": valid["refreshToken"], "expiresIn": 3600}})

    def on_its_own_loop(_):
        both_waiting.wait()
        return asyncio.run(accounts.access_token("etsy"))

    monkeypatch.setattr(accounts, "relay_request", relay)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tokens = list(pool.map(on_its_own_loop, range(2)))
    assert sent == ["r1"]
    assert tokens == ["a1", "a1"]
    saved = keychain.get_marketplace_accounts()["etsy"]
    assert saved["refreshToken"] == "r2" and "refreshClaim" not in saved


class EbayConnectionStatusTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        TokenRefreshTest.setUp(self)
        self.store["ebay"] = dict(self.store["etsy"])

    async def test_refused_refresh_is_visible_in_status_and_stops_repeated_refreshes(self):
        with patch.object(accounts, "relay_request", return_value=httpx.Response(401, json={"error": "invalid_grant"})) as relay:
            for _ in range(2):
                with self.assertRaises(accounts.SignInRequired):
                    await accounts.access_token("ebay")
            state = accounts.status()["accounts"]["ebay"]
        self.assertFalse(state["connected"])
        self.assertIn("Reconnect eBay", state["error"])
        self.assertEqual(relay.call_count, 1)
        self.assertEqual(self.store["ebay"]["refreshToken"], "r1")

    async def test_relay_refusal_and_outage_do_not_sign_the_seller_out(self):
        for status, body in [(401, {"error": "unauthorized"}), (503, {})]:
            with patch.object(accounts, "relay_request", return_value=httpx.Response(status, json=body)):
                with self.assertRaises(RelayError):
                    await accounts.access_token("ebay")
            self.assertTrue(accounts.status()["accounts"]["ebay"]["connected"])

    async def test_refusal_for_old_connection_does_not_mark_new_sign_in(self):
        async def relay(*args, **kwargs):
            self.store["ebay"] = {**self.store["ebay"], "connectedAt": 2, "accessToken": "new"}
            return httpx.Response(401, json={"error": "invalid_grant"})

        with patch.object(accounts, "relay_request", side_effect=relay):
            with self.assertRaises(accounts.SignInRequired):
                await accounts.access_token("ebay")
        self.assertTrue(accounts.status()["accounts"]["ebay"]["connected"])
        self.assertNotIn("authError", self.store["ebay"])


def test_editor_preserves_sign_in_failure_reason(monkeypatch):
    from anteroom.services.ebay_client import EbayClient
    from anteroom.services import native_marketplaces

    async def refused():
        raise accounts.SignInRequired("Reconnect eBay in Settings → Connections. Its sign-in is no longer valid.")

    monkeypatch.setattr(EbayClient, "connect", refused)
    with pytest.raises(native_marketplaces.NativeMarketplaceError, match="Reconnect eBay"):
        asyncio.run(native_marketplaces._require_ebay())


def test_expired_access_token_with_refresh_grant_is_not_assumed_signed_out(monkeypatch):
    saved = {"ebay": {"accessToken": "fixture", "refreshToken": "fixture-refresh", "expiresAt": 1}}
    monkeypatch.setattr(accounts, "get_marketplace_accounts", lambda: saved)
    state = accounts.status()["accounts"]["ebay"]
    assert state["connected"] is True
    assert state["error"] is None


class MarketplaceReconnectRecoveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        TokenRefreshTest.setUp(self)
        self.store.clear()
        clear_sign_ins()
        self.addCleanup(clear_sign_ins)

    async def test_each_refused_grant_recovers_only_after_a_new_sign_in(self):
        for marketplace in accounts.MARKETPLACES:
            with self.subTest(marketplace=marketplace):
                self.store[marketplace] = {"accountId": "fixture-seller", "connectedAt": 1,
                                           "accessToken": "fixture-old", "refreshToken": "fixture-refresh",
                                           "expiresAt": 1}
                with patch.object(accounts, "relay_request", return_value=httpx.Response(401, json={"error": "invalid_grant"})):
                    with self.assertRaises(accounts.SignInRequired):
                        await accounts.access_token(marketplace)
                state = accounts.status()["accounts"][marketplace]
                self.assertFalse(state["connected"])
                self.assertIn(f"Reconnect {accounts.NAMES[marketplace]}", state["error"])
                self.assertNotIn("fixture-refresh", str(state))
                self.assertNotIn("fixture-old", str(state))
                await in_worker_session(accounts._save_sign_in, marketplace, "fixture-state", "https://fixture.invalid")
                response = httpx.Response(200, json={"accountId": "fixture-seller", "username": "Fixture seller",
                                                       "tokens": {"accessToken": "fixture-new", "refreshToken": "fixture-new-refresh",
                                                                  "expiresIn": 3600}})
                with patch.object(accounts, "relay_request", return_value=response), patch.object(accounts, "start_listening"):
                    await accounts.finish_sign_in(marketplace, "fixture-state", "fixture-claim")
                state = accounts.status()["accounts"][marketplace]
                self.assertTrue(state["connected"])
                self.assertIsNone(state["error"])
                self.assertNotIn("authError", self.store[marketplace])
                with patch.object(accounts, "relay_request", side_effect=AssertionError("Fresh sign-in must not refresh")):
                    self.assertEqual(await accounts.access_token(marketplace), "fixture-new")


# Sign-ins in progress survive the process that started them: the hosted API
# deploys blue-green on every merge, and may run on more than one Machine.

class _Relay:
    """The relay: a new state per start; the tokens once, only with the claim."""

    def __init__(self):
        self.starts = 0
        self.claims: list[str] = []
        self.unreachable = 0

    async def __call__(self, method, path, params=None, **kwargs):
        params = params or {}
        if path.endswith("/start"):
            self.starts += 1
            return httpx.Response(200, json={"state": f"state-{self.starts}", "authorizeUrl": f"https://auth.example/{self.starts}"})
        if path == "/studio/oauth/result" and params.get("claim"):
            if self.unreachable:
                self.unreachable -= 1
                raise httpx.ConnectError("offline")
            await asyncio.sleep(0.01)
            self.claims.append(params["state"])
            if self.claims.count(params["state"]) > 1:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json={"accountId": "fixture-account", "username": "fixture_closet",
                                             "tokens": {"accessToken": "fixture-access", "refreshToken": "fixture-refresh",
                                                        "expiresIn": 3600}})
        if path == "/studio/oauth/result":
            return httpx.Response(202, json={"status": "pending"})
        raise AssertionError(path)


@pytest.fixture
def sign_in(monkeypatch):
    clear = clear_sign_ins
    clear()
    relay, saved = _Relay(), {}
    monkeypatch.setattr(accounts, "relay_request", relay)
    monkeypatch.setattr(accounts, "POLL_INTERVAL_S", 60)
    monkeypatch.setattr(accounts.webbrowser, "open", lambda url: True)
    monkeypatch.setattr(accounts, "start_listening", lambda: None)
    monkeypatch.setattr(accounts, "get_marketplace_accounts", lambda: dict(saved))
    monkeypatch.setattr(accounts, "set_marketplace_account", lambda name, account: saved.__setitem__(name, account))
    yield relay, saved
    clear()


def _new_process(monkeypatch):
    """A process that never saw the sign-in start: after a deploy, or another Machine."""
    for name, value in list(vars(accounts).items()):
        if name.startswith("_") and not name.startswith("__") and isinstance(value, dict):
            monkeypatch.setattr(accounts, name, {})


def test_a_sign_in_finishes_on_another_process_than_the_one_that_started_it(sign_in, monkeypatch):
    relay, saved = sign_in
    started = asyncio.run(accounts.start_sign_in("etsy"))
    assert started == {"authorizeUrl": "https://auth.example/1"}

    _new_process(monkeypatch)
    pending = accounts.status()["accounts"]["etsy"]
    assert pending["pending"] and pending["authorizeUrl"] == "https://auth.example/1"
    done = asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim-from-browser"))
    assert done == {"marketplace": "etsy", "label": "fixture_closet"}
    assert saved["etsy"]["accessToken"] == "fixture-access"
    assert relay.claims == ["state-1"]
    finished = accounts.status()["accounts"]["etsy"]
    assert finished["connected"] and not finished["pending"] and finished["error"] is None


def test_a_finished_sign_in_cannot_be_finished_again(sign_in):
    relay, _ = sign_in
    asyncio.run(accounts.start_sign_in("ebay"))
    asyncio.run(accounts.finish_sign_in("ebay", "state-1", "claim"))
    with pytest.raises(accounts.SignInNotFound):
        asyncio.run(accounts.finish_sign_in("ebay", "state-1", "claim"))
    assert relay.claims == ["state-1"]


def test_two_finishes_at_once_collect_the_tokens_once(sign_in):
    relay, _ = sign_in

    async def run():
        await accounts.start_sign_in("etsy")
        return await asyncio.gather(*(accounts.finish_sign_in("etsy", "state-1", "claim") for _ in range(2)),
                                    return_exceptions=True)

    outcomes = asyncio.run(run())
    assert sorted(type(outcome).__name__ for outcome in outcomes) == ["SignInNotFound", "dict"]
    assert relay.claims == ["state-1"]
    assert accounts.status()["accounts"]["etsy"]["error"] is None


def test_an_expired_sign_in_is_refused(sign_in, monkeypatch):
    from datetime import timedelta

    relay, saved = sign_in
    asyncio.run(accounts.start_sign_in("etsy"))
    later = accounts._now() + timedelta(seconds=accounts.SIGN_IN_TIMEOUT_S + 1)
    monkeypatch.setattr(accounts, "_now", lambda: later)
    _new_process(monkeypatch)
    status = accounts.status()["accounts"]["etsy"]
    assert not status["pending"] and status["authorizeUrl"] is None
    assert "expired" in status["error"]
    with pytest.raises(accounts.SignInNotFound):
        asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))
    assert relay.claims == [] and saved == {}


def test_an_expired_sign_in_error_clears_after_a_short_window(sign_in, monkeypatch):
    from datetime import timedelta

    relay, saved = sign_in
    asyncio.run(accounts.start_sign_in("etsy"))
    expired = accounts._now() + timedelta(seconds=accounts.SIGN_IN_TIMEOUT_S + 1)
    monkeypatch.setattr(accounts, "_now", lambda: expired)
    _new_process(monkeypatch)
    assert "expired" in accounts.status()["accounts"]["etsy"]["error"]

    stale = expired + timedelta(seconds=accounts.SIGN_IN_ERROR_WINDOW_S + 1)
    monkeypatch.setattr(accounts, "_now", lambda: stale)
    assert accounts.status()["accounts"]["etsy"]["error"] is None
    with pytest.raises(accounts.SignInNotFound):
        asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))
    assert relay.claims == [] and saved == {}


def test_a_finished_sign_in_error_clears_after_a_short_window(sign_in, monkeypatch):
    from datetime import timedelta

    from sqlalchemy import select

    from anteroom.database import SessionLocal
    from anteroom.models.marketplace_sign_in import MarketplaceSignIn

    relay, _saved = sign_in
    asyncio.run(accounts.start_sign_in("etsy"))
    now = accounts._now()
    with SessionLocal() as db:
        row = db.scalar(select(MarketplaceSignIn).where(MarketplaceSignIn.marketplace == "etsy"))
        row.error = "The Etsy sign-in failed."
        row.finished_at = now
        db.commit()
    later = now + timedelta(seconds=accounts.SIGN_IN_ERROR_WINDOW_S + 1)
    monkeypatch.setattr(accounts, "_now", lambda: later)
    _new_process(monkeypatch)
    assert accounts.status()["accounts"]["etsy"]["error"] is None


def test_only_the_latest_state_finishes(sign_in):
    relay, _ = sign_in
    asyncio.run(accounts.start_sign_in("etsy"))
    asyncio.run(accounts.start_sign_in("etsy"))
    for state in ("state-1", "made-up"):
        with pytest.raises(accounts.SignInNotFound):
            asyncio.run(accounts.finish_sign_in("etsy", state, "claim"))
    # A finish for the other marketplace does not take this one.
    with pytest.raises(accounts.SignInNotFound):
        asyncio.run(accounts.finish_sign_in("ebay", "state-2", "claim"))
    assert asyncio.run(accounts.finish_sign_in("etsy", "state-2", "claim"))["label"] == "fixture_closet"
    assert relay.claims == ["state-2"]


def test_a_finish_that_cannot_reach_the_relay_can_be_retried(sign_in):
    relay, _ = sign_in
    relay.unreachable = 1
    asyncio.run(accounts.start_sign_in("etsy"))
    with pytest.raises(httpx.ConnectError):
        asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))
    assert asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))["label"] == "fixture_closet"


def test_a_finish_the_relay_refuses_before_answering_can_be_retried(sign_in, monkeypatch):
    relay, _ = sign_in

    async def busy(method, path, params=None, **kwargs):
        if path == "/studio/oauth/result" and params and "claim" in params:
            raise RelayError("Anteroom's relay is busy. Try again in a minute.", 429)
        return await relay(method, path, params=params, **kwargs)

    asyncio.run(accounts.start_sign_in("etsy"))
    monkeypatch.setattr(accounts, "relay_request", busy)
    with pytest.raises(RelayError, match="busy"):
        asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))
    assert accounts.status()["accounts"]["etsy"]["pending"]
    monkeypatch.setattr(accounts, "relay_request", relay)
    assert asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))["label"] == "fixture_closet"


def test_a_finish_cancelled_while_waiting_on_the_relay_can_be_retried(sign_in, monkeypatch):
    relay, _ = sign_in

    async def slow(method, path, params=None, **kwargs):
        if path == "/studio/oauth/result" and params and "claim" in params:
            await asyncio.sleep(60)
        return await relay(method, path, params=params, **kwargs)

    async def cancelled_finish():
        task = asyncio.create_task(accounts.finish_sign_in("etsy", "state-1", "claim"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(accounts.start_sign_in("etsy"))
    monkeypatch.setattr(accounts, "relay_request", slow)
    asyncio.run(cancelled_finish())
    assert accounts.status()["accounts"]["etsy"]["pending"]
    monkeypatch.setattr(accounts, "relay_request", relay)
    assert asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))["label"] == "fixture_closet"


def test_a_finish_cancelled_while_taking_the_sign_in_can_be_retried(sign_in, monkeypatch):
    """The take commits on its worker thread even when the finish is cancelled meanwhile (#2246)."""
    relay, _ = sign_in
    consume = accounts._consume_sign_in

    def slow_consume(db, marketplace, state):
        time.sleep(0.3)
        return consume(db, marketplace, state)

    async def cancelled_finish():
        task = asyncio.create_task(accounts.finish_sign_in("etsy", "state-1", "claim"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(accounts.start_sign_in("etsy"))
    monkeypatch.setattr(accounts, "_consume_sign_in", slow_consume)
    asyncio.run(cancelled_finish())
    assert accounts.status()["accounts"]["etsy"]["pending"]
    monkeypatch.setattr(accounts, "_consume_sign_in", consume)
    assert asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))["label"] == "fixture_closet"


def test_a_refused_claim_ends_the_sign_in_with_its_reason(sign_in, monkeypatch):
    async def refused(method, path, params=None, **kwargs):
        if path.endswith("/start"):
            return httpx.Response(200, json={"state": "state-1", "authorizeUrl": "https://auth.example/1"})
        return httpx.Response(200, json={"error": "The seller declined."})

    monkeypatch.setattr(accounts, "relay_request", refused)
    asyncio.run(accounts.start_sign_in("ebay"))
    with pytest.raises(RelayError, match="declined"):
        asyncio.run(accounts.finish_sign_in("ebay", "state-1", "claim"))
    status = accounts.status()["accounts"]["ebay"]
    assert not status["pending"] and status["error"] == "The seller declined."
    with pytest.raises(accounts.SignInNotFound):
        asyncio.run(accounts.finish_sign_in("ebay", "state-1", "claim"))


def test_a_cancelled_sign_in_is_forgotten(sign_in):
    asyncio.run(accounts.start_sign_in("etsy"))
    accounts.cancel_sign_in("etsy")
    assert not accounts.status()["accounts"]["etsy"]["pending"]
    with pytest.raises(accounts.SignInNotFound):
        asyncio.run(accounts.finish_sign_in("etsy", "state-1", "claim"))


def test_the_watcher_reports_a_sign_in_the_relay_ended(sign_in, monkeypatch):
    async def declined(method, path, params=None, **kwargs):
        if path.endswith("/start"):
            return httpx.Response(200, json={"state": "state-1", "authorizeUrl": "https://auth.example/1"})
        return httpx.Response(200, json={"error": "Etsy sign-in was declined."})

    monkeypatch.setattr(accounts, "relay_request", declined)
    monkeypatch.setattr(accounts, "POLL_INTERVAL_S", 0)

    async def run():
        await accounts.start_sign_in("etsy")
        await accounts._watchers[(accounts._seller(), "etsy")]

    asyncio.run(run())
    status = accounts.status()["accounts"]["etsy"]
    assert not status["pending"] and status["error"] == "Etsy sign-in was declined."


def test_sign_in_polling_is_slow_and_backs_off(monkeypatch):
    assert accounts.POLL_INTERVAL_S >= 5
    monkeypatch.setattr(accounts, "POLL_INTERVAL_S", 5)
    monkeypatch.setattr(accounts, "POLL_MAX_INTERVAL_S", 10)
    assert accounts._next_poll_delay(5) == 10
    assert accounts._next_poll_delay(10) == 10
    assert accounts._next_poll_delay(0) == 5


def test_autodelist_classify_sales_batches_queries_in_constant_count(monkeypatch):
    """autodelist_for_sales._classify_sales runs O(1) SQL queries for 5 vs 25 paid sales."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from anteroom.database import Base
    from anteroom.models.conversation import Conversation
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services import listing_persistence, mac_workspace, user_settings

    monkeypatch.setattr(user_settings, "autodelist_enabled", lambda: True)
    monkeypatch.setattr(user_settings, "auto_adjust_quantity_enabled", lambda: False)
    monkeypatch.setattr(mac_workspace, "account_shown", lambda: False)

    def count_queries(n: int) -> tuple[int, dict[str, str]]:
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine)
        sale_ids: list[str] = []
        with Session() as db:
            for i in range(n):
                conv = Conversation(title=f"Item {i}", status="listed")
                db.add(conv)
                db.flush()
                rev_id = listing_persistence.save_revision(
                    db, conv.id, {"title": f"Item {i}", "quantity": 3}, "user", commit=False
                ).id
                MarketplaceListingRepo(db).save(
                    conv.id, "ebay",
                    {"state": "published", "listing_id": f"ebay-{i}",
                     "listing_url": f"https://www.ebay.com/itm/ebay-{i}", "revision_id": rev_id},
                )
                sale = MarketplaceSale(
                    marketplace="ebay", listing_id=f"ebay-{i}", order_id=f"ord-{i}", line_id=f"line-{i}",
                    quantity=1, order_status="paid", conversation_id=conv.id,
                )
                db.add(sale)
                db.flush()
                sale_ids.append(sale.id)
            db.commit()

        queries: list[str] = []
        event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
        notes = asyncio.run(accounts.autodelist_for_sales(sale_ids, session_factory=Session))
        return len(queries), notes

    q5, notes5 = count_queries(5)
    q25, notes25 = count_queries(25)
    assert len(notes5) == 5 and len(notes25) == 25
    assert q25 == q5, f"expected O(1) SQL queries (5 sales={q5}, 25 sales={q25})"


def test_autodelist_classify_sales_preserves_duplicates_none_listing_id_and_skips_ineligible(monkeypatch):
    """Batching stocks_after_sales preserves duplicate-key row handling, listing_id=None, and ineligible skips."""
    from datetime import timedelta
    from unittest.mock import AsyncMock

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from anteroom.database import Base
    from anteroom.models.conversation import Conversation, utcnow
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services import (
        listing_persistence,
        mac_workspace,
        sale_delist_followup,
        sale_inventory,
        sale_quantity_sync,
        user_settings,
    )

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    with Session() as db:
        # 1) Remaining stock with two paid sale rows sharing the exact same (conv_id, marketplace, listing_id) key.
        conv_rem = Conversation(title="Multi Remaining", status="listed")
        # 2) Sold-out item with two paid sale rows sharing the exact same key.
        conv_sold = Conversation(title="Single Sold Out", status="listed")
        # 3) Unknown stock with two paid sale rows sharing the exact same key.
        conv_unk = Conversation(title="Multi Unknown", status="listed")
        # 4) Paid sale with listing_id=None (single-unit -> sold_out).
        conv_none_lid = Conversation(title="No Listing ID", status="listed")
        # 5) Cancelled and refunded sales (must never be passed to stocks_after_sales).
        conv_skip = Conversation(title="Cancelled Or Refunded", status="listed")
        db.add_all([conv_rem, conv_sold, conv_unk, conv_none_lid, conv_skip])
        db.flush()

        rev_rem = listing_persistence.save_revision(db, conv_rem.id, {"title": "Multi Remaining", "quantity": 5}, "user", commit=False).id
        rev_sold = listing_persistence.save_revision(db, conv_sold.id, {"title": "Single Sold Out", "quantity": 1}, "user", commit=False).id
        rev_unk = listing_persistence.save_revision(db, conv_unk.id, {"title": "Multi Unknown", "quantity": 4}, "user", commit=False).id
        listing_persistence.save_revision(db, conv_none_lid.id, {"title": "No Listing ID", "quantity": 1}, "user", commit=False)
        listing_persistence.save_revision(db, conv_skip.id, {"title": "Cancelled Or Refunded", "quantity": 1}, "user", commit=False)

        future_check = (utcnow() + timedelta(minutes=5)).isoformat()
        MarketplaceListingRepo(db).save(
            conv_rem.id, "ebay",
            {"state": "published", "listing_id": "rem-1", "listing_url": "https://www.ebay.com/itm/rem-1",
             "revision_id": rev_rem,
             "inventory_observation": {"listing_id": "rem-1", "state": "active", "quantity": 2, "checked_at": future_check}},
        )
        MarketplaceListingRepo(db).save(
            conv_sold.id, "ebay",
            {"state": "published", "listing_id": "sold-1", "listing_url": "https://www.ebay.com/itm/sold-1", "revision_id": rev_sold},
        )
        MarketplaceListingRepo(db).save(
            conv_unk.id, "ebay",
            {"state": "published", "listing_id": "unk-1", "listing_url": "https://www.ebay.com/itm/unk-1", "revision_id": rev_unk},
        )

        s_rem_1 = MarketplaceSale(marketplace="ebay", listing_id="rem-1", order_id="or1", line_id="lr1", quantity=1, order_status="paid", conversation_id=conv_rem.id)
        s_rem_2 = MarketplaceSale(marketplace="ebay", listing_id="rem-1", order_id="or2", line_id="lr2", quantity=1, order_status="partially_refunded", conversation_id=conv_rem.id)
        s_sold_1 = MarketplaceSale(marketplace="ebay", listing_id="sold-1", order_id="os1", line_id="ls1", quantity=1, order_status="paid", conversation_id=conv_sold.id)
        s_sold_2 = MarketplaceSale(marketplace="ebay", listing_id="sold-1", order_id="os2", line_id="ls2", quantity=1, order_status="paid", conversation_id=conv_sold.id)
        s_unk_1 = MarketplaceSale(marketplace="ebay", listing_id="unk-1", order_id="ou1", line_id="lu1", quantity=1, order_status="paid", conversation_id=conv_unk.id)
        s_unk_2 = MarketplaceSale(marketplace="ebay", listing_id="unk-1", order_id="ou2", line_id="lu2", quantity=1, order_status="paid", conversation_id=conv_unk.id)
        s_none_lid = MarketplaceSale(marketplace="poshmark", listing_id=None, order_id="on1", line_id="ln1", quantity=1, order_status="paid", conversation_id=conv_none_lid.id)
        s_cancelled = MarketplaceSale(marketplace="ebay", listing_id="skip-1", order_id="oc1", line_id="lc1", quantity=1, order_status="cancelled", conversation_id=conv_skip.id)
        s_refunded = MarketplaceSale(marketplace="ebay", listing_id="skip-2", order_id="orf1", line_id="lrf1", quantity=1, order_status="refunded", conversation_id=conv_skip.id)
        s_unlinked = MarketplaceSale(marketplace="ebay", listing_id="unlinked-1", order_id="ox1", line_id="lx1", quantity=1, order_status="paid", conversation_id=None)

        all_sales = [s_rem_1, s_rem_2, s_sold_1, s_sold_2, s_unk_1, s_unk_2, s_none_lid, s_cancelled, s_refunded, s_unlinked]
        db.add_all(all_sales)
        db.commit()
        sale_ids = [s.id for s in all_sales]
        rem_ids = [s_rem_1.id, s_rem_2.id]
        sold_ids = [s_sold_1.id, s_sold_2.id]
        unk_ids = [s_unk_1.id, s_unk_2.id]
        none_lid_id = s_none_lid.id
        cancelled_id, refunded_id, unlinked_id = s_cancelled.id, s_refunded.id, s_unlinked.id
        conv_rem_id, conv_sold_id, conv_unk_id, conv_none_lid_id, conv_skip_id = (
            conv_rem.id, conv_sold.id, conv_unk.id, conv_none_lid.id, conv_skip.id,
        )

    observed_calls: list[list[tuple[str, str, str | None]]] = []
    real_stocks_after_sales = sale_inventory.stocks_after_sales

    def spy_stocks_after_sales(db_arg, keys):
        key_list = list(keys)
        observed_calls.append(key_list)
        return real_stocks_after_sales(db_arg, key_list)

    adjust_calls: list[tuple[str, int]] = []

    async def fake_adjust(sale_id: str, remaining: int, *, session_factory=None):
        adjust_calls.append((sale_id, remaining))
        return {"note": f"adjusted:{sale_id}:{remaining}"}

    pin_calls: list[tuple[str, list[str]]] = []

    def fake_pin(db_arg, conv_id: str, group_sale_ids: list[str]):
        pin_calls.append((conv_id, list(group_sale_ids)))
        return {}, {}

    monkeypatch.setattr(user_settings, "autodelist_enabled", lambda: True)
    monkeypatch.setattr(user_settings, "auto_adjust_quantity_enabled", lambda: True)
    monkeypatch.setattr(mac_workspace, "account_shown", lambda: False)
    monkeypatch.setattr(sale_inventory, "stocks_after_sales", spy_stocks_after_sales)
    monkeypatch.setattr(sale_quantity_sync, "adjust_quantities_for_sale", AsyncMock(side_effect=fake_adjust))
    monkeypatch.setattr(sale_delist_followup, "pin_first_delist", fake_pin)

    notes = asyncio.run(accounts.autodelist_for_sales(sale_ids, session_factory=Session))

    # Exactly one batched stocks_after_sales call with strictly pre-filtered keys.
    assert len(observed_calls) == 1
    passed_keys = observed_calls[0]
    assert all(conv_id is not None for conv_id, _m, _l in passed_keys)
    assert all(conv_id != conv_skip_id for conv_id, _m, _l in passed_keys)
    assert (conv_none_lid_id, "poshmark", None) in passed_keys
    assert set(passed_keys) == {
        (conv_rem_id, "ebay", "rem-1"),
        (conv_sold_id, "ebay", "sold-1"),
        (conv_unk_id, "ebay", "unk-1"),
        (conv_none_lid_id, "poshmark", None),
    }

    # Duplicate remaining-stock rows both run adjust_quantities_for_sale and get notes.
    assert adjust_calls == [(rem_ids[0], 2), (rem_ids[1], 2)]
    assert notes[rem_ids[0]] == f"adjusted:{rem_ids[0]}:2"
    assert notes[rem_ids[1]] == f"adjusted:{rem_ids[1]}:2"

    # Duplicate sold-out rows stay grouped under conv_sold_id; listing_id=None sold-out row is also grouped.
    assert pin_calls == [
        (conv_sold_id, sold_ids),
        (conv_none_lid_id, [none_lid_id]),
    ]
    assert notes[sold_ids[0]] == "It isn't listed anywhere else."
    assert notes[sold_ids[1]] == "It isn't listed anywhere else."
    assert notes[none_lid_id] == "It isn't listed anywhere else."

    # Duplicate unknown-stock rows both receive the review note.
    for uid in unk_ids:
        assert "Stock remains or could not be verified" in notes[uid]

    # Cancelled, refunded, and unlinked sales receive their expected notes.
    assert "cancelled, refunded" in notes[cancelled_id]
    assert "cancelled, refunded" in notes[refunded_id]
    assert "doesn't have this listing" in notes[unlinked_id]
