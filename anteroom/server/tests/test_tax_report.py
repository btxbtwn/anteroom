from datetime import UTC, datetime
import csv
import io
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from anteroom.database import Base, get_db, load_models
from anteroom.models.business_expense import BusinessExpense
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.routes.business_expenses import router
from anteroom.services import listing_persistence, tax_report
from anteroom.services.business_expenses import Category
from anteroom.services.sales_ledger import order_basis

ROOT = "/api/business-expenses"
PERIOD = {"start": "2026-01-01", "end": "2026-01-31"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    load_models()
    engine = create_engine(f"sqlite:///{tmp_path / 'tax.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(router)

    def session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = session
    with factory() as seed:
        yield TestClient(app), seed, factory
        seed.close()
    engine.dispose()


def _sale(db: Session, marketplace: str, order_id: str, **financials):
    sold = datetime(2026, 1, 10, 12, tzinfo=UTC)
    sale = MarketplaceSale(
        marketplace=marketplace, order_id=order_id, line_id=f"{order_id}-line", order_status="paid",
        quantity=1, sold_at=sold.replace(tzinfo=None), received_at=sold.replace(tzinfo=None), state="new",
    )
    data = {
        "currency": "USD", "item_revenue": "100.00", "shipping_credit": "5.00", "refunds": "10.00",
        "fees": "10.00", "shipping_cost": "6.00", "item_cost": "25.00",
    }
    data.update({key: None if value is None else str(value) for key, value in financials.items()})
    sale.financials = {**data, "order_basis": order_basis(sale)}
    db.add(sale)
    return sale


def _seed_books(db: Session):
    _sale(db, "ebay", "eb-1")
    _sale(db, "etsy", "et-1", item_revenue="50.00", shipping_credit="0", refunds="0", fees="5.00",
          shipping_cost="4.00", item_cost=None)
    cancelled = _sale(db, "ebay", "cancelled-1", item_revenue="500.00")
    cancelled.order_status = "cancelled"

    def expense(**values):
        return BusinessExpense(vendor="", description="", notes="", import_source="manual", **values)

    db.add_all([
        expense(
            incurred_date=datetime(2026, 1, 10, tzinfo=UTC).date(), amount_cents=1200, currency="USD",
            category="shipping_supplies", accounting_type="operating_expense",
        ),
        expense(
            incurred_date=datetime(2026, 1, 11, tzinfo=UTC).date(), amount_cents=3000, currency="USD",
            category="advertising", accounting_type="operating_expense",
        ),
        expense(
            incurred_date=datetime(2026, 1, 12, tzinfo=UTC).date(), amount_cents=700, currency="USD",
            category="mileage", accounting_type="operating_expense",
        ),
        expense(
            incurred_date=datetime(2026, 1, 13, tzinfo=UTC).date(), amount_cents=500, currency="USD",
            category="inventory_purchases", accounting_type="inventory_purchase", label="Spring box",
        ),
        expense(
            incurred_date=datetime(2026, 1, 14, tzinfo=UTC).date(), amount_cents=900, currency="CAD",
            category="shipping_supplies", accounting_type="operating_expense",
        ),
    ])

    for title, cost in (("Priced tee", 20), ("Unpriced tee", None)):
        conv = Conversation(title=title, status="active")
        db.add(conv)
        db.flush()
        listing_persistence.save_revision(db, conv.id, {
            "title": title, "price": 40, **({"cost": cost} if cost is not None else {}),
        }, "test", commit=False)
        db.add(MarketplaceListing(
            conversation_id=conv.id, marketplace="ebay", state="published", listing_id=f"test-{conv.id}",
        ))
    db.commit()


def test_tax_report_reconciles_with_profit_and_loss(client):
    api, db, _factory = client
    _seed_books(db)

    for mode in ("accrual", "cash"):
        pnl = api.get(f"{ROOT}/profit-and-loss", params={**PERIOD, "mode": mode})
        assert pnl.status_code == 200, pnl.text
        pnl_by_currency = {
            report["currency"]: {line["label"]: line["amount_cents"] for line in report["lines"]}
            for report in pnl.json()
        }
        tax = api.get(f"{ROOT}/tax-report", params={**PERIOD, "mode": mode,
            "k1099": '{"ebay":"110.00","etsy":"45.00"}'})
        assert tax.status_code == 200, tax.text
        body = tax.json()
        assert body["start"] == "2026-01-01" and body["end"] == "2026-01-31" and body["mode"] == mode
        assert body["disclaimer"].startswith("This summary is for planning only")
        assert {row["currency"] for row in body["currencies"]} == set(pnl_by_currency)
        usd = next(row for row in body["currencies"] if row["currency"] == "USD")
        pnl_usd = pnl_by_currency["USD"]
        cogs_label = "COGS" if mode == "accrual" else "Inventory Purchases"
        for field, label in (
            ("gross_sales_cents", "Gross Sales"), ("shipping_credit_cents", "Collected Shipping"),
            ("refunds_cents", "Refunds"), ("net_revenue_cents", "Net Revenue"),
            ("fees_cents", "Marketplace Fees"), ("shipping_cost_cents", "Shipping Costs"),
            ("cogs_cents", cogs_label), ("operating_expenses_cents", "Operating Expenses"),
            ("net_profit_cents", "Net Profit"),
        ):
            assert usd[field] == pnl_usd[label]
        assert usd["incomplete_sales"] == (1 if mode == "accrual" else 0)
        assert [row["category"] for row in usd["expenses"]] == ["shipping_supplies", "advertising", "mileage"]
        assert [row["amount_cents"] for row in usd["expenses"]] == [1200, 3000, 700]
        assert all(row["schedule_c_us"].startswith("Schedule C") and row["schedule_c_ca"].startswith("T2125")
                   for row in usd["expenses"])
        assert [row["marketplace"] for row in usd["marketplaces"]] == ["ebay", "etsy"]
        ebay, etsy = usd["marketplaces"]
        assert ebay["gross_sales_cents"] == 10000
        assert ebay["reported_1099k_cents"] == 11000 and ebay["difference_cents"] == 1000
        assert etsy["gross_sales_cents"] == 5000
        assert etsy["reported_1099k_cents"] == 4500 and etsy["difference_cents"] == -500
        assert body["inventory"] == {
            "active_listings": 2, "cost_known": 1, "unsold_cost_cents": 2000,
        }
        assert any("1 of 2 active listings have no recorded cost" in warning for warning in body["warnings"])
        assert any("USD: 1 sales have missing or out-of-date figures" in warning for warning in body["warnings"]) == (mode == "accrual")

    accrual = api.get(f"{ROOT}/tax-report", params={**PERIOD, "mode": "accrual"}).json()
    usd = next(row for row in accrual["currencies"] if row["currency"] == "USD")
    assert usd["cogs_cents"] == 2500 and usd["net_profit_cents"] == 4600
    cash = api.get(f"{ROOT}/tax-report", params={**PERIOD, "mode": "cash"}).json()
    usd = next(row for row in cash["currencies"] if row["currency"] == "USD")
    assert usd["cogs_cents"] == 500 and usd["net_profit_cents"] == 6600


def test_tax_report_csv_has_reconciliation_and_warnings(client):
    api, db, _factory = client
    _seed_books(db)
    response = api.get(f"{ROOT}/tax-report.csv", params={**PERIOD, "k1099": '{"ebay":"110.00"}'})
    assert response.status_code == 200, response.text
    text = response.text
    assert text.startswith("\ufeffstart,end,mode,currency,section,item,tax_line_us,tax_line_ca,amount,reported_1099k,difference,incomplete_sales,warning")
    rows = list(csv.DictReader(io.StringIO(text.removeprefix("\ufeff"))))
    summary = {(row["section"], row["item"]): row for row in rows}
    assert summary[("summary", "COGS")]["tax_line_us"].startswith("Schedule C")
    assert summary[("summary", "COGS")]["tax_line_ca"].startswith("T2125")
    assert summary[("summary", "Net profit")]["amount"] == "46.00"
    assert summary[("marketplace", "ebay")]["amount"] == "100.00"
    assert summary[("marketplace", "ebay")]["reported_1099k"] == "110.00"
    assert summary[("marketplace", "ebay")]["difference"] == "10.00"
    assert summary[("expense", "Shipping supplies")]["tax_line_us"].startswith("Schedule C")
    assert summary[("inventory", "Unsold active inventory cost (2 active, 1 with recorded cost)")]["amount"] == "20.00"
    warnings = {row["warning"] for row in rows if row["section"] == "warning"}
    assert "1 of 2 active listings have no recorded cost; unsold inventory cost counts only known costs." in warnings
    assert "USD: 1 sales have missing or out-of-date figures; totals use recorded figures." in warnings


@pytest.mark.parametrize("bad", [
    "not-json", '{"unknown":"10"}', '{"ebay":"-1"}', '{"ebay":"abc"}',
])
def test_tax_report_refuses_invalid_1099k_amounts(client, bad):
    api, _db, _factory = client
    response = api.get(f"{ROOT}/tax-report", params={**PERIOD, "k1099": bad})
    assert response.status_code == 422
    assert response.json()["detail"]


def test_tax_report_refuses_bad_dates(client):
    api, _db, _factory = client
    assert api.get(f"{ROOT}/tax-report", params={"start": "2026-02-01", "end": "2026-01-01"}).status_code == 422
    assert api.get(f"{ROOT}/tax-report", params={"start": "2026-01-01", "end": "2999-01-01"}).status_code == 422


def test_tax_line_mapping_covers_every_expense_category():
    labels = set(Category.__args__)
    assert set(tax_report.TAX_LINES) == labels
    assert set(tax_report.CATEGORY_LABELS) == labels
    for mapping in tax_report.TAX_LINES.values():
        assert mapping["us"].startswith("Schedule C, Part ")
        assert mapping["ca"].startswith("T2125, Part ")
    assert tax_report.TAX_LINES["inventory_purchases"]["us"].startswith("Schedule C, Part I, Line 4")
    assert tax_report.TAX_LINES["mileage"]["ca"].startswith("T2125, Part 4, Line 9281")
    assert tax_report.parse_reported_1099k('{"eBay":"1,234.56"}') == {"ebay": 123456}


def test_tax_report_keeps_entered_1099k_with_no_usd_books(client):
    api, _db, _factory = client
    response = api.get(f"{ROOT}/tax-report", params={**PERIOD, "k1099": '{"ebay":"500.00"}'})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["currency"] for row in body["currencies"]] == ["USD"]
    usd = body["currencies"][0]
    assert usd["gross_sales_cents"] == 0 and usd["net_profit_cents"] == 0
    assert usd["marketplaces"] == [{
        "marketplace": "ebay", "lines": 0, "gross_sales_cents": 0, "refunds_cents": 0, "fees_cents": 0,
        "shipping_credit_cents": 0, "shipping_cost_cents": 0, "incomplete_sales": 0,
        "reported_1099k_cents": 50000, "difference_cents": 50000,
    }]
    csv_response = api.get(f"{ROOT}/tax-report.csv", params={**PERIOD, "k1099": '{"ebay":"500.00"}'})
    assert csv_response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_response.text.removeprefix("\ufeff"))))
    market = [row for row in rows if row["section"] == "marketplace" and row["item"] == "ebay"]
    assert market and market[0]["reported_1099k"] == "500.00" and market[0]["difference"] == "500.00"


