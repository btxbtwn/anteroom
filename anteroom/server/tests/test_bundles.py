from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import sessionmaker

from anteroom.database import get_db, load_models
from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.repositories.queries import ListingRepo
from anteroom.routes import bundles
from anteroom.services import bulk_delete, bundles as service, item_status, listing_persistence, sales_ledger
from anteroom.services.vendoo_import import parse_notes


def _setup(engine):
    load_models()
    db = sessionmaker(bind=engine)()
    items = (
        ("Wool coat", 10, 1, "Women", {"chest": "40 in", "length": "36 in"}),
        ("Canvas tote", 15, 2, "Women", {"width": "14 in"}),
    )
    for index, (title, cost, quantity, dept, measurements) in enumerate(items):
        conv = Conversation(id=f"item-{index}", title=title, status="active")
        db.add(conv)
        db.flush()
        listing_persistence.save_revision(db, conv.id, {
            "title": title, "description": f"{title} description", "price": 20 + index * 10,
            "quantity": quantity, "cost": cost, "brand": "Test", "department": dept,
            "measurements": measurements,
        }, "test", commit=False)
    db.commit()
    app = FastAPI()
    app.include_router(bundles.router)
    app.dependency_overrides[get_db] = lambda: db
    return db, TestClient(app)


def test_bundle_draft_combines_fields_measurements_costs_and_is_idempotent(migrated_engine):
    db, client = _setup(migrated_engine)
    try:
        body = {
            "request_id": "a" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Coat and tote bundle", "price": 45, "sku": "BUNDLE-1", "include_photos": False,
        }
        response = client.post("/api/bundles", json=body)
        assert response.status_code == 200, response.text
        created = response.json()
        bundle_id = created["conversation_id"]
        assert [(c["conversation_id"], c["quantity"], c["cost_cents"]) for c in created["bundle"]["components"]] == [
            ("item-0", 1, 1000),
            ("item-1", 2, 3000),
        ]
        assert created["bundle"]["cost_cents"] == 4000
        listing = ListingRepo(db).get_current(bundle_id)
        saved = ListingRepo(db).get_revision(listing.current_revision_id).listing_json
        assert saved["title"] == "Coat and tote bundle"
        assert saved["price"] == 45 and saved["cost"] == 40 and saved["sku"] == "BUNDLE-1"
        assert "Wool coat description" in saved["description"] and "Canvas tote description" in saved["description"]
        assert "Chest: 40 in" in saved["description"] and "Width: 14 in" in saved["description"]
        assert db.query(BundleComponent).count() == 2
        assert service.bundle_block(db, "item-0") is not None

        retry = client.post("/api/bundles", json=body)
        assert retry.status_code == 200
        assert retry.json()["conversation_id"] == bundle_id
        different = client.post("/api/bundles", json={**body, "price": 40})
        assert different.status_code == 422
        reused = client.post("/api/bundles", json={**body, "request_id": "b" * 32})
        assert reused.status_code == 422
    finally:
        client.close()
        db.close()


def test_bundle_preview_and_marketplace_refusals_for_incompatible_items(migrated_engine):
    db, client = _setup(migrated_engine)
    try:
        # Add a Men's modern item so department mixing disables Poshmark & Depop, and Etsy rejects modern resale.
        men_conv = Conversation(id="item-men", title="Men's jacket", status="active")
        db.add(men_conv)
        db.flush()
        listing_persistence.save_revision(db, men_conv.id, {
            "title": "Men's jacket", "description": "Modern jacket", "price": 50,
            "quantity": 1, "cost": 20, "department": "Men",
            "etsy_specifics": {"who_made": "someone_else", "when_made": "2020_2026"},
        }, "test", commit=False)
        # Mark item-1 live on eBay so preview flags it as ineligible.
        db.add(MarketplaceListing(conversation_id="item-1", marketplace="ebay", state="published", listing_id="ebay-live-1"))
        db.commit()

        preview = client.post("/api/bundles/preview", json={"component_ids": ["item-0", "item-men", "item-1"]})
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["eligible_count"] == 2
        by_id = {row["conversation_id"]: row for row in data["rows"]}
        assert by_id["item-1"]["skip_reason"] is not None and "Delist" in by_id["item-1"]["skip_reason"]
        assert data["marketplace_support"]["ebay"]["supported"] is True
        assert data["marketplace_support"]["poshmark"]["supported"] is False
        assert data["marketplace_support"]["depop"]["supported"] is False
        assert data["marketplace_support"]["etsy"]["supported"] is False

        created = client.post("/api/bundles", json={
            "request_id": "f" * 32, "component_ids": ["item-0", "item-men"],
            "title": "Mixed dept bundle", "price": 70, "include_photos": False,
        })
        assert created.status_code == 200, created.text
        bundle_id = created.json()["conversation_id"]
        assert service.bundle_marketplace_block(db, bundle_id, "ebay") is None
        assert service.bundle_marketplace_block(db, bundle_id, "poshmark") is not None
        assert service.bundle_marketplace_block(db, bundle_id, "depop") is not None
        assert service.bundle_marketplace_block(db, bundle_id, "etsy") is not None
    finally:
        client.close()
        db.close()


