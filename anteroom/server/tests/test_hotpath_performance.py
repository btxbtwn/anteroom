"""Regression tests for Issue #2798 hotpath query bounds and exact behavioral parity."""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from anteroom.models.automation import Automation, AutomationApplication, ItemPriceBaseline
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.job import Job, JobEvent
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.similar_item import SimilarItemReview
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.services import (
    automations,
    chrome_import,
    home_dashboard,
    inventory_analytics,
    item_status,
    listing_sheet,
    sales_ledger,
    similar_items,
)


@contextmanager
def count_sql(engine):
    counts = [0]

    def _before(conn, cursor, statement, parameters, context, executemany):
        counts[0] += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        yield counts
    finally:
        event.remove(engine, "before_cursor_execute", _before)


def _make_session(engine):
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    return engine, Session


def _seed_items(db, n: int, *, start: int = 0) -> list[str]:
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    if start == 0:
        db.add(
            Automation(
                id="auto-drop",
                name="30d drop",
                prompt="Drop price 15% on active items listed over 30 days",
                status="active",
                timezone="UTC",
                schedule={"kind": "weekly", "weekdays": [1], "time": "09:00"},
                filters={"min_age_days": 30},
                actions=[{"type": "price", "mode": "percent", "value": 15, "floor": 12.0}],
                marketplaces=["poshmark", "ebay"],
                price_repeat="step",
                created_at=now - timedelta(days=90),
                updated_at=now - timedelta(days=90),
            )
        )
        db.flush()
    ids: list[str] = []
    for i in range(start, start + n):
        cid = f"item-{i:04d}"
        ids.append(cid)
        brand = "Nike" if i % 2 == 0 else "Patagonia"
        category = "Men > Outerwear > Jackets" if i % 3 == 0 else "Women > Tops"
        listed_at = now - timedelta(days=45 + (i % 60))
        conv = Conversation(
            id=cid,
            title=f"{brand} Fleece Jacket {i}",
            status="active",
            notes=json.dumps({"vendoo_tags": ["bin-a"], "sku": f"SKU-{i:04d}"}),
            created_at=listed_at,
            updated_at=listed_at,
        )
        db.add(conv)
        db.flush()

        rev_id = f"rev-{i:04d}"
        price = 50.0 + (i % 40)
        rev = ListingRevision(
            id=rev_id,
            conversation_id=cid,
            listing_json={
                "title": conv.title,
                "description": f"Great {brand} jacket in size M.",
                "brand": brand,
                "category": category,
                "condition": "Pre-Owned - Good",
                "size": "M",
                "color": "Black",
                "price": price,
                "quantity": 1,
                "sku": f"SKU-{i:04d}",
                "poshmark_specifics": {"brand": brand, "size": "M", "colors": ["Black"], "price": price},
            },
            inventory_quantity=1,
            source="user_form",
            created_at=listed_at,
        )
        db.add(rev)
        db.add(Listing(conversation_id=cid, current_revision_id=rev_id, updated_at=listed_at))
        db.add(
            Photo(
                id=f"photo-{i:04d}",
                conversation_id=cid,
                original_filename=f"{cid}.jpg",
                stored_filename=f"{cid}.jpg",
                mime_type="image/jpeg",
                size_bytes=2048,
                display_order=0,
                checksum=f"chk-{i:04d}",
            )
        )
        for market in ("poshmark", "ebay"):
            db.add(
                MarketplaceListing(
                    id=f"ml-{market}-{i:04d}",
                    conversation_id=cid,
                    marketplace=market,
                    state="published",
                    listing_id=f"{market}-{i:04d}",
                    listing_url=f"https://example.com/{market}/{i:04d}",
                    listed_price=price,
                    listed_at=listed_at,
                    created_at=listed_at,
                    updated_at=listed_at,
                )
            )
        if i % 4 == 0:
            db.add(ItemPriceBaseline(conversation_id=cid, original_price=price + 10.0, created_at=listed_at))
        if i % 5 == 0:
            db.add(
                AutomationApplication(
                    id=f"app-{i:04d}",
                    automation_id="auto-drop",
                    conversation_id=cid,
                    listed_at=listed_at,
                    applied_at=now - timedelta(days=40),
                )
            )
        job = Job(
            id=f"job-{i:04d}",
            conversation_id=cid,
            approved_revision_id=rev_id,
            listing_snapshot={"title": conv.title, "price": price},
            status="completed",
            current_step="done",
            created_at=listed_at,
            updated_at=listed_at,
        )
        db.add(job)
        db.flush()
        db.add(
            JobEvent(
                job_id=job.id,
                event_type="completed",
                payload={"marketplace": "poshmark"},
                created_at=listed_at,
            )
        )
    db.commit()
    return ids


