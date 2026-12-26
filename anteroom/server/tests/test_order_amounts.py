"""eBay and Etsy sales record their amounts from the marketplace's own order records."""
import asyncio
import copy
from contextlib import nullcontext
from datetime import datetime
from decimal import Decimal

import pytest
from test_order_recovery import dates, ebay_recovery, receipt, recovery  # noqa: F401 - fixtures
from test_order_recovery import ebay_imported, etsy_imported  # noqa: F401 - fixtures

from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import marketplace_accounts, order_amounts
from anteroom.services.sales_ledger import order_basis
from anteroom.services.sales_records import missing_fields, records

ORDER = "12-12345-12345"


@pytest.fixture(autouse=True)
def fresh_checks():
    order_amounts._checked.clear()
    yield
    order_amounts._checked.clear()


def usd(value):
    return {"value": value, "currency": "USD"}


def etsy_money(cents):
    return {"amount": cents, "divisor": 100, "currency_code": "USD"}


@pytest.fixture
def ebay_money_order(ebay_recovery):  # noqa: F811
    fixture = ebay_recovery
    fixture.order_detail.update({
        "pricingSummary": {"priceSubtotal": usd("40.00"), "priceDiscount": usd("-4.00"), "deliveryCost": usd("6.50")},
        "totalMarketplaceFee": usd("5.10"),
        "paymentSummary": {"refunds": [{"amount": usd("2.00"), "refundStatus": "REFUNDED"},
                                       {"amount": usd("9.00"), "refundStatus": "PENDING"}]},
        "lineItems": [{"legacyItemId": "123456789012", "lineItemCost": usd("40.00"), "discountedLineItemCost": usd("36.00")}],
    })
    fixture.finance_calls = []
    fixture.labels = [{"transactionId": "sale", "transactionType": "SALE", "orderId": ORDER, "bookingEntry": "CREDIT",
                       "amount": usd("33.40"), "totalFeeAmount": usd("5.10")},
                      {"transactionId": "label", "transactionType": "SHIPPING_LABEL", "orderId": ORDER,
                       "bookingEntry": "DEBIT", "amount": usd("4.85")}]
    original = fixture.remote.request

    async def request(method, path, *, xml=None, call=None, params=None):
        if path == "/sell/finances/v1/transaction":
            assert method == "GET" and params["filter"] == f"orderId:{{{ORDER}}}"
            fixture.finance_calls.append(params)
            return {"transactions": copy.deepcopy(fixture.labels), "total": len(fixture.labels)}
        return await original(method, path, xml=xml, call=call)

    fixture.remote.request = request
    return fixture


def recover_ebay(fixture):
    result = fixture.client.post("/api/marketplace-sales/recover", json={"marketplace": "ebay", "connected_at": "1", **dates()})
    assert result.status_code == 200, result.text
    return result.json()


def test_ebay_sale_records_price_shipping_fees_refunds_and_label(ebay_money_order):
    fixture = ebay_money_order
    recover_ebay(fixture)
    sale = fixture.db.query(MarketplaceSale).one()
    money = sale.financials
    assert (money["item_revenue"], money["shipping_credit"], money["fees"], money["refunds"], money["shipping_cost"]) == \
        ("36.00", "6.50", "5.10", "2.00", "4.85")
    assert money["source"] == "marketplace" and money["currency"] == "USD" and money["order_basis"] == order_basis(sale)
    record = next(row for row in records(fixture.db) if row["id"] == sale.id)
    assert not record["financials_stale"]
    assert set(missing_fields(record)) <= {"cost of goods"}


def test_complete_amounts_are_not_read_again_each_catch_up(ebay_money_order):
    fixture = ebay_money_order
    recover_ebay(fixture)
    revision = fixture.db.query(MarketplaceSale).one().financial_revision
    order_amounts._checked.clear()
    recover_ebay(fixture)
    assert len(fixture.finance_calls) == 1
    assert fixture.db.query(MarketplaceSale).one().financial_revision == revision


