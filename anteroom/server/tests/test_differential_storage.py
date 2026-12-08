"""Differential tests comparing SQLite and Postgres storage semantics side by side.

Under the Postgres test suite (ANTEROOM_TEST_DATABASE_URL set), `migrated_engine`
is PostgreSQL and each test compares it against an identically migrated SQLite
oracle running the exact same sequence of repository and service operations.
Under the SQLite suite, the oracle verifies deterministic repeatability across
two independent migrated engines.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from anteroom.database import make_engine
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.services import draft_scheduling, listing_persistence, schema_migrations


def _oracle_sqlite_engine(tmp_path: Path, name: str = "oracle.db") -> Engine:
    db_file = tmp_path / name
    engine = make_engine(f"sqlite:///{db_file}")
    schema_migrations.ensure_schema(engine)
    return engine


def _run_listing_and_marketplace_workload(engine: Engine) -> dict[str, Any]:
    """Execute a deterministic multi-step listing, revision, and marketplace state workload."""
    Session = sessionmaker(bind=engine)
    base_time = datetime(2026, 11, 10, 15, 30, 0)
    with Session() as db:
        items = [
            ("conv-001", "Patagonia Nano Puff Jacket — Size L", "Patagonia", 89.5, 1),
            ("conv-002", "Levi's 501 Vintage Jeans 32x30", "Levi's", 48.0, 3),
            ("conv-003", "Unbranded Wool Scarf", None, 22.0, 2),
        ]
        for idx, (cid, title, _brand, _price, _qty) in enumerate(items):
            db.add(
                Conversation(
                    id=cid,
                    title=title,
                    status="draft",
                    created_at=base_time + timedelta(minutes=idx),
                    updated_at=base_time + timedelta(minutes=idx),
                )
            )
        db.flush()

        revision_hashes: dict[str, list[str | None]] = {}
        for cid, title, brand, price, qty in items:
            r1 = listing_persistence.save_revision(
                db,
                cid,
                {
                    "title": title,
                    "brand": brand,
                    "price": price,
                    "quantity": qty,
                    "condition": "Good",
                    "description": f"{title}\n\nFlaws: None",
                },
                source="manual",
                commit=False,
            )
            r2 = listing_persistence.save_revision(
                db,
                cid,
                {
                    "title": f"{title} (Updated)",
                    "brand": brand,
                    "price": price + 5.0,
                    "quantity": qty,
                    "condition": "Good",
                    "description": f"{title}\n\nFlaws: Minor wear",
                },
                source="manual",
                commit=False,
            )
            revision_hashes[cid] = [r1.normalized_hash, r2.normalized_hash]

        repo = MarketplaceListingRepo(db)
        repo.save(
            "conv-001",
            "ebay",
            {
                "state": "published",
                "listing_id": "123456789012",
                "listing_url": "https://www.ebay.com/itm/123456789012",
                "listed_price": 94.5,
                "listed_at": base_time + timedelta(hours=1),
            },
        )
        repo.save(
            "conv-001",
            "poshmark",
            {
                "state": "published",
                "listing_id": "posh-abc-001",
                "listing_url": "https://poshmark.com/listing/posh-abc-001",
                "listed_price": 99.0,
                "listed_at": base_time + timedelta(hours=2),
            },
        )
        repo.save(
            "conv-002",
            "mercari",
            {
                "state": "draft",
                "draft_url": "https://www.mercari.com/sell/draft/m1/",
            },
        )
        db.commit()

        convs = db.query(Conversation).order_by(Conversation.id.asc()).all()
        listings = db.query(Listing).order_by(Listing.conversation_id.asc()).all()
        revs_by_id = {
            rev.id: rev
            for rev in db.query(ListingRevision).all()
        }
        mp_rows = (
            db.query(MarketplaceListing)
            .order_by(MarketplaceListing.conversation_id.asc(), MarketplaceListing.marketplace.asc())
            .all()
        )
        return {
            "revision_hashes": revision_hashes,
            "conversations": [(c.id, c.title, c.status) for c in convs],
            "current_listings": [
                (
                    lst.conversation_id,
                    (revs_by_id[lst.current_revision_id].listing_json if lst.current_revision_id else {}).get("title"),
                    (revs_by_id[lst.current_revision_id].listing_json if lst.current_revision_id else {}).get("brand"),
                    (revs_by_id[lst.current_revision_id].listing_json if lst.current_revision_id else {}).get("price"),
                    revs_by_id[lst.current_revision_id].inventory_quantity if lst.current_revision_id else None,
                )
                for lst in listings
            ],
            "summaries": repo.summaries(["conv-001", "conv-002", "conv-003"]),
            "listing_urls": repo.listing_urls(),
            "marketplace_listings": [
                (
                    row.conversation_id,
                    row.marketplace,
                    row.state,
                    row.listing_id,
                    row.listing_url,
                    row.draft_url,
                    float(row.listed_price) if row.listed_price is not None else None,
                )
                for row in mp_rows
            ],
        }


def _run_scheduling_and_sales_workload(engine: Engine) -> dict[str, Any]:
    """Run draft scheduling, edit-unschedule, and sales ordering against one engine."""
    Session = sessionmaker(bind=engine)
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    scheduled_at = now + timedelta(hours=4)

    with Session() as db:
        conv = Conversation(id="sched-001", title="Arc'teryx Shell Jacket", status="draft")
        db.add(conv)
        db.flush()
        rev = listing_persistence.save_revision(
            db,
            conv.id,
            {
                "title": "Arc'teryx Shell Jacket",
                "description": "Clean technical shell.\n\nFlaws: None",
                "brand": "Arc'teryx",
                "category": "Men > Coats & Jackets",
                "condition": "Good",
                "price": 180.0,
                "quantity": 2,
                "size": "L",
                "color": "Black",
            },
            source="manual",
            commit=True,
        )

        listing_row = db.query(Listing).filter(Listing.conversation_id == conv.id).one()
        listing_row.ready_to_list = True
        listing_row.scheduled_publish_at = scheduled_at.replace(tzinfo=None)
        listing_row.scheduled_marketplaces = ["ebay", "poshmark"]
        listing_row.scheduled_revision_id = rev.id
        listing_row.scheduled_confirmed_at = now.replace(tzinfo=None)
        listing_row.scheduled_status = "scheduled"
        db.commit()

        before_edit = (
            listing_row.ready_to_list,
            listing_row.scheduled_publish_at.isoformat() if listing_row.scheduled_publish_at else None,
            list(listing_row.scheduled_marketplaces or []),
            listing_row.scheduled_status,
        )

        # Editing a scheduled draft must unschedule it cleanly on both engines.
        unscheduled = draft_scheduling.unschedule_on_edit(db, conv.id)
        db.commit()
        db.refresh(listing_row)
        after_edit = (
            unscheduled,
            listing_row.scheduled_publish_at,
            listing_row.scheduled_marketplaces,
            listing_row.scheduled_confirmed_at,
            listing_row.scheduled_status,
        )

        db.add_all(
            [
                MarketplaceSale(
                    conversation_id=conv.id,
                    marketplace="ebay",
                    order_id="ord-100",
                    line_id="line-1",
                    listing_id="itm-100",
                    quantity=1,
                    order_status="paid",
                    financials={"gross": 180.0, "fees": 23.4},
                    sold_at=(now + timedelta(minutes=10)).replace(tzinfo=None),
                ),
                MarketplaceSale(
                    conversation_id=conv.id,
                    marketplace="poshmark",
                    order_id="ord-101",
                    line_id="line-1",
                    listing_id="itm-101",
                    quantity=1,
                    order_status="cancelled",
                    financials={"gross": 185.0, "fees": 37.0},
                    sold_at=(now + timedelta(minutes=20)).replace(tzinfo=None),
                ),
            ]
        )
        db.commit()

        sales = (
            db.query(MarketplaceSale)
            .filter(MarketplaceSale.conversation_id == conv.id)
            .order_by(MarketplaceSale.order_id.asc())
            .all()
        )
        return {
            "before_edit": before_edit,
            "after_edit": after_edit,
            "sales": [
                (s.marketplace, s.order_id, s.line_id, s.order_status, s.quantity, s.financials)
                for s in sales
            ],
        }


def test_differential_listing_and_marketplace_parity(migrated_engine: Engine, tmp_path: Path) -> None:
    oracle = _oracle_sqlite_engine(tmp_path, "oracle-listings.db")
    try:
        actual = _run_listing_and_marketplace_workload(migrated_engine)
        expected = _run_listing_and_marketplace_workload(oracle)
        assert actual == expected
    finally:
        oracle.dispose()


def test_differential_scheduling_and_sales_parity(migrated_engine: Engine, tmp_path: Path) -> None:
    oracle = _oracle_sqlite_engine(tmp_path, "oracle-sched.db")
    try:
        actual = _run_scheduling_and_sales_workload(migrated_engine)
        expected = _run_scheduling_and_sales_workload(oracle)
        assert actual == expected
    finally:
        oracle.dispose()