def test_automations_preview_query_count_is_constant_not_n_plus_one(migrated_engine):
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    preview_plain = {
        "name": "Drop 15% after 30 days",
        "timezone": "UTC",
        "schedule": {"kind": "weekly", "weekdays": [1], "time": "09:00"},
        "filters": {"min_age_days": 30},
        "actions": [{"type": "price", "mode": "percent", "value": 15, "floor": 12.0}],
        "marketplaces": ["poshmark", "ebay"],
    }
    preview_filtered = {
        **preview_plain,
        "filters": {"min_age_days": 30, "brand": "patagonia", "category": "jacket"},
    }

    engine, Session = _make_session(migrated_engine)
    with Session() as db:
        _seed_items(db, 5)
    with count_sql(engine) as q_small, Session() as db:
        res_small = automations.preview(db, preview_plain, now=now)
    with count_sql(engine) as q_small_f, Session() as db:
        res_small_f = automations.preview(db, preview_filtered, now=now)

    with Session() as db:
        _seed_items(db, 30, start=5)
    with count_sql(engine) as q_large, Session() as db:
        res_large = automations.preview(db, preview_plain, now=now)
    with count_sql(engine) as q_large_f, Session() as db:
        res_large_f = automations.preview(db, preview_filtered, now=now)

    assert len([i for i in res_small["items"] if i["include"]]) == 5
    assert len([i for i in res_large["items"] if i["include"]]) == 35
    assert len([i for i in res_large_f["items"] if i["include"]]) > len(
        [i for i in res_small_f["items"] if i["include"]]
    )

    # Constant bounded query count (independent of item count — no N+1 regression).
    assert q_small[0] <= 22
    assert q_large[0] <= 22
    assert abs(q_large[0] - q_small[0]) <= 2
    assert q_large_f[0] <= 24
    assert abs(q_large_f[0] - q_small_f[0]) <= 2


def test_listing_sheet_query_count_constant_and_matches_single_item(migrated_engine):
    engine, Session = _make_session(migrated_engine)
    with Session() as db:
        ids = _seed_items(db, 25)

    with count_sql(engine) as q5, Session() as db:
        batch5 = listing_sheet.for_listings(db, "poshmark", ids[:5])
    with count_sql(engine) as q25, Session() as db:
        batch25 = listing_sheet.for_listings(db, "poshmark", ids)

    # Constant bounded query count regardless of batch size (5 vs 25 items).
    assert q5[0] <= 12
    assert q25[0] <= 12
    assert q25[0] <= q5[0]

    # Exact parity against single-item calls.
    with Session() as db:
        single = listing_sheet.for_listings(db, "poshmark", [ids[0]])
    assert batch25["listings"][ids[0]] == single["listings"][ids[0]]
    assert batch5["listings"][ids[0]] == single["listings"][ids[0]]


