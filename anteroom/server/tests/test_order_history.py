import asyncio
import json
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.marketplace_sale_check import MarketplaceSaleCheck
from anteroom.services import order_history, user_settings
from anteroom.services.order_history import (
    MAX_ORDERS,
    HistoryError,
    Line,
    Order,
    line_amounts,
    parse_orders,
)


def test_oversized_read_is_rejected_before_cleanup_can_run():
    with pytest.raises(HistoryError, match="too many orders"):
        parse_orders("depop", {"orders": [{}] * (MAX_ORDERS + 1)})


@pytest.mark.parametrize(("region", "currency", "accepted"), [
    ("CA", "CAD", True), ("CA", "USD", False), ("CA", "GBP", False),
    (None, "USD", True), (None, "CAD", False),
])
def test_poshmark_history_validates_and_preserves_site_currency(region, currency, accepted):
    raw = {"orders": [{
        "order_id": "receipt", "status": "paid", "currency": currency,
        "totals": {"item_revenue": "25.00"},
        "lines": [{"line_id": "line-1", "listing_id": "a" * 24}],
    }]}
    if accepted:
        [order] = parse_orders("poshmark", raw, seller_region=region)
        assert order.currency == currency
        assert order.totals["item_revenue"] == Decimal("25.00")
    else:
        with pytest.raises(HistoryError, match="unreadable order"):
            parse_orders("poshmark", raw, seller_region=region)


def test_bundle_amounts_preserve_totals_to_the_cent():
    order = Order("123", "paid", False, datetime(2026, 11, 1), "USD",
                  {field: Decimal("1.00") for field in
                   ("item_revenue", "shipping_credit", "refunds", "fees", "shipping_cost")},
                  tuple(Line(str(i), str(i), (), Decimal("1"), None) for i in range(3)))
    amounts = line_amounts(order)
    for field in order.totals:
        assert sum(row[field] for row in amounts) == Decimal("1.00")
        assert all(row[field].as_tuple().exponent == -2 for row in amounts)


@pytest.fixture
def history_db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    settings = {}
    monkeypatch.setattr(user_settings, "read_settings", lambda: settings.copy())
    monkeypatch.setattr(user_settings, "update_settings", lambda mutate: mutate(settings))
    monkeypatch.setattr(order_history, "bridge_can_read", lambda: True)
    with factory() as db:
        db.add(Conversation(id="coat", title="Coat", notes=json.dumps({
            "vendooListingUrls": {"depop": "https://www.depop.com/products/shop-coat-136d/"},
        })))
        db.commit()
    yield factory
    engine.dispose()


def placeholder(db):
    sale = MarketplaceSale(marketplace="depop", order_id="shop-coat-136d", line_id="shop-coat-136d",
                           listing_id="shop-coat-136d", conversation_id="coat")
    db.add(sale)
    db.commit()
    return sale.id


@pytest.mark.parametrize("code,expected", [
    ("signed_out", "Sign in"), ("challenge", "browser check"),
    ("rate_limited", "limiting"), ("network", "did not answer"),
    ("schema_drift", "can't read"), ("rejected", "refused"),
])
def test_history_failure_explains_action_and_preserves_records(history_db, monkeypatch, code, expected):
    with history_db() as db:
        sale_id = placeholder(db)
    monkeypatch.setattr("anteroom.services.browser_bridge.request", AsyncMock(return_value={"ok": False, "error": code}))
    result = asyncio.run(order_history.sync("depop", session_factory=history_db))
    assert result["ok"] is False
    assert expected in result["error"]
    with history_db() as db:
        assert db.get(MarketplaceSale, sale_id) is not None


@pytest.mark.parametrize("partial", [{"more": True}, {"unreadable": 1}])
def test_partial_history_preserves_old_listing_reports(history_db, monkeypatch, partial):
    with history_db() as db:
        sale_id = placeholder(db)
    monkeypatch.setattr("anteroom.services.browser_bridge.request", AsyncMock(return_value={
        "ok": True, "orders": [], **partial,
    }))
    result = asyncio.run(order_history.sync("depop", session_factory=history_db))
    assert result["ok"] is True
    with history_db() as db:
        assert db.get(MarketplaceSale, sale_id) is not None


