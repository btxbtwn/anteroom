"""Tests for issue #2361: verified marketplace connections, connection_id attribution, and ended listing history."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import uuid

from alembic import command
import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.database import SessionLocal
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_connection import MarketplaceConnection, MarketplaceListingHistory
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.services import (
    auto_relist,
    ebay_account_deletion,
    ebay_client,
    etsy_listings,
    etsy_workspace,
    keychain,
    marketplace_accounts,
    marketplace_connections,
    marketplace_delist,
    order_recovery,
    relay_sales,
    schema_migrations,
)
from test_seller_ownership import migration_config, migration_engine  # noqa: F401


@pytest.fixture
def isolated_accounts(monkeypatch):
    """In-memory Keychain store + clean connection/sign-in/listing/sale tables for one test."""
    store: dict[str, dict] = {}
    conn_tokens: dict[str, dict] = {}

    def _get_accounts():
        return {k: dict(v) for k, v in store.items()}

    def _set_account(marketplace: str, account: dict):
        store[marketplace] = dict(account)

    def _update_accounts(mutate):
        mutate(store)

    def _del_account(marketplace: str):
        store.pop(marketplace, None)

    def _get_conn(cid: str):
        return dict(conn_tokens[cid]) if cid in conn_tokens else None

    def _set_conn(cid: str, account: dict):
        conn_tokens[cid] = dict(account)
        return True

    def _update_conn(cid: str, mutate):
        cur = conn_tokens.get(cid, {})
        mutate(cur)
        if cur:
            conn_tokens[cid] = cur

    def _del_conn(cid: str):
        conn_tokens.pop(cid, None)
        return True

    for mod in (keychain, marketplace_accounts, ebay_client, etsy_listings):
        if hasattr(mod, "get_marketplace_accounts"):
            monkeypatch.setattr(mod, "get_marketplace_accounts", _get_accounts)
    monkeypatch.setattr(keychain, "set_marketplace_account", _set_account)
    monkeypatch.setattr(keychain, "update_marketplace_accounts", _update_accounts)
    monkeypatch.setattr(keychain, "delete_marketplace_account", _del_account)
    monkeypatch.setattr(keychain, "get_connection_tokens", _get_conn)
    monkeypatch.setattr(keychain, "set_connection_tokens", _set_conn)
    monkeypatch.setattr(keychain, "update_connection_tokens", _update_conn)
    monkeypatch.setattr(keychain, "delete_connection_tokens", _del_conn)
    monkeypatch.setattr(marketplace_accounts, "set_marketplace_account", _set_account)
    monkeypatch.setattr(marketplace_accounts, "update_marketplace_accounts", _update_accounts)
    monkeypatch.setattr(marketplace_accounts, "delete_marketplace_account", _del_account)
    monkeypatch.setattr(marketplace_accounts, "set_connection_tokens", _set_conn)
    monkeypatch.setattr(marketplace_accounts, "update_connection_tokens", _update_conn)
    monkeypatch.setattr(marketplace_accounts, "delete_connection_tokens", _del_conn)
    monkeypatch.setattr(marketplace_accounts, "start_listening", lambda: None)
    monkeypatch.setattr(marketplace_accounts, "POLL_INTERVAL_S", 60)
    monkeypatch.setattr(marketplace_accounts.webbrowser, "open", lambda _url: True)
    monkeypatch.setattr(ebay_account_deletion, "get_marketplace_accounts", _get_accounts)
    monkeypatch.setattr(ebay_account_deletion, "delete_marketplace_account", _del_account)
    monkeypatch.setattr(ebay_account_deletion, "delete_connection_tokens", _del_conn)

    def _clean():
        from anteroom.models.automation import MarketplaceRelistLog
        from anteroom.models.job import Job, JobEvent
        from anteroom.models.marketplace_sign_in import MarketplaceSignIn

        with SessionLocal() as db:
            db.query(MarketplaceRelistLog).delete()
            db.query(MarketplaceSignIn).delete()
            db.query(MarketplaceListingHistory).delete()
            db.query(MarketplaceSale).delete()
            db.query(MarketplaceListing).delete()
            db.query(JobEvent).delete()
            db.query(Job).delete()
            db.query(MarketplaceConnection).delete()
            db.commit()

    _clean()
    yield store, conn_tokens
    _clean()


def _make_item(db: Session, title: str = "Vintage Jacket") -> Conversation:
    conv = Conversation(id=f"conv-{uuid.uuid4().hex[:12]}", title=title)
    db.add(conv)
    db.commit()
    return conv


def test_refuses_reconnecting_ebay_as_different_seller_and_preserves_original(isolated_accounts, monkeypatch):
    store, conn_tokens = isolated_accounts
    calls: list[tuple[str, str, dict]] = []
    next_seller = {"accountId": "seller-x", "username": "closet_x"}

    async def fake_relay(method, path, params=None, **kwargs):
        params = dict(params or {})
        calls.append((method, path, params))
        if path.endswith("/start"):
            return httpx.Response(200, json={"state": f"st-{len(calls)}", "authorizeUrl": "https://auth.ebay.test"})
        if path == "/studio/oauth/result" and params.get("claim"):
            return httpx.Response(200, json={
                "accountId": next_seller["accountId"],
                "username": next_seller["username"],
                "tokens": {"accessToken": f"tok-{next_seller['accountId']}", "refreshToken": "ref", "expiresIn": 3600},
            })
        if method == "DELETE" and path.startswith("/studio/accounts/"):
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(202, json={"status": "pending"})

    monkeypatch.setattr(marketplace_accounts, "relay_request", fake_relay)
    monkeypatch.setattr(marketplace_accounts, "get_relay_device", lambda: {"deviceId": "dev-1", "token": "t"})

    # 1. Connect eBay as seller X and save a live listing bound to X.
    asyncio.run(marketplace_accounts.start_sign_in("ebay"))
    start_state_1 = next(c for c in calls if c[1].endswith("/start"))
    assert "expectedAccountId" not in start_state_1[2]
    done = asyncio.run(marketplace_accounts.finish_sign_in("ebay", "st-1", "claim-1"))
    assert done == {"marketplace": "ebay", "label": "closet_x"}

    with SessionLocal() as db:
        conn_x = marketplace_connections.active_connection(db, "ebay")
        assert conn_x is not None and conn_x.account_id == "seller-x"
        assert conn_tokens[conn_x.id]["accessToken"] == "tok-seller-x"
        conv = _make_item(db)
        MarketplaceListingRepo(db).save(conv.id, "ebay", {
            "state": "published",
            "listing_id": "123456789012",
            "ebay_listing_id": "123456789012",
            "listing_url": "https://www.ebay.com/itm/123456789012",
        })
        row = MarketplaceListingRepo(db).row(conv.id, "ebay")
        assert row is not None and row.connection_id == conn_x.id

    # 2. Attempt sign-in as seller Y while X is active: start sends expectedAccountId=seller-x,
    #    and finish refuses even if an older relay returned Y's tokens.
    next_seller = {"accountId": "seller-y", "username": "closet_y"}
    asyncio.run(marketplace_accounts.start_sign_in("ebay"))
    start_call_2 = [c for c in calls if c[1].endswith("/start")][-1]
    assert start_call_2[2]["expectedAccountId"] == "seller-x"
    state_2 = f"st-{len(calls)}"

    with pytest.raises(marketplace_accounts.DifferentSellerError, match="closet_x"):
        asyncio.run(marketplace_accounts.finish_sign_in("ebay", state_2, "claim-2"))

    # Seller X's connection, tokens, listing, and relay link are unchanged; Y was unlinked if linked.
    assert store["ebay"]["accountId"] == "seller-x"
    assert store["ebay"]["accessToken"] == "tok-seller-x"
    assert ("DELETE", "/studio/accounts/ebay/seller-y", {}) in calls
    assert ("DELETE", "/studio/accounts/ebay/seller-x", {}) not in calls
    with SessionLocal() as db:
        conn_after = marketplace_connections.active_connection(db, "ebay")
        assert conn_after is not None and conn_after.id == conn_x.id and conn_after.account_id == "seller-x"
        row_after = MarketplaceListingRepo(db).row(conv.id, "ebay")
        assert row_after is not None and row_after.connection_id == conn_x.id

    # 3. Reconnect as seller X succeeds, keeps the same connection_id, and advances connectedAt.
    old_identity = ebay_client.identity()
    next_seller = {"accountId": "seller-x", "username": "closet_x_renamed"}
    asyncio.run(marketplace_accounts.start_sign_in("ebay"))
    state_3 = f"st-{len(calls)}"
    done_3 = asyncio.run(marketplace_accounts.finish_sign_in("ebay", state_3, "claim-3"))
    assert done_3 == {"marketplace": "ebay", "label": "closet_x_renamed"}

    with SessionLocal() as db:
        conn_re = marketplace_connections.active_connection(db, "ebay")
        assert conn_re is not None and conn_re.id == conn_x.id and conn_re.label == "closet_x_renamed"
        row_re = MarketplaceListingRepo(db).row(conv.id, "ebay")
        assert row_re is not None and row_re.connection_id == conn_x.id
    with pytest.raises(ebay_client.EbayFailure):
        ebay_client.assert_identity(old_identity)

    # 4. Disconnect unlinks X on the relay, clears tokens, and retains the connection row as disconnected.
    asyncio.run(marketplace_accounts.disconnect("ebay"))
    assert ("DELETE", "/studio/accounts/ebay/seller-x", {}) in calls
    assert "ebay" not in store
    assert conn_x.id not in conn_tokens
    with SessionLocal() as db:
        assert marketplace_connections.active_connection(db, "ebay") is None
        kept = db.get(MarketplaceConnection, conn_x.id)
        assert kept is not None and kept.status == "disconnected" and kept.disconnected_at is not None


def test_etsy_two_shops_refusal_and_write_identity_fence(isolated_accounts, monkeypatch):
    store, _conn_tokens = isolated_accounts
    calls: list[tuple[str, str, dict]] = []
    next_shop = {"accountId": "101", "shopName": "ShopOne", "userId": "901"}

    async def fake_relay(method, path, params=None, **kwargs):
        params = dict(params or {})
        calls.append((method, path, params))
        if path.endswith("/start"):
            return httpx.Response(200, json={"state": f"etsy-{len(calls)}", "authorizeUrl": "https://auth.etsy.test"})
        if path == "/studio/oauth/result" and params.get("claim"):
            return httpx.Response(200, json={
                "accountId": next_shop["accountId"],
                "shopName": next_shop["shopName"],
                "userId": next_shop["userId"],
                "tokens": {"accessToken": f"{next_shop['userId']}.tok", "refreshToken": "r", "expiresIn": 3600},
            })
        if method == "DELETE" and path.startswith("/studio/accounts/"):
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(202, json={"status": "pending"})

    monkeypatch.setattr(marketplace_accounts, "relay_request", fake_relay)
    monkeypatch.setattr(marketplace_accounts, "get_relay_device", lambda: {"deviceId": "dev-1", "token": "t"})

    asyncio.run(marketplace_accounts.start_sign_in("etsy"))
    asyncio.run(marketplace_accounts.finish_sign_in("etsy", "etsy-1", "c1"))
    with SessionLocal() as db:
        conn_101 = marketplace_connections.active_connection(db, "etsy")
        assert conn_101 is not None and conn_101.account_id == "101"

    # Attempt to sign in as shop 202 -> refused.
    next_shop = {"accountId": "202", "shopName": "ShopTwo", "userId": "902"}
    asyncio.run(marketplace_accounts.start_sign_in("etsy"))
    start_2 = [c for c in calls if c[1].endswith("/start")][-1]
    assert start_2[2]["expectedAccountId"] == "101"
    with pytest.raises(marketplace_accounts.DifferentSellerError, match="ShopOne"):
        asyncio.run(marketplace_accounts.finish_sign_in("etsy", f"etsy-{len(calls)}", "c2"))
    assert store["etsy"]["accountId"] == "101"

    # Etsy identity fence checks DB active status even if credentials dict still looks cached.
    ident = etsy_workspace.identity()
    etsy_workspace.assert_identity(ident)
    with SessionLocal() as db:
        marketplace_connections.mark_disconnected(db, "etsy", "101")
    with pytest.raises(etsy_workspace.EtsyFailure):
        etsy_workspace.assert_identity(ident)


def test_delist_and_relist_retain_ended_listing_ids_and_match_late_sales(isolated_accounts):
    store, _ = isolated_accounts
    store["ebay"] = {"accountId": "seller-hist", "label": "hist_shop", "accessToken": "tok", "connectedAt": 100.0}
    with SessionLocal() as db:
        marketplace_connections.sync_from_credentials(db, accounts=store)
        conn = marketplace_connections.active_connection(db, "ebay")
        assert conn is not None
        conv = _make_item(db, "Selvedge Denim")
        MarketplaceListingRepo(db).save(conv.id, "ebay", {
            "state": "published",
            "listing_id": "111222333444",
            "ebay_listing_id": "111222333444",
            "ebay_sku": "ar-denim",
            "ebay_offer_id": "offer-1",
            "listing_url": "https://www.ebay.com/itm/111222333444",
            "listed_price": 45.0,
        })

        # Delist clears the live URL on marketplace_listings but preserves the ended ID in history.
        marketplace_delist._forget_deleted_listing(db, conv.id, "ebay", "111222333444")
        current = MarketplaceListingRepo(db).row(conv.id, "ebay")
        assert current is not None and current.listing_url is None and current.listing_id is None
        hist = marketplace_connections.listing_history(db, conv.id, marketplace="ebay")
        assert len(hist) == 1
        assert hist[0]["listingId"] == "111222333444"
        assert hist[0]["connectionId"] == conn.id
        assert hist[0]["accountId"] == "seller-hist"
        assert hist[0]["endReason"] == "delisted"

        # A late order arriving for the ended listing ID still matches this item via history.
        sale = relay_sales.record_sale(
            db,
            marketplace="ebay",
            order_id="late-ord-1",
            line_id="late-line-1",
            listing_id="111222333444",
            quantity=1,
            sold_at=datetime.now(UTC).replace(tzinfo=None),
            connection_id=conn.id,
        )
        assert sale is not None
        assert sale.conversation_id == conv.id
        assert sale.connection_id == conn.id

        # Auto-relist swap also archives the old listing ID before replacing it.
        MarketplaceListingRepo(db).save(conv.id, "ebay", {
            "state": "published",
            "listing_id": "222333444555",
            "ebay_listing_id": "222333444555",
            "listing_url": "https://www.ebay.com/itm/222333444555",
            "listed_price": 40.0,
        })
        auto_relist.swap_tracked_listing_id(
            db,
            conv.id,
            "ebay",
            old_listing_id="222333444555",
            new_listing_id="333444555666",
            new_listing_url="https://www.ebay.com/itm/333444555666",
            new_price=36.0,
            now=datetime.now(UTC).replace(tzinfo=None),
        )
        db.commit()
        hist_after = marketplace_connections.listing_history(db, conv.id, marketplace="ebay")
        assert [h["listingId"] for h in hist_after] == ["222333444555", "111222333444"]
        assert hist_after[0]["endReason"] == "relisted"


def test_webhook_sales_stamp_connection_id_and_refuse_wrong_ebay_account(isolated_accounts, monkeypatch):
    store, _ = isolated_accounts
    store["ebay"] = {"accountId": "ebay-seller-1", "label": "ebay_one", "accessToken": "etok", "connectedAt": 10.0}
    store["etsy"] = {"accountId": "555", "label": "EtsyOne", "accessToken": "999.tok", "connectedAt": 20.0}
    with SessionLocal() as db:
        synced = marketplace_connections.sync_from_credentials(db, accounts=store)
        ebay_conn_id = synced["ebay"].id
        etsy_conn_id = synced["etsy"].id
        conv = _make_item(db, "Wool Sweater")
        conv_id = conv.id
        MarketplaceListingRepo(db).save(conv_id, "etsy", {
            "state": "published",
            "listing_id": "777888",
            "etsy_shop_id": "555",
            "listing_url": "https://www.etsy.com/listing/777888",
        })

    # Etsy webhook stamps connection_id from shop 555.
    async def read_receipt(shop_id, receipt_id):
        assert shop_id == "555" and receipt_id == "rcpt-1"
        return {"transactions": [{"transaction_id": "tx-1", "listing_id": 777888, "quantity": 1, "paid_timestamp": 1700000000}]}

    monkeypatch.setattr("anteroom.services.user_settings.sale_detection_enabled", lambda _m: True)
    created = asyncio.run(relay_sales.handle_event(
        {"source": "etsy", "eventType": "order.paid", "accountId": "555", "ids": {"shop_id": ["555"], "receipt_id": ["rcpt-1"]}},
        session_factory=SessionLocal,
        read_etsy_receipt=read_receipt,
    ))
    assert len(created) == 1
    with SessionLocal() as db:
        sale = db.get(MarketplaceSale, created[0])
        assert sale is not None and sale.connection_id == etsy_conn_id and sale.conversation_id == conv_id

    # eBay webhook for a DIFFERENT userId than connected is refused instead of misattributing.
    async def fake_connect():
        return ebay_client.EbayClient("etok", ("ebay-seller-1", "10.0"))

    monkeypatch.setattr(ebay_client.EbayClient, "connect", classmethod(lambda cls: fake_connect()))
    with pytest.raises(order_recovery.RecoveryError, match="different eBay account"):
        asyncio.run(relay_sales.handle_event(
            {"source": "ebay", "eventType": "ORDER_CONFIRMATION", "accountId": "other-seller", "ids": {"userId": ["other-seller"], "orderId": ["ord-wrong"]}},
            session_factory=SessionLocal,
            read_etsy_receipt=read_receipt,
        ))
    assert ebay_conn_id is not None


def test_only_one_live_or_unsettled_listing_per_marketplace_across_connections(isolated_accounts):
    with SessionLocal() as db:
        conv = _make_item(db, "Leather Boots")
        conn_a = MarketplaceConnection(marketplace="ebay", account_id="seller-a", label="A", status="active")
        conn_b = MarketplaceConnection(marketplace="ebay", account_id="seller-b", label="B", status="disconnected")
        db.add_all([conn_a, conn_b])
        db.commit()

        # One published + one resting draft on two connections is allowed.
        db.add_all([
            MarketplaceListing(conversation_id=conv.id, marketplace="ebay", connection_id=conn_a.id, state="published"),
            MarketplaceListing(conversation_id=conv.id, marketplace="ebay", connection_id=conn_b.id, state="draft"),
        ])
        db.commit()

        # Promoting the second connection to live or unsettled while the first is live violates the partial unique index.
        row_b = MarketplaceListingRepo(db).row(conv.id, "ebay", connection_id=conn_b.id)
        assert row_b is not None
        row_b.state = "publishing"
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_ebay_account_deletion_scopes_to_deleted_connection(isolated_accounts):
    store, _ = isolated_accounts
    store["ebay"] = {"accountId": "seller-a", "label": "A", "accessToken": "tok-a", "connectedAt": 1.0}
    with SessionLocal() as db:
        conv = _make_item(db, "Canvas Tote")
        conv_id = conv.id
        conn_a = MarketplaceConnection(marketplace="ebay", account_id="seller-a", label="A", status="active")
        conn_b = MarketplaceConnection(marketplace="ebay", account_id="seller-b", label="B", status="disconnected")
        db.add_all([conn_a, conn_b])
        db.flush()
        db.add_all([
            MarketplaceListing(conversation_id=conv_id, marketplace="ebay", connection_id=conn_a.id, state="published", listing_id="1001"),
            MarketplaceListing(conversation_id=conv_id, marketplace="ebay", connection_id=conn_b.id, state="draft", listing_id="2002"),
            MarketplaceListingHistory(conversation_id=conv_id, marketplace="ebay", connection_id=conn_a.id, listing_id="1000"),
            MarketplaceListingHistory(conversation_id=conv_id, marketplace="ebay", connection_id=conn_b.id, listing_id="2000"),
        ])
        db.commit()
        conn_b_id = conn_b.id

    assert ebay_account_deletion.purge("seller-a", SessionLocal) is True
    with SessionLocal() as db:
        remaining = db.query(MarketplaceListing).filter_by(conversation_id=conv_id, marketplace="ebay").all()
        assert len(remaining) == 1 and remaining[0].connection_id == conn_b_id
        remaining_hist = db.query(MarketplaceListingHistory).filter_by(conversation_id=conv_id, marketplace="ebay").all()
        assert len(remaining_hist) == 1 and remaining_hist[0].connection_id == conn_b_id


def test_previous_release_upgrade_backfills_connections_for_existing_listings_and_sales(engine_at_revision, monkeypatch):
    engine = engine_at_revision("8afbfbc151dd")
    now = datetime.now(UTC).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO conversations (id, title) VALUES ('old-item', 'Old Coat')"))
        conn.execute(sa.text(
            "INSERT INTO photos (id, conversation_id, original_filename, stored_filename, mime_type, size_bytes, display_order) "
            "VALUES ('old-photo', 'old-item', 'a.jpg', 'old-photo.jpg', 'image/jpeg', 123, 0)"
        ))
        conn.execute(sa.text(
            "INSERT INTO marketplace_listings (id, conversation_id, marketplace, state, listing_id, listing_url, created_at, updated_at) "
            "VALUES ('ml-ebay', 'old-item', 'ebay', 'published', '999888777666', 'https://www.ebay.com/itm/999888777666', :now, :now), "
            "('ml-etsy', 'old-item', 'etsy', 'published', '444555', 'https://www.etsy.com/listing/444555', :now, :now)"
        ), {"now": now})
        conn.execute(sa.text(
            "INSERT INTO marketplace_sales (id, marketplace, order_id, line_id, listing_id, conversation_id, state, received_at) "
            "VALUES ('ms-ebay', 'ebay', 'o1', 'l1', '999888777666', 'old-item', 'new', :now), "
            "('ms-etsy', 'etsy', 'o2', 'l2', '444555', 'old-item', 'new', :now)"
        ), {"now": now})

    assert schema_migrations.ensure_schema(engine) == schema_migrations.head_revision()

    creds = {
        "ebay": {"accountId": "legacy-ebay", "label": "LegacyEbay", "accessToken": "tok-e", "connectedAt": 50.0},
        "etsy": {"accountId": "888", "label": "LegacyEtsy", "accessToken": "123.tok", "connectedAt": 60.0},
    }
    monkeypatch.setattr(keychain, "get_connection_tokens", lambda _cid: None)
    monkeypatch.setattr(keychain, "set_connection_tokens", lambda _cid, _val: True)
    with Session(engine) as db:
        synced = marketplace_connections.sync_from_credentials(db, accounts=creds)
        assert set(synced) == {"ebay", "etsy"}
        ebay_ml = db.get(MarketplaceListing, "ml-ebay")
        etsy_ml = db.get(MarketplaceListing, "ml-etsy")
        ebay_ms = db.get(MarketplaceSale, "ms-ebay")
        etsy_ms = db.get(MarketplaceSale, "ms-etsy")
        assert ebay_ml is not None and ebay_ml.connection_id == synced["ebay"].id
        assert etsy_ml is not None and etsy_ml.connection_id == synced["etsy"].id
        assert ebay_ms is not None and ebay_ms.connection_id == synced["ebay"].id
        assert etsy_ms is not None and etsy_ms.connection_id == synced["etsy"].id
        assert db.execute(sa.text("SELECT id FROM photos WHERE conversation_id = 'old-item'")).scalar_one() == "old-photo"


def test_in_flight_job_pins_writes_after_account_switch(isolated_accounts):
    from anteroom.repositories.queries import JobRepo
    from anteroom.services import native_marketplaces

    with SessionLocal() as db:
        conv = _make_item(db, "Selvedge Jeans")
        conn_x = MarketplaceConnection(marketplace="ebay", account_id="seller-x", label="X", status="active")
        db.add(conn_x)
        db.commit()

        job = JobRepo(db).create(conv.id, "rev-1", {"price": 60.0}, status="dispatched", current_step="native_ebay_list")
        MarketplaceListingRepo(db).save(
            conv.id,
            "ebay",
            {"state": "publishing", "action": "list", "job_id": job.id, "operation_id": job.id},
            connection_id=conn_x.id,
        )

        # Disconnect X and connect Y while the job is still running.
        conn_x.status = "disconnected"
        conn_y = MarketplaceConnection(marketplace="ebay", account_id="seller-y", label="Y", status="active")
        db.add(conn_y)
        db.commit()

        # Result writes stay pinned to X's row rather than inserting a second active row for Y.
        stored = native_marketplaces._apply_result(
            db,
            conv.id,
            "ebay",
            job.id,
            "list",
            {"ok": False, "error": "timed out"},
        )
        assert stored["state"] == "unknown"
        assert stored["connection_id"] == conn_x.id
        rows = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").all()
        assert len(rows) == 1 and rows[0].connection_id == conn_x.id

        # Same guarantee for _finish_job and mark_interrupted when a row is still busy on X.
        rows[0].state = "publishing"
        db.commit()
        native_marketplaces._finish_job(db, job.id, conv.id, "ebay")
        db.expire_all()
        rows = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").all()
        assert len(rows) == 1 and rows[0].connection_id == conn_x.id and rows[0].state == "unknown"

        rows[0].state = "publishing"
        db.commit()
        native_marketplaces.mark_interrupted(db, job.id)
        db.expire_all()
        rows = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").all()
        assert len(rows) == 1 and rows[0].connection_id == conn_x.id and rows[0].state == "unknown"


def test_save_active_state_on_new_connection_while_old_is_live_raises_conflict(isolated_accounts):
    from anteroom.repositories.marketplace_listings import ActiveListingConflictError
    from anteroom.services import native_marketplaces

    with SessionLocal() as db:
        conv = _make_item(db, "Silk Scarf")
        conn_x = MarketplaceConnection(marketplace="ebay", account_id="seller-x", label="X", status="active")
        db.add(conn_x)
        db.commit()

        MarketplaceListingRepo(db).save(
            conv.id,
            "ebay",
            {"state": "published", "listing_id": "555111", "listing_url": "https://www.ebay.com/itm/555111"},
            connection_id=conn_x.id,
        )

        conn_x.status = "disconnected"
        conn_y = MarketplaceConnection(marketplace="ebay", account_id="seller-y", label="Y", status="active")
        db.add(conn_y)
        db.commit()

        # Must raise a domain conflict error instead of an unhandled IntegrityError.
        with pytest.raises(ActiveListingConflictError, match="previously connected account"):
            MarketplaceListingRepo(db).save(conv.id, "ebay", {"state": "publishing"})

        # _store surfaces that conflict as a 409 NativeMarketplaceError and leaves X's live row intact.
        with pytest.raises(native_marketplaces.NativeMarketplaceError) as exc_info:
            native_marketplaces._store(db, conv.id, "ebay", {"state": "publishing"}, resolve_active=True)
        assert exc_info.value.status_code == 409

        rows = db.query(MarketplaceListing).filter_by(conversation_id=conv.id, marketplace="ebay").all()
        assert len(rows) == 1 and rows[0].connection_id == conn_x.id and rows[0].state == "published"


def test_auto_relist_reconcile_and_swap_prefer_job_and_live_row_over_retained_draft(isolated_accounts):
    from datetime import timedelta

    from anteroom.models.automation import MarketplaceRelistLog
    from anteroom.repositories.queries import JobRepo

    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conv = _make_item(db, "Corduroy Jacket")
        conn_a = MarketplaceConnection(marketplace="ebay", account_id="seller-a", label="A", status="disconnected")
        conn_b = MarketplaceConnection(marketplace="ebay", account_id="seller-b", label="B", status="active")
        db.add_all([conn_a, conn_b])
        db.flush()

        # Insert A's resting draft FIRST (with a newer updated_at) so naive .first() would pick A.
        draft_a = MarketplaceListing(
            conversation_id=conv.id,
            marketplace="ebay",
            connection_id=conn_a.id,
            state="draft",
            listing_id=None,
            updated_at=now + timedelta(seconds=10),
        )
        job = JobRepo(db).create(conv.id, "rev-2", {"price": 45.0}, status="completed", current_step="native_ebay_list")
        live_b = MarketplaceListing(
            conversation_id=conv.id,
            marketplace="ebay",
            connection_id=conn_b.id,
            state="published",
            job_id=job.id,
            listing_id="999002",
            ebay_listing_id="999002",
            listing_url="https://www.ebay.com/itm/999002",
            listed_at=now,
            updated_at=now,
        )
        pending = MarketplaceRelistLog(
            conversation_id=conv.id,
            marketplace="ebay",
            old_listing_id="999001",
            old_price=50.0,
            new_price=45.0,
            status="relist_pending",
            native_job_id=job.id,
            created_at=now - timedelta(minutes=1),
        )
        db.add_all([draft_a, live_b, pending])
        db.commit()

        # Summaries and for_conversations must prefer B's live row over A's resting draft.
        assert MarketplaceListingRepo(db).summaries(conv.id)[conv.id]["ebay"]["state"] == "published"
        assert MarketplaceListingRepo(db).for_conversations([conv.id])[conv.id]["ebay"]["listing_id"] == "999002"

        # Reconciling pending relists must pick B's row by job_id and mark the relist completed.
        still_pending = auto_relist._reconcile_pending_relists(db, now, marketplace="ebay")
        assert still_pending == set()
        db.expire_all()
        assert db.get(MarketplaceRelistLog, pending.id).status == "completed"
        assert db.get(MarketplaceListing, draft_a.id).state == "draft"
        assert db.get(MarketplaceListing, live_b.id).listing_id == "999002"

        # Direct swap without job_id/connection_id must still target B's live row rather than promoting A's draft.
        auto_relist.swap_tracked_listing_id(
            db,
            conv.id,
            "ebay",
            old_listing_id="999002",
            new_listing_id="999003",
            new_listing_url="https://www.ebay.com/itm/999003",
            new_price=42.0,
            now=now + timedelta(minutes=2),
        )
        db.commit()
        db.expire_all()
        assert db.get(MarketplaceListing, draft_a.id).state == "draft"
        updated_b = db.get(MarketplaceListing, live_b.id)
        assert updated_b is not None and updated_b.state == "published" and updated_b.listing_id == "999003"


def test_downgrade_refuses_before_ddl_when_multi_connection_or_history_exists(migration_engine):  # noqa: F811
    engine = migration_engine
    config = migration_config(engine)
    command.upgrade(config, "head")
    now = datetime.now(UTC).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO conversations (id, title) VALUES ('dg-item', 'Wool Hat')"))
        conn.execute(
            sa.text(
                "INSERT INTO marketplace_connections (id, marketplace, account_id, status, connected_at, created_at, updated_at) "
                "VALUES ('c1', 'ebay', 'acct-1', 'active', :now, :now, :now), "
                "('c2', 'ebay', 'acct-2', 'disconnected', :now, :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO marketplace_listings (id, conversation_id, marketplace, connection_id, state, created_at, updated_at) "
                "VALUES ('m1', 'dg-item', 'ebay', 'c1', 'published', :now, :now), "
                "('m2', 'dg-item', 'ebay', 'c2', 'draft', :now, :now)"
            ),
            {"now": now},
        )

    with pytest.raises(RuntimeError, match="without data loss"):
        command.downgrade(config, "8afbfbc151dd")

    # No DDL ran: marketplace_sales.connection_id and the partial indexes remain intact.
    inspector = sa.inspect(engine)
    assert "connection_id" in {col["name"] for col in inspector.get_columns("marketplace_sales")}
    assert "uq_marketplace_listings_active_item" in {idx["name"] for idx in inspector.get_indexes("marketplace_listings")}

    # Even with only one listing row, retained history blocks downgrade before DDL.
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM marketplace_listings WHERE id = 'm2'"))
        conn.execute(
            sa.text(
                "INSERT INTO marketplace_listing_history (id, conversation_id, marketplace, connection_id, listing_id, ended_at, end_reason) "
                "VALUES ('h1', 'dg-item', 'ebay', 'c1', '555666', :now, 'delisted')"
            ),
            {"now": now},
        )
    with pytest.raises(RuntimeError, match="without data loss"):
        command.downgrade(config, "8afbfbc151dd")
    inspector = sa.inspect(engine)
    assert "connection_id" in {col["name"] for col in inspector.get_columns("marketplace_sales")}


def test_marketplace_timeline_combines_live_history_sales_and_notes_without_duplicates(isolated_accounts):
    import json
    from fastapi.testclient import TestClient
    from anteroom.main import app

    store, _ = isolated_accounts
    store["ebay"] = {"accountId": "seller-tl", "label": "tl_shop", "accessToken": "tok", "connectedAt": 100.0}
    t0 = datetime(2026, 11, 1, 10, 0, 0)
    t1 = datetime(2026, 11, 5, 14, 30, 0)
    t2 = datetime(2026, 11, 10, 9, 15, 0)
    t3 = datetime(2026, 11, 12, 16, 0, 0)

    with SessionLocal() as db:
        marketplace_connections.sync_from_credentials(db, accounts=store)
        conv = _make_item(db, "Canvas Jacket")
        conv_id = conv.id
        # Initial eBay listing -> delisted (archived) -> re-listed live.
        MarketplaceListingRepo(db).save(conv_id, "ebay", {
            "state": "published",
            "listing_id": "1001",
            "ebay_listing_id": "1001",
            "listing_url": "https://www.ebay.com/itm/1001",
            "listed_price": 55.0,
            "listed_at": t0,
        })
        marketplace_delist._forget_deleted_listing(db, conv_id, "ebay", "1001")
        # Also record a matching marketplaceDelists note for 1001 — should deduplicate against archived history.
        conv = db.get(Conversation, conv_id)
        assert conv is not None
        conv.notes = json.dumps({
            "marketplaceDelists": {
                "ebay": {"state": "deleted", "listing_id": "1001", "at": t1.replace(tzinfo=UTC).isoformat()},
                "mercari": {"state": "deleted", "listing_id": "m999", "at": t2.replace(tzinfo=UTC).isoformat(), "already": True},
            },
            "marketplaceMarks": {
                "poshmark": {"state": "not_listed", "at": t3.replace(tzinfo=UTC).isoformat()},
            },
            "vendooDates": {
                "listedByMarketplace": {"mercari": "2026-10-20T08:00:00Z"},
            },
        })
        db.commit()

        # Re-list eBay with a new live listing.
        MarketplaceListingRepo(db).save(conv_id, "ebay", {
            "state": "published",
            "listing_id": "2002",
            "ebay_listing_id": "2002",
            "listing_url": "https://www.ebay.com/itm/2002",
            "listed_price": 49.0,
            "listed_at": t2,
        })
        # Record a paid sale on eBay.
        relay_sales.record_sale(
            db,
            marketplace="ebay",
            order_id="ord-tl-1",
            line_id="line-tl-1",
            listing_id="2002",
            quantity=1,
            sold_at=t3,
        )

    client = TestClient(app)
    resp = client.get(f"/api/listings/{conv_id}/marketplace-history")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["history"]) == 1
    events = body["events"]

    ebay_events = [e for e in events if e["marketplace"] == "ebay"]
    # Should have: delisted(archived, now), sold(t3), listed(2002 at t2), listed(1001 at t0) — no duplicate delist!
    assert sum(1 for e in ebay_events if e["type"] == "delisted") == 1
    assert any(e["type"] == "sold" and e.get("listingId") == "2002" for e in ebay_events)
    assert any(e["type"] == "listed" and e.get("listingId") == "2002" and e.get("current") is True and e.get("price") == 49.0 for e in ebay_events)
    assert any(e["type"] == "listed" and e.get("listingId") == "1001" and e.get("price") == 55.0 for e in ebay_events)

    # Mercari fallback: already_gone delist + Vendoo listed date.
    mercari_events = [e for e in events if e["marketplace"] == "mercari"]
    assert [e["type"] for e in mercari_events] == ["already_gone", "listed"]

    # Poshmark fallback: marked_not_listed.
    posh_events = [e for e in events if e["marketplace"] == "poshmark"]
    assert [e["type"] for e in posh_events] == ["marked_not_listed"]

    # Filtered by marketplace.
    filtered = client.get(f"/api/listings/{conv_id}/marketplace-history?marketplace=mercari")
    assert filtered.status_code == 200
    assert all(e["marketplace"] == "mercari" for e in filtered.json()["events"])

    # Missing listing returns 404.
    assert client.get("/api/listings/does-not-exist/marketplace-history").status_code == 404


def test_verify_active_account_fails_closed_when_no_connection_row_exists(isolated_accounts, monkeypatch):
    store, _conn_tokens = isolated_accounts
    store["ebay"] = {"accountId": "seller-missing", "label": "missing_ebay", "accessToken": "tok-e", "connectedAt": "100"}
    store["etsy"] = {"accountId": "555", "label": "missing_etsy", "accessToken": "tok-et", "connectedAt": "200"}

    # No MarketplaceConnection rows exist yet -> must fail closed for both eBay and Etsy.
    with SessionLocal() as db:
        assert marketplace_connections.verify_active_account(db, "ebay", "seller-missing") is False
        assert marketplace_connections.verify_active_account(db, "etsy", "555") is False

    with pytest.raises(ebay_client.EbayFailure):
        ebay_client.assert_identity(("seller-missing", "100"))
    with pytest.raises(etsy_workspace.EtsyFailure):
        etsy_workspace.assert_identity(("555", "200"))

    # Etsy listing write path must also refuse before calling Etsy API when no connection row exists.
    api_calls: list[tuple[str, str]] = []

    async def fake_etsy_api(method: str, path: str, **_kwargs):
        api_calls.append((method, path))
        return {"listing_id": 999}

    monkeypatch.setattr(marketplace_accounts, "etsy_api", fake_etsy_api)
    snapshot = {
        "title": "Vintage Wool Coat",
        "description": "Clean vintage coat.",
        "price": 65.0,
        "quantity": 1,
        "etsy_specifics": {
            "taxonomy_id": 123,
            "who_made": "someone_else",
            "when_made": "1990s",
            "is_supply": False,
        },
    }
    res = asyncio.run(
        etsy_listings.execute(
            "save_draft",
            snapshot,
            [],
            {},
            lambda _patch: None,
            lambda: True,
            shipping_profile_id="1",
            readiness_state_id="2",
        )
    )
    assert res["ok"] is False
    assert "connected shop changed" in (res.get("error") or "")
    assert api_calls == []

    # Syncing credentials creates active connection rows -> verification passes for matching IDs only.
    with SessionLocal() as db:
        marketplace_connections.sync_from_credentials(db, accounts=store)
        assert marketplace_connections.verify_active_account(db, "ebay", "seller-missing") is True
        assert marketplace_connections.verify_active_account(db, "ebay", "other-seller") is False
        assert marketplace_connections.verify_active_account(db, "etsy", "555") is True
        assert marketplace_connections.verify_active_account(db, "etsy", "999") is False

    ebay_client.assert_identity(("seller-missing", "100"))
    etsy_workspace.assert_identity(("555", "200"))

    # Disconnecting the connection row fails closed again.
    with SessionLocal() as db:
        marketplace_connections.mark_disconnected(db, "ebay", "seller-missing")
        marketplace_connections.mark_disconnected(db, "etsy", "555")
        assert marketplace_connections.verify_active_account(db, "ebay", "seller-missing") is False
        assert marketplace_connections.verify_active_account(db, "etsy", "555") is False

    with pytest.raises(ebay_client.EbayFailure):
        ebay_client.assert_identity(("seller-missing", "100"))
    with pytest.raises(etsy_workspace.EtsyFailure):
        etsy_workspace.assert_identity(("555", "200"))


def test_browser_marketplace_account_persistence_expected_id_and_legacy_warning(isolated_accounts):
    """Issue #2564: persist browser account IDs, pass expected_account_id, warn on legacy extensions."""
    from anteroom.repositories.queries import JobRepo
    from anteroom.services import native_marketplaces

    posh_id = "a1b2c3d4e5f6a1b2c3d4e5f6"
    other_posh_id = "f6e5d4c3b2a1f6e5d4c3b2a1"

    with SessionLocal() as db:
        # Invalid formats are ignored.
        assert marketplace_connections.record_browser_account(db, "poshmark", "not-24-hex") is None
        assert marketplace_connections.record_browser_account(db, "depop", "not-numeric") is None
        assert marketplace_connections.record_browser_account(db, "mercari", "abc") is None

        # Valid IDs are persisted and never silently overwritten by a different account.
        posh_conn = marketplace_connections.record_browser_account(db, "poshmark", posh_id, label="closet_a")
        depop_conn = marketplace_connections.record_browser_account(db, "depop", "42", label="depop_a")
        merc_conn = marketplace_connections.record_browser_account(db, "mercari", "7", label="merc_a")
        assert posh_conn is not None and posh_conn.account_id == posh_id
        assert depop_conn is not None and depop_conn.account_id == "42"
        assert merc_conn is not None and merc_conn.account_id == "7"

        kept = marketplace_connections.record_browser_account(db, "poshmark", other_posh_id, label="closet_b")
        assert kept is not None and kept.id == posh_conn.id and kept.account_id == posh_id
        assert marketplace_connections.expected_account_id(db, "poshmark") == posh_id
        assert marketplace_connections.expected_account_id(db, "depop") == "42"
        assert marketplace_connections.expected_account_id(db, "mercari") == "7"

        # _execute_payload carries expected_account_id when provided.
        payload = native_marketplaces._execute_payload(
            "poshmark",
            "list",
            {"operation_id": "op-1"},
            {"title": "Tee", "price": 20},
            [],
            expected_account_id=posh_id,
        )
        assert payload["expected_account_id"] == posh_id

        # Legacy extension omitting observedAccountId gets a clear "Update the Chrome extension" warning.
        conv = _make_item(db, "Vintage Tee")
        job = JobRepo(db).create(conv.id, "rev-2564", {"title": "Vintage Tee", "price": 20})
        MarketplaceListingRepo(db).save(conv.id, "poshmark", {
            "state": "listing",
            "job_id": job.id,
            "action": "list",
        })
        stored = native_marketplaces._apply_result(
            db,
            conv.id,
            "poshmark",
            job.id,
            "list",
            {"ok": True, "state": "published", "listing_url": f"https://poshmark.com/listing/{'b' * 24}"},
        )
        assert stored["state"] == "published"
        assert "Update the Chrome extension" in (stored.get("error") or "")
        assert stored.get("error_code") == "extension_update_required"

        # Updated extension returning observedAccountId stamps connection_id without the update warning.
        job2 = JobRepo(db).create(conv.id, "rev-2564", {"title": "Vintage Tee", "price": 20})
        MarketplaceListingRepo(db).save(conv.id, "depop", {
            "state": "saving",
            "job_id": job2.id,
            "action": "save_draft",
        })
        stored_depop = native_marketplaces._apply_result(
            db,
            conv.id,
            "depop",
            job2.id,
            "save_draft",
            {
                "ok": True,
                "state": "draft",
                "draft_url": "https://www.depop.com/sellinghub/drafts/edit/123456/",
                "observedAccountId": "42",
            },
        )
        assert stored_depop["state"] == "draft"
        assert "Update the Chrome extension" not in (stored_depop.get("error") or "")
        row = MarketplaceListingRepo(db).row(conv.id, "depop")
        assert row is not None and row.connection_id == depop_conn.id

        # Explicit reconnect (allow_switch=True) disconnects the old browser account while preserving history.
        switched = marketplace_connections.record_browser_account(
            db, "poshmark", other_posh_id, label="closet_b", allow_switch=True,
        )
        assert switched is not None and switched.account_id == other_posh_id and switched.status == "active"
        old_posh = db.get(MarketplaceConnection, posh_conn.id)
        assert old_posh is not None and old_posh.status == "disconnected"
        assert marketplace_connections.expected_account_id(db, "poshmark") == other_posh_id

        # Resting (delisted) browser listing from account A starts cleanly under newly connected account B,
        # never reusing account A's connection_id or stale draft_url.
        conv2 = _make_item(db, "Delisted Jacket")
        MarketplaceListingRepo(db).save(conv2.id, "poshmark", {
            "state": "not_saved",
            "draft_url": f"https://poshmark.com/edit-listing/{'c' * 24}",
        }, connection_id=posh_conn.id, resolve_active_connection=False)
        resting = native_marketplaces._record(db, conv2.id, "poshmark")
        assert resting.get("connection_id") == posh_conn.id
        rebound = native_marketplaces._record(db, conv2.id, "poshmark", connection_id=switched.id)
        assert rebound.get("connection_id") != posh_conn.id
        assert rebound.get("draft_url") is None


