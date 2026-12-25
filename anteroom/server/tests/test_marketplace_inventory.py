import asyncio
from unittest.mock import AsyncMock

import pytest

import test_ebay_import
import test_etsy_import

from anteroom.services import listing_persistence
from anteroom.models.listing import ListingRevision
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ListingRepo
from anteroom.services import marketplace_inventory

ITEM_ID = test_ebay_import.ITEM_ID
ebay_imported = test_ebay_import.imported
etsy_imported = test_etsy_import.imported


def import_item(fixture, marketplace):
    identifier = ITEM_ID if marketplace == "ebay" else "555"
    response = fixture.client.post(f"/api/{marketplace}/import", json={"listing_id": identifier})
    assert response.status_code == 200, response.text
    return response.json()["conversation_id"]


def read_listings(fixture, conv_id):
    """Read each linked eBay and Etsy listing, as Anteroom does after a sale."""
    from anteroom.services.marketplace_delist import listings

    outcome = {}
    for marketplace, entry in listings(fixture.db, conv_id).items():
        if marketplace not in {"ebay", "etsy"} or not entry.get("listing_id"):
            continue
        try:
            inventory = asyncio.run(marketplace_inventory.observe(
                conv_id, marketplace, entry["listing_id"], session_factory=lambda: fixture.db))
        except Exception as exc:  # noqa: BLE001 - the test reads the failure
            outcome[marketplace] = {"ok": False, "error": str(exc)}
        else:
            outcome[marketplace] = {"ok": True, "inventory": inventory}
    return outcome


def test_etsy_read_reports_exact_remote_differences_without_overwriting_edits(etsy_imported):
    fixture = etsy_imported
    conv_id = import_item(fixture, "etsy")
    listing_persistence.save_revision(fixture.db, conv_id, {"title": "My coat", "price": 99, "quantity": 8}, "user")
    outcome = read_listings(fixture, conv_id)["etsy"]
    assert outcome["ok"] is True
    assert outcome["inventory"]["state"] == "active"
    assert outcome["inventory"]["price"] == 45.5
    assert outcome["inventory"]["quantity"] == 3
    assert outcome["inventory"]["differences"] == [
        {"field": "price", "local": 99, "remote": 45.5}, {"field": "quantity", "local": 8, "remote": 3}]
    assert fixture.db.query(ListingRevision).count() == 2
    assert ListingRepo(fixture.db).get_revisions(conv_id)[0].listing_json["price"] == 99
    assert fixture.db.query(MarketplaceSale).count() == 0
    assert len(fixture.remote.downloads) == 2


def test_ebay_read_subtracts_sold_quantity_and_retains_local_revision(ebay_imported, monkeypatch):
    fixture = ebay_imported
    monkeypatch.setattr(marketplace_inventory, "assert_identity", lambda _: None)
    conv_id = import_item(fixture, "ebay")
    outcome = read_listings(fixture, conv_id)["ebay"]
    assert outcome["ok"] and outcome["inventory"]["quantity"] == 3
    assert outcome["inventory"]["differences"] == []
    assert fixture.db.query(ListingRevision).count() == 1
    assert len(fixture.downloads) == 2


@pytest.mark.parametrize("state", ["inactive", "sold_out", "expired", "removed", "draft"])
def test_inactive_etsy_status_is_observed_without_inventing_a_sale(etsy_imported, state):
    conv_id = import_item(etsy_imported, "etsy")
    etsy_imported.remote.item["state"] = state
    etsy_imported.remote.calls.clear()
    outcome = read_listings(etsy_imported, conv_id)["etsy"]
    assert outcome["ok"] and outcome["inventory"]["state"] == state
    assert outcome["inventory"]["quantity"] is None
    assert etsy_imported.db.query(MarketplaceSale).count() == 0
    assert etsy_imported.remote.calls == [("listings/555", {"includes": "Images"})]
    assert MarketplaceListingRepo(etsy_imported.db).get(conv_id, "etsy")["state"] == "published"


@pytest.mark.parametrize("state", ["Ended", "Completed"])
def test_ended_ebay_is_observed_without_a_sale_or_delist(ebay_imported, monkeypatch, state):
    monkeypatch.setattr(marketplace_inventory, "assert_identity", lambda _: None)
    conv_id = import_item(ebay_imported, "ebay")
    ebay_imported.remote.item.find("SellingStatus/ListingStatus").text = state
    outcome = read_listings(ebay_imported, conv_id)["ebay"]
    assert outcome["ok"] and outcome["inventory"]["state"] == state.lower()
    assert outcome["inventory"]["quantity"] is None
    assert ebay_imported.db.query(MarketplaceSale).count() == 0


@pytest.mark.parametrize("key,value", [("shop_id", 99), ("listing_id", 556), ("state", "unexpected")])
def test_etsy_unowned_or_unreliable_read_is_not_a_success(etsy_imported, key, value):
    conv_id = import_item(etsy_imported, "etsy")
    etsy_imported.remote.item[key] = value
    outcome = read_listings(etsy_imported, conv_id)["etsy"]
    assert not outcome["ok"] and outcome["error"]
    assert "inventory" not in outcome