def test_amounts_the_seller_entered_are_never_overwritten(ebay_money_order):
    fixture = ebay_money_order
    recover_ebay(fixture)
    sale = fixture.db.query(MarketplaceSale).one()
    entered = {"source": "seller", "currency": "USD", "item_revenue": "50", "fees": "7", "item_cost": "5"}
    sale.financials, sale.financial_revision = entered, 9
    fixture.db.commit()
    order_amounts._checked.clear()
    fixture.order_detail["lastModifiedDate"] = "2026-10-26T12:30:00Z"
    recover_ebay(fixture)
    fixture.db.refresh(sale)
    assert sale.financials == entered and sale.financial_revision == 9


def test_stale_kept_amounts_are_refreshed_keeping_what_the_marketplace_does_not_report(ebay_money_order):
    fixture = ebay_money_order
    fixture.labels = fixture.labels[:1]  # The label was bought elsewhere.
    recover_ebay(fixture)
    sale = fixture.db.query(MarketplaceSale).one()
    sale.financials = {"source": "vendoo", "currency": "USD", "item_revenue": "30", "fees": "3", "shipping_cost": "4.10",
                       "item_cost": "6", "order_basis": "0" * 64}
    fixture.db.commit()
    order_amounts._checked.clear()
    recover_ebay(fixture)
    fixture.db.refresh(sale)
    money = sale.financials
    assert (money["item_revenue"], money["fees"], money["shipping_cost"], money["item_cost"]) == ("36.00", "5.10", "4.10", "6")
    assert money["source"] == "marketplace" and money["order_basis"] == order_basis(sale)


def test_unreadable_fulfillment_amounts_leave_the_sale_recorded_without_them(ebay_recovery):  # noqa: F811
    recover_ebay(ebay_recovery)
    sale = ebay_recovery.db.query(MarketplaceSale).one()
    assert sale.order_status == "paid" and sale.financials is None


def money_receipt(**changes):
    row = receipt()
    row.update({"subtotal": etsy_money(2500), "total_shipping_cost": etsy_money(599), "discount_amt": etsy_money(0),
                "refunds": [{"amount": etsy_money(300)}]})
    row["transactions"][0]["price"] = etsy_money(2500)
    row.update(changes)
    return row


def test_etsy_sale_records_price_buyer_shipping_and_refunds(recovery):  # noqa: F811
    recovery.remote.receipts = [money_receipt()]
    result = recovery.client.post("/api/marketplace-sales/recover", json={"marketplace": "etsy", "connected_at": "1", **dates()})
    assert result.status_code == 200, result.text
    sale = recovery.db.query(MarketplaceSale).one()
    money = sale.financials
    assert (money["item_revenue"], money["shipping_credit"], money["refunds"]) == ("25", "5.99", "3")
    # Etsy does not report its fees or label purchases per order.
    assert money["fees"] is None and money["shipping_cost"] is None and money["source"] == "marketplace"


def test_older_etsy_sales_are_filled_newest_first_and_not_reread(recovery, monkeypatch):  # noqa: F811
    db = recovery.db
    for order_id, day in (("100", 1), ("101", 3)):
        db.add(MarketplaceSale(marketplace="etsy", order_id=order_id, line_id="200", listing_id="555", quantity=1,
                               order_status="paid", sold_at=datetime(2026, 1, day)))
    db.commit()
    reads = []
    original = marketplace_accounts.etsy_api

    async def read(method, path, *, params=None, **kwargs):
        if path.startswith("shops/42/receipts/"):
            assert method == "GET"
            receipt_id = path.rsplit("/", 1)[1]
            reads.append(receipt_id)
            return money_receipt(receipt_id=int(receipt_id))
        return await original(method, path, params=params, **kwargs)

    monkeypatch.setattr(marketplace_accounts, "etsy_api", read)
    assert asyncio.run(order_amounts.backfill("etsy", lambda: nullcontext(db), limit=1)) == 1
    assert reads == ["101"]
    assert asyncio.run(order_amounts.backfill("etsy", lambda: nullcontext(db))) == 1
    assert reads == ["101", "100"]
    assert all(row.financials["item_revenue"] == "25" for row in db.query(MarketplaceSale).all())
    assert asyncio.run(order_amounts.backfill("etsy", lambda: nullcontext(db))) == 0
    assert reads == ["101", "100"]