def test_connection_scoped_ebay_and_etsy_tokens_and_identity_checks(isolated_accounts):
    """Issue #2562: eBay & Etsy clients read per-connection tokens and verify connection status/account/connected_at."""
    import time
    from datetime import UTC, datetime, timedelta

    store, conn_tokens = isolated_accounts
    now = datetime.now(UTC).replace(tzinfo=None)

    with SessionLocal() as db:
        ebay_a = MarketplaceConnection(
            marketplace="ebay", account_id="ebay-a", label="Shop A", status="active", connected_at=now - timedelta(hours=2),
        )
        ebay_b = MarketplaceConnection(
            marketplace="ebay", account_id="ebay-b", label="Shop B", status="active", connected_at=now - timedelta(hours=1),
        )
        etsy_a = MarketplaceConnection(
            marketplace="etsy", account_id="101", label="Etsy A", status="active", connected_at=now - timedelta(hours=2),
        )
        etsy_b = MarketplaceConnection(
            marketplace="etsy", account_id="202", label="Etsy B", status="active", connected_at=now - timedelta(hours=1),
        )
        db.add_all([ebay_a, ebay_b, etsy_a, etsy_b])
        db.commit()
        ebay_a_id, ebay_b_id = ebay_a.id, ebay_b.id
        _etsy_a_id, etsy_b_id = etsy_a.id, etsy_b.id
        ebay_b_connected_at = ebay_b.connected_at
        etsy_b_connected_at = etsy_b.connected_at

    # Legacy slot holds only account A; per-connection slot holds account B (fresh token).
    future = time.time() + 3600
    store["ebay"] = {"accountId": "ebay-a", "accessToken": "tok-ebay-a", "expiresAt": future, "connectedAt": 100}
    conn_tokens[ebay_b_id] = {
        "connectionId": ebay_b_id,
        "accountId": "ebay-b",
        "accessToken": "tok-ebay-b",
        "expiresAt": future,
        "connectedAt": 200,
    }
    store["etsy"] = {"accountId": "101", "accessToken": "tok-etsy-a", "expiresAt": future, "connectedAt": 300}
    conn_tokens[etsy_b_id] = {
        "connectionId": etsy_b_id,
        "accountId": "202",
        "accessToken": "tok-etsy-b",
        "expiresAt": future,
        "connectedAt": 400,
    }

    # 1. Connecting explicitly to ebay_b uses ebay_b's per-connection slot, never ebay_a's legacy slot.
    eb_client = asyncio.run(ebay_client.EbayClient.connect(connection_id=ebay_b_id))
    assert eb_client.token == "tok-ebay-b"
    assert eb_client.seller == ("ebay-b", "200")
    assert eb_client.connection_id == ebay_b_id

    # 2. One-time copy for ebay_a copies matching legacy slot into conn_tokens[ebay_a_id]; never copies across accounts.
    assert ebay_a_id not in conn_tokens
    eb_client_a = asyncio.run(ebay_client.EbayClient.connect(connection_id=ebay_a_id))
    assert eb_client_a.token == "tok-ebay-a"
    assert conn_tokens[ebay_a_id]["accessToken"] == "tok-ebay-a"

    # 3. Connecting explicitly to etsy_b uses etsy_b's per-connection slot.
    et_client = asyncio.run(etsy_workspace.EtsyClient.connect(connection_id=etsy_b_id))
    assert et_client.shop_id == "202"
    assert et_client.connection_id == etsy_b_id
    assert etsy_listings.connected_shop_id(connection_id=etsy_b_id) == "202"

    # 4. Changing connected_at on the connection row invalidates assert_identity with 409.
    with SessionLocal() as db:
        row = db.get(MarketplaceConnection, ebay_b_id)
        assert row is not None
        row.connected_at = ebay_b_connected_at + timedelta(seconds=30)
        row_et = db.get(MarketplaceConnection, etsy_b_id)
        assert row_et is not None
        row_et.connected_at = etsy_b_connected_at + timedelta(seconds=30)
        db.commit()

    with pytest.raises(ebay_client.EbayFailure):
        ebay_client.assert_identity(
            eb_client.seller, connection_id=ebay_b_id, expected_connected_at=ebay_b_connected_at,
        )
    with pytest.raises(etsy_workspace.EtsyFailure):
        et_client.assert_current()


def test_connection_slot_never_mirrors_another_accounts_legacy_credentials(isolated_accounts):
    store, conn_tokens = isolated_accounts
    now = datetime.now(UTC).replace(tzinfo=None)
    with SessionLocal() as db:
        conn = MarketplaceConnection(
            marketplace="ebay", account_id="seller-a", label="Shop A", status="active", connected_at=now,
        )
        db.add(conn)
        db.commit()
        conn_id = conn.id

    store["ebay"] = {"accountId": "seller-b", "accessToken": "tok-b", "connectedAt": 10}
    with SessionLocal() as db:
        row = db.get(MarketplaceConnection, conn_id)
        assert row is not None
        assert marketplace_connections.load_connection_tokens(row) == {}
    assert conn_id not in conn_tokens