def test_history_freezes_vendoo_sale_before_clearing_listing_reports(history_db, monkeypatch):
    with history_db() as db:
        placeholder(db)
        conv = db.get(Conversation, "coat")
        notes = json.loads(conv.notes)
        notes.update(vendooStatus="sold", vendooSale={"marketplace": "depop", "price": 20, "fees": 2})
        conv.notes = json.dumps(notes)
        db.commit()
    monkeypatch.setattr("anteroom.services.browser_bridge.request", AsyncMock(return_value={"ok": True, "orders": []}))
    assert asyncio.run(order_history.sync("depop", session_factory=history_db))["ok"] is True
    with history_db() as db:
        sale = db.query(MarketplaceSale).one()
        assert sale.source == "vendoo"
        assert sale.financials["item_revenue"] == "20"
        assert sale.financials["fees"] == "2"


def test_successful_history_read_records_last_sale_check_and_failure_keeps_it(history_db, monkeypatch):
    old = datetime(2026, 11, 1, 12, 0)
    with history_db() as db:
        db.add(MarketplaceSaleCheck(marketplace="depop", last_success_at=old, updated_at=old))
        db.commit()
    monkeypatch.setattr("anteroom.services.browser_bridge.request", AsyncMock(return_value={
        "ok": True, "orders": [],
    }))
    assert asyncio.run(order_history.sync("depop", session_factory=history_db))["ok"] is True
    with history_db() as db:
        row = db.query(MarketplaceSaleCheck).filter_by(marketplace="depop").one()
        assert row.last_success_at > old
        recorded = row.last_success_at
    monkeypatch.setattr("anteroom.services.browser_bridge.request", AsyncMock(return_value={
        "ok": False, "error": "network",
    }))
    assert asyncio.run(order_history.sync("depop", session_factory=history_db))["ok"] is False
    with history_db() as db:
        assert db.query(MarketplaceSaleCheck).filter_by(marketplace="depop").one().last_success_at == recorded
    monkeypatch.setattr("anteroom.services.browser_bridge.request", AsyncMock(return_value={
        "ok": True, "orders": [], "unreadable": 1,
    }))
    assert asyncio.run(order_history.sync("depop", session_factory=history_db))["ok"] is True
    with history_db() as db:
        assert db.query(MarketplaceSaleCheck).filter_by(marketplace="depop").one().last_success_at == recorded


def test_new_order_replaces_only_one_manual_sale_and_keeps_its_date(history_db):
    with history_db() as db:
        for index in (1, 2):
            db.add(MarketplaceSale(marketplace="depop", order_id=f"manual-{index}", line_id="1",
                                   conversation_id="coat", source="seller", sold_at=datetime(2026, 10, index),
                                   financials={"source": "seller", "sold_on": f"2026-10-0{index}", "item_cost": "5"}))
        db.commit()
        order = Order("receipt", "paid", False, datetime(2026, 10, 2, 12), "USD",
                      dict.fromkeys(order_history.TOTALS), (Line("line", "shop-coat-136d", (), None, None),))
        result = order_history.save_orders(db, "depop", [order], datetime(2026, 11, 1))
        assert result["replaced"] == 1
        assert db.query(MarketplaceSale).count() == 2
        assert db.query(MarketplaceSale).filter_by(order_id="manual-1").one()
        sale = db.query(MarketplaceSale).filter_by(order_id="receipt").one()
        assert sale.financials["sold_on"] == "2026-10-02"
        assert sale.sold_at == datetime(2026, 10, 2)
        repeated = order_history.save_orders(db, "depop", [order], datetime(2026, 11, 1))
        assert repeated["recorded"] == repeated["replaced"] == 0
        assert db.query(MarketplaceSale).count() == 2


def test_order_replaces_a_listing_report_without_losing_corrected_amounts(history_db):
    with history_db() as db:
        sale_id = placeholder(db)
        old = db.get(MarketplaceSale, sale_id)
        old.financials = {"source": "seller", "item_revenue": "23.50", "fees": "2.75"}
        db.commit()
        order = Order("receipt", "paid", False, datetime(2026, 10, 2), "USD",
                      dict.fromkeys(order_history.TOTALS), (Line("line", "shop-coat-136d", (), None, None),))
        result = order_history.save_orders(db, "depop", [order], datetime(2026, 11, 1))
        assert result["replaced"] == 1
        sale = db.query(MarketplaceSale).one()
        assert sale.order_id == "receipt"
        assert sale.financials["item_revenue"] == "23.50"
        assert sale.financials["fees"] == "2.75"