def test_bundle_component_edit_requires_confirm_and_recalculates_cost(migrated_engine):
    db, client = _setup(migrated_engine)
    try:
        bundle_id = client.post("/api/bundles", json={
            "request_id": "1" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Bundle", "price": 45, "include_photos": False,
        }).json()["conversation_id"]

        unconfirmed = client.patch(f"/api/bundles/{bundle_id}/components", json={
            "confirm": False,
            "components": [
                {"conversation_id": "item-0", "quantity": 1, "cost_cents": 1200},
                {"conversation_id": "item-1", "quantity": 1, "cost_cents": 1500},
            ],
        })
        assert unconfirmed.status_code == 400

        updated = client.patch(f"/api/bundles/{bundle_id}/components", json={
            "confirm": True,
            "components": [
                {"conversation_id": "item-0", "quantity": 1, "cost_cents": 1200},
                {"conversation_id": "item-1", "quantity": 1, "cost_cents": 1500},
            ],
        })
        assert updated.status_code == 200, updated.text
        assert updated.json()["cost_cents"] == 2700
        listing = ListingRepo(db).get_current(bundle_id)
        saved = ListingRepo(db).get_revision(listing.current_revision_id).listing_json
        assert saved["cost"] == 27.0
    finally:
        client.close()
        db.close()


def test_unbundle_requires_confirmation_and_blocks_while_bundle_is_live_and_blocks_delete(migrated_engine):
    db, client = _setup(migrated_engine)
    try:
        created = client.post("/api/bundles", json={
            "request_id": "c" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Bundle", "price": 45, "include_photos": False,
        }).json()
        bundle_id = created["conversation_id"]
        # Bundled component cannot be deleted while in a bundle.
        assert bulk_delete.review_row(db, "item-0")["skip_reason"] is not None

        assert client.post(f"/api/bundles/{bundle_id}/unbundle", json={"confirm": False}).status_code == 400
        db.add(MarketplaceListing(conversation_id=bundle_id, marketplace="ebay", state="published", listing_id="live-1"))
        db.commit()
        refused = client.post(f"/api/bundles/{bundle_id}/unbundle", json={"confirm": True})
        assert refused.status_code == 409, refused.text
        assert db.query(BundleComponent).count() == 2
        live = db.query(MarketplaceListing).filter_by(conversation_id=bundle_id).one()
        live.state = "deleted"
        db.commit()
        released = client.post(f"/api/bundles/{bundle_id}/unbundle", json={"confirm": True})
        assert released.status_code == 200, released.text
        assert released.json()["released"] == ["item-0", "item-1"]
        assert db.query(BundleComponent).count() == 0
        assert service.bundle_block(db, "item-0") is None
        assert bulk_delete.review_row(db, "item-0")["skip_reason"] is None
    finally:
        client.close()
        db.close()