def test_listing_only_reports_and_cancelled_orders_are_not_filled(recovery):  # noqa: F811
    db = recovery.db
    db.add(MarketplaceSale(marketplace="etsy", order_id="555", line_id="555", listing_id="555", order_status="paid"))
    db.add(MarketplaceSale(marketplace="etsy", order_id="102", line_id="200", listing_id="555", order_status="cancelled"))
    db.commit()
    assert order_amounts._backlog(db, "etsy", 10) == []


def test_ebay_lines_of_one_item_share_the_order_by_price():
    detail = {"pricingSummary": {"priceSubtotal": usd("30.00"), "deliveryCost": usd("5.00"), "deliveryDiscount": usd("-5.00")},
              "totalMarketplaceFee": usd("4.00"), "paymentSummary": {"refunds": []},
              "lineItems": [{"legacyItemId": "1", "lineItemCost": usd("10.00")}, {"legacyItemId": "1", "lineItemCost": usd("20.00")}]}
    money = order_amounts.ebay_money(detail, [("1-a", "1"), ("1-b", "1")], None)
    assert money is not None
    assert money.totals == {"item_revenue": Decimal("30.00"), "shipping_credit": Decimal("0.00"), "refunds": Decimal(0),
                            "fees": Decimal("4.00"), "shipping_cost": None}
    # The two lines cannot be told apart by item ID, so the order is shared evenly.
    assert money.line_revenue == {"1-a": None, "1-b": None}


@pytest.mark.parametrize("detail", [{}, {"pricingSummary": {"priceSubtotal": {"value": "10", "currency": "EUR"}}},
                                    {"pricingSummary": {"priceSubtotal": usd("bad")}}])
def test_unreadable_or_foreign_currency_orders_record_no_amounts(detail):
    assert order_amounts.ebay_money(detail, [("1-a", "1")], None) is None
    assert order_amounts.etsy_money({"subtotal": {"amount": 100, "divisor": 100, "currency_code": "EUR"}}, [("1", "1")]) is None