def test_settled_poshmark_orders_recheck_only_legacy_overstated_fees(history_db):
    with history_db() as db:
        rows = [
            # Legacy doubled single-item orders (<$15 and >=$15): must be re-read.
            MarketplaceSale(
                marketplace="poshmark", order_id="doubled-small", line_id="l1", listing_id="a" * 24,
                source="marketplace", order_status="paid",
                financials={"currency": "USD", "item_revenue": "10.00", "fees": "5.90", "order_final": True, "source": "marketplace"},
            ),
            MarketplaceSale(
                marketplace="poshmark", order_id="doubled-large", line_id="l2", listing_id="b" * 24,
                source="marketplace", order_status="paid",
                financials={"currency": "USD", "item_revenue": "18.00", "fees": "7.20", "order_final": True, "source": "marketplace"},
            ),
            # Normal single-item USD and CAD orders: stay settled.
            MarketplaceSale(
                marketplace="poshmark", order_id="normal-usd", line_id="l3", listing_id="c" * 24,
                source="marketplace", order_status="paid",
                financials={"currency": "USD", "item_revenue": "10.00", "fees": "2.95", "order_final": True, "source": "marketplace"},
            ),
            MarketplaceSale(
                marketplace="poshmark", order_id="normal-cad", line_id="l4", listing_id="d" * 24,
                source="marketplace", order_status="paid",
                financials={"currency": "CAD", "item_revenue": "15.00", "fees": "3.95", "order_final": True, "source": "marketplace"},
            ),
            # Normal 2-item bundle ($28 total, $5.60 total fees): stays settled.
            MarketplaceSale(
                marketplace="poshmark", order_id="normal-bundle", line_id="b1", listing_id="e" * 24,
                source="marketplace", order_status="paid",
                financials={"currency": "USD", "item_revenue": "12.00", "fees": "2.40", "order_final": True, "source": "marketplace"},
            ),
            MarketplaceSale(
                marketplace="poshmark", order_id="normal-bundle", line_id="b2", listing_id="f" * 24,
                source="marketplace", order_status="paid",
                financials={"currency": "USD", "item_revenue": "16.00", "fees": "3.20", "order_final": True, "source": "marketplace"},
            ),
            # Seller-edited row with high fees: never re-read or overwritten.
            MarketplaceSale(
                marketplace="poshmark", order_id="seller-edited", line_id="l5", listing_id="1" * 24,
                source="marketplace", order_status="paid",
                financials={"currency": "USD", "item_revenue": "10.00", "fees": "5.90", "order_final": True, "source": "seller"},
            ),
            # Already verified by fixed parser (v2): stays settled even if fee > 20%.
            MarketplaceSale(
                marketplace="poshmark", order_id="verified-v2", line_id="l6", listing_id="2" * 24,
                source="marketplace", order_status="paid",
                financials={
                    "currency": "USD", "item_revenue": "10.00", "fees": "5.90",
                    "order_final": True, "source": "marketplace", "fee_parser_version": 2,
                },
            ),
        ]
        db.add_all(rows)
        db.commit()
        settled = set(order_history.settled_orders(db, "poshmark"))
        assert "doubled-small" not in settled
        assert "doubled-large" not in settled
        assert {"normal-usd", "normal-cad", "normal-bundle", "seller-edited", "verified-v2"} <= settled


def test_poshmark_sync_refreshes_doubled_fees_once_and_skips_old_desktop_bridge(history_db, monkeypatch):
    order_id = "1234567890abcdef12345678"
    with history_db() as db:
        db.add(MarketplaceSale(
            marketplace="poshmark", order_id=order_id, line_id="l1", listing_id="a" * 24,
            source="marketplace", order_status="paid",
            financials={"currency": "USD", "item_revenue": "10.00", "fees": "5.90", "shipping_cost": "0.00",
                        "order_final": True, "source": "marketplace"},
        ))
        db.commit()

    # Old desktop Bridge (< 0.2.111) keeps the order in settled to avoid pointless re-reads.
    monkeypatch.setattr("anteroom.services.extension_connection.current_extension",
                        lambda: type("Ext", (), {"version": "0.2.110"})())
    old_bridge_req = AsyncMock(return_value={"ok": True, "orders": []})
    monkeypatch.setattr("anteroom.services.browser_bridge.request", old_bridge_req)
    assert asyncio.run(order_history.sync("poshmark", session_factory=history_db))["ok"] is True
    assert order_id in old_bridge_req.await_args.args[2]["settled"]

    # Updated Bridge (>= 0.2.111) omits it from settled, receives corrected fee + parser_version=2,
    # saves the corrected fee, and marks it settled for subsequent passes.
    monkeypatch.setattr("anteroom.services.extension_connection.current_extension",
                        lambda: type("Ext", (), {"version": "0.2.111"})())
    fixed_bridge_req = AsyncMock(return_value={
        "ok": True,
        "parser_version": 2,
        "orders": [{
            "order_id": order_id, "status": "paid", "final": True,
            "sold_at": "2026-11-15T00:31:21Z", "currency": "USD",
            "totals": {"item_revenue": "10.00", "shipping_credit": "0.00", "refunds": "0.00",
                       "fees": "2.95", "shipping_cost": "0.00"},
            "lines": [{"line_id": "l1", "listing_id": "a" * 24, "alt_ids": [], "weight": "10.00", "item_revenue": None}],
        }],
    })
    monkeypatch.setattr("anteroom.services.browser_bridge.request", fixed_bridge_req)
    assert asyncio.run(order_history.sync("poshmark", session_factory=history_db))["ok"] is True
    assert order_id not in fixed_bridge_req.await_args.args[2]["settled"]
    with history_db() as db:
        sale = db.query(MarketplaceSale).filter_by(order_id=order_id).one()
        assert sale.financials["fees"] == "2.95"
        assert sale.financials["fee_parser_version"] == 2
        assert order_id in order_history.settled_orders(db, "poshmark")


