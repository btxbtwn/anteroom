import csv
import json
from datetime import UTC, datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base, get_db, load_models
from anteroom.main import app
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ListingRepo
from anteroom.services import marketplace_accounts


@pytest.fixture
def ledger(monkeypatch):
    from anteroom.services import user_settings

    settings = {}
    monkeypatch.setattr(user_settings, "read_settings", lambda: settings.copy())
    monkeypatch.setattr(user_settings, "update_settings", lambda mutate: mutate(settings))
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(Conversation(id="coat", title="Wool coat", status="active", notes='{"private":"never-export"}'))
    db.commit()
    listing_persistence.save_revision(db, "coat", {"title": "Wool coat", "price": 45.5, "quantity": 3, "cost": 5, "sku": "COAT-1", "description": "Wool coat"}, "user")
    sale = MarketplaceSale(marketplace="ebay", order_id="order", line_id="line", listing_id="123456789012", quantity=2, conversation_id="coat")
    db.add(sale)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    remote = AsyncMock(side_effect=AssertionError("Local ledger must never contact a marketplace"))
    monkeypatch.setattr(marketplace_accounts, "etsy_api", remote)
    monkeypatch.setattr(marketplace_accounts, "autodelist_for_sales", remote)
    client = TestClient(app)
    yield SimpleNamespace(client=client, db=db, sale=sale, remote=remote)
    remote.assert_not_called()
    client.close()
    app.dependency_overrides.pop(get_db, None)
    db.close()
    engine.dispose()


def filters():
    today = datetime.now(UTC).date()
    return {"start": (today - timedelta(days=29)).isoformat(), "end": today.isoformat()}


def record(ledger):
    response = ledger.client.get(f"/api/sales-ledger/{ledger.sale.id}")
    assert response.status_code == 200, response.text
    return response.json()


def save(ledger, **changes):
    current = record(ledger)
    body = {"currency": "USD", "item_revenue": "45.50", "shipping_credit": "5.00", "refunds": "2.00", "fees": "6.25",
            "shipping_cost": "4.10", "item_cost": "10.00", "expected_revision": current["financial_revision"],
            "expected_order_basis": current["order_basis"], **changes}
    return ledger.client.put(f"/api/sales-ledger/{ledger.sale.id}/financials", json=body)