def test_changed_ebay_owner_is_rejected(ebay_imported, monkeypatch):
    monkeypatch.setattr(marketplace_inventory, "assert_identity", lambda _: None)
    conv_id = import_item(ebay_imported, "ebay")
    ebay_imported.remote.item.find("Seller/UserID").text = "someone-else"
    outcome = read_listings(ebay_imported, conv_id)["ebay"]
    assert not outcome["ok"] and "connected eBay seller" in outcome["error"]


def test_account_change_during_etsy_read_discards_the_observation(etsy_imported):
    conv_id = import_item(etsy_imported, "etsy")
    etsy_imported.remote.after_read = lambda: etsy_imported.remote.accounts["etsy"].update(connectedAt=2)
    outcome = read_listings(etsy_imported, conv_id)["etsy"]
    assert not outcome["ok"] and "connection changed" in outcome["error"]


@pytest.mark.parametrize("mutation", ["variations", "currency", "multiple-offerings"])
def test_unreliable_etsy_inventory_keeps_status_with_an_explicit_warning(etsy_imported, mutation):
    conv_id = import_item(etsy_imported, "etsy")
    if mutation == "variations":
        etsy_imported.remote.item["has_variations"] = True
    elif mutation == "currency":
        etsy_imported.remote.offering["price"]["currency_code"] = "EUR"
    else:
        etsy_imported.remote.product["offerings"].append(dict(etsy_imported.remote.offering))
    outcome = read_listings(etsy_imported, conv_id)["etsy"]
    assert outcome["ok"] and outcome["inventory"]["state"] == "active"
    assert outcome["inventory"]["price"] is None and outcome["inventory"]["quantity"] is None
    assert outcome["inventory"]["warning"]


def test_replaced_link_during_a_read_discards_stale_values(etsy_imported):
    conv_id = import_item(etsy_imported, "etsy")
    etsy_imported.remote.after_read = lambda: MarketplaceListingRepo(etsy_imported.db).save(
        conv_id, "etsy", {"listing_url": "https://www.etsy.com/listing/556"})
    outcome = read_listings(etsy_imported, conv_id)["etsy"]
    assert not outcome["ok"] and "link or status changed" in outcome["error"]


def test_a_sale_of_a_multi_unit_item_reads_its_stock_once(etsy_imported):
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services.sale_inventory import stock_after_sale

    conv_id = import_item(etsy_imported, "etsy")
    sale = MarketplaceSale(marketplace="etsy", listing_id="555", order_id="order", line_id="line", quantity=1, conversation_id=conv_id)
    etsy_imported.db.add(sale)
    etsy_imported.db.commit()
    sale_id = sale.id
    etsy_imported.remote.calls.clear()
    asyncio.run(marketplace_inventory.read_after_sales([sale_id], session_factory=lambda: etsy_imported.db))
    assert stock_after_sale(etsy_imported.db, conv_id, "etsy", "555") == {"status": "remaining", "remaining": 3}
    calls = list(etsy_imported.remote.calls)
    # Already known: no second read.
    asyncio.run(marketplace_inventory.read_after_sales([sale_id], session_factory=lambda: etsy_imported.db))
    assert etsy_imported.remote.calls == calls


def test_a_one_of_a_kind_sale_is_not_read(etsy_imported):
    from anteroom.models.marketplace_sale import MarketplaceSale

    etsy_imported.remote.offering["quantity"] = 1
    conv_id = import_item(etsy_imported, "etsy")
    sale = MarketplaceSale(marketplace="etsy", listing_id="555", order_id="order", line_id="line", quantity=1, conversation_id=conv_id)
    etsy_imported.db.add(sale)
    etsy_imported.db.commit()
    etsy_imported.remote.calls.clear()
    asyncio.run(marketplace_inventory.read_after_sales([sale.id], session_factory=lambda: etsy_imported.db))
    assert etsy_imported.remote.calls == []


def test_a_failed_read_after_a_sale_leaves_stock_unknown(etsy_imported, monkeypatch):
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services.sale_inventory import stock_after_sale

    conv_id = import_item(etsy_imported, "etsy")
    sale = MarketplaceSale(marketplace="etsy", listing_id="555", order_id="order", line_id="line", quantity=1, conversation_id=conv_id)
    etsy_imported.db.add(sale)
    etsy_imported.db.commit()
    monkeypatch.setattr(marketplace_inventory, "_etsy", AsyncMock(side_effect=RuntimeError("fixture-token private response")))
    asyncio.run(marketplace_inventory.read_after_sales([sale.id], session_factory=lambda: etsy_imported.db))
    assert stock_after_sale(etsy_imported.db, conv_id, "etsy", "555")["status"] == "unknown"