def test_bundle_sale_reconciles_components_and_allocates_without_double_counting(migrated_engine):
    db, client = _setup(migrated_engine)
    try:
        bundle_id = client.post("/api/bundles", json={
            "request_id": "d" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Bundle", "price": 45, "include_photos": False,
        }).json()["conversation_id"]

        # Component cannot be recorded as an independent sale.
        with pytest.raises(sales_ledger.LedgerError) as error:
            sales_ledger.record_seller_sale(db, "item-0", sales_ledger.SellerSale(
                marketplace="ebay", sold_on=datetime.now(UTC).date(), request_id="e" * 32,
                currency="USD", item_revenue="20", shipping_credit="0", refunds="0",
                fees="1", shipping_cost="1", item_cost="5",
            ))
        assert error.value.status == 409 and "part of a bundle" in str(error.value)

        # Record one sale on the bundle itself.
        result = sales_ledger.record_seller_sale(db, bundle_id, sales_ledger.SellerSale(
            marketplace="ebay", sold_on=datetime.now(UTC).date(), request_id="2" * 32,
            currency="USD", item_revenue="45.01", shipping_credit="0", refunds="0",
            fees="5.00", shipping_cost="4.00", item_cost="40.00",
        ))
        assert result["status"] == "sold"

        # Exactly ONE MarketplaceSale row exists (no double-counting in P&L / analytics).
        sales = db.query(MarketplaceSale).all()
        assert len(sales) == 1
        allocations = sales[0].financials["bundle_allocations"]
        assert len(allocations) == 2
        assert sum(entry["allocated_proceeds_cents"] for entry in allocations) == 4501
        # item-0 (cost 1000) vs item-1 (cost 3000) -> 25% / 75% of 4501 = 1125 + 3376
        assert [entry["allocated_proceeds_cents"] for entry in allocations] == [1125, 3376]

        # Components reflect sold status through item_status without duplicate sales.
        st0 = item_status.status_for(db, "item-0", parse_notes(db.get(Conversation, "item-0").notes))
        st1 = item_status.status_for(db, "item-1", parse_notes(db.get(Conversation, "item-1").notes))
        assert st0.status == "sold" and st0.units_sold == 1
        assert st1.status == "sold" and st1.units_sold == 2

        # Sold bundle cannot be unbundled.
        unbundle_resp = client.post(f"/api/bundles/{bundle_id}/unbundle", json={"confirm": True})
        assert unbundle_resp.status_code == 409

        # Deleting the seller-recorded bundle sale reopens components so they aren't stuck sold.
        sales_ledger.delete_seller_sale(db, sales[0].id, sales[0].financial_revision or 1)
        reloaded = db.get(Conversation, "item-0")
        assert reloaded.status != "sold" and reloaded.settled_at is None
        released = client.post(f"/api/bundles/{bundle_id}/unbundle", json={"confirm": True})
        assert released.status_code == 200
    finally:
        client.close()
        db.close()


def test_unsettled_listing_blocks_bundling_and_scheduling_respects_bundle_guards(migrated_engine):
    from anteroom.services import draft_scheduling

    db, client = _setup(migrated_engine)
    try:
        # An item with an in-flight publish cannot be bundled.
        db.add(MarketplaceListing(conversation_id="item-0", marketplace="ebay", state="publishing"))
        db.commit()
        refused = client.post("/api/bundles", json={
            "request_id": "3" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Blocked bundle", "price": 45, "include_photos": False,
        })
        assert refused.status_code == 409
        db.query(MarketplaceListing).delete()
        db.commit()

        bundle_id = client.post("/api/bundles", json={
            "request_id": "4" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Draft bundle", "price": 45, "include_photos": False,
        }).json()["conversation_id"]
        with pytest.raises(draft_scheduling.SchedulePublishError) as err:
            draft_scheduling._validate_ready(db, "item-0", marketplaces=["ebay"])
        assert err.value.status_code == 409 and "part of a bundle" in str(err.value)
        assert bundle_id
    finally:
        client.close()
        db.close()


