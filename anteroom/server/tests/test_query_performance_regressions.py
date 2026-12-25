"""Query-count, zero-write, and parity regression tests for #3162, #3166, and #3170."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import event, inspect
from sqlalchemy.orm import sessionmaker

from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import home_dashboard, order_history, order_recovery
from anteroom.services.order_history import Line as HistoryLine, Order
from anteroom.services.order_recovery import OrderLine as RecoveryLine
from anteroom.services.price_consistency import DriftReader, price_listings


@pytest.fixture
def db(migrated_engine):
    Session = sessionmaker(bind=migrated_engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def _capture_sql(db):
    statements: list[str] = []
    engine = db.get_bind()

    def _listener(_conn, _cursor, statement, _params, _context, _execmany):
        statements.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _listener)


def _make_history_orders(count: int, sold_at: datetime) -> list[Order]:
    return [
        Order(
            order_id=f"pm-ord-{i:03d}",
            status="paid",
            final=True,
            sold_at=sold_at,
            currency="USD",
            totals={
                "item_revenue": Decimal("25.00"),
                "shipping_credit": Decimal("0.00"),
                "refunds": Decimal("0.00"),
                "fees": Decimal("5.00"),
                "shipping_cost": Decimal("0.00"),
            },
            lines=(
                HistoryLine(
                    line_id=f"pm-line-{i:03d}",
                    listing_id=f"pm-list-{i:03d}",
                    alt_ids=(),
                    weight=Decimal("1"),
                    item_revenue=Decimal("25.00"),
                ),
            ),
        )
        for i in range(count)
    ]


def test_save_orders_unchanged_constant_queries_and_zero_writes(db):
    """#3162: unchanged order_history.save_orders scales with page, not line count, and issues zero writes."""
    sold_at = datetime(2026, 11, 1, 12, 0, 0)
    observed = datetime(2026, 11, 2, 12, 0, 0)

    for i in range(20):
        conv = Conversation(id=f"conv-pm-{i:03d}", title=f"Item {i}", status="active")
        db.add(conv)
        db.add(MarketplaceListing(
            conversation_id=conv.id,
            marketplace="poshmark",
            state="published",
            listing_id=f"pm-list-{i:03d}",
        ))
    db.commit()

    orders_20 = _make_history_orders(20, sold_at)
    first = order_history.save_orders(db, "poshmark", orders_20, observed, fee_parser_version=2)
    assert first["recorded"] == 20

    with _capture_sql(db) as stmts_1:
        res_1 = order_history.save_orders(db, "poshmark", orders_20[:1], observed + timedelta(minutes=5), fee_parser_version=2)

    with _capture_sql(db) as stmts_20:
        res_20 = order_history.save_orders(db, "poshmark", orders_20, observed + timedelta(minutes=10), fee_parser_version=2)

    assert res_1["updated"] == 1 and res_1["recorded"] == 0
    assert res_20["updated"] == 20 and res_20["recorded"] == 0
    assert len(stmts_20) == len(stmts_1)
    assert len(stmts_20) <= 6
    writes = [s for s in stmts_20 if s.upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    assert writes == []


def test_order_recovery_unchanged_constant_queries_and_zero_writes(db):
    """#3162: unchanged order_recovery._save executes constant SQL and zero writes."""
    sold_at = datetime(2026, 11, 1, 12, 0, 0)
    observed = datetime(2026, 11, 2, 12, 0, 0)

    for i in range(20):
        conv = Conversation(id=f"conv-eb-{i:03d}", title=f"eBay Item {i}", status="active")
        db.add(conv)
        db.add(MarketplaceListing(
            conversation_id=conv.id,
            marketplace="ebay",
            state="published",
            listing_id=f"1234567890{i:02d}",
        ))
    db.commit()

    lines_20 = [
        RecoveryLine(
            order_id=f"eb-ord-{i:03d}",
            line_id=f"eb-line-{i:03d}",
            listing_id=f"1234567890{i:02d}",
            quantity=1,
            status="paid",
            sold_at=sold_at,
            modified_at=sold_at,
        )
        for i in range(20)
    ]
    first = order_recovery._save(db, "ebay", lines_20, observed)
    assert first["recorded"] == 20

    with _capture_sql(db) as stmts_1:
        res_1 = order_recovery._save(db, "ebay", lines_20[:1], observed + timedelta(minutes=5))

    with _capture_sql(db) as stmts_20:
        res_20 = order_recovery._save(db, "ebay", lines_20, observed + timedelta(minutes=10))

    assert res_1["unchanged"] == 1
    assert res_20["unchanged"] == 20
    assert len(stmts_20) == len(stmts_1)
    assert len(stmts_20) <= 6
    writes = [s for s in stmts_20 if s.upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    assert writes == []


def test_home_and_attention_no_savepoints(db):
    """#3166: home_summary and attention_inbox avoid SAVEPOINT round trips and bound query counts."""
    now = datetime(2026, 12, 1, 15, 0, 0, tzinfo=UTC)
    for i in range(5):
        conv = Conversation(id=f"conv-home-{i}", title=f"Jacket {i}", status="active")
        db.add(conv)
        rev = ListingRevision(
            conversation_id=conv.id,
            listing_json={"title": f"Jacket {i}", "price": 40.0 + i, "brand": "Patagonia"},
            etsy_eligible=True,
            source="ai",
        )
        db.add(rev)
        db.flush()
        db.add(Listing(conversation_id=conv.id, current_revision_id=rev.id))
        db.add(MarketplaceListing(
            conversation_id=conv.id,
            marketplace="ebay",
            state="published",
            listing_id=f"eb-{i}",
            revision_id=rev.id,
            listed_price=40.0 + i,
            listed_at=datetime(2026, 11, 20, 12, 0, 0),
        ))
    db.commit()

    with _capture_sql(db) as stmts_home:
        home_dashboard.home_summary(db, tz_name="UTC", now=now)

    with _capture_sql(db) as stmts_att:
        home_dashboard.attention_inbox(db, now=now)

    assert not any("SAVEPOINT" in s.upper() for s in stmts_home)
    assert not any("SAVEPOINT" in s.upper() for s in stmts_att)
    assert len(stmts_home) <= 40
    assert len(stmts_att) <= 35


def test_drift_reader_exact_parity_with_locks_and_anchors(db):
    """#3170: optimized DriftReader matches full price_listings for live items, locked drafts, and anchors."""
    items = [
        ("c-live", {"title": "Live", "price": 50.0, "ebay_specifics": {"price": 50.0}}, {"ebay": {"state": "published", "price": 40.0}}),
        ("c-locked-draft", {"title": "Locked Draft", "price": 50.0, "seller_fields": ["ebay_specifics.price"], "ebay_specifics": {"price": 62.0}}, {}),
        ("c-plain-draft", {"title": "Plain Draft", "price": 50.0, "ebay_specifics": {"price": 62.0}}, {}),
    ]
    for conv_id, doc, _direct in items:
        db.add(Conversation(id=conv_id, title=doc["title"], status="active"))
        rev = ListingRevision(conversation_id=conv_id, listing_json=doc, etsy_eligible=True, source="ai")
        db.add(rev)
        db.flush()
        db.add(Listing(conversation_id=conv_id, current_revision_id=rev.id))
    db.commit()

    for anchor in ("general", "ebay"):
        rules = {
            "enabled": True,
            "anchor": anchor,
            "rules": {
                "ebay": {"percent": 10, "fixed": 0, "rounding": "none"},
                "poshmark": {"percent": 15, "fixed": 0, "rounding": "whole"},
            },
        }
        with patch("anteroom.services.price_consistency.active_rules", return_value=rules):
            full_reader = DriftReader(db)
            fast_reader = DriftReader(
                db,
                live_conv_ids={"c-live"},
                base_prices={conv_id: doc["price"] for conv_id, doc, _ in items},
            )
            for conv_id, _doc, direct in items:
                assert fast_reader.drift(conv_id, direct) == full_reader.drift(conv_id, direct)
            assert "c-locked-draft" in price_listings(db, "c-locked-draft")


def test_hotpath_indexes_migration_upgrade(engine_at_revision):
    """Upgrade from d7e4b2a1c908 adds all five hotpath composite indexes cleanly."""
    from anteroom.services.schema_migrations import ensure_schema

    engine = engine_at_revision("d7e4b2a1c908")
    ensure_schema(engine)
    inspector = inspect(engine)
    expected = {
        "marketplace_sales": "ix_marketplace_sales_owner_market_listing",
        "marketplace_listings": "ix_marketplace_listings_owner_market_listing",
        "photos": {"ix_photos_owner_checksum", "ix_photos_owner_conv_market_order"},
        "jobs": "ix_jobs_owner_conv_created",
    }
    for table, names in expected.items():
        present = {idx["name"] for idx in inspector.get_indexes(table)}
        wanted = {names} if isinstance(names, str) else names
        assert wanted.issubset(present), f"Missing {wanted - present} on {table}"