def test_a_sale_reads_stock_before_deciding_to_delist_elsewhere(monkeypatch):
    from anteroom.services import marketplace_accounts

    order = []
    monkeypatch.setattr(marketplace_inventory, "read_after_sales", AsyncMock(side_effect=lambda *a, **k: order.append("read")))
    monkeypatch.setattr(marketplace_accounts, "autodelist_for_sales", AsyncMock(side_effect=lambda *a, **k: order.append("delist") or {}))
    monkeypatch.setattr(marketplace_accounts, "_notify_sales", lambda *a: None)
    asyncio.run(marketplace_accounts.announce_sales(["sale"], session_factory=lambda: None))
    assert order == ["read", "delist"]


def test_stock_read_after_a_sale_holds_no_transaction_during_the_remote_read(etsy_imported):
    """Hosted Postgres ends a connection idle in a transaction after 30 s; the read can take longer."""
    from anteroom.models.marketplace_sale import MarketplaceSale

    conv_id = import_item(etsy_imported, "etsy")
    sale = MarketplaceSale(marketplace="etsy", listing_id="555", order_id="order", line_id="line", quantity=1, conversation_id=conv_id)
    etsy_imported.db.add(sale)
    etsy_imported.db.commit()
    sale_id = sale.id
    during_read = []
    etsy_imported.remote.after_read = lambda: during_read.append(etsy_imported.db.in_transaction())
    asyncio.run(marketplace_inventory.read_after_sales([sale_id], session_factory=lambda: etsy_imported.db))
    assert during_read and not any(during_read)


def test_stock_read_after_a_sale_keeps_database_steps_off_the_event_loop(etsy_imported):
    """On the Mac this runs on the server loop after a sale; a query there waiting on SQLite's write lock froze every request."""
    import threading

    from sqlalchemy import event

    conv_id = import_item(etsy_imported, "etsy")
    sale = MarketplaceSale(marketplace="etsy", listing_id="555", order_id="order", line_id="line", quantity=1,
                           conversation_id=conv_id)
    etsy_imported.db.add(sale)
    etsy_imported.db.commit()
    sale_id = sale.id
    engine = etsy_imported.db.get_bind()
    on_loop = []

    async def run():
        loop_thread = threading.get_ident()

        def note(*_args, **_kwargs):
            on_loop.append(threading.get_ident() == loop_thread)

        event.listen(engine, "before_cursor_execute", note)
        try:
            await marketplace_inventory.read_after_sales([sale_id], session_factory=lambda: etsy_imported.db)
        finally:
            event.remove(engine, "before_cursor_execute", note)

    asyncio.run(run())
    assert on_loop, "expected database statements"
    assert not any(on_loop), f"{sum(on_loop)} of {len(on_loop)} statements ran on the event loop thread"


def test_unknown_stock_batches_queries_in_constant_count(monkeypatch):
    """_unknown_stock runs O(1) SQL queries regardless of batch size and keeps sorted target order."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from anteroom.database import Base
    from anteroom.models.conversation import Conversation
    from anteroom.services import sale_inventory

    def count_queries(n: int) -> tuple[int, list[tuple[str, str, str]]]:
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
                    {"state": "published", "listing_id": f"ebay-{i:02d}",
                     "listing_url": f"https://www.ebay.com/itm/ebay-{i:02d}", "revision_id": rev_id},
                )
                sale = MarketplaceSale(
                    marketplace="ebay", listing_id=f"ebay-{i:02d}", order_id=f"ord-{i}", line_id=f"line-{i}",
                    quantity=1, order_status="paid", conversation_id=conv.id,
                )
                db.add(sale)
                db.flush()
                sale_ids.append(sale.id)
            db.commit()

        queries: list[str] = []
        event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
        result = marketplace_inventory._unknown_stock(Session, sale_ids)
        return len(queries), result

    q5, targets5 = count_queries(5)
    q25, targets25 = count_queries(25)
    assert len(targets5) == 5 and targets5 == sorted(targets5)
    assert len(targets25) == 25 and targets25 == sorted(targets25)
    assert q25 == q5, f"expected O(1) SQL queries (5 sales={q5}, 25 sales={q25})"

    # Short-circuit when no paid eBay/Etsy targets qualify (no stocks_after_sales call).
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        conv = Conversation(title="Skipped", status="listed")
        db.add(conv)
        db.flush()
        s_cancelled = MarketplaceSale(
            marketplace="ebay", listing_id="e1", order_id="o1", line_id="l1",
            quantity=1, order_status="cancelled", conversation_id=conv.id,
        )
        s_unlinked = MarketplaceSale(
            marketplace="etsy", listing_id="e2", order_id="o2", line_id="l2",
            quantity=1, order_status="paid", conversation_id=None,
        )
        s_posh = MarketplaceSale(
            marketplace="poshmark", listing_id="p1", order_id="o3", line_id="l3",
            quantity=1, order_status="paid", conversation_id=conv.id,
        )
        db.add_all([s_cancelled, s_unlinked, s_posh])
        db.commit()
        skipped_ids = [s_cancelled.id, s_unlinked.id, s_posh.id]

    called = False

    def fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("stocks_after_sales should not be called when targets is empty")

    monkeypatch.setattr(sale_inventory, "stocks_after_sales", fail_if_called)
    assert marketplace_inventory._unknown_stock(Session, skipped_ids) == []
    assert not called
