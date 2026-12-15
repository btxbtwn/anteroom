import json
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, get_db, load_models
from anteroom.main import app
from anteroom.models.business_expense import BusinessExpense
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.sale_return import SaleReturn
from anteroom.models.stock_location import StockLocation
from anteroom.services import (
    home_dashboard,
    listing_persistence,
    marketplace_accounts,
    order_history,
    profit_and_loss,
    sales_ledger,
)
from anteroom.services.order_history import Line, Order


@pytest.fixture
def returns_env(monkeypatch):
    from anteroom.services import user_settings

    settings = {}
    monkeypatch.setattr(user_settings, "read_settings", lambda: settings.copy())
    monkeypatch.setattr(
        user_settings, "update_settings", lambda mutate: mutate(settings)
    )
    load_models()
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    today = datetime.now(UTC).replace(tzinfo=None)
    conv = Conversation(id="coat", title="Wool coat", status="active", notes="{}")
    db.add(conv)
    location = StockLocation(name="Shelf A", postal_code="10001")
    db.add(location)
    db.commit()
    listing_persistence.save_revision(
        db,
        "coat",
        {
            "title": "Wool coat",
            "price": 45.5,
            "quantity": 1,
            "cost": 10,
            "sku": "COAT-1",
        },
        "user",
    )
    sale = MarketplaceSale(
        marketplace="ebay",
        order_id="order-1",
        line_id="line-1",
        listing_id="123456789012",
        quantity=1,
        order_status="paid",
        source="marketplace",
        conversation_id="coat",
        sold_at=today,
        received_at=today,
        state="dismissed",
        financials={
            "currency": "USD",
            "item_revenue": "45.50",
            "shipping_credit": "0.00",
            "refunds": "0.00",
            "fees": "2.00",
            "shipping_cost": "3.00",
            "item_cost": "10.00",
            "source": "seller",
        },
    )
    db.add(sale)
    db.commit()
    monkeypatch.setattr(
        marketplace_accounts,
        "etsy_api",
        AsyncMock(side_effect=AssertionError("No marketplace call")),
    )
    monkeypatch.setattr(
        marketplace_accounts,
        "autodelist_for_sales",
        AsyncMock(side_effect=AssertionError("No marketplace call")),
    )
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    yield SimpleNamespace(
        client=client,
        db=db,
        conv=conv,
        sale=sale,
        location=location,
        today=today.date(),
    )
    client.close()
    app.dependency_overrides.pop(get_db, None)
    db.close()
    engine.dispose()


def _settle(env, sale_status="paid"):
    from anteroom.models.conversation import utcnow

    env.sale.order_status = sale_status
    env.conv.status = "sold"
    env.conv.settled_at = utcnow()
    env.conv.settled_by_seller = False
    env.db.commit()


def _return(env, **overrides):
    body = {
        "reason": "damaged",
        "note": "Torn seam",
        "returned_condition": "Worn",
        "restock": True,
        "restock_location_id": env.location.id,
        "refund_cents": 4550,
        "return_shipping_cents": 550,
        "expected_revision": env.sale.financial_revision,
        **overrides,
    }
    return env.client.post(f"/api/sales-ledger/{env.sale.id}/return", json=body)