def test_tax_report_reads_the_shop_once(client, monkeypatch):
    api, db, _factory = client
    _seed_books(db)
    original = tax_report.sales_records_service.read_analytics_inputs
    calls = []

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(tax_report.sales_records_service, "read_analytics_inputs", counting)
    monkeypatch.setattr(tax_report.inventory_analytics, "load_rows", lambda *_args, **_kwargs: pytest.fail("tax report re-read inventory"))
    response = api.get(f"{ROOT}/tax-report", params=PERIOD)
    assert response.status_code == 200, response.text
    assert len(calls) == 1


def test_tax_report_counts_remaining_units_for_multi_quantity_inventory(client):
    api, db, _factory = client
    _seed_books(db)
    conv = Conversation(title="Three pack", status="active")
    db.add(conv)
    db.flush()
    listing_persistence.save_revision(db, conv.id, {
        "title": "Three pack", "price": 60, "quantity": 3, "cost": 20,
    }, "test", commit=False)
    sale = _sale(db, "ebay", "pack-1")
    sale.conversation_id = conv.id
    db.add(MarketplaceListing(
        conversation_id=conv.id, marketplace="ebay", state="published", listing_id=f"test-{conv.id}",
    ))
    db.commit()
    body = api.get(f"{ROOT}/tax-report", params=PERIOD).json()
    assert body["inventory"] == {"active_listings": 3, "cost_known": 2, "unsold_cost_cents": 6000}
    csv_response = api.get(f"{ROOT}/tax-report.csv", params=PERIOD)
    assert csv_response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_response.text.removeprefix("\ufeff"))))
    inventory_rows = [row for row in rows if row["section"] == "inventory"]
    assert [row["amount"] for row in inventory_rows] == ["60.00"]