def _poshmark_reply(order_id: str, fees: str, parser_version: int | None) -> dict:
    reply: dict = {
        "ok": True,
        "orders": [{
            "order_id": order_id, "status": "paid", "final": True,
            "sold_at": "2026-11-15T00:31:21Z", "currency": "USD",
            "totals": {"item_revenue": "10.00", "shipping_credit": "0.00", "refunds": "0.00",
                       "fees": fees, "shipping_cost": "0.00"},
            "lines": [{"line_id": "l1", "listing_id": "a" * 24, "alt_ids": [], "weight": "10.00", "item_revenue": None}],
        }],
    }
    if parser_version is not None:
        reply["parser_version"] = parser_version
    return reply


def test_hosted_relay_to_old_bridge_rereads_doubled_order_once_until_a_fixed_bridge_answers(history_db, monkeypatch):
    order_id = "1234567890abcdef12345678"
    with history_db() as db:
        db.add(MarketplaceSale(
            marketplace="poshmark", order_id=order_id, line_id="l1", listing_id="a" * 24,
            source="marketplace", order_status="paid",
            financials={"currency": "USD", "item_revenue": "10.00", "fees": "5.90", "shipping_cost": "0.00",
                        "order_final": True, "source": "marketplace"},
        ))
        db.commit()
    monkeypatch.setattr("anteroom.services.service_context.current", lambda: type("Ctx", (), {"seller_id": "seller", "acting_user_id": "seller"})())
    monkeypatch.setattr("anteroom.services.seller_region.seller_region", lambda: type("Region", (), {"country": "US"})())
    monkeypatch.setattr("anteroom.services.vendoo_sales_archive.ensure_archived", lambda _db: None)
    relay = type("Relay", (), {})()
    monkeypatch.setattr("anteroom.services.hosted_browser_relay.relay_for", lambda _seller: relay)

    # The seller's Chrome runs an older Bridge: the doubled order is re-read once,
    # then stays settled instead of being fetched again on every scheduled sync.
    relay.read = AsyncMock(return_value=_poshmark_reply(order_id, "5.90", None))
    assert asyncio.run(order_history.sync("poshmark", session_factory=history_db))["ok"] is True
    assert order_id not in relay.read.await_args.args[1]["settled"]
    assert asyncio.run(order_history.sync("poshmark", session_factory=history_db))["ok"] is True
    assert order_id in relay.read.await_args.args[1]["settled"]

    # Chrome updates: its first read clears the legacy stamp, the next re-reads and fixes the fee.
    relay.read = AsyncMock(return_value={"ok": True, "parser_version": 2, "orders": []})
    assert asyncio.run(order_history.sync("poshmark", session_factory=history_db))["ok"] is True
    assert order_id in relay.read.await_args.args[1]["settled"]
    relay.read = AsyncMock(return_value=_poshmark_reply(order_id, "2.95", 2))
    assert asyncio.run(order_history.sync("poshmark", session_factory=history_db))["ok"] is True
    assert order_id not in relay.read.await_args.args[1]["settled"]
    with history_db() as db:
        sale = db.query(MarketplaceSale).filter_by(order_id=order_id).one()
        assert sale.financials["fees"] == "2.95"
        assert sale.financials["fee_parser_version"] == 2
        assert order_id in order_history.settled_orders(db, "poshmark")