def test_similar_items_matches_bruteforce_title_similarity_and_reuses_preloaded(migrated_engine):
    engine, Session = _make_session(migrated_engine)
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    samples = [
        ("c1", "Nike Air Max 90 Running Shoes Black Size 10", "Nike", "active"),
        ("c2", "Nike Air Max 90 Running Shoes Black Size 10.5", "Nike", "active"),
        ("c3", "Nike Running Shoes Air Max 90 Black Size 10", "Nike", "active"),
        ("c4", "Adidas Air Max 90 Running Shoes Black Size 10", "Adidas", "active"),
        ("c5", "Vintage Levi 501 Straight Leg Blue Jeans 32x30", "Levi's", "active"),
        ("c6", "Vintage Levi 501 Straight Leg Blue Jeans 32x32", "Levi's", "draft"),
        ("c7", "Patagonia Better Sweater Quarter Zip Fleece Mens L", "Patagonia", "active"),
        ("c8", "Patagonia Better Sweater Quarter Zip Fleece Mens XL", "Patagonia", "sold"),
        ("c9", "Air Max 90 Running Shoes Black Size 10", "", "active"),
        ("c10", "Carhartt Detroit Canvas Work Jacket Brown Large", "Carhartt", "sold"),
        ("c11", "Carhartt Detroit Canvas Work Jacket Brown XL", "Carhartt", "sold"),
    ]
    with Session() as db:
        for cid, title, brand, status in samples:
            db.add(Conversation(id=cid, title=title, status=status, created_at=now, updated_at=now))
            db.flush()
            rev_id = f"rev-{cid}"
            db.add(
                ListingRevision(
                    id=rev_id,
                    conversation_id=cid,
                    listing_json={"title": title, "brand": brand, "price": 45.0},
                    inventory_quantity=1,
                    source="user_form",
                    created_at=now,
                )
            )
            db.add(Listing(conversation_id=cid, current_revision_id=rev_id, updated_at=now))
        db.commit()

    with Session() as db:
        found = similar_items.find_similar(db, compute_fingerprints=False)
        # Brute-force reference using chrome_import.title_similarity directly.
        # similar_items matches all non-merged pairs whose brands agree.
        expected: dict[tuple[str, str], float] = {}
        for i in range(len(samples)):
            for j in range(i + 1, len(samples)):
                a_id, a_t, a_b, _a_st = samples[i]
                b_id, b_t, b_b, _b_st = samples[j]
                if a_b and b_b and a_b.casefold() != b_b.casefold():
                    continue
                score = chrome_import.title_similarity(a_t, b_t)
                if score >= chrome_import.MATCH_THRESHOLD:
                    key = (a_id, b_id) if a_id < b_id else (b_id, a_id)
                    expected[key] = round(score, 2)

        got = {
            (pair["first"]["id"], pair["second"]["id"]): pair["score"]
            for pair in found["pairs"]
        }
        assert got == expected
        assert ("c1", "c2") in got
        assert ("c1", "c4") not in got  # Different brand excluded
        assert ("c7", "c8") in got  # Active + sold pair included

        # Preloaded mode skips Conversation, ListingRevision, and SimilarItemReview scans.
        inputs = inventory_analytics.read_analytics_inputs(db)
        pre_facets = {cid: (brand, price) for cid, (price, _cost, brand, _cat) in inputs.facets.items()}
        pre_convs = [(cid, title, st, notes) for cid, title, st, notes in inputs.conversations]
        pre_reviewed = {
            (r.first_id, r.second_id)
            for r in db.query(SimilarItemReview).all()
        }
        with count_sql(engine) as q_pre:
            found_pre = similar_items.find_similar(
                db,
                compute_fingerprints=False,
                preloaded_facets=pre_facets,
                preloaded_conversations=pre_convs,
                preloaded_reviewed=pre_reviewed,
            )
        assert found_pre == found
        # Only fetches cover photos / sizes / marketplace listings for the matched pairs (<= 6 queries).
        assert q_pre[0] <= 6


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "not a dict",
        {},
        {"currency": "USD"},
        {"currency": "USD\n", "item_revenue": "45.50"},
        {"currency": "US", "item_revenue": "45.50"},
        {"currency": "usd", "item_revenue": "45.50"},
        {"currency": "USD", "item_revenue": "45.50", "fees": "-9.10", "shipping_cost": "5.00", "item_cost": "10.00"},
        {"currency": "USD", "item_revenue": "0045.50", "fees": "-00.25", "shipping_credit": "0", "refunds": ""},
        {"currency": "USD", "item_revenue": " 12.34 ", "fees": " -1.25 ", "shipping_cost": None},
        {"currency": "USD", "item_revenue": "-5.00"},
        {"currency": "USD", "item_revenue": 45.5},
        {"currency": "USD", "item_revenue": "12.34567"},
        {"currency": "USD", "item_revenue": "   "},
        {"currency": "USD", "item_revenue": "45.50", "extra": "ignored"},
    ],
)
def test_sales_ledger_financial_values_parity_with_pydantic(raw):
    sale = MarketplaceSale(
        id="sale-parity",
        marketplace="ebay",
        order_id="ord-1",
        line_id="line-1",
        quantity=1,
        order_status="paid",
        source="api",
        state="resolved",
        financials=raw,
    )
    if isinstance(raw, dict):
        sale.financials = {**raw, "order_basis": sales_ledger.order_basis(sale)}
    got_data, got_stale = sales_ledger.financial_values(sale)

    if sale.financials is None:
        exp_data, exp_stale = None, False
    elif not isinstance(sale.financials, dict):
        exp_data, exp_stale = None, True
    else:
        try:
            exp_data = sales_ledger.FinancialEntry.model_validate(
                {field: sale.financials.get(field) for field in ("currency", *sales_ledger.AMOUNTS)}
            ).model_dump()
            exp_stale = sale.financials.get("order_basis") != sales_ledger.order_basis(sale)
        except ValidationError:
            exp_data, exp_stale = None, True

    assert (got_data, got_stale) == (exp_data, exp_stale)