def report(ledger, **params):
    response = ledger.client.get("/api/sales-ledger", params={**filters(), **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_search_filters_all_records_and_the_export_not_only_the_current_page(ledger):
    for index in range(55):
        ledger.db.add(MarketplaceSale(marketplace="ebay", order_id=f"search-order-{index}", line_id="1", conversation_id="coat"))
    ledger.db.commit()
    page = report(ledger, q="search-order-54")
    assert page["summary"]["lines"] == 1 and len(page["rows"]) == 1
    assert page["rows"][0]["order_id"] == "search-order-54"
    response = ledger.client.get("/api/sales-ledger/export/sales.csv", params={**filters(), "q": "search-order-54"})
    exported = list(csv.DictReader(StringIO(response.text.lstrip("\ufeff"))))
    assert len(exported) == 1 and exported[0]["order_id"] == "search-order-54"


def test_attention_filters_distinguish_unknown_profit_from_a_loss(ledger):
    assert report(ledger, attention="missing")["summary"]["lines"] == 1
    assert report(ledger, attention="loss")["rows"] == []
    assert save(ledger, item_cost="100").status_code == 200
    page = report(ledger, attention="loss")
    assert page["summary"]["lines"] == 1 and page["rows"][0]["profit"] == "-61.85"
    assert report(ledger, attention="review")["rows"] == []
    response = ledger.client.get("/api/sales-ledger", params={**filters(), "attention": "invalid"})
    assert response.status_code == 422


def imported_sale(ledger, **changes):
    conv = ledger.db.get(Conversation, "coat")
    conv.notes = json.dumps({"vendooStatus": "sold", "vendooSale": {
        "price": 45.5, "cost": 10, "fees": 6.25, "shippingCost": 4.1,
        "shippingCredit": 5, "marketplace": "ebay",
        "soldAt": datetime.now(UTC).isoformat(), **changes,
    }})
    ledger.db.commit()


def test_vendoo_amounts_are_frozen_on_matching_order(ledger):
    imported_sale(ledger)
    row = report(ledger)["rows"][0]
    assert row["financials"]["fees"] == "6.25"
    assert row["profit"] == "20.15"
    from anteroom.services.inventory_analytics import load_rows

    analytics_sale = next(item for item in load_rows(ledger.db) if item.sale_id == ledger.sale.id)
    assert float(row["profit"]) == round(analytics_sale.profit, 2)
    assert record(ledger)["financials"] == row["financials"]
    assert ledger.sale.financials["source"] == "vendoo"
    assert report(ledger)["summary"]["lines"] == 1


def test_vendoo_only_sale_is_visible_in_records_and_csv(ledger):
    imported_sale(ledger, marketplace="poshmark")
    rows = report(ledger, marketplace="poshmark")["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["source"] == "vendoo"
    assert row["profit"] == "30.15"
    assert ledger.client.get(f"/api/sales-ledger/{row['id']}").json() == row
    csv_response = ledger.client.get("/api/sales-ledger/export/sales.csv", params={**filters(), "marketplace": "poshmark"})
    exported = list(csv.DictReader(StringIO(csv_response.text.lstrip("\ufeff"))))
    assert len(exported) == 1 and exported[0]["profit"] == "30.15"
    assert ledger.db.query(MarketplaceSale).count() == 2


def test_frozen_vendoo_sale_does_not_read_later_note_changes(ledger):
    imported_sale(ledger, marketplace="poshmark")
    original = report(ledger, marketplace="poshmark")["rows"][0]
    imported_sale(ledger, marketplace="poshmark", fees=999, price=999)
    frozen = report(ledger, marketplace="poshmark")["rows"][0]
    assert frozen["financials"] == original["financials"]
    assert frozen["id"] == original["id"]
    assert ledger.db.query(MarketplaceSale).count() == 2


def test_marketplace_order_keeps_seller_corrections_when_replacing_manual_sale(ledger):
    from decimal import Decimal

    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.order_history import Line, Order, save_orders

    slug = "shop-wool-coat-136d"
    ledger.sale.marketplace = "depop"
    ledger.sale.source = "seller"
    ledger.sale.listing_id = slug
    ledger.db.commit()
    MarketplaceListingRepo(ledger.db).save("coat", "depop", {
        "state": "published", "listing_url": f"https://www.depop.com/products/{slug}/",
    })
    assert save(ledger).status_code == 200
    corrected = dict(ledger.sale.financials)
    order = Order("receipt", "paid", False, datetime.now(UTC).replace(tzinfo=None), "USD",
                  {field: Decimal("1") for field in
                   ("item_revenue", "shipping_credit", "refunds", "fees", "shipping_cost")},
                  (Line("receipt-line", slug, (), Decimal("1"), None),))
    result = save_orders(ledger.db, "depop", [order], datetime.now(UTC).replace(tzinfo=None))
    assert result["replaced"] == 1
    sale = ledger.db.query(MarketplaceSale).one()
    assert sale.order_id == "receipt"
    assert sale.financials["source"] == "seller"
    for field in ("item_revenue", "fees", "item_cost", "shipping_cost"):
        assert sale.financials[field] == corrected[field]


def test_an_order_reread_unchanged_keeps_an_open_ledger_edit_valid(ledger):
    """Each order-history read restamps the open orders it sees; only a real change stops an older editor (#2496)."""
    from decimal import Decimal

    from anteroom.services.order_history import Line, Order, save_orders

    slug = "shop-wool-coat-136d"
    ledger.sale.marketplace, ledger.sale.order_id, ledger.sale.line_id, ledger.sale.listing_id = "depop", "receipt", "line", slug
    ledger.db.commit()
    sold = datetime.now(UTC).replace(tzinfo=None, microsecond=0) - timedelta(days=1)

    def read(revenue="40.00"):
        totals = {field: Decimal("0") for field in ("shipping_credit", "refunds", "fees", "shipping_cost")}
        order = Order("receipt", "paid", False, sold, "USD",
                      {**totals, "item_revenue": Decimal(revenue)}, (Line("line", slug, (), Decimal("1"), None),))
        save_orders(ledger.db, "depop", [order], datetime.now(UTC).replace(tzinfo=None))

    read()
    opened = record(ledger)
    read()  # Nothing new: the order is restamped as seen again.
    assert record(ledger)["financial_revision"] == opened["financial_revision"]
    assert not record(ledger)["financials_stale"]
    body = {**opened["financials"], "item_cost": "12.00", "expected_revision": opened["financial_revision"],
            "expected_order_basis": opened["order_basis"]}
    saved = ledger.client.put(f"/api/sales-ledger/{ledger.sale.id}/financials", json=body)
    assert saved.status_code == 200, saved.text

    opened = record(ledger)
    ledger.sale.financials = {**ledger.sale.financials, "source": "marketplace"}
    ledger.db.commit()
    read("38.00")  # New amounts from the marketplace: the older editor must reload.
    body = {**opened["financials"], "expected_revision": opened["financial_revision"],
            "expected_order_basis": opened["order_basis"]}
    assert ledger.client.put(f"/api/sales-ledger/{ledger.sale.id}/financials", json=body).status_code == 409


def test_local_financials_take_precedence_and_missing_vendoo_fees_stay_unknown(ledger):
    imported_sale(ledger, fees=None)
    row = report(ledger)["rows"][0]
    assert row["financials"]["fees"] is None and row["profit"] is None
    assert save(ledger).json()["profit"] == "28.15"
    assert report(ledger)["rows"][0]["profit"] == "28.15"


def test_inventory_reports_missing_sale_fields_and_clears_them_when_recorded(ledger):
    imported_sale(ledger, fees=None, shippingCost=None)
    response = ledger.client.get("/api/conversations")
    assert response.status_code == 200, response.text
    coat = next(row for row in response.json() if row["id"] == "coat")
    assert coat["missing_sale_data"] == ["fees", "shipping you paid"]
    assert report(ledger)["rows"][0]["missing_sale_data"] == ["fees", "shipping you paid"]
    save(ledger)
    assert ledger.client.get("/api/conversations/coat").json()["missing_sale_data"] == []
    assert ledger.client.get("/api/conversations").json()[0]["missing_sale_data"] == []


def test_imported_sale_is_editable_locally_and_preserves_corrections(ledger):
    imported_sale(ledger, marketplace="poshmark")
    row = report(ledger, marketplace="poshmark")["rows"][0]
    result = ledger.client.put(f"/api/sales-ledger/{row['id']}/financials", json={
        **row["financials"], "expected_revision": row["financial_revision"], "expected_order_basis": row["order_basis"],
    })
    assert result.status_code == 200, result.text
    assert result.json()["profit"] == "30.15"
    assert result.json()["financial_revision"] == row["financial_revision"] + 1
    assert ledger.db.query(MarketplaceSale).count() == 2
    assert ledger.client.put(f"/api/sales-ledger/{row['id']}/financials", json={
        **row["financials"], "expected_revision": 0, "expected_order_basis": row["order_basis"],
    }).status_code == 409
    imported_sale(ledger, marketplace="poshmark", fees=7)
    assert ledger.client.get(f"/api/sales-ledger/{row['id']}").json()["financials"]["fees"] == "6.25"


def test_matching_uses_all_orders_before_filtering_by_date(ledger):
    imported_sale(ledger, soldAt="2020-01-01T12:00:00Z")
    older = MarketplaceSale(marketplace="ebay", order_id="old", line_id="old-line", conversation_id="coat",
                            sold_at=datetime(2020, 1, 1), received_at=datetime(2020, 1, 1))
    ledger.db.add(older)
    ledger.db.commit()
    assert report(ledger)["rows"][0]["financials"] is None
    rows = report(ledger, start="2020-01-01", end="2020-01-01")["rows"]
    assert len(rows) == 1 and rows[0]["id"] == older.id and rows[0]["profit"] == "30.15"


def test_cleared_marketplace_listing_does_not_flag_complete_vendoo_sale(ledger):
    imported_sale(ledger)
    ledger.db.add(MarketplaceSale(marketplace="depop", order_id="cleared", line_id="cleared", conversation_id="coat"))
    ledger.db.commit()
    assert ledger.client.get("/api/conversations").json()[0]["missing_sale_data"] == []


def test_import_uses_the_same_recorded_item_cost_as_analytics(ledger):
    imported_sale(ledger, cost=None)
    row = report(ledger)["rows"][0]
    # The saved listing costs $5 per unit and this order has two units.
    assert float(row["financials"]["item_cost"]) == 10
    assert row["profit"] == "30.15"
    assert "cost of goods" not in row["missing_sale_data"]


def test_import_dates_are_filtered_in_utc_and_unknown_dates_are_flagged(ledger):
    imported_sale(ledger, soldAt="2020-01-01T23:30:00-06:00")
    rows = report(ledger, start="2020-01-02", end="2020-01-02")["rows"]
    assert len(rows) == 1 and rows[0]["sold_at"] == "2020-01-02T05:30:00+00:00"
    imported_sale(ledger, soldAt=None)
    assert record(ledger)["sold_at"] == rows[0]["sold_at"]


def test_imported_sale_can_fill_missing_amounts_and_date_without_vendoo(ledger):
    from anteroom.services.inventory_analytics import load_rows

    ledger.db.delete(ledger.sale)
    ledger.db.commit()
    imported_sale(ledger, marketplace="poshmark", fees=None, soldAt=None)
    row = report(ledger, marketplace="poshmark")["rows"][0]
    response = ledger.client.put(f"/api/sales-ledger/{row['id']}/financials", json={
        **row["financials"], "fees": "8", "sold_on": "2020-03-04",
        "expected_revision": row["financial_revision"], "expected_order_basis": row["order_basis"],
    })
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["profit"] == "28.4" and saved["missing_sale_data"] == []
    assert saved["sold_at"].startswith("2020-03-04")
    assert report(ledger, marketplace="poshmark", start="2020-03-04", end="2020-03-04")["summary"]["lines"] == 1
    analytics = next(item for item in load_rows(ledger.db) if item.sale_id == row["id"])
    assert analytics.sold_at.date().isoformat() == "2020-03-04"
    assert round(analytics.profit, 2) == 28.4
    assert ledger.client.get("/api/conversations/coat").json()["missing_sale_data"] == []


def test_amounts_only_save_keeps_the_sellers_date_override(ledger):
    imported_sale(ledger, marketplace="poshmark")
    row = report(ledger, marketplace="poshmark")["rows"][0]

    def put(row, **changes):
        body = {key: value for key, value in row["financials"].items() if key != "sold_on"}
        response = ledger.client.put(f"/api/sales-ledger/{row['id']}/financials", json={
            **body, **changes,
            "expected_revision": row["financial_revision"], "expected_order_basis": row["order_basis"],
        })
        assert response.status_code == 200, response.text
        return response.json()

    dated = put(row, sold_on="2020-03-04")
    kept = put(dated, fees="9")
    stored = ledger.db.get(MarketplaceSale, row["id"], populate_existing=True)
    assert stored.financials["sold_on"] == "2020-03-04"
    assert kept["sold_at"].startswith("2020-03-04")

    cleared = put(kept, sold_on=None)
    put(cleared, fees="7")
    stored = ledger.db.get(MarketplaceSale, row["id"], populate_existing=True)
    assert "sold_on" in stored.financials and stored.financials["sold_on"] is None
    assert stored.sold_at is None


def test_imported_sale_rejects_changes_from_an_outdated_import(ledger):
    imported_sale(ledger, marketplace="poshmark")
    row = report(ledger, marketplace="poshmark")["rows"][0]
    imported_sale(ledger, marketplace="poshmark", fees=10)
    result = ledger.client.put(f"/api/sales-ledger/{row['id']}/financials", json={
        **row["financials"], "expected_revision": 0, "expected_order_basis": row["order_basis"],
    })
    assert result.status_code == 409
    assert ledger.db.query(MarketplaceSale).count() == 2


def test_local_unknown_amounts_are_not_replaced_with_old_imported_amounts(ledger):
    from anteroom.services.inventory_analytics import load_rows

    imported_sale(ledger)
    response = save(ledger, fees=None, item_cost=None, item_revenue=None)
    assert response.status_code == 200
    row = next(item for item in load_rows(ledger.db) if item.sale_id == ledger.sale.id)
    assert row.fees is None and row.sold_price is None
    # With no item cost of its own, the sale uses the item's cost: $10 from Vendoo for each of two units.
    assert row.cost == 20


def test_financials_are_saved_on_the_existing_line_and_use_exact_decimal_totals(ledger):
    response = save(ledger)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["net_revenue"] == "48.50" and row["profit"] == "28.15"
    assert row["financial_revision"] == 1 and row["financials_stale"] is False
    assert ledger.db.query(MarketplaceSale).count() == 1
    assert ListingRepo(ledger.db).get_revisions("coat")[0].listing_json["quantity"] == 3
    totals = report(ledger)["summary"]
    assert totals["currencies"][0]["profit"] == "28.15"
    assert totals["currencies"][0]["profit_known"] == 1


def test_unknown_amounts_remain_unknown_and_explicit_zero_is_known(ledger):
    assert record(ledger)["profit"] is None
    assert save(ledger, fees=None).json()["profit"] is None
    assert report(ledger)["summary"]["currencies"][0]["profit"] is None
    row = save(ledger, fees="0", refunds="0", shipping_cost="0", item_cost="0", shipping_credit="0").json()
    assert row["profit"] == "45.50"


def test_net_fee_credits_are_supported_without_floating_point_roundoff(ledger):
    row = save(ledger, item_revenue="0.1", shipping_credit="0.2", refunds="0", fees="-0.01", shipping_cost="0", item_cost="0").json()
    assert row["net_revenue"] == "0.3" and row["profit"] == "0.31"


def test_currencies_are_never_combined(ledger):
    save(ledger)
    other = MarketplaceSale(marketplace="etsy", order_id="other", line_id="other", listing_id="555")
    ledger.db.add(other)
    ledger.db.commit()
    row = ledger.client.get(f"/api/sales-ledger/{other.id}").json()
    body = {"currency": "EUR", "item_revenue": "10", "shipping_credit": "0", "refunds": "0", "fees": "1", "shipping_cost": "0", "item_cost": "2",
            "expected_revision": 0, "expected_order_basis": row["order_basis"]}
    assert ledger.client.put(f"/api/sales-ledger/{other.id}/financials", json=body).status_code == 200
    totals = report(ledger)["summary"]
    assert [(group["currency"], group["profit"]) for group in totals["currencies"]] == [("EUR", "7"), ("USD", "28.15")]
    assert totals["unmatched"] == 1


def test_stale_financial_editor_cannot_overwrite_another_edit(ledger):
    before = record(ledger)
    assert save(ledger).status_code == 200
    result = save(ledger, expected_revision=before["financial_revision"], item_revenue="99")
    assert result.status_code == 409
    assert record(ledger)["financials"]["item_revenue"] == "45.50"


@pytest.mark.parametrize("change", [{"quantity": 3}, {"order_status": "refunded"}, {"conversation_id": None}])
def test_order_changes_require_review_and_prevent_an_old_editor_saving(ledger, change):
    assert save(ledger).status_code == 200
    before = record(ledger)
    for key, value in change.items():
        setattr(ledger.sale, key, value)
    ledger.db.commit()
    result = save(ledger, expected_order_basis=before["order_basis"])
    assert result.status_code == 409
    current = record(ledger)
    assert current["financials_stale"] and current["profit"] is None
    assert report(ledger)["summary"]["needs_review"] == 1
    assert save(ledger).json()["financials_stale"] is False


@pytest.mark.parametrize("change", [{"fees": "NaN"}, {"item_revenue": "Infinity"}, {"item_cost": "-1"}, {"refunds": "1e3"},
    {"item_revenue": 45.5}, {"fees": True}, {"currency": "usd"}, {"currency": "US"}, {"private": "never-export"}])
def test_invalid_financial_data_is_rejected_without_changing_any_record(ledger, change):
    assert save(ledger, **change).status_code == 422
    assert record(ledger)["financial_revision"] == 0


def test_dismissed_and_refunded_orders_remain_visible_without_reopening_alerts(ledger):
    ledger.sale.state = "dismissed"
    ledger.sale.order_status = "refunded"
    ledger.db.commit()
    assert save(ledger, refunds="45.50").status_code == 200
    row = report(ledger)["rows"][0]
    assert row["alert_state"] == "dismissed" and row["order_status"] == "refunded"
    assert ledger.db.query(MarketplaceSale).one().state == "dismissed"


def test_pagination_and_export_cover_the_same_full_filtered_dataset(ledger):
    for index in range(54):
        ledger.db.add(MarketplaceSale(marketplace="etsy", order_id=f"order-{index}", line_id="line", listing_id="555"))
    ledger.db.commit()
    first, second = report(ledger), report(ledger, page=2)
    assert len(first["rows"]) == 50 and len(second["rows"]) == 5
    assert first["summary"]["lines"] == 55 and first["has_more"] and not second["has_more"]
    response = ledger.client.get("/api/sales-ledger/export/sales.csv", params=filters())
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 55
    filtered = report(ledger, marketplace="ebay")
    assert filtered["summary"]["lines"] == 1
    assert ledger.client.get("/api/sales-ledger", params={**filters(), "page": 0}).status_code == 422


def test_csv_preserves_unknowns_and_numeric_fee_credits_while_neutralizing_text_formulas(ledger):
    ledger.db.get(Conversation, "coat").title = '=HYPERLINK("https://attacker.test")'
    ledger.db.commit()
    save(ledger, fees="-1.25", item_cost=None)
    response = ledger.client.get("/api/sales-ledger/export/sales.csv", params=filters())
    row = next(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert row["title"].startswith("'=")
    assert row["fees"] == "-1.25" and row["item_cost"] == "10" and row["profit"] == "35.65"
    assert "never-export" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_inventory_export_uses_current_local_values_and_only_validated_clean_links(ledger):
    MarketplaceListingRepo(ledger.db).save("coat", "ebay", {"state": "published", "listing_url": "https://www.ebay.com/itm/123456789012?private=never-export"})
    response = ledger.client.get("/api/sales-ledger/export/inventory.csv")
    row = next(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert row["local_quantity"] == "3" and row["recorded_cost"] == "5.0"
    assert row["saved_ebay_url"] == "https://www.ebay.com/itm/123456789012"
    assert "never-export" not in response.text and "notes" not in row
    assert set(row) >= {"conversation_id", "title", "description", "local_status", "sku", "price"}


def test_date_filters_are_utc_and_export_errors_remain_json(ledger):
    assert ledger.client.get("/api/sales-ledger", params={"start": "2000-02-02", "end": "2000-01-01"}).status_code == 422
    assert ledger.client.get("/api/sales-ledger/export/sales.csv", params={**filters(), "marketplace": "vendoo"}).status_code == 422
    assert ledger.client.get("/api/sales-ledger/missing").status_code == 404


def test_mark_as_sold_amounts_make_a_complete_record_using_the_items_cost_of_goods(ledger):
    sold_on = datetime.now(UTC).date().isoformat()
    response = ledger.client.post("/api/conversations/coat/marketplace-listings/sold", json={
        "marketplace": "other", "sold_on": sold_on, "quantity": 1, "currency": "USD", "item_revenue": "40",
        "shipping_credit": "5", "fees": "4", "shipping_cost": "6", "request_id": "a" * 32})
    assert response.status_code == 200, response.text
    sale = response.json()["sale"]
    # Exactly what the form took, plus the item's $5 Cost of Goods; no refund was asked for.
    assert {key: sale["financials"][key] for key in ("item_revenue", "shipping_credit", "fees", "shipping_cost", "item_cost")} == {
        "item_revenue": "40", "shipping_credit": "5", "fees": "4", "shipping_cost": "6", "item_cost": "5"}
    assert sale["missing_sale_data"] == [] and sale["profit"] == "30"
    assert sale["sold_at"].startswith(sold_on)


def test_record_form_keeps_amounts_it_does_not_show(ledger):
    assert save(ledger, refunds="2.00", item_cost="7").status_code == 200
    current = record(ledger)
    response = ledger.client.put(f"/api/sales-ledger/{ledger.sale.id}/financials", json={
        "currency": "USD", "item_revenue": "50", "shipping_credit": "0", "fees": "5", "shipping_cost": "4",
        "expected_revision": current["financial_revision"], "expected_order_basis": current["order_basis"]})
    assert response.status_code == 200, response.text
    saved = response.json()["financials"]
    assert saved["refunds"] == "2.00" and saved["item_cost"] == "7" and saved["item_revenue"] == "50"


def _sold_hat(ledger, *, with_order: bool):
    ledger.db.add(Conversation(id="hat", title="Felt hat", status="active", notes="{}"))
    ledger.db.commit()
    listing_persistence.save_revision(ledger.db, "hat", {"title": "Felt hat", "price": 20, "quantity": 1, "description": "Felt hat"}, "user")
    if with_order:
        ledger.db.add(MarketplaceSale(id="hat-order", marketplace="ebay", order_id="hat-order", line_id="hat-line",
                                      listing_id="222222222222", conversation_id="hat"))
    # Clearing the other listings after the sale reads each of them as sold: a listing, not an order.
    for marketplace, listing in (("poshmark", "p1"), ("mercari", "m1")):
        ledger.db.add(MarketplaceSale(id=f"hat-{marketplace}", marketplace=marketplace, order_id=listing, line_id=listing,
                                      listing_id=listing, conversation_id="hat"))
    ledger.db.commit()


def test_cleared_listings_of_a_sold_item_are_not_extra_sale_records(ledger):
    _sold_hat(ledger, with_order=True)
    hat = [row["id"] for row in report(ledger)["rows"] if row["conversation_id"] == "hat"]
    assert hat == ["hat-order"]
    assert report(ledger)["summary"]["lines"] == 2
    assert ledger.client.get("/api/sales-ledger/hat-mercari").status_code == 404


def test_a_sold_item_with_only_cleared_listings_keeps_one_sale_record(ledger):
    _sold_hat(ledger, with_order=False)
    hat = [row["id"] for row in report(ledger)["rows"] if row["conversation_id"] == "hat"]
    assert len(hat) == 1


def _sold_once_twice(ledger):
    """A sold one-unit item whose Etsy sale is on the ledger as the kept Vendoo copy and as Etsy's order."""
    from datetime import datetime as dt

    ledger.db.add(Conversation(id="blouse", title="Paisley blouse", status="active", notes="{}"))
    ledger.db.commit()
    listing_persistence.save_revision(ledger.db, "blouse", {"title": "Paisley blouse", "price": 18, "quantity": 1, "description": "Paisley blouse"}, "user")
    ledger.db.add(MarketplaceSale(id="vendoo-blouse", marketplace="etsy", order_id="Vendoo import", line_id="blouse", listing_id=None,
                                  quantity=1, order_status="paid", source="vendoo", state="dismissed", conversation_id="blouse",
                                  sold_at=dt(2026, 10, 24, 12), financials={"currency": "USD", "item_revenue": "18", "source": "vendoo"}))
    ledger.db.add(MarketplaceSale(id="etsy-blouse", marketplace="etsy", order_id="4211998766", line_id="5263428371", listing_id="4400000001",
                                  quantity=1, conversation_id="blouse", sold_at=dt(2026, 10, 24, 15)))
    ledger.db.commit()


def test_a_kept_vendoo_sale_and_the_marketplace_order_for_it_count_once(ledger):
    from anteroom.services.inventory_analytics import load_rows
    from anteroom.services.item_status import status_for

    _sold_once_twice(ledger)
    sold = [row for row in load_rows(ledger.db) if row.conversation_id == "blouse" and row.status == "sold"]
    assert [row.sale_id for row in sold] == ["etsy-blouse"]
    assert status_for(ledger.db, "blouse", {}).units_sold == 1
    rows = report(ledger, start="1970-01-01")["rows"]
    assert [row["id"] for row in rows if row["conversation_id"] == "blouse"] == ["etsy-blouse"]


def test_archived_historical_sales_omit_vendoo_copy(ledger):
    from datetime import datetime as dt

    from anteroom.services.vendoo_sales_archive import LEGACY_ORDER_ID, ORDER_ID, archive

    assert "vendoo" not in ORDER_ID.lower()
    ledger.db.add(Conversation(id="legacy-sold", title="Vintage denim jacket", status="active",
                               notes='{"vendooStatus":"sold","vendooSale":{"price":42,"marketplace":"poshmark","soldAt":"2026-10-01T12:00:00Z"}}'))
    ledger.db.add(Conversation(id="legacy-row", title="Wool scarf", status="active", notes="{}"))
    ledger.db.add(MarketplaceSale(id="vendoo-legacy-row", marketplace="ebay", order_id=LEGACY_ORDER_ID, line_id="legacy-row",
                                  listing_id=None, quantity=1, order_status="paid", source="vendoo", state="dismissed",
                                  conversation_id="legacy-row", sold_at=dt(2026, 10, 2, 12),
                                  financials={"currency": "USD", "item_revenue": "25", "source": "vendoo"}))
    ledger.db.commit()
    assert archive(ledger.db) >= 1
    rows = {row["conversation_id"]: row for row in report(ledger, start="1970-01-01")["rows"]}
    assert rows["legacy-sold"]["order_id"] == ORDER_ID
    assert rows["legacy-row"]["order_id"] == ORDER_ID
    assert "vendoo" not in rows["legacy-sold"]["order_id"].lower()
    assert "vendoo" not in rows["legacy-row"]["order_id"].lower()


def test_an_ebay_line_saved_under_both_id_forms_counts_once(ledger):
    from anteroom.services.item_status import paid_lines

    for sale_id, line_id in (("long", "377487606253-10087353543813"), ("short", "10087353543813")):
        ledger.db.add(MarketplaceSale(id=sale_id, marketplace="ebay", order_id="13-15364-10317", line_id=line_id,
                                      listing_id="377487606253", conversation_id="coat"))
    ledger.db.commit()
    assert sorted(line.id for line in paid_lines(ledger.db)["coat"]) == sorted([ledger.sale.id, "long"])
    ids = [row["id"] for row in report(ledger)["rows"]]
    assert "short" not in ids and "long" in ids


@pytest.mark.parametrize("reverse", [False, True])
def test_ebay_duplicate_index_preserves_suffix_and_order_boundaries(reverse):
    from anteroom.services.item_status import repeated_lines

    class CountedId(str):
        comparisons = 0

        def endswith(self, *args):
            CountedId.comparisons += 1
            return super().endswith(*args)

    def line(identity, order, line_id, marketplace="ebay", source="marketplace"):
        return MarketplaceSale(id=identity, order_id=order, line_id=CountedId(line_id),
                               marketplace=marketplace, source=source, received_at=datetime(2026, 1, 1))

    lines = [line(str(i), "order", f"item-{i}") for i in range(100)]
    lines += [line("bare", "order", "0"), line("nested", "order", "prefix-item-1"),
              line("other-order", "different", "2"), line("other-market", "order", "3", "etsy"),
              line("same-id", "order", "item-4"), line("partial", "order", "tem-5"),
              line("import", "order", "6", source="manual")]
    if reverse:
        lines.reverse()
    assert repeated_lines(lines) == {"bare", "1"}
    # Bound pair comparisons without depending on wall-clock scheduling.
    assert CountedId.comparisons <= 4 * len(lines)


def test_a_vendoo_sale_from_before_a_relist_still_counts(ledger):
    from datetime import datetime as dt

    from anteroom.services.item_status import paid_lines

    _sold_once_twice(ledger)
    ledger.db.get(MarketplaceSale, "vendoo-blouse").sold_at = dt(2026, 3, 1, 12)
    ledger.db.commit()
    assert sorted(line.id for line in paid_lines(ledger.db)["blouse"]) == ["etsy-blouse", "vendoo-blouse"]


@pytest.mark.parametrize("cost", [0, 5, None])
def test_listing_cost_is_known_before_sale_financials_are_recorded(ledger, cost):
    listing_persistence.save_revision(ledger.db, "coat", {"title": "Wool coat", "cost": cost}, "user")
    row = report(ledger)["rows"][0]
    assert ("cost of goods" in row["missing_sale_data"]) == (cost is None)
    assert "fees" in row["missing_sale_data"]
    missing = ledger.client.get("/api/conversations/coat").json()["missing_sale_data"]
    assert ("cost of goods" in missing) == (cost is None)


@pytest.mark.parametrize("value,message", [
    ("-5", "Use a decimal amount with up to four decimal places. Only net fees may be negative."),
    (5, "Enter money as a decimal string."),
])
def test_invalid_money_reports_seller_instruction_without_validator_prefix(value, message):
    from pydantic import ValidationError
    from anteroom.services.sales_ledger import FinancialEntry

    valid = FinancialEntry(currency="USD", shipping_credit="5.1250", fees="-1.50")
    assert (valid.shipping_credit, valid.fees) == ("5.1250", "-1.50")
    with pytest.raises(ValidationError) as failed:
        FinancialEntry(currency="USD", shipping_credit=value)
    assert failed.value.errors()[0]["msg"] == message


def test_sales_ledger_respects_seller_timezone(ledger):
    # A sale at 2026-10-20 04:30 UTC is Oct 19 at 11:30 PM CDT (UTC-5).
    prior = MarketplaceSale(
        marketplace="depop", order_id="tz-prior", line_id="tz-prior-1", listing_id="l-prior",
        quantity=1, order_status="paid", source="marketplace", state="dismissed",
        conversation_id="coat",
        sold_at=datetime(2026, 10, 19, 3, 0),
        received_at=datetime(2026, 10, 19, 3, 0),
    )
    evening = MarketplaceSale(
        marketplace="etsy", order_id="tz-evening", line_id="tz-evening-1", listing_id="l-evening",
        quantity=1, order_status="paid", source="marketplace", state="dismissed",
        conversation_id="coat",
        sold_at=datetime(2026, 10, 20, 4, 30),
        received_at=datetime(2026, 10, 20, 4, 30),
    )
    ledger.db.add_all([prior, evening])
    ledger.db.commit()

    response = ledger.client.get(
        "/api/sales-ledger",
        params={"start": "2026-10-19", "end": "2026-10-19", "timezone": "America/Chicago"},
    )
    assert response.status_code == 200
    order_ids = [row["order_id"] for row in response.json()["rows"]]
    assert "tz-evening" in order_ids
    assert "tz-prior" not in order_ids

    # Saving amounts without changing sold_on keeps the marketplace timestamp intact.
    evening_row = next(row for row in response.json()["rows"] if row["order_id"] == "tz-evening")
    saved = ledger.client.put(
        f"/api/sales-ledger/{evening_row['id']}/financials",
        params={"timezone": "America/Chicago"},
        json={
            "currency": "USD",
            "item_revenue": "10.50",
            "shipping_credit": "14.44",
            "fees": "2.10",
            "shipping_cost": "11.00",
            "item_cost": "1.72",
            "expected_revision": evening_row["financial_revision"],
            "expected_order_basis": evening_row["order_basis"],
        },
    )
    assert saved.status_code == 200
    assert saved.json()["sold_at"] == "2026-10-20T04:30:00+00:00"
