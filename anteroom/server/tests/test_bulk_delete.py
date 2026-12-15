"""Seller-reviewed bulk delete from Anteroom: refuses live items and never delists."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base, get_db, load_models
from anteroom.models.conversation import Conversation
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import JobRepo, ListingRepo
from anteroom.routes import bulk_delete as route

EBAY_URL = "https://www.ebay.com/itm/123456789012"


@pytest.fixture
def db():
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def client(db, monkeypatch):
    async def never(*args, **kwargs):
        raise AssertionError("bulk delete must never delist")

    monkeypatch.setattr("anteroom.services.marketplace_delist.delist", never)
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client


def _item(db, title, *, status="draft", live=False):
    conv = Conversation(title=title, status=status)
    db.add(conv)
    db.commit()
    listing_persistence.save_revision(db, conv.id, {"title": title, "price": 20}, "test")
    if live:
        MarketplaceListingRepo(db).save(conv.id, "ebay", {"state": "published", "listing_id": "123456789012", "listing_url": EBAY_URL})
    return conv


def _preview(client, ids):
    response = client.post("/api/listings/bulk-delete/preview", json={"conversation_ids": ids})
    assert response.status_code == 200, response.text
    return {row["title"]: row for row in response.json()["rows"]}


def _delete(client, rows, confirm=True):
    body = {"rows": [{"conversation_id": row["conversation_id"], "review_token": row["review_token"]} for row in rows], "confirm": confirm}
    return client.post("/api/listings/bulk-delete/delete", json=body)


def test_live_items_are_refused_and_vendoo_listed_items_warned(db, client):
    draft, live, vendoo = _item(db, "Draft"), _item(db, "Live", live=True), _item(db, "Vendoo", status="active")
    rows = _preview(client, [draft.id, live.id, vendoo.id, "missing"])
    assert rows["Draft"]["review_token"] and not rows["Draft"]["warning"]
    assert "Still listed on eBay" in rows["Live"]["skip_reason"] and rows["Live"]["review_token"] is None
    assert rows["Vendoo"]["review_token"] and "earlier import" in rows["Vendoo"]["warning"]
    assert db.get(Conversation, draft.id) is not None


def test_delete_needs_confirmation_and_the_reviewed_item(db, client):
    draft, other = _item(db, "Draft"), _item(db, "Other")
    rows = _preview(client, [draft.id, other.id])
    assert _delete(client, [rows["Draft"]], confirm=False).status_code == 400
    listing_persistence.save_revision(db, other.id, {"title": "Other", "price": 25}, "user_form")
    result = _delete(client, [rows["Draft"], rows["Other"]]).json()
    assert result["deleted"] == [draft.id]
    assert "changed since the review" in result["skipped"][0]["reason"]
    assert db.get(Conversation, draft.id) is None and db.get(Conversation, other.id) is not None


def test_an_item_that_went_live_or_got_a_job_after_review_is_kept(db, client):
    first, second = _item(db, "First"), _item(db, "Second")
    rows = _preview(client, [first.id, second.id])
    MarketplaceListingRepo(db).save(first.id, "ebay", {"state": "published", "listing_id": "123456789012", "listing_url": EBAY_URL})
    JobRepo(db).create(second.id, ListingRepo(db).get_current(second.id).current_revision_id, {}, status="dispatched")
    result = _delete(client, [rows["First"], rows["Second"]]).json()
    assert result["deleted"] == []
    assert db.get(Conversation, first.id) is not None and db.get(Conversation, second.id) is not None


def test_sold_items_are_blocked_even_as_draft_and_private_drafts_are_warned(db, client):
    from anteroom.models.marketplace_sale import MarketplaceSale

    sold = _item(db, "Sold draft")
    db.add(MarketplaceSale(conversation_id=sold.id, marketplace="ebay", order_id="o-1", line_id="l-1", order_status="paid"))
    private_draft = _item(db, "Private draft")
    MarketplaceListingRepo(db).save(private_draft.id, "poshmark", {"state": "draft", "draft_url": "https://poshmark.com/draft/1"})
    db.commit()

    rows = _preview(client, [sold.id, private_draft.id])
    assert rows["Sold draft"]["review_token"] is None
    assert "sales" in rows["Sold draft"]["skip_reason"].lower()
    assert rows["Private draft"]["review_token"] and rows["Private draft"]["skip_reason"] is None
    assert "private draft" in (rows["Private draft"]["warning"] or "").lower()
    assert "Poshmark" in (rows["Private draft"]["warning"] or "")


def test_relisted_pending_review_is_not_suppressed_by_stale_delist_note(db, client):
    import json

    relisted = _item(db, "Relisted pending")
    relisted.notes = json.dumps({"marketplaceDelists": {"mercari": {"state": "deleted", "listing_id": "m11111111111"}}})
    MarketplaceListingRepo(db).save(relisted.id, "mercari", {"state": "pending_review"})
    db.commit()

    rows = _preview(client, [relisted.id])
    assert rows["Relisted pending"]["review_token"] is None
    assert "Still listed on Mercari" in rows["Relisted pending"]["skip_reason"]
