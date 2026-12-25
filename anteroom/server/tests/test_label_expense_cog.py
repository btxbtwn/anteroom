"""Tests for issue #2680: label-linked inventory purchase expenses and dynamic rolling-average COG."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session, sessionmaker

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

from anteroom.database import get_db
from anteroom.main import app
from anteroom.models.business_expense import BusinessExpense
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.routes.business_expenses import router as expenses_router
from anteroom.services import (
    inventory_analytics,
    inventory_labels,
    job_snapshot,
    label_costs,
    profit_and_loss,
    sales_ledger,
    sales_records,
)

ROOT = "/api/business-expenses"
PERIOD = {"start": "2026-01-01", "end": "2026-12-31"}
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)


def _call_mcp(client: TestClient, name: str, arguments: dict | None = None, extra_headers: dict | None = None):
    resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}},
        headers=extra_headers or {},
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    text = result["content"][0]["text"]
    if result.get("isError"):
        return {"error": text}, True
    return json.loads(text), False


@pytest.fixture
def isolated_app(tmp_path):
    from anteroom.services.schema_migrations import alembic_config

    url = f"sqlite:///{tmp_path / 'label_cog.sqlite3'}"
    config = alembic_config(url)
    command.upgrade(config, "5d83c1a9f4e2")
    engine = create_engine(url)
    assert "label" not in {c["name"] for c in inspect(engine).get_columns("business_expenses")}
    command.upgrade(config, "head")
    assert "label" in {c["name"] for c in inspect(engine).get_columns("business_expenses")}
    assert "ix_business_expenses_owner_label" in {i["name"] for i in inspect(engine).get_indexes("business_expenses")}

    test_app = FastAPI()
    test_app.include_router(expenses_router)

    def session():
        with Session(engine) as db:
            yield db

    test_app.dependency_overrides[get_db] = session
    with TestClient(test_app) as client:
        yield client, engine, config
    engine.dispose()


def _seed_item(
    db: Session,
    conv_id: str,
    title: str,
    *,
    labels: str = "",
    status: str = "draft",
    price: float = 40.0,
    cost: float | None = None,
    note_cog: str | None = None,
    quantity: int = 1,
    box_id: str | None = None,
    live_market: str | None = None,
    user_id: str | None = None,
) -> Conversation:
    owner = {"user_id": user_id} if user_id else {}
    notes_dict: dict = {}
    if labels:
        notes_dict["vendooLabels"] = labels
    if note_cog is not None:
        notes_dict["cog"] = note_cog
    conv = Conversation(
        id=conv_id,
        title=title,
        status=status,
        notes=json.dumps(notes_dict) if notes_dict else "",
        box_id=box_id,
        **owner,
    )
    db.add(conv)
    db.flush()
    doc: dict = {"title": title, "price": price, "quantity": quantity}
    if cost is not None:
        doc["cost"] = cost
    rev = ListingRevision(
        id=f"rev-{conv_id}",
        conversation_id=conv_id,
        listing_json=doc,
        source="test",
        **owner,
    )
    db.add(rev)
    db.flush()
    db.add(Listing(conversation_id=conv_id, current_revision_id=rev.id, **owner))
    if live_market:
        db.add(MarketplaceListing(
            conversation_id=conv_id,
            marketplace=live_market,
            state="published",
            listing_id=f"{live_market}-{conv_id}",
            revision_id=rev.id,
            listed_price=price,
            listed_at=NOW.replace(tzinfo=None) - timedelta(days=5),
            **owner,
        ))
    return conv


def _seed_sale(
    db: Session,
    conv_id: str,
    order_id: str,
    *,
    marketplace: str = "ebay",
    quantity: int = 1,
    currency: str = "USD",
    revenue: str = "50.00",
    fees: str = "5.00",
    shipping_cost: str = "5.00",
    shipping_credit: str = "0.00",
    item_cost: str | None = None,
    sold_at: datetime | None = None,
    user_id: str | None = None,
) -> MarketplaceSale:
    owner = {"user_id": user_id} if user_id else {}
    when = (sold_at or datetime(2026, 5, 10, 12, 0)).replace(tzinfo=None)
    sale = MarketplaceSale(
        conversation_id=conv_id,
        marketplace=marketplace,
        order_id=order_id,
        line_id="1",
        quantity=quantity,
        order_status="paid",
        sold_at=when,
        received_at=when,
        state="dismissed",
        **owner,
    )
    sale.financials = {
        "currency": currency,
        "item_revenue": revenue,
        "shipping_credit": shipping_credit,
        "refunds": "0.00",
        "fees": fees,
        "shipping_cost": shipping_cost,
        "item_cost": item_cost,
        "order_basis": sales_ledger.order_basis(sale),
        "source": "seller",
    }
    db.add(sale)
    return sale


def test_alembic_downgrade_and_reupgrade_label_column(isolated_app):
    _client, engine, config = isolated_app
    command.downgrade(config, "5d83c1a9f4e2")
    assert "label" not in {c["name"] for c in inspect(engine).get_columns("business_expenses")}
    command.upgrade(config, "head")
    assert "label" in {c["name"] for c in inspect(engine).get_columns("business_expenses")}


def test_expense_label_validation_and_csv_roundtrip(isolated_app):
    client, _engine, _config = isolated_app

    # Valid inventory_purchases expense trims & collapses internal whitespace.
    created = client.post(ROOT, json={
        "incurred_date": "2026-02-01",
        "amount_cents": 5000,
        "category": "inventory_purchases",
        "vendor": "Goodwill",
        "label": "  InPerson   Thrifting  ",
    })
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["label"] == "InPerson Thrifting"

    # Rejects blank, comma-containing, >100 chars, and non-inventory-purchase categories.
    for bad in [
        {"category": "inventory_purchases", "label": ""},
        {"category": "inventory_purchases", "label": "   "},
        {"category": "inventory_purchases", "label": "Bin 1, Bin 2"},
        {"category": "inventory_purchases", "label": "x" * 101},
        {"category": "shipping_supplies", "label": "InPerson Thrifting"},
        {"category": "other", "label": "InPerson Thrifting"},
    ]:
        resp = client.post(ROOT, json={"incurred_date": "2026-02-02", "amount_cents": 1000, **bad})
        assert resp.status_code == 422, f"Expected 422 for {bad}, got {resp.status_code}: {resp.text}"

    # Rejects keeping a label when changing category away from inventory_purchases.
    changed = client.put(f"{ROOT}/{row['id']}", json={
        "incurred_date": "2026-02-01",
        "amount_cents": 5000,
        "category": "other",
        "label": "InPerson Thrifting",
        "expected_revision": row["revision"],
    })
    assert changed.status_code == 422

    # Allows clearing label to None when switching category.
    cleared = client.put(f"{ROOT}/{row['id']}", json={
        "incurred_date": "2026-02-01",
        "amount_cents": 5000,
        "category": "other",
        "label": None,
        "expected_revision": row["revision"],
    })
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["label"] is None

    # CSV template includes label, import validates category + label, export sanitizes formula labels.
    assert ",label" in client.get(f"{ROOT}/template.csv").text
    bad_csv = "incurred_date,amount_cents,category,label\n2026-02-03,2500,shipping_supplies,Thrifting\n"
    bad_preview = client.post(f"{ROOT}/import/preview", json={"content": bad_csv}).json()
    assert bad_preview["valid"] == 0
    assert len(bad_preview["issues"]) == 1

    good_csv = (
        "incurred_date,amount_cents,category,label\n"
        "2026-02-03,2500,inventory_purchases,=Haul\n"
        "2026-02-04,1200,shipping_supplies,\n"
    )
    imported = client.post(f"{ROOT}/import", json={"content": good_csv}).json()
    assert imported["imported"] == 2, imported
    exported = client.get(f"{ROOT}/expenses.csv", params=PERIOD).text
    assert "'=Haul" in exported


def test_dynamic_rolling_average_residual_split_multiquantity_and_precedence(isolated_app):
    client, engine, _config = isolated_app
    # Log two receipts on the same label with different casing: $60 + $40 = $100.
    for amount, lbl in [(6000, "InPersonThrifting"), (4000, "inpersonthrifting")]:
        resp = client.post(ROOT, json={
            "incurred_date": "2026-03-01",
            "amount_cents": amount,
            "category": "inventory_purchases",
            "label": lbl,
        })
        assert resp.status_code == 201, resp.text

    with Session(engine) as db:
        # 1) Draft item wearing the label (no manual cost) -> pooled (1 unit)
        _seed_item(db, "draft-1", "Draft Tee", labels="InPersonThrifting", status="draft")
        # 2) Active item wearing the label (no manual cost) -> pooled (1 unit)
        _seed_item(db, "active-1", "Active Jacket", labels="InPersonThrifting", live_market="ebay")
        # 3) Multi-quantity item: quantity 3, 1 unit sold without manual cost -> 3 units total (pooled)
        _seed_item(db, "multi-1", "3-Pack Hats", labels="inpersonthrifting", quantity=3, live_market="ebay")
        _seed_sale(db, "multi-1", "ord-multi-1", quantity=1, revenue="30.00", fees="3.00", shipping_cost="2.00", item_cost=None)
        # 4) Item wearing the label with explicit manual COG $25.00 -> deducted from pool!
        _seed_item(db, "manual-1", "Leather Boots", labels="InPersonThrifting", cost=25.0, live_market="ebay")
        # 5) Sold item with sale-line manual item_cost override $15.00 -> deducted from pool!
        _seed_item(db, "sale-override-1", "Vintage Bag", labels="InPersonThrifting")
        _seed_sale(db, "sale-override-1", "ord-override-1", quantity=1, revenue="80.00", fees="8.00", shipping_cost="6.00", item_cost="15.00")
        # 6) Unlinked label item -> no derived cost
        _seed_item(db, "plain-only", "Plain Sweater", labels="PlainLabel", live_market="ebay")
        db.commit()
        rev_count_before = db.query(ListingRevision).count()

        # Pool = $100.00. Manual overrides = $25.00 (manual-1) + $15.00 (sale-override-1) = $40.00.
        # Remaining pool = $60.00 across 1 (draft-1) + 1 (active-1) + 3 (multi-1) = 5 pooled units => $12.00/unit!
        rows = inventory_analytics.load_rows(db)
        by_id = {(r.conversation_id, r.status): r for r in rows}

        assert by_id[("draft-1", "draft")].cost == 12.0
        assert by_id[("active-1", "active")].cost == 12.0
        assert by_id[("multi-1", "active")].cost == 12.0
        assert by_id[("multi-1", "sold")].cost == 12.0  # 1 sold unit * $12
        assert by_id[("manual-1", "active")].cost == 25.0  # Manual beats label
        assert by_id[("sale-override-1", "sold")].cost == 15.0  # Sale-line override kept
        assert by_id[("plain-only", "active")].cost is None

        # Scoped read for a single item matches whole-shop calculation!
        scoped_rows = inventory_analytics.load_rows(db, conversation_id="draft-1")
        assert len(scoped_rows) == 1 and scoped_rows[0].cost == 12.0

        # job_snapshot obeys manual > label without mutating revisions or notes.
        conv_active = db.get(Conversation, "active-1")
        snap = job_snapshot.prepare_listing_snapshot(db, conv_active, {"title": "Active Jacket", "price": 40.0})
        assert snap["cost"] == 12.0
        conv_plain = db.get(Conversation, "plain-only")
        snap_plain = job_snapshot.prepare_listing_snapshot(db, conv_plain, {"title": "Plain Sweater", "price": 40.0})
        assert snap_plain.get("cost") is None
        # A listing's own cost is a manual override: the label pool must not replace it.
        conv_manual = db.get(Conversation, "manual-1")
        manual_doc = {"title": "Leather Boots", "price": 40.0, "cost": 25.0}
        assert job_snapshot.prepare_listing_snapshot(db, conv_manual, manual_doc)["cost"] == 25.0
        bulk = job_snapshot.prepare_listing_snapshots(db, [(conv_manual, manual_doc), (conv_active, {"title": "A"})])
        assert bulk["manual-1"]["cost"] == 25.0
        assert bulk["active-1"]["cost"] == 12.0
        assert db.query(ListingRevision).count() == rev_count_before

        # Sales records reflect computed label COG and clear "cost of goods" from missing_sale_data.
        recs = {r["order_id"]: r for r in sales_records.records(db)}
        assert recs["ord-multi-1"]["financials"]["item_cost"] == "12"
        assert "cost of goods" not in recs["ord-multi-1"]["missing_sale_data"]
        # Profit on ord-multi-1 = 30 - 3 - 2 - 12 = 13.00
        assert recs["ord-multi-1"]["profit"] == "13.00"

        # Cash vs Accrual P&L: zero double-counting!
        pnl_end = date(2026, 6, 30)
        accrual = {
            line.label: line.amount_cents
            for line in profit_and_loss.report(db, date(2026, 1, 1), pnl_end, "accrual")[0].lines
        }
        cash = {
            line.label: line.amount_cents
            for line in profit_and_loss.report(db, date(2026, 1, 1), pnl_end, "cash")[0].lines
        }
        # Accrual COGS = $12 (ord-multi-1) + $15 (ord-override-1) = $27.00 (2700 cents).
        assert accrual["COGS"] == 2700
        # Cash Inventory Purchases = $100 (2 label expenses) = 10000 cents.
        assert cash["Inventory Purchases"] == 10000
        assert profit_and_loss.report(db, date(2026, 1, 1), pnl_end, "accrual")[0].incomplete_sales == 0

        # Analytics payload exposes label_pools with spent, returned, profit, ROI, and live $/item.
        analytics = inventory_analytics.inventory_analytics(db, range_id="all", now=NOW)
        pools = {p["id"]: p for p in analytics["label_pools"]}
        pool = pools["inpersonthrifting"]
        assert pool["spent"] == 100.0
        # Returned = (30 - 3 - 2) + (80 - 8 - 6) = 25 + 66 = 91.00
        assert pool["returned"] == 91.0
        assert pool["profit"] == -9.0
        assert pool["roi"] == -0.09
        assert pool["cost_per_item"] == 12.0
        assert pool["item_count"] == 5
        assert pool["total_units"] == 7
        assert pool["pooled_units"] == 5

    # HTTP endpoint /api/business-expenses/label-costs matches.
    resp = client.get(f"{ROOT}/label-costs")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["pools"]) == 1
    assert data["pools"][0]["cost_per_unit"] == 12.0
    assert "InPersonThrifting" in data["available_labels"]
    assert "PlainLabel" in data["available_labels"]

    # Adding a new $10 expense immediately recalculates pooled items to ($110 - $40) / 5 = $14.00!
    assert client.post(ROOT, json={
        "incurred_date": "2026-04-01",
        "amount_cents": 1000,
        "category": "inventory_purchases",
        "label": "InPersonThrifting",
    }).status_code == 201
    recalc = client.get(f"{ROOT}/label-costs").json()
    assert recalc["pools"][0]["cost_per_unit"] == 14.0


def test_listing_sheet_reads_label_pools_once(isolated_app, monkeypatch):
    _client, engine, _config = isolated_app
    from anteroom.services import listing_sheet

    with Session(engine) as db:
        db.add(BusinessExpense(
            incurred_date=date(2026, 3, 1), amount_cents=3000, category="inventory_purchases",
            accounting_type="inventory_purchase", vendor="Goodwill", description="", notes="", label="Haul",
        ))
        for index in range(3):
            _seed_item(db, f"sheet-{index}", f"Item {index}", labels="Haul")
        db.commit()

        calls: list[int] = []
        real = label_costs.compute_label_pools_for_keys

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        monkeypatch.setattr(label_costs, "compute_label_pools_for_keys", counting)
        listing_sheet.for_listings(db, "ebay", [f"sheet-{index}" for index in range(3)])
        assert len(calls) == 1


def test_scoped_label_pool_skips_unrelated_lots_while_preserving_overlaps(isolated_app, monkeypatch):
    _client, engine, _config = isolated_app

    with Session(engine) as db:
        for label_name, cents in (("LotA", 4000), ("LotB", 6000), ("LotUnrelated", 9000)):
            db.add(BusinessExpense(
                incurred_date=date(2026, 3, 1), amount_cents=cents, category="inventory_purchases",
                accounting_type="inventory_purchase", vendor="Wholesale", description="", notes="", label=label_name,
            ))
        _seed_item(db, "a-only", "Item A", labels="LotA")
        _seed_item(db, "a-and-b", "Item AB", labels="LotA, LotB")
        _seed_item(db, "b-only", "Item B", labels="LotB")
        _seed_item(db, "u-1", "Unrelated 1", labels="LotUnrelated")
        _seed_item(db, "u-2", "Unrelated 2", labels="LotUnrelated")
        db.commit()

        queried_paid_ids: set[str] = set()
        real_read_paid = label_costs.read_paid_lines

        def spy_read_paid(session, conv_ids):
            queried_paid_ids.update(conv_ids)
            return real_read_paid(session, conv_ids)

        monkeypatch.setattr(label_costs, "read_paid_lines", spy_read_paid)

        scoped = label_costs.compute_label_pools_for_keys(db, {"lota"})
        # Unrelated lot items were never loaded for paid-line queries during the scoped lookup.
        assert queried_paid_ids == {"a-only", "a-and-b", "b-only"}

        full = label_costs.load_label_cost_snapshot(db)
        # Transitive overlap (LotA <-> LotB) matches the full snapshot identically.
        for item_id in ("a-only", "a-and-b", "b-only"):
            assert scoped.item_info(item_id) == full.item_info(item_id)


def test_csv_import_keys_for_unlabelled_expenses_match_pre_label_imports():
    from hashlib import sha256

    from anteroom.services.business_expenses import ExpenseInput
    from anteroom.services.expense_csv import _import_key

    expense = ExpenseInput(incurred_date=date(2026, 2, 4), amount_cents=1200, category="shipping_supplies")
    pre_label = expense.model_dump_json(exclude={"label"})
    assert '"label"' not in pre_label
    assert _import_key(expense) == sha256(pre_label.encode()).hexdigest()
    labelled = ExpenseInput(
        incurred_date=date(2026, 2, 4), amount_cents=1200, category="inventory_purchases", label="Haul",
    )
    assert _import_key(labelled) != _import_key(labelled.model_copy(update={"label": "Other"}))


def test_residual_split_clamps_at_zero_and_warns_when_overrides_exceed_pool(isolated_app):
    client, engine, _config = isolated_app
    assert client.post(ROOT, json={
        "incurred_date": "2026-03-01",
        "amount_cents": 5000,  # $50.00
        "category": "inventory_purchases",
        "label": "Raghouse",
    }).status_code == 201

    with Session(engine) as db:
        _seed_item(db, "i1", "Expensive Coat", labels="Raghouse", cost=80.0)
        _seed_item(db, "i2", "Basic Tee", labels="Raghouse")
        db.commit()

        rows = {r.conversation_id: r for r in inventory_analytics.load_rows(db)}
        assert rows["i1"].cost == 80.0
        assert rows["i2"].cost == 0.0  # Clamped at $0.00, never negative!

    pool = client.get(f"{ROOT}/label-costs").json()["pools"][0]
    assert pool["pool_exceeded"] is True
    assert pool["remaining_pool_cents"] == 0
    assert pool["cost_per_unit"] == 0.0
    assert any("exceed" in w.lower() for w in pool["warnings"])


def test_mixed_currencies_and_multiple_expense_linked_labels(isolated_app):
    client, engine, _config = isolated_app
    # Label A has mixed currencies (USD + CAD); Label B has USD only.
    assert client.post(ROOT, json={
        "incurred_date": "2026-03-01", "amount_cents": 2000, "currency": "USD",
        "category": "inventory_purchases", "label": "AlphaHaul",
    }).status_code == 201
    assert client.post(ROOT, json={
        "incurred_date": "2026-03-02", "amount_cents": 4000, "currency": "CAD",
        "category": "inventory_purchases", "label": "AlphaHaul",
    }).status_code == 201
    assert client.post(ROOT, json={
        "incurred_date": "2026-03-03", "amount_cents": 3000, "currency": "USD",
        "category": "inventory_purchases", "label": "BetaHaul",
    }).status_code == 201

    with Session(engine) as db:
        # Wears BOTH AlphaHaul and BetaHaul -> deterministically picks AlphaHaul (alphabetical) & warns!
        _seed_item(db, "both-1", "Overlap Tee", labels="BetaHaul, AlphaHaul")
        _seed_item(db, "cad-sold", "Canada Sale", labels="AlphaHaul")
        _seed_sale(db, "cad-sold", "ord-cad", currency="CAD", revenue="60.00", fees="6.00", shipping_cost="4.00", item_cost=None)
        _seed_item(db, "beta-only", "Beta Shirt", labels="BetaHaul")
        db.commit()

        snapshot = label_costs.load_label_cost_snapshot(db)
        alpha = snapshot.pools["alphahaul"]
        beta = snapshot.pools["betahaul"]
        assert alpha.mixed_currencies is True
        assert alpha.currencies == ["CAD", "USD"]
        assert alpha.currency == "USD"
        assert alpha.total_spent_cents == 2000  # USD pool only, never sums USD+CAD
        assert alpha.cost_per_unit == 10.0  # $20 / 2 items (both-1 + cad-sold)
        assert alpha.multi_label_item_count == 1
        assert any("Mixed currencies" in w for w in alpha.warnings)
        assert any("multiple expense-linked labels" in w for w in alpha.warnings)

        # BetaHaul only counts beta-only (both-1 was deterministically assigned to AlphaHaul).
        assert beta.item_count == 1
        assert beta.cost_per_unit == 30.0
        assert beta.multi_label_item_count == 1

        # CAD sale gets CAD pool share ($40 CAD / 2 items = $20.00 CAD), not USD!
        cad_records = {r["order_id"]: r for r in sales_records.records(db)}
        assert cad_records["ord-cad"]["financials"]["currency"] == "CAD"
        assert cad_records["ord-cad"]["financials"]["item_cost"] == "20"


def test_rename_label_updates_business_expenses_atomically(isolated_app):
    client, engine, _config = isolated_app
    exp1 = client.post(ROOT, json={
        "incurred_date": "2026-03-01", "amount_cents": 2500,
        "category": "inventory_purchases", "label": "OldHaul",
    }).json()
    exp2 = client.post(ROOT, json={
        "incurred_date": "2026-03-02", "amount_cents": 1500,
        "category": "inventory_purchases", "label": "oldhaul",
    }).json()

    with Session(engine) as db:
        _seed_item(db, "item-1", "Jacket", labels="OldHaul, Vintage", live_market="ebay")
        db.commit()
        rev_count = db.query(ListingRevision).count()

        renamed = inventory_labels.rename_label(db, "OLDHAUL", "SpringBins")
        assert renamed["items_changed"] == 1
        assert renamed["expenses_changed"] == 2
        assert db.query(ListingRevision).count() == rev_count

        # Both expenses and the item now carry "SpringBins", preserving the $40 pool!
        assert db.get(BusinessExpense, exp1["id"]).label == "SpringBins"
        assert db.get(BusinessExpense, exp2["id"]).label == "SpringBins"
        snapshot = label_costs.load_label_cost_snapshot(db)
        assert "oldhaul" not in snapshot.pools
        assert snapshot.pools["springbins"].total_spent_cents == 4000
        assert snapshot.pools["springbins"].cost_per_unit == 40.0


def test_mcp_tools_expose_label_expenses_and_derived_cog(migrated_engine, monkeypatch):
    sessions = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", sessions)
    with sessions() as db:
        db.add(BusinessExpense(
            incurred_date=date.today(),
            amount_cents=3200,
            currency="USD",
            category="inventory_purchases",
            vendor="Estate Sale",
            description="Spring haul",
            notes="",
            accounting_type="inventory_purchase",
            import_source="manual",
            label="EstateHaul",
        ))
        _seed_item(db, "mcp-1", "Vintage Tee", labels="EstateHaul, Plain")
        _seed_item(db, "mcp-2", "Denim Jacket", labels="EstateHaul")
        db.commit()

    client = TestClient(app)

    # search_expenses returns label and filters by label case-insensitively.
    found, err = _call_mcp(client, "search_expenses", {"label": "estatehaul"})
    assert not err, found
    assert found["total"] == 1
    assert found["expenses"][0]["label"] == "EstateHaul"

    none_found, err = _call_mcp(client, "search_expenses", {"label": "OtherLabel"})
    assert not err and none_found["total"] == 0

    # get_listing returns cost_of_goods with derived amount & source="label".
    listing, err = _call_mcp(client, "get_listing", {"conversation_id": "mcp-1"})
    assert not err, listing
    assert listing["cost_of_goods"]["amount"] == 16.0
    assert listing["cost_of_goods"]["source"] == "label"
    assert listing["cost_of_goods"]["label"] == "EstateHaul"

    # get_labels enriches EstateHaul with spent/cost_per_unit while keeping Plain minimal.
    labels_resp, err = _call_mcp(client, "get_labels")
    assert not err, labels_resp
    by_label = {row["label"]: row for row in labels_resp["labels"]}
    assert by_label["Plain"] == {"label": "Plain", "items": 1}
    assert by_label["EstateHaul"]["items"] == 2
    assert by_label["EstateHaul"]["spent"] == 32.0
    assert by_label["EstateHaul"]["cost_per_unit"] == 16.0
    assert by_label["EstateHaul"]["expense_count"] == 1


def test_hosted_postgres_rls_isolates_label_expenses_between_sellers(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice_headers = headers(signing_keys, USER_ID)
    bob_headers = headers(signing_keys, BOB)

    # Alice creates a label-linked inventory purchase expense and an item wearing that label.
    exp = client.post(ROOT, json={
        "incurred_date": "2026-03-05",
        "amount_cents": 2400,
        "category": "inventory_purchases",
        "label": "SharedName",
    }, headers=alice_headers)
    assert exp.status_code == 201, exp.text
    conv_a = client.post("/api/conversations", json={
        "title": "Alice Shirt",
        "notes": json.dumps({"vendooLabels": "SharedName"}),
    }, headers=alice_headers)
    assert conv_a.status_code == 200, conv_a.text

    # Bob creates an item wearing the same label name, with NO expenses of his own.
    conv_b = client.post("/api/conversations", json={
        "title": "Bob Shirt",
        "notes": json.dumps({"vendooLabels": "SharedName"}),
    }, headers=bob_headers)
    assert conv_b.status_code == 200, conv_b.text

    alice_pools = client.get(f"{ROOT}/label-costs", headers=alice_headers)
    assert alice_pools.status_code == 200, alice_pools.text
    assert len(alice_pools.json()["pools"]) == 1
    assert alice_pools.json()["pools"][0]["item_count"] == 1
    assert alice_pools.json()["pools"][0]["cost_per_unit"] == 24.0

    bob_pools = client.get(f"{ROOT}/label-costs", headers=bob_headers)
    assert bob_pools.status_code == 200, bob_pools.text
    assert bob_pools.json()["pools"] == []


def test_double_spaced_item_label_attaches_to_purchase_expense_and_deduplicates_picker(isolated_app):
    """#2689: Item labels saved with extra internal spaces match expense pools and show once in picker."""
    client, engine, _config = isolated_app
    with Session(engine) as db:
        _seed_item(db, "spaced-1", "Spaced Label Tee", labels="Spaced  Label", status="draft")
        db.commit()

    resp = client.post(ROOT, json={
        "incurred_date": "2026-03-01",
        "amount_cents": 1234,
        "category": "inventory_purchases",
        "label": "Spaced  Label",
    })
    assert resp.status_code == 201, resp.text
    assert resp.json()["label"] == "Spaced Label"

    pools_resp = client.get(f"{ROOT}/label-costs")
    assert pools_resp.status_code == 200, pools_resp.text
    body = pools_resp.json()
    assert len(body["pools"]) == 1
    assert body["pools"][0]["label"] == "Spaced Label"
    assert body["pools"][0]["item_count"] == 1
    assert body["pools"][0]["cost_per_unit"] == 12.34
    assert body["available_labels"] == ["Spaced Label"]
