"""Read-volume and correctness tests for MCP search_inventory and Home/Needs Attention (#2394)."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation, Photo
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.sourcing import SourceBox
from anteroom.services import (  # noqa: F401
    business_context,
    category_fields,
    home_dashboard,
    listing_persistence,
    mcp_http,
    schema_migrations,
    similar_items,
)
from anteroom.services.marketplace_delist import DELIST_INCOMPLETE
from test_seller_ownership import migration_engine  # noqa: F401


def _heavy_listing_json(index: int, *, title: str, brand: str, size: str, price: float,
                        cost: float | None = 10.0, quantity: int | None = 1,
                        sku: str = "", condition: str | None = "Good",
                        labels: list[str] | None = None) -> dict:
    """Realistic ~35 KB listing document matching production marketplace_forms size."""
    doc: dict = {
        "title": title,
        "brand": brand,
        "size": size,
        "price": price,
        "cost": cost,
        "quantity": quantity,
        "sku": sku,
        "condition": condition,
        "category_path": ["Women", "Tops", "Blouses"],
        "type": "Blouse",
        "ebay_specifics": {"season": ["Spring"], "material": ["Cotton"]},
        # ~34 KB of marketplace form schemas & cached dropdown metadata.
        "marketplace_forms": {
            "ebay": {"schema_blob": f"item-{index}-" + ("x" * 17000)},
            "poshmark": {"schema_blob": f"item-{index}-" + ("y" * 17000)},
        },
    }
    if labels is not None:
        doc["labels"] = labels
    return doc


def _value_bytes(value) -> int:
    """Measure untruncated serialized bytes of a DB cell or ORM row."""
    if value is None:
        return 4
    if hasattr(value, "_sa_instance_state"):
        attrs = {k: v for k, v in value.__dict__.items() if k != "_sa_instance_state"}
        return len(json.dumps(attrs, default=str).encode("utf-8"))
    if isinstance(value, (dict, list)):
        return len(json.dumps(value, default=str).encode("utf-8"))
    return len(str(value).encode("utf-8"))


def _row_bytes(row) -> int:
    if isinstance(row, tuple) or hasattr(row, "_fields"):
        return sum(_value_bytes(cell) for cell in tuple(row))
    return _value_bytes(row)


def _capture_orm_reads(db: Session):
    """Observe executed ORM queries, their SQL, row count, and untruncated serialized size."""
    records: list[tuple[str, int, int]] = []

    def measure(state):
        result = state.invoke_statement()
        frozen = result.freeze()
        sql = str(state.statement.compile(dialect=db.bind.dialect))
        byte_size = sum(_row_bytes(row) for row in frozen.data)
        records.append((sql, len(frozen.data), byte_size))
        return frozen()

    return records, measure


def test_search_inventory_reads_compact_fields_on_1400_item_shop(migration_engine):  # noqa: F811
    engine = migration_engine
    schema_migrations.ensure_schema(engine)
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    item_count = 1400
    seller_a = "00000000-0000-0000-0000-000000000001"
    seller_b = "00000000-0000-0000-0000-000000000002"
    owner = seller_a if engine.dialect.name == "postgresql" else "00000000-0000-0000-0000-000000000000"

    with Session(engine) as db:
        db.add(SourceBox(id="box-1", user_id=owner, store="Thrift", title="Winter Bin"))
        db.flush()

        conversations: list[Conversation] = []
        revisions: list[ListingRevision] = []
        listings: list[Listing] = []
        photos: list[Photo] = []
        market_rows: list[MarketplaceListing] = []

        for idx in range(item_count):
            conv_id = f"inv-{idx:04d}"
            rev_id = f"rev-{idx:04d}"
            is_special_rev_labels = idx == 0
            is_zero_values = idx == 1
            is_no_rev = idx == 2
            is_fav_boxed = idx == 3

            if is_special_rev_labels:
                notes = json.dumps({"sellerNotes": "Stored in attic"})
            elif is_zero_values:
                notes = json.dumps({"vendooLabels": "Clearance"})
            elif is_fav_boxed:
                notes = json.dumps({"vendooLabels": "Bin-A, Featured", "sku": "NOTE-SKU-3"})
            else:
                notes = json.dumps({"vendooLabels": "General", "sku": f"SKU-{idx:04d}"})

            status = "active" if idx % 3 == 0 else ("sold" if idx % 3 == 1 else "draft")
            conversations.append(Conversation(
                id=conv_id,
                user_id=owner,
                title=f"Fallback Title {idx:04d}",
                status=status,
                notes=notes,
                box_id="box-1" if is_fav_boxed else None,
                favorite=is_fav_boxed,
                updated_at=now + timedelta(seconds=idx),
            ))

            if not is_no_rev:
                if is_special_rev_labels:
                    doc = _heavy_listing_json(
                        idx, title="Rare Silk Scarf", brand="Hermes", size="OS",
                        price=250.0, cost=40.0, quantity=2, sku="SCARF-01",
                        condition="Like New", labels=["Luxury", "RevisionOnlyLabel"],
                    )
                elif is_zero_values:
                    doc = _heavy_listing_json(
                        idx, title="Free Sample Tee", brand="Gap", size="M",
                        price=0, cost=0, quantity=0, sku="", condition="",
                    )
                elif is_fav_boxed:
                    doc = _heavy_listing_json(
                        idx, title="Favorite Wool Sweater", brand="Pendleton", size="L",
                        price=85.5, cost=15.0, quantity=1, sku="", condition="Good",
                        labels=["IgnoredBecauseNotesHasVendooLabels"],
                    )
                else:
                    doc = _heavy_listing_json(
                        idx, title=f"Catalog Item {idx:04d}", brand=f"Brand{idx % 20}",
                        size="M", price=25.0 + (idx % 50), sku=f"SKU-{idx:04d}",
                    )
                revisions.append(ListingRevision(
                    id=rev_id, user_id=owner, conversation_id=conv_id,
                    source="test", listing_json=doc,
                ))
                listings.append(Listing(
                    conversation_id=conv_id, user_id=owner, current_revision_id=rev_id,
                ))

            if idx in (0, 3):
                market_rows.append(MarketplaceListing(
                    user_id=owner, conversation_id=conv_id, marketplace="ebay",
                    state="published", listing_id=f"eb-{idx}",
                    listing_url=f"https://www.ebay.com/itm/{idx}",
                    revision_id=rev_id,
                ))

            # 5 main photos per item = 7,000 rows total.
            for order in range(5):
                photos.append(Photo(
                    id=f"p-{idx:04d}-{order}", user_id=owner, conversation_id=conv_id,
                    original_filename=f"{order}.jpg", stored_filename=f"{idx}-{order}.jpg",
                    mime_type="image/jpeg", size_bytes=100, display_order=order,
                    checksum=f"chk-{idx:04d}-{order}",
                ))

        # Add a second seller's item on Postgres to verify RLS scoping.
        if engine.dialect.name == "postgresql":
            conversations.append(Conversation(
                id="bob-only", user_id=seller_b, title="Bob Secret Jacket", status="active",
                notes=json.dumps({"vendooLabels": "Secret"}), updated_at=now + timedelta(days=1),
            ))
            revisions.append(ListingRevision(
                id="bob-rev", user_id=seller_b, conversation_id="bob-only", source="test",
                listing_json=_heavy_listing_json(9999, title="Bob Secret Jacket", brand="SecretBrand",
                                                 size="L", price=999.0, condition="New"),
            ))
            listings.append(Listing(conversation_id="bob-only", user_id=seller_b, current_revision_id="bob-rev"))

        db.add_all(conversations)
        db.flush()
        db.add_all(revisions)
        db.flush()
        db.add_all(listings)
        db.add_all(photos)
        db.add_all(market_rows)
        db.commit()

    def _run_checks(session: Session) -> None:
        # Measure baseline full listing_json read for the same 1,400 items.
        baseline_rows = session.execute(
            select(Listing.conversation_id, Listing.current_revision_id, ListingRevision.listing_json)
            .outerjoin(ListingRevision, ListingRevision.id == Listing.current_revision_id)
        ).all()
        baseline_bytes = sum(_row_bytes(row) for row in baseline_rows)
        assert baseline_bytes > 40_000_000  # ~48 MB for 1,400 x 35 KB docs

        reads, measure = _capture_orm_reads(session)
        event.listen(session, "do_orm_execute", measure, retval=True)
        try:
            unfiltered = mcp_http._tool_search_inventory(session, {"limit": 25, "offset": 0})
        finally:
            event.remove(session, "do_orm_execute", measure)

        total_bytes = sum(b for _, _, b in reads)
        reduction = 1.0 - (total_bytes / baseline_bytes)
        print(
            f"search_inventory 1400-item shop: baseline_bytes={baseline_bytes:,} "
            f"actual_bytes={total_bytes:,} reduction={reduction:.2%} "
            f"queries={len(reads)} total_rows={sum(r for _, r, _ in reads)}"
        )

        # Done-when: bytes read fall by at least 90% vs reading full listing_json.
        assert reduction >= 0.90, f"Expected >=90% byte reduction, got {reduction:.2%}"

        # Listing query must use inventory_fields rather than selecting full listing_json.
        listing_sqls = [sql for sql, _, _ in reads if "listing_revisions" in sql]
        assert listing_sqls
        assert any("inventory_fields" in sql for sql in listing_sqls)
        for sql in listing_sqls:
            # Must not select the raw whole column `listing_revisions.listing_json` standalone
            # (only narrow key extractions via JSON_EXTRACT on SQLite or `#>`/`->` on Postgres).
            assert not re.search(
                r"(?<!JSON_EXTRACT\()listing_revisions\.listing_json(?!\s*(?:#>|->))", sql
            ), f"Whole listing_json column selected: {sql}"

        # Photo counting must aggregate in SQL instead of fetching all 7,000 photo rows.
        photo_rows_read = sum(r for sql, r, _ in reads if "FROM photos" in sql)
        assert photo_rows_read <= item_count, f"Expected grouped photo counts <= {item_count}, read {photo_rows_read}"

        # Verify exact results across filters and edge cases.
        assert unfiltered["total"] == item_count
        assert len(unfiltered["items"]) == 25

        # Revision-only labels, sellerNotes, condition, brand, sku, price, cost, quantity, photo_count
        by_rev_label = mcp_http._tool_search_inventory(session, {"query": "RevisionOnlyLabel"})
        assert by_rev_label["total"] == 1
        scarf = by_rev_label["items"][0]
        assert scarf["conversation_id"] == "inv-0000"
        assert scarf["title"] == "Rare Silk Scarf"
        assert scarf["brand"] == "Hermes"
        assert scarf["price"] == 250.0
        assert scarf["cost"] == 40.0
        assert scarf["quantity"] == 2
        assert scarf["sku"] == "SCARF-01"
        assert scarf["condition"] == "Like New"
        assert scarf["labels"] == ["Luxury", "RevisionOnlyLabel"]
        assert scarf["live_marketplaces"] == ["ebay"]
        assert scarf["photo_count"] == 5

        by_note = mcp_http._tool_search_inventory(session, {"query": "attic"})
        assert [item["conversation_id"] for item in by_note["items"]] == ["inv-0000"]

        # Zero values (price=0, cost=0, quantity=0) and empty condition -> None
        zero_res = mcp_http._tool_search_inventory(session, {"query": "Free Sample Tee"})
        assert zero_res["total"] == 1
        zero_item = zero_res["items"][0]
        assert zero_item["price"] == 0
        assert zero_item["cost"] == 0
        assert zero_item["quantity"] == 0
        assert zero_item["condition"] is None
        assert zero_item["labels"] == ["Clearance"]

        # Item with no revision falls back to Conversation.title
        no_rev_res = mcp_http._tool_search_inventory(session, {"query": "Fallback Title 0002"})
        assert no_rev_res["total"] == 1
        assert no_rev_res["items"][0]["conversation_id"] == "inv-0002"
        assert no_rev_res["items"][0]["price"] is None

        # Combined filters (favorites_only + box_id + marketplace) and vendooLabels precedence
        fav_res = mcp_http._tool_search_inventory(session, {
            "favorites_only": True, "box_id": "box-1", "marketplace": "ebay",
        })
        assert fav_res["total"] == 1
        fav = fav_res["items"][0]
        assert fav["conversation_id"] == "inv-0003"
        assert fav["sku"] == "NOTE-SKU-3"
        assert fav["labels"] == ["Bin-A", "Featured"]
        assert fav["favorite"] is True
        assert fav["box_id"] == "box-1"

        # Verify Bob's item never leaks into Seller A's search on Postgres.
        secret_res = mcp_http._tool_search_inventory(session, {"query": "Bob Secret"})
        assert secret_res["total"] == 0

    if engine.dialect.name == "postgresql":
        from anteroom.services.hosted_database import SellerDatabaseSession

        with SellerDatabaseSession(bind=engine, user_id=seller_a) as seller_db:
            _run_checks(seller_db)
    else:
        with Session(engine) as db:
            _run_checks(db)


def test_attention_reads_latest_failed_jobs_and_avoids_photo_table_sort(migration_engine):  # noqa: F811
    engine = migration_engine
    schema_migrations.ensure_schema(engine)
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    item_count = 1400
    seller_a = "00000000-0000-0000-0000-000000000001"
    seller_b = "00000000-0000-0000-0000-000000000002"
    owner = seller_a if engine.dialect.name == "postgresql" else "00000000-0000-0000-0000-000000000000"

    with Session(engine) as db:
        conversations: list[Conversation] = []
        revisions: list[ListingRevision] = []
        listings: list[Listing] = []
        jobs: list[Job] = []
        photos: list[Photo] = []

        for idx in range(item_count):
            conv_id = f"att-{idx:04d}"
            rev_id = f"arev-{idx:04d}"
            title = f"Unique Vintage Garment {idx:04d} Code{idx:04d}"
            brand = f"Brand{idx:04d}"
            size = "M"
            notes_dict: dict = {"sellerNotes": "x" * 1000}

            # Duplicate test cases:
            # 1) att-0010 & att-0011: similar title, same brand, same size -> SHOULD match
            if idx == 10:
                title, brand, size = "Patagonia Better Sweater Fleece Jacket Navy", "Patagonia", "L"
            elif idx == 11:
                title, brand, size = "Navy Patagonia Better Sweater Jacket Fleece", "patagonia", "L"
            # 2) att-0012: same title & brand, DIFFERENT size -> must NOT match 10 or 11
            elif idx == 12:
                title, brand, size = "Patagonia Better Sweater Fleece Jacket Navy", "Patagonia", "S"
            # 3) att-0020 & att-0021: shared photo checksum -> SHOULD match
            # 4) att-0030 & att-0031: shared photo checksum, but att-0031 is mergedInto -> must NOT match
            elif idx == 31:
                notes_dict["mergedInto"] = "att-0030"
            # 5) att-0005: latest job is failed native_delist, ALREADY resolved in notes -> must NOT alert
            elif idx == 5:
                notes_dict["marketplaceDelists"] = {"ebay": {"state": "deleted"}}

            conversations.append(Conversation(
                id=conv_id, user_id=owner, title=title, status="active",
                notes=json.dumps(notes_dict), updated_at=now + timedelta(seconds=idx),
            ))
            revisions.append(ListingRevision(
                id=rev_id, user_id=owner, conversation_id=conv_id, source="test",
                listing_json=_heavy_listing_json(
                    idx, title=title, brand=brand, size=size, price=45.0,
                ),
            ))
            listings.append(Listing(
                conversation_id=conv_id, user_id=owner, current_revision_id=rev_id,
            ))

            # 2 jobs per item = 2,800 jobs total:
            # - Every item has an old failed job
            # - Items 0..4 have a NEWER failed job (5 real alerts)
            # - Item 5 has a NEWER failed native_delist job that is resolved in notes
            # - Items 6..1399 have a NEWER completed job (recovered -> must NOT alert)
            jobs.append(Job(
                id=f"job-old-{idx:04d}", user_id=owner, conversation_id=conv_id,
                approved_revision_id=rev_id, listing_snapshot={},
                status="failed", last_error="Old failure",
                created_at=now - timedelta(days=2), updated_at=now - timedelta(days=2),
            ))
            if idx < 5:
                jobs.append(Job(
                    id=f"job-new-{idx:04d}", user_id=owner, conversation_id=conv_id,
                    approved_revision_id=rev_id, listing_snapshot={},
                    status="failed", last_error=f"Current error {idx}",
                    created_at=now - timedelta(hours=1), updated_at=now - timedelta(hours=1),
                ))
            elif idx == 5:
                jobs.append(Job(
                    id=f"job-new-{idx:04d}", user_id=owner, conversation_id=conv_id,
                    approved_revision_id=rev_id, listing_snapshot={},
                    status="failed", current_step="native_delist", last_error=DELIST_INCOMPLETE,
                    created_at=now - timedelta(hours=1), updated_at=now - timedelta(hours=1),
                ))
            else:
                jobs.append(Job(
                    id=f"job-new-{idx:04d}", user_id=owner, conversation_id=conv_id,
                    approved_revision_id=rev_id, listing_snapshot={},
                    status="completed", last_error=None,
                    created_at=now - timedelta(hours=1), updated_at=now - timedelta(hours=1),
                ))

            # 5 photos per item = 7,000 photos total.
            for order in range(5):
                if idx in (20, 21) and order == 1:
                    checksum = "shared-dup-photo"
                elif idx in (30, 31) and order == 0:
                    checksum = "shared-merged-photo"
                elif 40 <= idx < 50 and order == 4:
                    # Stock placeholder on 10 items (> _SHARED_LIMIT=6): must NOT match.
                    checksum = "stock-placeholder-photo"
                else:
                    checksum = f"uniq-chk-{idx:04d}-{order}"
                photos.append(Photo(
                    id=f"ap-{idx:04d}-{order}", user_id=owner, conversation_id=conv_id,
                    original_filename=f"{order}.jpg", stored_filename=f"a-{idx}-{order}.jpg",
                    mime_type="image/jpeg", size_bytes=100, display_order=order,
                    checksum=checksum, created_at=now + timedelta(seconds=order),
                ))

        # Second seller on Postgres with a failed job and matching photo checksum.
        if engine.dialect.name == "postgresql":
            conversations.append(Conversation(
                id="bob-att", user_id=seller_b, title="Patagonia Better Sweater Fleece Jacket Navy",
                status="active", notes="{}", updated_at=now,
            ))
            revisions.append(ListingRevision(
                id="bob-arev", user_id=seller_b, conversation_id="bob-att", source="test",
                listing_json=_heavy_listing_json(
                    9999, title="Patagonia Better Sweater Fleece Jacket Navy",
                    brand="Patagonia", size="L", price=45.0,
                ),
            ))
            listings.append(Listing(conversation_id="bob-att", user_id=seller_b, current_revision_id="bob-arev"))
            jobs.append(Job(
                id="bob-job-fail", user_id=seller_b, conversation_id="bob-att",
                approved_revision_id="bob-arev", listing_snapshot={},
                status="failed", last_error="Bob error", created_at=now, updated_at=now,
            ))
            photos.append(Photo(
                id="bob-photo", user_id=seller_b, conversation_id="bob-att",
                original_filename="0.jpg", stored_filename="bob-0.jpg",
                mime_type="image/jpeg", size_bytes=100, display_order=0,
                checksum="uniq-chk-0000-0", created_at=now,
            ))

        db.add_all(conversations)
        db.flush()
        db.add_all(revisions)
        db.flush()
        db.add_all(listings)
        db.add_all(jobs)
        db.add_all(photos)
        db.commit()

    def _run_checks(session: Session) -> None:
        reads, measure = _capture_orm_reads(session)
        event.listen(session, "do_orm_execute", measure, retval=True)
        try:
            inbox = home_dashboard.attention_inbox(session, now=now.replace(tzinfo=UTC))
        finally:
            event.remove(session, "do_orm_execute", measure)

        job_reads = [(sql, r, b) for sql, r, b in reads if "from jobs" in sql.lower()]
        photo_reads = [(sql, r, b) for sql, r, b in reads if "from photos" in sql.lower()]
        rev_json_reads = [
            (sql, r, b) for sql, r, b in reads
            if "listing_revisions" in sql.lower() and "listing_json" in sql.lower()
        ]
        print(
            f"attention_inbox 1400-item shop: queries={len(reads)} "
            f"job_rows={sum(r for _, r, _ in job_reads)} "
            f"photo_rows={sum(r for _, r, _ in photo_reads)} "
            f"rev_json_rows={sum(r for _, r, _ in rev_json_reads)} "
            f"total_bytes={sum(b for _, _, b in reads):,}"
        )

        # 1. Jobs: read ONLY the latest failed jobs (6 rows: 5 active + 1 resolved native_delist),
        # never all 2,800 jobs or all 1,400 latest jobs, and never listing_snapshot.
        assert job_reads
        assert all("listing_snapshot" not in sql.lower() for sql, _, _ in job_reads)
        assert sum(r for _, r, _ in job_reads) <= 10, (
            f"Expected only latest failed jobs (<=10), read {sum(r for _, r, _ in job_reads)}"
        )

        # 2. Photos: NEVER sort the whole photos table; read only shared checksums + matched covers.
        for sql, _, _ in photo_reads:
            low = sql.lower()
            if "order by" in low:
                assert "where" in low and "conversation_id" in low, (
                    f"Unfiltered ORDER BY on photos table: {sql}"
                )
        assert sum(r for _, r, _ in photo_reads) <= 50, (
            f"Expected compact photo reads (<=50 rows), read {sum(r for _, r, _ in photo_reads)}"
        )

        # 3. listing_revisions: similar_items reads inventory_fields for the shop and touches
        # listing_json ONLY for candidate/matched duplicate items (<= 20 rows, not 1,400).
        assert sum(r for _, r, _ in rev_json_reads) <= 20, (
            f"Expected listing_json reads only for candidate pairs (<=20), read {sum(r for _, r, _ in rev_json_reads)}"
        )

        # 4. Exact attention inbox results.
        attention = inbox["needs_attention"]
        failed_keys = sorted(item["key"] for item in attention if item["kind"] == "failed_job")
        assert failed_keys == [f"failed-job:att-{i:04d}:job-new-{i:04d}" for i in range(5)]

        dup_keys = sorted(item["key"] for item in attention if item["kind"] == "duplicate_listing")
        assert dup_keys == ["duplicate:att-0010:att-0011", "duplicate:att-0020:att-0021"]

        # 5. Direct find_similar result keeps full item metadata (size, brand, price, cover_url).
        sim = similar_items.find_similar(session, compute_fingerprints=False)
        pairs_by_ids = {
            frozenset((pair["first"]["id"], pair["second"]["id"])): pair
            for pair in sim["pairs"]
        }
        assert set(pairs_by_ids) == {
            frozenset(("att-0010", "att-0011")),
            frozenset(("att-0020", "att-0021")),
        }
        title_pair = pairs_by_ids[frozenset(("att-0010", "att-0011"))]
        assert title_pair["reasons"] == ["similar_title"]
        assert title_pair["first"]["size"] == "L"
        assert title_pair["second"]["size"] == "L"
        assert title_pair["first"]["brand"].lower() == "patagonia"
        assert title_pair["first"]["price"] == 45.0
        assert title_pair["first"]["cover_url"].startswith("/api/photos/ap-0010-0/")
        photo_pair = pairs_by_ids[frozenset(("att-0020", "att-0021"))]
        assert photo_pair["reasons"] == ["same_photo"]
        assert photo_pair["first"]["cover_url"].startswith("/api/photos/ap-0020-0/")

    if engine.dialect.name == "postgresql":
        from anteroom.services.hosted_database import SellerDatabaseSession

        with SellerDatabaseSession(bind=engine, user_id=seller_a) as seller_db:
            _run_checks(seller_db)
    else:
        with Session(engine) as db:
            _run_checks(db)
