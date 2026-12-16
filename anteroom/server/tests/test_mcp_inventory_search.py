"""Correctness of SQL-side inventory search filtering, ordering and pagination."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import event
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation, Photo
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import mcp_http, schema_migrations

SELLER_A = "00000000-0000-0000-0000-000000000001"
SELLER_B = "00000000-0000-0000-0000-000000000002"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC).replace(tzinfo=None)


def _owner(engine) -> str:
    return SELLER_A if engine.dialect.name == "postgresql" else "00000000-0000-0000-0000-000000000000"


def _add_item(
    db: Session,
    conv_id: str,
    *,
    owner: str,
    title: str | None = None,
    status: str = "draft",
    notes: dict | None = None,
    listing: dict | None = None,
    updated_at: datetime | None = None,
    favorite: bool = False,
    photos: int = 0,
    live: dict[str, str] | None = None,
    sale: tuple[str, str, str] | None = None,
    scheduled_status: str | None = None,
    validation_status: str | None = None,
    validation_errors: list | None = None,
    draft_hold_reason: str | None = None,
    revision_id: str | None = None,
) -> str:
    conv_id = conv_id
    rev_id = revision_id or f"{conv_id}-rev"
    db.add(Conversation(
        id=conv_id,
        user_id=owner,
        title=title if title is not None else f"Title {conv_id}",
        notes=json.dumps(notes) if notes is not None else None,
        status=status,
        favorite=favorite,
        updated_at=updated_at or NOW,
    ))
    db.flush()
    if listing is not None:
        db.add(ListingRevision(
            id=rev_id,
            user_id=owner,
            conversation_id=conv_id,
            source="test",
            listing_json=listing,
        ))
        db.flush()
        db.add(Listing(
            conversation_id=conv_id,
            user_id=owner,
            current_revision_id=rev_id,
            scheduled_status=scheduled_status,
            validation_status=validation_status,
            validation_errors=validation_errors,
            draft_hold_reason=draft_hold_reason,
        ))
    elif (
        scheduled_status is not None
        or validation_status is not None
        or draft_hold_reason is not None
    ):
        db.add(Listing(
            conversation_id=conv_id,
            user_id=owner,
            current_revision_id=None,
            scheduled_status=scheduled_status,
            validation_status=validation_status,
            validation_errors=validation_errors,
            draft_hold_reason=draft_hold_reason,
        ))
    for marketplace, state in (live or {}).items():
        db.add(MarketplaceListing(
            user_id=owner,
            conversation_id=conv_id,
            marketplace=marketplace,
            state=state,
            listing_id=f"{conv_id}-{marketplace}",
            listing_url=f"https://www.{marketplace}.com/item/{conv_id}",
            revision_id=rev_id,
        ))
    if sale is not None:
        marketplace, order_id, line_id = sale
        db.add(MarketplaceSale(
            user_id=owner,
            conversation_id=conv_id,
            marketplace=marketplace,
            order_id=order_id,
            line_id=line_id,
            listing_id=f"{conv_id}-{marketplace}",
            quantity=1,
            order_status="paid",
            source="marketplace",
            sold_at=NOW,
            received_at=NOW,
        ))
    for order in range(photos):
        db.add(Photo(
            id=f"{conv_id}-photo-{order}",
            user_id=owner,
            conversation_id=conv_id,
            original_filename=f"{order}.jpg",
            stored_filename=f"{conv_id}-{order}.jpg",
            mime_type="image/jpeg",
            size_bytes=100,
            display_order=order,
            checksum=f"chk-{conv_id}-{order}",
        ))
    db.flush()
    return conv_id


def _search(db: Session, **args) -> dict:
    return mcp_http._tool_search_inventory(db, args)


def test_search_inventory_status_text_pagination_and_order_are_sql_side(migrated_engine):  # noqa: F811
    engine = migrated_engine
    schema_migrations.ensure_schema(engine)
    owner = _owner(engine)
    with Session(engine) as db:
        _add_item(db, "stale-live", owner=owner, title="Blue Wool Coat", status="draft",
                  live={"ebay": "published"}, updated_at=NOW + timedelta(minutes=8))
        _add_item(db, "stale-sold", owner=owner, title="Red Silk Scarf", status="active",
                  sale=("ebay", "ord-stale", "line-stale"), updated_at=NOW + timedelta(minutes=6))
        _add_item(db, "notes-draft", owner=owner, title="Green Cotton Tee", status="active",
                  notes={"vendooStatus": "draft"}, updated_at=NOW + timedelta(minutes=5))
        _add_item(
            db, "notes-active", owner=owner, title="Brown Leather Boots", status="draft",
            notes={"vendooStatus": "active"}, updated_at=NOW + timedelta(minutes=4),
            listing={"title": "Brown Leather Boots", "brand": "Example Boots", "sku": "BOOT-1",
                     "price": 80, "condition": "Good", "labels": ["Boots", "Leather"]},
        )
        # Complex seller-mark/delist fallback: delisted Poshmark import is a draft, not active.
        _add_item(
            db, "fallback-delisted", owner=owner, title="Yellow Rain Jacket", status="active",
            notes={
                "vendooStatus": "active",
                "vendooMarketplaces": ["poshmark"],
                "vendooListingUrls": {"poshmark": "https://poshmark.com/listing/abcdefghijklmnopqrstuvwx"},
                "marketplaceDelists": {"poshmark": {"state": "deleted", "listing_id": "abcdefghijklmnopqrstuvwx"}},
            },
            updated_at=NOW + timedelta(minutes=7),
        )
        # No listing row and no photos: fields fall back to the conversation and zero.
        _add_item(db, "missing-listing", owner=owner, title="Purple Missing Listing", status="draft",
                  updated_at=NOW + timedelta(minutes=1))
        # Collision at the same timestamp proves the id DESC tiebreak across pages.
        _add_item(db, "tie-a", owner=owner, title="Tie Item A", status="draft",
                  updated_at=NOW + timedelta(minutes=3))
        _add_item(db, "tie-b", owner=owner, title="Tie Item B", status="draft",
                  updated_at=NOW + timedelta(minutes=3))
        db.commit()

        drafts = _search(db, status="draft")
        assert drafts["total"] == 5
        assert [item["conversation_id"] for item in drafts["items"]] == [
            "fallback-delisted", "notes-draft", "tie-b", "tie-a", "missing-listing",
        ]
        assert next(i for i in drafts["items"] if i["conversation_id"] == "fallback-delisted")["status"] == "draft"
        active = _search(db, status="active")
        assert active["total"] == 2
        assert {item["conversation_id"] for item in active["items"]} == {"stale-live", "notes-active"}
        sold = _search(db, status="sold")
        assert [item["conversation_id"] for item in sold["items"]] == ["stale-sold"]

        # Text matches revision fields, seller notes, and the missing-listing title fallback.
        assert [i["conversation_id"] for i in _search(db, query="example boots")["items"]] == ["notes-active"]
        assert [i["conversation_id"] for i in _search(db, query="BOOT-1")["items"]] == ["notes-active"]
        assert [i["conversation_id"] for i in _search(db, query="leather")["items"]] == ["notes-active"]
        assert [i["conversation_id"] for i in _search(db, query="purple missing")["items"]] == ["missing-listing"]
        missing = _search(db, query="purple missing")["items"][0]
        assert missing["title"] == "Purple Missing Listing"
        assert missing["photo_count"] == 0 and missing["price"] is None and missing["labels"] == []
        assert missing["draft_hold_reason"] is None

        # SQL count/pagination keeps exact total while loading only the requested page.
        page1 = _search(db, limit=2, offset=0)
        page2 = _search(db, limit=2, offset=2)
        page3 = _search(db, limit=2, offset=4)
        page4 = _search(db, limit=2, offset=6)
        page5 = _search(db, limit=2, offset=8)
        assert page1["total"] == page2["total"] == page3["total"] == 8
        assert page4["total"] == 8 and page5["items"] == []
        combined = page1["items"] + page2["items"] + page3["items"] + page4["items"]
        assert [item["conversation_id"] for item in combined] == [
            "stale-live", "fallback-delisted", "stale-sold", "notes-draft",
            "notes-active", "tie-b", "tie-a", "missing-listing",
        ]
        assert [i["conversation_id"] for i in _search(db, status="draft", query="item", limit=1, offset=1)["items"]] == ["tie-a"]


def test_search_inventory_text_filters_cover_all_fields_and_escape_like_wildcards(migrated_engine):  # noqa: F811
    engine = migrated_engine
    schema_migrations.ensure_schema(engine)
    owner = _owner(engine)
    with Session(engine) as db:
        _add_item(
            db, "rev-fields", owner=owner, title="Plain Title", status="draft",
            notes={"sellerNotes": "Stored in attic", "sku": ""},
            listing={"title": "Hidden Revision Title", "sku": "REV-SKU", "brand": "RevBrand",
                     "labels": ["Luxury", "RevisionOnlyLabel"]},
        )
        _add_item(
            db, "note-labels", owner=owner, title="Second Item", status="draft",
            notes={"vendooLabels": "Shelf  A,  Bin-B", "sku": "NOTE-SKU"},
            listing={"title": "Second Item", "sku": "", "labels": ["IgnoredRevisionLabel"]},
        )
        _add_item(db, "percent-item", owner=owner, title="100% Cotton Tee", status="draft")
        _add_item(db, "plain-item", owner=owner, title="Plain Cotton Tee", status="draft")
        _add_item(db, "underscore-item", owner=owner, title="Code_A Shirt", status="draft")
        db.commit()

        def ids(query: str) -> list[str]:
            return [item["conversation_id"] for item in _search(db, query=query)["items"]]

        assert ids("hidden revision") == ["rev-fields"]
        assert ids("rev-sku") == ["rev-fields"]
        assert ids("revbrand") == ["rev-fields"]
        assert ids("revisiononlylabel") == ["rev-fields"]
        assert ids("luxury revisiononlylabel") == ["rev-fields"]
        assert ids("attic") == ["rev-fields"]
        assert ids("note-sku") == ["note-labels"]
        assert ids("ignored-sku") == []
        assert ids("shelf a") == ["note-labels"]
        assert ids("bin-b") == ["note-labels"]
        assert ids("ignoredrevisionlabel") == []
        # Python substring semantics: % and _ are literal characters, not LIKE wildcards.
        assert ids("%") == ["percent-item"]
        assert ids("_") == ["underscore-item"]


def test_search_inventory_marketplace_filters_use_live_and_sold_records(migrated_engine):  # noqa: F811
    engine = migrated_engine
    schema_migrations.ensure_schema(engine)
    owner = _owner(engine)
    with Session(engine) as db:
        _add_item(db, "direct-ebay", owner=owner, title="Direct Ebay", status="active",
                  live={"ebay": "published"})
        _add_item(db, "imported-etsy", owner=owner, title="Imported Etsy", status="draft",
                  notes={"vendooMarketplaces": ["etsy"]})
        _add_item(
            db, "sold-ledger", owner=owner, title="Sold Ledger", status="active",
            live={"ebay": "published"},
            sale=("ebay", "ord-sold", "line-sold"),
        )
        _add_item(
            db, "sold-import", owner=owner, title="Sold Import", status="active",
            notes={
                "vendooStatus": "sold",
                "vendooMarketplaces": ["poshmark", "ebay"],
                "vendooDates": {"soldByMarketplace": {"poshmark": "2026-11-01T00:00:00Z"}},
            },
        )
        _add_item(
            db, "marked-not-listed", owner=owner, title="Marked Not Listed", status="active",
            notes={
                "vendooStatus": "active",
                "vendooMarketplaces": ["mercari"],
                "marketplaceMarks": {"mercari": {"state": "not_listed"}},
            },
        )
        db.commit()

        ebay = _search(db, marketplace="ebay")
        assert {i["conversation_id"] for i in ebay["items"]} == {"direct-ebay", "sold-import"}
        assert "sold-ledger" not in {i["conversation_id"] for i in ebay["items"]}
        assert {i["conversation_id"] for i in _search(db, marketplace="etsy")["items"]} == {"imported-etsy"}
        assert {i["conversation_id"] for i in _search(db, marketplace="poshmark")["items"]} == set()
        assert {i["conversation_id"] for i in _search(db, marketplace="mercari")["items"]} == set()
        sold_ebay = _search(db, marketplace="ebay", status="sold")
        assert [item["conversation_id"] for item in sold_ebay["items"]] == ["sold-import"]


def test_search_inventory_reads_only_the_page_after_filters(migrated_engine):  # noqa: F811
    engine = migrated_engine
    schema_migrations.ensure_schema(engine)
    owner = _owner(engine)
    item_count = 400
    with Session(engine) as db:
        for index in range(item_count):
            _add_item(
                db, f"item-{index:04d}", owner=owner,
                title=f"Inventory Item {index:04d}",
                status="draft" if index % 2 else "active",
                notes={"vendooLabels": "Bulk", "sellerNotes": f"Bin {index % 20}"},
                listing={
                    "title": f"Inventory Item {index:04d}",
                    "brand": f"Brand{index % 10}",
                    "sku": f"SKU-{index:04d}",
                    "price": 10 + index % 50,
                    "labels": ["Bulk"],
                    "marketplace_forms": {"large": "x" * 2000},
                },
                updated_at=NOW + timedelta(seconds=index),
            )
        db.commit()
    with Session(engine) as db:
        rows = []
        statements = []

        def capture(state):
            result = state.invoke_statement()
            frozen = result.freeze()
            rows.append(len(frozen.data))
            statements.append(str(state.statement.compile(dialect=db.bind.dialect)))
            return frozen()

        event.listen(db, "do_orm_execute", capture, retval=True)
        try:
            result = _search(db, status="draft", query="Inventory Item 03", limit=5)
        finally:
            event.remove(db, "do_orm_execute", capture)
        assert result["total"] == 50
        assert len(result["items"]) == 5
        assert result["items"][0]["conversation_id"] == "item-0399"
        # A page-sized search must not read every inventory row or any full listing body.
        assert sum(rows) < 120, f"search read {sum(rows)} rows for a 5-item page"
        assert all(
            "listing_json" not in sql or "JSON_EXTRACT" in sql or "#>" in sql or "->" in sql
            for sql in statements
        )


def test_search_inventory_isolates_sellers_on_postgres(migrated_engine):  # noqa: F811
    engine = migrated_engine
    if engine.dialect.name != "postgresql":
        return
    from anteroom.services.hosted_database import SellerDatabaseSession

    schema_migrations.ensure_schema(engine)
    with Session(engine) as db:
        _add_item(db, "alice-live", owner=SELLER_A, title="Alice Public Coat", status="active",
                  live={"ebay": "published"})
        _add_item(db, "bob-secret", owner=SELLER_B, title="Bob Secret Coat", status="active",
                  live={"ebay": "published"}, notes={"sellerNotes": "Bob private note"})
        db.commit()

    with SellerDatabaseSession(bind=engine, user_id=SELLER_A) as seller_db:
        assert [i["conversation_id"] for i in _search(seller_db, status="active")["items"]] == ["alice-live"]
        assert _search(seller_db, query="Bob Secret")["total"] == 0
        assert _search(seller_db, marketplace="ebay")["total"] == 1
        assert _search(seller_db, query="private note")["total"] == 0


def test_search_inventory_text_casefold_and_revision_label_punctuation_match_python(migrated_engine):  # noqa: F811
    engine = migrated_engine
    schema_migrations.ensure_schema(engine)
    owner = _owner(engine)
    with Session(engine) as db:
        _add_item(db, "umlaut-title", owner=owner, title="Straße Jacket", status="draft")
        _add_item(
            db, "umlaut-notes", owner=owner, title="Plain Jacket", status="draft",
            notes={"sellerNotes": "Fits Straße sizing"},
        )
        _add_item(db, "ascii-title", owner=owner, title="STRASSE Plain Tee", status="draft")
        _add_item(
            db, "punct-labels", owner=owner, title="Plain Label Item", status="draft",
            listing={"title": "Plain Label Item", "labels": ["A,B", "[Odd]"]},
        )
        db.commit()

        def ids(query: str) -> list[str]:
            return [item["conversation_id"] for item in _search(db, query=query)["items"]]

        expected = ["umlaut-notes", "ascii-title", "umlaut-title"]
        assert set(ids("Straße")) == set(expected)
        assert set(ids("STRASSE")) == set(expected)
        assert set(ids("strasse")) == set(expected)
        # Revision-only array labels preserve their punctuation, as item_labels does.
        assert ids("a,b") == ["punct-labels"]
        assert ids("[odd]") == ["punct-labels"]
        assert ids("a b") == []
        assert _search(db, query="strasse")["total"] == 3


def test_search_inventory_includes_draft_hold_reason_on_sql_and_fallback_rows(migrated_engine):  # noqa: F811
    engine = migrated_engine
    schema_migrations.ensure_schema(engine)
    owner = _owner(engine)
    with Session(engine) as db:
        _add_item(
            db, "held-sql", owner=owner, title="Held SQL Coat", status="active",
            live={"ebay": "published"}, draft_hold_reason="Needs model photo",
        )
        _add_item(
            db, "held-fallback", owner=owner, title="Held Fallback Coat", status="active",
            notes={"vendooStatus": "active", "marketplaceMarks": {"ebay": {"state": "listed"}}},
            draft_hold_reason="Fallback hold",
        )
        _add_item(db, "not-held", owner=owner, title="Not On Hold Coat", status="active",
                  live={"ebay": "published"})
        db.commit()

        by_id = {item["conversation_id"]: item for item in _search(db, status="active", query="Held")["items"]}
        assert set(by_id) == {"held-sql", "held-fallback"}
        assert by_id["held-sql"]["draft_hold_reason"] == "Needs model photo"
        assert by_id["held-fallback"]["draft_hold_reason"] == "Fallback hold"
        # The SQL page path and fallback path both emit the field for an ordinary read too.
        everything = {item["conversation_id"]: item for item in _search(db, query="Coat")["items"]}
        assert everything["held-sql"]["draft_hold_reason"] == "Needs model photo"
        assert everything["held-fallback"]["draft_hold_reason"] == "Fallback hold"
        assert everything["not-held"]["draft_hold_reason"] is None
