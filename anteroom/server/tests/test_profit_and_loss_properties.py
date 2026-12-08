"""Property-based tests for profit_and_loss.py accounting identities and CSV import idempotency."""
from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import sessionmaker

from anteroom.models.business_expense import BusinessExpense
from anteroom.models.sourcing import SourceBox
from anteroom.services import expense_csv, profit_and_loss

_SETTINGS = settings(
    derandomize=True,
    database=None,
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

_CENTS_ST = st.integers(min_value=0, max_value=50_000)
_CURRENCY_ST = st.sampled_from(("USD", "CAD"))
_STATUS_ST = st.sampled_from(("paid", "delivered", "cancelled", "cancellation_pending"))
_BASE_DAY = date(2026, 6, 1)


def _money_str(cents: int) -> str:
    return f"{Decimal(cents) / Decimal(100):.2f}"


@st.composite
def _sale_record_st(draw):
    day_offset = draw(st.integers(min_value=0, max_value=29))
    hour = draw(st.integers(min_value=0, max_value=23))
    minute = draw(st.integers(min_value=0, max_value=59))
    moment = datetime.combine(_BASE_DAY + timedelta(days=day_offset), time(hour, minute), UTC)
    status = draw(_STATUS_ST)
    currency = draw(_CURRENCY_ST)
    return {
        "order_status": status,
        "sold_at": moment.isoformat(),
        "received_at": moment.isoformat(),
        "financials_stale": False,
        "financials": {
            "currency": currency,
            "item_revenue": _money_str(draw(_CENTS_ST)),
            "shipping_credit": _money_str(draw(_CENTS_ST)),
            "refunds": _money_str(draw(_CENTS_ST)),
            "fees": _money_str(draw(_CENTS_ST)),
            "shipping_cost": _money_str(draw(_CENTS_ST)),
            "item_cost": _money_str(draw(_CENTS_ST)),
        },
    }


def _lines_map(rep: profit_and_loss.CurrencyReport) -> dict[str, int]:
    return {line.label: line.amount_cents for line in rep.lines}


def _reset_tables(Session) -> None:
    with Session() as db:
        db.query(BusinessExpense).delete()
        db.query(SourceBox).delete()
        db.commit()


@_SETTINGS
@given(
    sales=st.lists(_sale_record_st(), min_size=1, max_size=15),
    mode=st.sampled_from(("accrual", "cash")),
)
def test_accounting_identities_and_cancelled_exclusion(migrated_engine, sales, mode):
    Session = sessionmaker(bind=migrated_engine)
    _reset_tables(Session)
    start = _BASE_DAY
    end = _BASE_DAY + timedelta(days=29)
    with Session() as db:
        reports = profit_and_loss.report(db, start, end, mode, sales=sales)
        # Also verify cancelled/pending sales have zero impact compared to filtering them out.
        active_only = [s for s in sales if s["order_status"] not in {"cancelled", "cancellation_pending"}]
        reports_active = profit_and_loss.report(db, start, end, mode, sales=active_only)
    assert reports == reports_active

    inv_label = "COGS" if mode == "accrual" else "Inventory Purchases"
    for rep in reports:
        m = _lines_map(rep)
        assert m["Net Revenue"] == m["Gross Sales"] + m["Collected Shipping"] - m["Refunds"]
        assert m["Net Profit"] == (
            m["Net Revenue"]
            - m[inv_label]
            - m["Marketplace Fees"]
            - m["Shipping Costs"]
            - m["Operating Expenses"]
        )


@_SETTINGS
@given(
    item_rev_cents=st.integers(min_value=100, max_value=50_000),
    shipping_cents=st.integers(min_value=0, max_value=10_000),
    extra_cost_cents=st.integers(min_value=0, max_value=5_000),
    mode=st.sampled_from(("accrual", "cash")),
)
def test_passthrough_or_loss_shipping_never_inflates_net_profit(
    migrated_engine, item_rev_cents, shipping_cents, extra_cost_cents, mode
):
    """When shipping cost >= collected shipping, shipping never inflates Net Profit."""
    Session = sessionmaker(bind=migrated_engine)
    _reset_tables(Session)
    moment = datetime(2026, 6, 10, 12, 0, tzinfo=UTC).isoformat()
    base_sale = {
        "order_status": "paid",
        "sold_at": moment,
        "received_at": moment,
        "financials_stale": False,
        "financials": {
            "currency": "USD",
            "item_revenue": _money_str(item_rev_cents),
            "shipping_credit": "0.00",
            "refunds": "0.00",
            "fees": "0.00",
            "shipping_cost": "0.00",
            "item_cost": "0.00",
        },
    }
    with_shipping = {
        **base_sale,
        "financials": {
            **base_sale["financials"],
            "shipping_credit": _money_str(shipping_cents),
            "shipping_cost": _money_str(shipping_cents + extra_cost_cents),
        },
    }
    with Session() as db:
        [r_base] = profit_and_loss.report(db, _BASE_DAY, _BASE_DAY + timedelta(days=20), mode, sales=[base_sale])
        [r_ship] = profit_and_loss.report(db, _BASE_DAY, _BASE_DAY + timedelta(days=20), mode, sales=[with_shipping])
    base_profit = _lines_map(r_base)["Net Profit"]
    ship_profit = _lines_map(r_ship)["Net Profit"]
    assert ship_profit == base_profit - extra_cost_cents
    assert ship_profit <= base_profit


@_SETTINGS
@given(
    sales=st.lists(_sale_record_st(), min_size=1, max_size=15),
    split_day=st.integers(min_value=1, max_value=28),
    mode=st.sampled_from(("accrual", "cash")),
)
def test_half_open_date_additivity(migrated_engine, sales, split_day, mode):
    """Partitioning [t0, t2) into [t0, t1) + [t1, t2) sums exactly to [t0, t2) for every line."""
    Session = sessionmaker(bind=migrated_engine)
    _reset_tables(Session)
    t0 = datetime.combine(_BASE_DAY, time.min, UTC)
    t1 = datetime.combine(_BASE_DAY + timedelta(days=split_day), time.min, UTC)
    t2 = datetime.combine(_BASE_DAY + timedelta(days=30), time.min, UTC)
    start = _BASE_DAY
    end = _BASE_DAY + timedelta(days=29)
    with Session() as db:
        whole = {r.currency: _lines_map(r) for r in profit_and_loss.report(db, start, end, mode, sales=sales, after=t0, before=t2)}
        left = {r.currency: _lines_map(r) for r in profit_and_loss.report(db, start, end, mode, sales=sales, after=t0, before=t1)}
        right = {r.currency: _lines_map(r) for r in profit_and_loss.report(db, start, end, mode, sales=sales, after=t1, before=t2)}

    all_currencies = set(whole) | set(left) | set(right)
    for currency in all_currencies:
        w = whole.get(currency, {})
        l_map = left.get(currency, {})
        r_map = right.get(currency, {})
        for label in set(w) | set(l_map) | set(r_map):
            assert w.get(label, 0) == l_map.get(label, 0) + r_map.get(label, 0)


@_SETTINGS
@given(
    rows=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=15),
            st.integers(min_value=1, max_value=25_000),
            st.sampled_from(("shipping_supplies", "platform_fees", "inventory_purchases", "other")),
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 ", min_size=1, max_size=20),
        ),
        min_size=1,
        max_size=8,
    )
)
def test_expense_csv_import_is_idempotent_for_profit_and_loss(migrated_engine, rows):
    """Importing the same expense CSV twice produces zero duplicate rows and identical P&L totals."""
    Session = sessionmaker(bind=migrated_engine)
    _reset_tables(Session)
    csv_rows = [
        [
            (_BASE_DAY + timedelta(days=offset)).isoformat(),
            str(amount_cents),
            "USD",
            category,
            vendor.strip() or "Vendor",
        ]
        for offset, amount_cents, category, vendor in rows
    ]
    payload = expense_csv.render(["incurred_date", "amount_cents", "currency", "category", "vendor"], csv_rows)
    with Session() as db:
        first_res = expense_csv.load(db, payload, commit=True)
        assert not first_res.issues
        pnl_after_first = profit_and_loss.report(db, _BASE_DAY, _BASE_DAY + timedelta(days=20), "cash", sales=[])
        second_res = expense_csv.load(db, payload, commit=True)
        assert second_res.imported == 0
        assert second_res.duplicates >= first_res.imported
        pnl_after_second = profit_and_loss.report(db, _BASE_DAY, _BASE_DAY + timedelta(days=20), "cash", sales=[])
    assert pnl_after_first == pnl_after_second