def test_checked_orders_wait_before_being_read_again(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(order_amounts.time, "monotonic", lambda: clock[0])
    assert order_amounts._due("etsy", "1") is True
    assert order_amounts._due("etsy", "1") is False
    clock[0] += order_amounts.RECHECK_S
    assert order_amounts._due("etsy", "1") is True


def _counted_session_factory(db):
    """Wrap db's engine/sessionmaker to count session checkouts, active sessions, SELECTs, and commits."""
    from contextlib import contextmanager

    from sqlalchemy import event
    from sqlalchemy.orm import Session, sessionmaker

    engine = db.get_bind()
    maker = sessionmaker(bind=engine)
    stats = {"sessions": 0, "active": 0, "selects": 0, "commits": 0}

    def before_exec(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            stats["selects"] += 1

    def after_commit(_session):
        stats["commits"] += 1

    event.listen(engine, "before_cursor_execute", before_exec)
    event.listen(Session, "after_commit", after_commit)

    @contextmanager
    def factory():
        stats["sessions"] += 1
        stats["active"] += 1
        session = maker()
        try:
            yield session
        finally:
            session.close()
            stats["active"] -= 1

    def cleanup():
        event.remove(engine, "before_cursor_execute", before_exec)
        event.remove(Session, "after_commit", after_commit)

    return factory, stats, cleanup


def _seed_etsy_page(db, count: int, *, filled: bool):
    orders = []
    for i in range(count):
        order_id = f"batch-{i:02d}"
        line_id = f"line-{i:02d}"
        sale = MarketplaceSale(
            marketplace="etsy",
            order_id=order_id,
            line_id=line_id,
            listing_id=f"555{i:02d}",
            quantity=1,
            order_status="paid",
            source="marketplace",
            sold_at=datetime(2026, 10, 1, 12, 0, 0),
        )
        if filled:
            sale.financials = {
                "currency": "USD",
                "item_revenue": "25",
                "shipping_credit": "5.99",
                "refunds": "3",
                "fees": None,
                "shipping_cost": None,
                "item_cost": None,
                "order_basis": order_basis(sale),
                "updated_at": "2026-10-01T12:00:00+00:00",
                "source": "marketplace",
            }
        db.add(sale)
        row = money_receipt(receipt_id=1000 + i)
        row["transactions"][0]["transaction_id"] = line_id
        orders.append((order_id, row))
    db.commit()
    return orders


def test_record_empty_orders_uses_zero_sessions(recovery):  # noqa: F811
    factory, stats, cleanup = _counted_session_factory(recovery.db)
    try:
        assert asyncio.run(order_amounts.record(factory, "etsy", [], datetime(2026, 10, 2))) == 0
    finally:
        cleanup()
    assert stats == {"sessions": 0, "active": 0, "selects": 0, "commits": 0}


def test_record_batches_25_orders_when_none_need_amounts(recovery):  # noqa: F811
    orders = _seed_etsy_page(recovery.db, 25, filled=True)
    factory, stats, cleanup = _counted_session_factory(recovery.db)
    try:
        changed = asyncio.run(order_amounts.record(factory, "etsy", orders, datetime(2026, 10, 2)))
    finally:
        cleanup()
    assert changed == 0
    assert stats == {"sessions": 1, "active": 0, "selects": 1, "commits": 0}


def test_record_batches_25_orders_when_all_need_amounts(recovery):  # noqa: F811
    orders = _seed_etsy_page(recovery.db, 25, filled=False)
    factory, stats, cleanup = _counted_session_factory(recovery.db)
    try:
        changed = asyncio.run(order_amounts.record(factory, "etsy", orders, datetime(2026, 10, 2)))
    finally:
        cleanup()
    assert changed == 25
    assert stats == {"sessions": 2, "active": 0, "selects": 2, "commits": 1}
    recovery.db.expire_all()
    sales = recovery.db.query(MarketplaceSale).order_by(MarketplaceSale.order_id).all()
    assert len(sales) == 25
    for sale in sales:
        money = sale.financials
        assert (money["item_revenue"], money["shipping_credit"], money["refunds"]) == ("25", "5.99", "3")
        assert money["fees"] is None and money["shipping_cost"] is None
        assert money["source"] == "marketplace" and money["order_basis"] == order_basis(sale)
        assert sale.financial_revision == 1


def test_record_releases_db_session_before_awaiting_ebay_labels(recovery, monkeypatch):  # noqa: F811
    sale = MarketplaceSale(
        marketplace="ebay",
        order_id=ORDER,
        line_id="123456789012-1234567",
        listing_id="123456789012",
        quantity=1,
        order_status="paid",
        source="marketplace",
        sold_at=datetime(2026, 10, 1, 12, 0, 0),
    )
    recovery.db.add(sale)
    recovery.db.commit()
    detail = {
        "orderId": ORDER,
        "pricingSummary": {"priceSubtotal": usd("40.00"), "deliveryCost": usd("5.00")},
        "totalMarketplaceFee": usd("4.50"),
        "paymentSummary": {"refunds": []},
        "lineItems": [{"legacyItemId": "123456789012", "lineItemCost": usd("40.00")}],
    }
    factory, stats, cleanup = _counted_session_factory(recovery.db)
    observed_active = []

    async def fake_labels(_client, _order_id):
        observed_active.append(stats["active"])
        return Decimal("4.25")

    monkeypatch.setattr(order_amounts, "_ebay_labels", fake_labels)
    try:
        changed = asyncio.run(order_amounts.record(factory, "ebay", [(ORDER, detail)], datetime(2026, 10, 2), client=object()))
    finally:
        cleanup()
    assert changed == 1
    assert observed_active == [0]
    assert stats == {"sessions": 2, "active": 0, "selects": 2, "commits": 1}
    recovery.db.expire_all()
    assert recovery.db.query(MarketplaceSale).one().financials["shipping_cost"] == "4.25"


def test_record_isolates_per_order_errors_in_parse_and_store_phases(recovery, monkeypatch):  # noqa: F811
    orders = _seed_etsy_page(recovery.db, 3, filled=False)
    # Phase 2 failure on order 0, Phase 3 failure on order 1, order 2 succeeds.
    real_etsy_money = order_amounts.etsy_money

    def flaky_etsy_money(source, lines):
        if source.get("receipt_id") == 1000:
            raise RuntimeError("boom parse")
        return real_etsy_money(source, lines)

    real_line_amounts = order_amounts.line_amounts

    def flaky_line_amounts(order):
        if order.order_id == "batch-01":
            raise RuntimeError("boom store")
        return real_line_amounts(order)

    monkeypatch.setattr(order_amounts, "etsy_money", flaky_etsy_money)
    monkeypatch.setattr(order_amounts, "line_amounts", flaky_line_amounts)
    factory, stats, cleanup = _counted_session_factory(recovery.db)
    try:
        changed = asyncio.run(order_amounts.record(factory, "etsy", orders, datetime(2026, 10, 2)))
    finally:
        cleanup()
    assert changed == 1
    assert stats == {"sessions": 2, "active": 0, "selects": 2, "commits": 1}
    recovery.db.expire_all()
    by_id = {row.order_id: row for row in recovery.db.query(MarketplaceSale).all()}
    assert by_id["batch-00"].financials is None and by_id["batch-00"].financial_revision == 0
    assert by_id["batch-01"].financials is None and by_id["batch-01"].financial_revision == 0
    assert by_id["batch-02"].financials["item_revenue"] == "25" and by_id["batch-02"].financial_revision == 1


def test_record_preserves_due_short_circuit_and_rate_limiting_for_unreadable_and_duplicate_orders(recovery):  # noqa: F811
    orders = _seed_etsy_page(recovery.db, 3, filled=False)
    # Mark batch-02 already filled so needs_amounts is False -> _due must NOT be called for it.
    filled_sale = recovery.db.query(MarketplaceSale).filter_by(order_id="batch-02").one()
    filled_sale.financials = {
        "currency": "USD",
        "item_revenue": "25",
        "shipping_credit": "5.99",
        "refunds": "3",
        "fees": None,
        "shipping_cost": None,
        "item_cost": None,
        "order_basis": order_basis(filled_sale),
        "updated_at": "2026-10-01T12:00:00+00:00",
        "source": "marketplace",
    }
    recovery.db.commit()

    # batch-00 appears unreadable first, then readable: _due must rate-limit the second entry.
    # batch-01 appears twice readable: only the first should be processed.
    # batch-02 is already filled: _due must be short-circuited so it stays unchecked.
    batch_input = [
        ("batch-00", None),
        ("batch-00", orders[0][1]),
        ("batch-01", orders[1][1]),
        ("batch-01", orders[1][1]),
        ("batch-02", orders[2][1]),
    ]
    factory, stats, cleanup = _counted_session_factory(recovery.db)
    try:
        changed = asyncio.run(order_amounts.record(factory, "etsy", batch_input, datetime(2026, 10, 2)))
    finally:
        cleanup()
    assert changed == 1
    assert stats == {"sessions": 2, "active": 0, "selects": 2, "commits": 1}
    recovery.db.expire_all()
    by_id = {row.order_id: row for row in recovery.db.query(MarketplaceSale).all()}
    assert by_id["batch-00"].financials is None
    assert by_id["batch-01"].financials["item_revenue"] == "25" and by_id["batch-01"].financial_revision == 1
    # batch-00 was rate-limited; batch-02 was short-circuited and NOT added to _checked.
    assert any(order_id == "batch-00" for _, _, order_id in order_amounts._checked)
    assert not any(order_id == "batch-02" for _, _, order_id in order_amounts._checked)
    # Clearing batch-02 financials later within RECHECK_S should fill it immediately.
    by_id["batch-02"].financials = None
    recovery.db.commit()
    factory2, _, cleanup2 = _counted_session_factory(recovery.db)
    try:
        assert asyncio.run(order_amounts.record(factory2, "etsy", [("batch-02", orders[2][1])], datetime(2026, 10, 2))) == 1
    finally:
        cleanup2()