def test_imported_live_component_blocked_and_scheduled_bundle_unscheduled_on_edit_or_unbundle(migrated_engine):
    import json
    from anteroom.models.listing import Listing

    db, client = _setup(migrated_engine)
    try:
        # 1. Imported live URL in notes.vendooListingUrls blocks bundling.
        third = Conversation(
            id="item-2", title="Silk scarf", status="active",
            notes=json.dumps({"vendooListingUrls": {"ebay": "https://www.ebay.com/itm/1234567890"}}),
        )
        db.add(third)
        db.flush()
        listing_persistence.save_revision(db, third.id, {
            "title": "Silk scarf", "description": "Scarf description", "price": 25,
            "quantity": 1, "cost": 8, "department": "Women",
        }, "test", commit=False)
        db.commit()

        refused = client.post("/api/bundles", json={
            "request_id": "5" * 32, "component_ids": ["item-0", "item-2"],
            "title": "Should block imported live", "price": 50, "include_photos": False,
        })
        assert refused.status_code == 409

        # Clear imported live URL and create a 3-item bundle.
        third.notes = ""
        db.commit()
        bundle_id = client.post("/api/bundles", json={
            "request_id": "6" * 32, "component_ids": ["item-0", "item-1", "item-2"],
            "title": "Three-item bundle", "price": 75, "include_photos": False,
        }).json()["conversation_id"]

        # 2. Scheduled publishing in progress blocks component edits and unbundling.
        listing = db.query(Listing).filter_by(conversation_id=bundle_id).one()
        listing.scheduled_status = "publishing"
        listing.ready_to_list = True
        db.commit()
        assert client.post(f"/api/bundles/{bundle_id}/unbundle", json={"confirm": True}).status_code == 409
        assert client.patch(f"/api/bundles/{bundle_id}/components", json={
            "confirm": True,
            "components": [
                {"conversation_id": "item-0", "quantity": 1, "cost_cents": 1000},
                {"conversation_id": "item-1", "quantity": 2, "cost_cents": 3000},
            ],
        }).status_code == 409

        # 3. Removing item-2 while scheduled clears schedule, reconciles description, and clears ready_to_list.
        listing.scheduled_status = "scheduled"
        listing.ready_to_list = True
        db.commit()
        updated = client.patch(f"/api/bundles/{bundle_id}/components", json={
            "confirm": True,
            "components": [
                {"conversation_id": "item-0", "quantity": 1, "cost_cents": 1000},
                {"conversation_id": "item-1", "quantity": 2, "cost_cents": 3000},
            ],
        })
        assert updated.status_code == 200, updated.text
        db.refresh(listing)
        assert listing.scheduled_status != "scheduled"
        assert listing.ready_to_list is False
        saved = ListingRepo(db).get_revision(listing.current_revision_id).listing_json
        assert "Silk scarf" not in saved["description"] and "Scarf description" not in saved["description"]
        assert "Wool coat" in saved["description"] and "Canvas tote" in saved["description"]

        # 4. Unbundling a scheduled bundle clears its schedule.
        listing.scheduled_status = "scheduled"
        db.commit()
        released = client.post(f"/api/bundles/{bundle_id}/unbundle", json={"confirm": True})
        assert released.status_code == 200
        db.refresh(listing)
        assert listing.scheduled_status != "scheduled"
    finally:
        client.close()
        db.close()


def _seed_bundle_items(db, count: int, prefix: str = "batch") -> list[str]:
    ids: list[str] = []
    for index in range(count):
        conv_id = f"{prefix}-{index}"
        ids.append(conv_id)
        conv = Conversation(id=conv_id, title=f"Item {prefix}-{index}", status="active")
        db.add(conv)
        db.flush()
        listing_persistence.save_revision(db, conv_id, {
            "title": f"Item {prefix}-{index}", "description": f"Desc {index}",
            "price": 20.0 + index, "quantity": 1, "cost": 5.0,
            "brand": "Test", "department": "Women",
        }, "test", commit=False)
    db.commit()
    return ids


def _capture_sql(engine, fn):
    from sqlalchemy import event

    statements: list[tuple[str, object]] = []

    def before_exec(_conn, _cursor, statement, params, _ctx, _executemany):
        statements.append((statement, params))

    event.listen(engine, "before_cursor_execute", before_exec)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", before_exec)
    return statements, result