def test_item_status_single_and_multi_quantity_parity(migrated_engine):
    engine, Session = _make_session(migrated_engine)
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    with Session() as db:
        # Single-qty sold item
        db.add(Conversation(id="s1", title="Single", status="active", created_at=now, updated_at=now))
        db.flush()
        db.add(
            ListingRevision(
                id="r-s1",
                conversation_id="s1",
                listing_json={"title": "Single", "quantity": 1},
                inventory_quantity=1,
                source="user_form",
                created_at=now,
            )
        )
        db.add(Listing(conversation_id="s1", current_revision_id="r-s1", updated_at=now))
        db.add(
            MarketplaceSale(
                id="sale-s1",
                conversation_id="s1",
                marketplace="ebay",
                order_id="ord-s1",
                line_id="line-s1",
                order_status="paid",
                quantity=1,
                sold_at=now,
                financials={"currency": "USD", "item_revenue": "30.00"},
            )
        )

        # Multi-qty partially sold item (qty=3, 1 sold -> 2 remaining)
        db.add(Conversation(id="m1", title="Multi", status="active", created_at=now, updated_at=now))
        db.flush()
        db.add(
            ListingRevision(
                id="r-m1",
                conversation_id="m1",
                listing_json={"title": "Multi", "quantity": 3},
                inventory_quantity=3,
                source="user_form",
                created_at=now,
            )
        )
        db.add(Listing(conversation_id="m1", current_revision_id="r-m1", updated_at=now))
        db.add(
            MarketplaceListing(
                id="ml-m1",
                conversation_id="m1",
                marketplace="ebay",
                state="published",
                listing_id="eb-m1",
                listed_price=25.0,
                listed_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        db.add(
            MarketplaceSale(
                id="sale-m1",
                conversation_id="m1",
                marketplace="ebay",
                order_id="ord-m1",
                line_id="line-m1",
                order_status="paid",
                quantity=1,
                sold_at=now,
                financials={"currency": "USD", "item_revenue": "25.00"},
            )
        )
        db.commit()

    with Session() as db:
        convs = [("s1", {}), ("m1", {})]
        whole = item_status.statuses(db, convs, whole_shop=True)
        scoped = item_status.statuses(db, convs, whole_shop=False)
        assert whole["s1"] == scoped["s1"]
        assert whole["m1"] == scoped["m1"]
        assert whole["s1"].status == "sold"
        assert whole["s1"].quantity == 1
        assert whole["s1"].units_sold == 1
        assert whole["m1"].status == "active"
        assert whole["m1"].quantity == 3
        assert whole["m1"].units_sold == 1


def test_summaries_and_live_revisions_single_query_parity(migrated_engine):
    engine, Session = _make_session(migrated_engine)
    with Session() as db:
        _seed_items(db, 10)

    with Session() as db:
        repo = MarketplaceListingRepo(db)
        expected_summaries = repo.summaries()
        expected_live = repo.live_revisions()
        with count_sql(engine) as q_combined:
            got_summaries, got_live = repo.summaries_and_live_revisions()

    assert q_combined[0] == 1
    assert got_summaries == expected_summaries
    assert got_live == expected_live


def test_home_summary_reuses_analytics_inputs_with_bounded_queries(migrated_engine):
    engine, Session = _make_session(migrated_engine)
    with Session() as db:
        _seed_items(db, 15)

    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    with count_sql(engine) as q_home, Session() as db:
        summary = home_dashboard.home_summary(db, tz_name="UTC", now=now)
    with count_sql(engine) as q_att, Session() as db:
        attention = home_dashboard.attention_inbox(db, now=now)

    assert summary["needs_attention"] == attention["needs_attention"]
    assert q_home[0] <= 60
    assert q_att[0] <= 45


def test_home_summary_preserves_same_sku_duplicate_alerts(migrated_engine):
    """On Postgres, note_fields(SUMMARY_NOTE_KEYS) must keep sku so home_summary matches attention_inbox."""
    from sqlalchemy.orm import sessionmaker

    from anteroom.repositories.note_fields import SUMMARY_NOTE_KEYS

    assert "sku" in SUMMARY_NOTE_KEYS
    assert "mergedInto" in SUMMARY_NOTE_KEYS

    Session = sessionmaker(bind=migrated_engine, autoflush=False, autocommit=False)
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    naive = now.replace(tzinfo=None)
    with Session() as db:
        db.add(Conversation(
            id="sku-dup-1", title="Red Wool Sweater", status="active",
            notes=json.dumps({"sku": "BIN-42"}), created_at=naive, updated_at=naive,
        ))
        db.add(Conversation(
            id="sku-dup-2", title="Blue Denim Jeans", status="active",
            notes=json.dumps({"sku": "BIN-42"}), created_at=naive, updated_at=naive,
        ))
        db.commit()

    with Session() as db:
        summary = home_dashboard.home_summary(db, tz_name="UTC", now=now)
        attention = home_dashboard.attention_inbox(db, now=now)

    summary_dups = [i for i in summary["needs_attention"] if i["kind"] == "duplicate_listing"]
    attention_dups = [i for i in attention["needs_attention"] if i["kind"] == "duplicate_listing"]
    assert len(summary_dups) == 1
    assert summary_dups == attention_dups
