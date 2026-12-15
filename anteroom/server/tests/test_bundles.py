from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import sessionmaker

from anteroom.database import get_db, load_models
from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.queries import ListingRepo
from anteroom.routes import bundles
from anteroom.services import bundles as service, listing_persistence


def _setup(engine):
    load_models()
    db = sessionmaker(bind=engine)()
    for index, (title, cost, quantity) in enumerate((("Wool coat", 10, 1), ("Canvas tote", 15, 2))):
        conv = Conversation(id=f"item-{index}", title=title, status="active")
        db.add(conv)
        db.flush()
        listing_persistence.save_revision(db, conv.id, {
            "title": title, "description": f"{title} description", "price": 20 + index * 10,
            "quantity": quantity, "cost": cost, "brand": "Test",
        }, "test", commit=False)
    db.commit()
    app = FastAPI()
    app.include_router(bundles.router)
    app.dependency_overrides[get_db] = lambda: db
    return db, TestClient(app)


def test_bundle_draft_combines_fields_costs_and_components_and_is_idempotent(migrated_engine):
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
        assert created["bundle"]["components"] == [
            {"conversation_id": "item-0", "title": "Wool coat", "quantity": 1, "cost_cents": 1000},
            {"conversation_id": "item-1", "title": "Canvas tote", "quantity": 2, "cost_cents": 3000},
        ]
        assert created["bundle"]["cost_cents"] == 4000
        listing = ListingRepo(db).get_current(bundle_id)
        saved = ListingRepo(db).get_revision(listing.current_revision_id).listing_json
        assert saved["title"] == "Coat and tote bundle"
        assert saved["price"] == 45 and saved["cost"] == 40 and saved["sku"] == "BUNDLE-1"
        assert "Wool coat description" in saved["description"] and "Canvas tote description" in saved["description"]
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


def test_unbundle_requires_confirmation_and_blocks_while_bundle_is_live(migrated_engine):
    db, client = _setup(migrated_engine)
    try:
        created = client.post("/api/bundles", json={
            "request_id": "c" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Bundle", "price": 45, "include_photos": False,
        }).json()
        bundle_id = created["conversation_id"]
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
    finally:
        client.close()
        db.close()


def test_bundled_component_cannot_be_recorded_as_an_independent_sale(migrated_engine):
    from datetime import UTC, datetime
    from anteroom.services import sales_ledger

    db, client = _setup(migrated_engine)
    try:
        client.post("/api/bundles", json={
            "request_id": "d" * 32, "component_ids": ["item-0", "item-1"],
            "title": "Bundle", "price": 45, "include_photos": False,
        })
        with pytest.raises(sales_ledger.LedgerError) as error:
            sales_ledger.record_seller_sale(db, "item-0", sales_ledger.SellerSale(
                marketplace="ebay", sold_on=datetime.now(UTC).date(), request_id="e" * 32,
                currency="USD", item_revenue="20", shipping_credit="0", refunds="0",
                fees="1", shipping_cost="1", item_cost="5",
            ))
        assert error.value.status == 409 and "part of a bundle" in str(error.value)
    finally:
        client.close()
        db.close()