def test_bundle_queries_are_constant_between_5_and_15_components(migrated_engine):
    load_models()
    db = sessionmaker(bind=migrated_engine)()
    try:
        ids_5 = _seed_bundle_items(db, 5, prefix="five")
        ids_15 = _seed_bundle_items(db, 15, prefix="fifteen")

        db.expire_all()
        prev_5, _ = _capture_sql(
            migrated_engine,
            lambda: service.preview_bundle(db, service.BundlePreviewRequest(component_ids=ids_5)),
        )
        db.expire_all()
        prev_15, _ = _capture_sql(
            migrated_engine,
            lambda: service.preview_bundle(db, service.BundlePreviewRequest(component_ids=ids_15)),
        )
        assert len(prev_5) == len(prev_15)

        db.expire_all()
        create_5, created_5 = _capture_sql(
            migrated_engine,
            lambda: service.create_bundle(db, service.BundleCreate(
                request_id="7" * 32, component_ids=ids_5, title="Bundle 5", price=100.0, include_photos=False,
            )),
        )
        db.expire_all()
        create_15, created_15 = _capture_sql(
            migrated_engine,
            lambda: service.create_bundle(db, service.BundleCreate(
                request_id="8" * 32, component_ids=ids_15, title="Bundle 15", price=300.0, include_photos=False,
            )),
        )
        assert len(create_5) == len(create_15)
        # include_photos=False must skip querying component photos completely.
        for cid in ids_5:
            assert not any("FROM photos" in stmt and cid in str(params) for stmt, params in create_5)
        for cid in ids_15:
            assert not any("FROM photos" in stmt and cid in str(params) for stmt, params in create_15)

        db.expire_all()
        view_5, _ = _capture_sql(
            migrated_engine,
            lambda: service.bundle_view(db, created_5["conversation_id"]),
        )
        db.expire_all()
        view_15, _ = _capture_sql(
            migrated_engine,
            lambda: service.bundle_view(db, created_15["conversation_id"]),
        )
        assert len(view_5) == len(view_15)
    finally:
        db.close()


def test_bundle_preview_and_create_ignore_marketplace_specific_photos(migrated_engine):
    from anteroom.models.conversation import Photo

    db, client = _setup(migrated_engine)
    try:
        db.add_all([
            Photo(
                conversation_id="item-0", original_filename="a.jpg", stored_filename="a.jpg",
                mime_type="image/jpeg", size_bytes=100, display_order=0, marketplace=None,
            ),
            Photo(
                conversation_id="item-0", original_filename="b.jpg", stored_filename="b.jpg",
                mime_type="image/jpeg", size_bytes=100, display_order=1, marketplace=None,
            ),
            # Marketplace-specific photo must be excluded from bundle preview count.
            Photo(
                conversation_id="item-0", original_filename="ebay.jpg", stored_filename="ebay.jpg",
                mime_type="image/jpeg", size_bytes=100, display_order=0, marketplace="ebay",
            ),
            Photo(
                conversation_id="item-1", original_filename="c.jpg", stored_filename="c.jpg",
                mime_type="image/jpeg", size_bytes=100, display_order=0, marketplace=None,
            ),
            Photo(
                conversation_id="item-1", original_filename="posh.jpg", stored_filename="posh.jpg",
                mime_type="image/jpeg", size_bytes=100, display_order=0, marketplace="poshmark",
            ),
        ])
        db.commit()

        preview = client.post("/api/bundles/preview", json={"component_ids": ["item-0", "item-1"]})
        assert preview.status_code == 200, preview.text
        data = preview.json()
        by_id = {row["conversation_id"]: row for row in data["rows"]}
        assert by_id["item-0"]["photo_count"] == 2
        assert by_id["item-1"]["photo_count"] == 1
        assert data["total_photo_count"] == 3
    finally:
        client.close()
        db.close()


def test_create_bundle_409_parity_for_unsettled_and_imported_live_items(migrated_engine):
    import json

    db, client = _setup(migrated_engine)
    try:
        # Unsettled row (state="publishing", listing_id=None) on an item that also fails an earlier
        # eligibility check (sold) must still return 409, matching pre-batching parity.
        item_0 = db.get(Conversation, "item-0")
        item_0.status = "sold"
        db.add(MarketplaceListing(conversation_id="item-0", marketplace="ebay", state="publishing", listing_id=None))
        db.commit()

        refused_unsettled = client.post("/api/bundles", json={
            "request_id": "9" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Unsettled sold item", "price": 45, "include_photos": False,
        })
        assert refused_unsettled.status_code == 409

        # Imported live URL in notes.vendooListingUrls also returns 409 even when sold.
        db.query(MarketplaceListing).delete()
        item_0.notes = json.dumps({"vendooListingUrls": {"ebay": "https://www.ebay.com/itm/1234567890"}})
        db.commit()

        refused_imported = client.post("/api/bundles", json={
            "request_id": "0" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Imported live sold item", "price": 45, "include_photos": False,
        })
        assert refused_imported.status_code == 409
    finally:
        client.close()
        db.close()