def test_older_parser_amounts_replace_a_verified_poshmark_stamp(history_db):
    order_id = "1234567890abcdef12345678"
    [order] = parse_orders("poshmark", {"orders": _poshmark_reply(order_id, "5.90", None)["orders"]})
    with history_db() as db:
        db.add(MarketplaceSale(
            marketplace="poshmark", order_id=order_id, line_id="l1", listing_id="a" * 24,
            source="marketplace", order_status="paid",
            financials={"currency": "USD", "item_revenue": "10.00", "fees": "2.95",
                        "order_final": False, "source": "marketplace", "fee_parser_version": 2},
        ))
        db.commit()
        order_history.save_orders(db, "poshmark", [order], datetime(2026, 11, 20))
        sale = db.query(MarketplaceSale).filter_by(order_id=order_id).one()
        assert sale.financials["fees"] == "5.90"
        assert sale.financials["fee_parser_version"] == 1
        assert order_history.release_legacy_poshmark_reads(db) == 1
        assert order_id not in order_history.settled_orders(db, "poshmark")


def test_partial_order_history_pass_keeps_listing_only_reports(history_db, monkeypatch):
    with history_db() as db:
        db.add(MarketplaceSale(
            marketplace="depop", order_id="shop-jacket-1", line_id="shop-jacket-1", listing_id="shop-jacket-1",
            source="marketplace", order_status="paid",
        ))
        db.commit()

    monkeypatch.setattr(
        "anteroom.services.service_context.current",
        lambda: type("Ctx", (), {"seller_id": "seller", "acting_user_id": "seller"})(),
    )
    monkeypatch.setattr("anteroom.services.vendoo_sales_archive.ensure_archived", lambda _db: None)
    monkeypatch.setattr("anteroom.services.cloud_sessions.has_active_session", lambda _m: False)
    monkeypatch.setattr(order_history, "bridge_can_read", lambda _m=None: True)
    relay = type("Relay", (), {})()
    monkeypatch.setattr("anteroom.services.hosted_browser_relay.relay_for", lambda _seller: relay)

    # An incremental (partial) pass stops early with more=False, unreadable=0: must keep listing-only reports.
    relay.read = AsyncMock(return_value={"ok": True, "orders": [], "more": False, "unreadable": 0, "partial": True})
    res = asyncio.run(order_history.sync("depop", session_factory=history_db))
    assert res["ok"] is True
    assert "cleared" not in res
    with history_db() as db:
        assert db.query(MarketplaceSale).filter_by(marketplace="depop", listing_id="shop-jacket-1").count() == 1

    # A full pass (partial=False) with more=False and unreadable=0 clears the stale listing-only report.
    relay.read = AsyncMock(return_value={"ok": True, "orders": [], "more": False, "unreadable": 0, "partial": False})
    res = asyncio.run(order_history.sync("depop", session_factory=history_db))
    assert res["ok"] is True
    assert res["cleared"] == 1
    with history_db() as db:
        assert db.query(MarketplaceSale).filter_by(marketplace="depop", listing_id="shop-jacket-1").count() == 0


def test_save_orders_batches_listing_lookup_queries_for_5_vs_25_new_lines():
    from sqlalchemy import event

    select_counts = {}
    for n in (5, 25):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine)
        orders = [
            Order(
                order_id=f"ord-{i}",
                status="paid",
                final=True,
                sold_at=datetime(2026, 11, 1),
                currency="USD",
                totals={
                    "item_revenue": Decimal("20.00"),
                    "shipping_credit": None,
                    "refunds": None,
                    "fees": Decimal("2.00"),
                    "shipping_cost": None,
                },
                lines=(Line(f"line-{i}", f"shop-item-{i}", (), Decimal("20.00"), Decimal("20.00")),),
            )
            for i in range(n)
        ]
        selects: list[str] = []

        def listener(_conn, _cursor, statement, _parameters, _context, _executemany, sink=selects):
            if statement.lstrip().upper().startswith("SELECT"):
                sink.append(statement)

        with Session() as db:
            event.listen(engine, "before_cursor_execute", listener)
            try:
                res = order_history.save_orders(db, "depop", orders, datetime(2026, 11, 2))
            finally:
                event.remove(engine, "before_cursor_execute", listener)
        assert res["recorded"] == n
        select_counts[n] = len(selects)
        engine.dispose()

    assert select_counts[5] == select_counts[25]
    assert select_counts[25] <= 6