def test_restocked_return_reopens_item_and_reflects_refund_and_return_shipping(
    returns_env,
):
    _settle(returns_env)
    response = _return(returns_env)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["return"]["reason"] == "damaged"
    assert body["return"]["refund_cents"] == 4550
    assert body["return"]["return_shipping_cents"] == 550
    assert body["return"]["restocked_at"] is not None
    assert body["sale"]["order_status"] == "refunded"
    assert body["sale"]["financials"]["refunds"] == "45.50"
    assert body["sale"]["return"]["reason"] == "damaged"

    db = returns_env.db
    db.expire_all()
    conv = db.get(Conversation, "coat")
    assert conv.status != "sold"
    assert conv.settled_at is None
    assert conv.stock_location_id == returns_env.location.id
    expense = db.get(BusinessExpense, body["return"]["return_expense_id"])
    assert (
        expense is not None
        and expense.amount_cents == 550
        and expense.category == "shipping_labels"
    )

    accrual = {
        line.label: line.amount_cents
        for line in profit_and_loss.report(
            db, returns_env.today, returns_env.today, "accrual"
        )[0].lines
    }
    cash = {
        line.label: line.amount_cents
        for line in profit_and_loss.report(
            db, returns_env.today, returns_env.today, "cash"
        )[0].lines
    }
    assert accrual["Refunds"] == 4550
    assert accrual["Operating Expenses"] == 550
    assert accrual["Net Profit"] == -2050
    assert cash["Operating Expenses"] == 550
    assert cash["Net Profit"] == -1050

    row = returns_env.client.get(f"/api/sales-ledger/{returns_env.sale.id}").json()
    assert row["return"]["refund_cents"] == 4550
    page = returns_env.client.get(
        "/api/sales-ledger",
        params={
            "start": returns_env.today.isoformat(),
            "end": returns_env.today.isoformat(),
        },
    ).json()
    assert page["summary"]["returns"]["count"] == 1
    assert page["summary"]["returns"]["reasons"] == [
        {"reason": "damaged", "label": "Damaged", "count": 1}
    ]
    assert page["rows"][0]["return"]["reason"] == "damaged"
    paid_order = Order(
        returns_env.sale.order_id,
        "paid",
        False,
        returns_env.sale.sold_at,
        "USD",
        {
            field: Decimal("0.00")
            for field in (
                "item_revenue",
                "shipping_credit",
                "refunds",
                "fees",
                "shipping_cost",
            )
        },
        (Line(returns_env.sale.line_id, "123456789012", (), Decimal("1"), None),),
    )
    order_history.save_orders(
        db, "ebay", [paid_order], datetime.now(UTC).replace(tzinfo=None)
    )
    db.expire_all()
    synced_sale = db.get(MarketplaceSale, returns_env.sale.id)
    synced_conv = db.get(Conversation, "coat")
    assert synced_sale.order_status == "refunded"
    assert synced_sale.financials["source"] == "seller"
    assert synced_sale.financial_revision == body["sale"]["financial_revision"]
    assert synced_conv.status != "sold" and synced_conv.settled_at is None
    filtered = returns_env.client.get(
        "/api/sales-ledger",
        params={
            "start": returns_env.today.isoformat(),
            "end": returns_env.today.isoformat(),
            "q": "no matching sale",
        },
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["summary"]["returns"]["count"] == 0
    local_end = datetime.now(ZoneInfo("Pacific/Kiritimati")).date().isoformat()
    ahead = returns_env.client.get(
        "/api/sales-ledger",
        params={
            "start": returns_env.today.isoformat(),
            "end": local_end,
            "timezone": "Pacific/Kiritimati",
        },
    )
    assert ahead.status_code == 200, ahead.text


def test_unsellable_return_stays_out_of_active_inventory(returns_env):
    _settle(returns_env)
    response = _return(
        returns_env, restock=False, return_shipping_cents=0, reason="changed_mind"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["return"]["restocked_at"] is None
    db = returns_env.db
    db.expire_all()
    conv = db.get(Conversation, "coat")
    assert conv.status == "draft"
    assert conv.settled_at is not None and conv.settled_by_seller is True
    assert db.query(BusinessExpense).count() == 0
    assert db.query(SaleReturn).count() == 1


def test_refunded_sale_needs_attention_until_return_recorded(returns_env):
    _settle(returns_env, sale_status="refunded")
    before = home_dashboard.attention_inbox(returns_env.db)["needs_attention"]
    key = f"return-review:{returns_env.sale.id}"
    assert any(
        item["key"] == key and item["kind"] == "return_review" for item in before
    )
    response = _return(returns_env, refund_cents=None, return_shipping_cents=0)
    assert response.status_code == 200, response.text
    after = home_dashboard.attention_inbox(returns_env.db)["needs_attention"]
    assert not any(item["key"] == key for item in after)


def test_marketplace_refund_updates_reopen_automatically_settled_item(returns_env):
    _settle(returns_env)
    order = Order(
        returns_env.sale.order_id,
        "refunded",
        True,
        returns_env.sale.sold_at,
        "USD",
        {
            field: Decimal("0.00")
            for field in (
                "item_revenue",
                "shipping_credit",
                "refunds",
                "fees",
                "shipping_cost",
            )
        },
        (Line(returns_env.sale.line_id, "123456789012", (), Decimal("1"), None),),
    )
    order_history.save_orders(
        returns_env.db, "ebay", [order], returns_env.sale.received_at
    )
    returns_env.db.expire_all()
    conv = returns_env.db.get(Conversation, "coat")
    assert conv.status != "sold"
    assert conv.settled_at is None


def test_return_updates_existing_record_and_rejects_stale_revision(returns_env):
    _settle(returns_env)
    first = _return(returns_env)
    assert first.status_code == 200, first.text
    assert first.json()["sale"]["financial_revision"] == 1
    expense = returns_env.db.get(
        BusinessExpense, first.json()["return"]["return_expense_id"]
    )
    expense.incurred_date = date(2026, 1, 10)
    returns_env.db.commit()
    sale = returns_env.db.get(MarketplaceSale, returns_env.sale.id)
    returns_env.db.refresh(sale)
    stale = returns_env.client.post(
        f"/api/sales-ledger/{sale.id}/return",
        json={
            "reason": "size",
            "restock": True,
            "refund_cents": 4550,
            "return_shipping_cents": 700,
            "expected_revision": first.json()["sale"]["financial_revision"] - 1,
        },
    )
    assert stale.status_code == 409
    second = returns_env.client.post(
        f"/api/sales-ledger/{sale.id}/return",
        json={
            "reason": "size",
            "restock": True,
            "refund_cents": 4550,
            "return_shipping_cents": 700,
            "expected_revision": sale.financial_revision,
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["sale"]["financial_revision"] == 2
    assert returns_env.db.query(SaleReturn).count() == 1
    expenses = returns_env.db.query(BusinessExpense).all()
    assert len(expenses) == 1 and expenses[0].amount_cents == 700
    assert expenses[0].incurred_date == date(2026, 1, 10)
    note_only = returns_env.client.post(
        f"/api/sales-ledger/{sale.id}/return",
        json={
            "reason": "other",
            "note": "Changed only the note",
            "restock": True,
            "refund_cents": 4550,
            "return_shipping_cents": 700,
            "expected_revision": 2,
        },
    )
    assert note_only.status_code == 200, note_only.text
    assert note_only.json()["sale"]["financial_revision"] == 3


def test_restocking_seller_sale_clears_marketplace_sold_mark(returns_env):
    created = returns_env.client.post(
        "/api/conversations", json={"title": "Returned marked tee"}
    ).json()
    returns_env.client.put(
        f"/api/conversations/{created['id']}/listing",
        json={
            "listing": {
                "title": "Returned marked tee",
                "price": 25,
                "quantity": 1,
                "cost": 5,
            },
            "expected_revision_id": "",
        },
    ).raise_for_status()
    sold = returns_env.client.post(
        f"/api/conversations/{created['id']}/marketplace-listings/sold",
        json={
            "marketplace": "ebay",
            "currency": "USD",
            "item_revenue": "25",
            "shipping_credit": "0",
            "refunds": "0",
            "fees": "1",
            "shipping_cost": "2",
            "item_cost": "5",
            "sold_on": returns_env.today.isoformat(),
            "request_id": "a" * 32,
        },
    )
    assert sold.status_code == 200, sold.text
    sale = sold.json()["sale"]
    returned = returns_env.client.post(
        f"/api/sales-ledger/{sale['id']}/return",
        json={
            "reason": "size",
            "restock": True,
            "refund_cents": 2500,
            "return_shipping_cents": 0,
            "expected_revision": sale["financial_revision"],
        },
    )
    assert returned.status_code == 200, returned.text
    returns_env.db.expire_all()
    conv = returns_env.db.get(Conversation, created["id"])
    assert conv.status != "sold"
    assert conv.settled_at is None
    notes = json.loads(conv.notes or "{}")
    assert "ebay" not in (notes.get("marketplaceMarks") or {})


def test_partially_refunded_return_recomputes_order_basis(returns_env):
    _settle(returns_env, sale_status="partially_refunded")
    returns_env.sale.financials = {
        **returns_env.sale.financials,
        "refunds": "10.00",
        "order_basis": sales_ledger.order_basis(returns_env.sale),
    }
    returns_env.db.commit()
    response = _return(returns_env, refund_cents=None, return_shipping_cents=0)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sale"]["order_status"] == "refunded"
    assert body["sale"]["financials_stale"] is False
    returns_env.db.expire_all()
    sale = returns_env.db.get(MarketplaceSale, returns_env.sale.id)
    assert sale.financials["order_basis"] == sales_ledger.order_basis(sale)


def test_paid_sale_return_rejects_zero_refund(returns_env):
    _settle(returns_env)
    for refund in (0, None):
        response = _return(returns_env, refund_cents=refund)
        assert response.status_code == 422, response.text
    returns_env.db.expire_all()
    conv = returns_env.db.get(Conversation, "coat")
    assert conv.status == "sold" and conv.settled_at is not None


def test_deleting_sale_removes_return_expense(returns_env):
    _settle(returns_env)
    returns_env.sale.source = "seller"
    returns_env.db.commit()
    first = _return(returns_env)
    assert first.status_code == 200, first.text
    assert returns_env.db.query(BusinessExpense).count() == 1
    deleted = returns_env.client.delete(
        f"/api/sales-ledger/{returns_env.sale.id}",
        params={"expected_revision": first.json()["sale"]["financial_revision"]},
    )
    assert deleted.status_code == 200, deleted.text
    assert returns_env.db.query(SaleReturn).count() == 0
    assert returns_env.db.query(BusinessExpense).count() == 0


def test_restocked_imported_sold_item_is_not_stuck_sold(returns_env):
    returns_env.conv.notes = json.dumps({"vendooStatus": "sold"})
    returns_env.db.commit()
    _settle(returns_env)
    response = _return(returns_env, refund_cents=4550, return_shipping_cents=0)
    assert response.status_code == 200, response.text
    returns_env.db.expire_all()
    conv = returns_env.db.get(Conversation, "coat")
    assert conv.status != "sold"
    assert conv.settled_at is None
    assert json.loads(conv.notes or "{}")["vendooStatus"] != "sold"


def test_seller_entered_marketplace_return_refund_can_be_corrected(returns_env):
    _settle(returns_env)
    returns_env.sale.financials = {
        **returns_env.sale.financials,
        "source": "marketplace",
        "order_basis": sales_ledger.order_basis(returns_env.sale),
    }
    returns_env.db.commit()
    first = _return(returns_env, refund_cents=4550, return_shipping_cents=0)
    assert first.status_code == 200, first.text
    corrected = returns_env.client.post(
        f"/api/sales-ledger/{returns_env.sale.id}/return",
        json={
            "reason": "damaged",
            "restock": True,
            "refund_cents": 4000,
            "return_shipping_cents": 0,
            "expected_revision": first.json()["sale"]["financial_revision"],
        },
    )
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["sale"]["financials"]["refunds"] == "40.00"


def test_marketplace_provided_refund_still_cannot_be_overwritten(returns_env):
    _settle(returns_env, sale_status="refunded")
    returns_env.sale.source = "marketplace"
    returns_env.sale.financials = {
        **returns_env.sale.financials,
        "source": "marketplace",
        "refunds": "10.00",
        "order_basis": sales_ledger.order_basis(returns_env.sale),
    }
    returns_env.db.commit()
    response = _return(
        returns_env,
        expected_revision=returns_env.sale.financial_revision,
        refund_cents=2000,
        return_shipping_cents=0,
    )
    assert response.status_code == 422, response.text


def test_marketplace_sync_cannot_undo_return_with_marketplace_financials(
    returns_env,
):
    _settle(returns_env, sale_status="refunded")
    returns_env.sale.source = "marketplace"
    returns_env.sale.financials = {
        **returns_env.sale.financials,
        "source": "marketplace",
        "refunds": "10.00",
        "order_basis": sales_ledger.order_basis(returns_env.sale),
    }
    returns_env.db.commit()
    response = _return(
        returns_env,
        refund_cents=None,
        return_shipping_cents=0,
        expected_revision=returns_env.sale.financial_revision,
    )
    assert response.status_code == 200, response.text
    paid_order = Order(
        returns_env.sale.order_id,
        "paid",
        False,
        returns_env.sale.sold_at,
        "USD",
        {
            field: Decimal("0.00")
            for field in (
                "item_revenue",
                "shipping_credit",
                "refunds",
                "fees",
                "shipping_cost",
            )
        },
        (Line(returns_env.sale.line_id, "123456789012", (), Decimal("1"), None),),
    )
    order_history.save_orders(
        returns_env.db,
        "ebay",
        [paid_order],
        datetime.now(UTC).replace(tzinfo=None),
    )
    returns_env.db.expire_all()
    sale = returns_env.db.get(MarketplaceSale, returns_env.sale.id)
    conv = returns_env.db.get(Conversation, "coat")
    assert sale.order_status == "refunded"
    assert sale.financials["refunds"] == "10.00"
    assert sale.financials["order_basis"] == sales_ledger.order_basis(sale)
    assert conv.status != "sold" and conv.settled_at is None
