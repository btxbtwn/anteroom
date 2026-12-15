"""eBay Auto-Relist preserves approved photos before ending the original listing (#2872)."""
from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

from anteroom import database
from anteroom.models.conversation import Photo
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import approved_photos, auto_relist, listing_persistence, native_marketplaces


class _MemoryPhotoStore:
    def __init__(self, initial: dict[str, bytes], *, fail_read: Exception | None = None):
        self.files = dict(initial)
        self.fail_read = fail_read
        self.counter = 0

    def read(self, key: str) -> bytes:
        if self.fail_read is not None:
            raise self.fail_read
        return self.files[key]

    def edited_key(self, source_key: str) -> str:
        self.counter += 1
        return f"copy/{self.counter}/{source_key}"

    def put(self, key: str, data: bytes) -> None:
        self.files[key] = data

    def exists(self, key: str) -> bool:
        return key in self.files

    def delete(self, key: str) -> None:
        self.files.pop(key, None)


def _seed_ebay_due_item(Session, *, price: float = 40.0, price_drop_percent: float = 10.0):
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    photo_bytes = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    checksum = hashlib.sha256(photo_bytes).hexdigest()
    with Session() as db:
        conv = ConversationRepo(db).create(title="Vintage Denim Jacket")
        conv_id = conv.id
        db.add(Photo(
            conversation_id=conv_id,
            original_filename="front.jpg",
            stored_filename="orig/front.jpg",
            mime_type="image/jpeg",
            size_bytes=len(photo_bytes),
            checksum=checksum,
            width=800,
            height=800,
            display_order=0,
        ))
        listing_json = {
            "title": "Vintage Denim Jacket",
            "description": "Classic denim jacket in good pre-owned condition.",
            "price": price,
            "brand": "Levi's",
            "size": "M",
            "condition": "Pre-owned - Good",
            "direct_category_ids": {"ebay": "57988"},
            "ebay_specifics": {"price": price, "department": "Men"},
            "selected_marketplaces": ["ebay"],
        }
        rev = listing_persistence.save_revision(db, conv_id, listing_json, source="user")
        listed_at = (now - timedelta(days=30) + timedelta(minutes=10)).replace(tzinfo=None)
        db.add(MarketplaceListing(
            conversation_id=conv_id,
            marketplace="ebay",
            state="published",
            listing_id="123456789012",
            listing_url="https://www.ebay.com/itm/123456789012",
            revision_id=rev.id,
            listed_at=listed_at,
            listed_price=price,
        ))
        db.commit()
        rule_body: dict = {"enabled": True}
        if price_drop_percent > 0:
            rule_body.update(
                price_adjust_mode="percent",
                price_adjust_value=price_drop_percent,
                price_floor=10.0,
            )
        auto_relist.save_rule(db, "ebay", rule_body, confirm=True)
    return conv_id, now, {"orig/front.jpg": photo_bytes}


@pytest.fixture
def isolated_db(migrated_engine, monkeypatch):
    Session = sessionmaker(bind=migrated_engine)
    monkeypatch.setattr(database, "SessionLocal", Session)
    yield Session


def test_ebay_relist_photo_503_keeps_original_live_and_restores_price(isolated_db):
    conv_id, now, initial_files = _seed_ebay_due_item(isolated_db, price=40.0, price_drop_percent=10.0)
    store = _MemoryPhotoStore(initial_files, fail_read=HTTPException(503, "Could not access the saved photo"))
    events: list[str] = []

    async def fake_delist(*_args, **_kwargs):
        events.append("delist")
        return {"ebay": {"state": "deleted"}}

    async def fake_list_now(*_args, **_kwargs):
        events.append("list_now")
        return {"state": "published", "listing_id": "999999999999"}

    fake_client = SimpleNamespace(seller=("acct-1", "store"))
    with (
        patch.object(approved_photos, "photo_store", return_value=store),
        patch.object(approved_photos, "COPY_RETRY_DELAYS", (0, 0)),
        patch("anteroom.services.ebay_client.EbayClient.connect", AsyncMock(return_value=fake_client)),
        patch.object(native_marketplaces, "check_ebay_relist_readiness", AsyncMock(return_value=None)),
        patch("anteroom.services.marketplace_delist.delist", side_effect=fake_delist) as delist_mock,
        patch.object(native_marketplaces, "list_now", side_effect=fake_list_now) as list_mock,
    ):
        outcomes = asyncio.run(auto_relist.run_auto_relist(now=now))

    assert events == []
    delist_mock.assert_not_called()
    list_mock.assert_not_called()
    assert len(outcomes) == 1
    assert outcomes[0]["status"] == "failed"
    assert "approved photos" in (outcomes[0]["reason"] or "").lower()
    with isolated_db() as db:
        live = db.query(MarketplaceListing).filter_by(conversation_id=conv_id, marketplace="ebay").one()
        assert live.state == "published"
        assert live.listing_id == "123456789012"
        current = db.query(Listing).filter_by(conversation_id=conv_id).one()
        rev = db.get(ListingRevision, current.current_revision_id)
        assert rev is not None
        assert auto_relist.price_for(rev.listing_json, "ebay") == 40.0
    assert list(store.files.keys()) == ["orig/front.jpg"]


@pytest.mark.parametrize("refresh", [False, True])
def test_ebay_relist_reuses_prepared_photos_without_recopying_on_success(isolated_db, refresh):
    conv_id, now, initial_files = _seed_ebay_due_item(isolated_db, price=40.0, price_drop_percent=10.0)
    with isolated_db() as db:
        source = db.get(Listing, conv_id).current_revision_id
    candidate = auto_relist.RelistCandidate(
        conv_id, "ebay", "123456789012", source, "refresh-1", "Refreshed denim jacket", "Denim jacket", 55,
    ) if refresh else None
    store = _MemoryPhotoStore(initial_files)
    events: list[str] = []
    real_capture = approved_photos.capture
    capture_calls = 0

    def spy_capture(photos):
        nonlocal capture_calls
        capture_calls += 1
        events.append("capture")
        return real_capture(photos)

    async def fake_delist(*_args, **_kwargs):
        events.append("delist")
        with isolated_db() as db:
            if refresh:
                from anteroom.services.marketplace_delist import _record_delete

                assert db.get(Listing, conv_id).current_revision_id == source
                _record_delete(db, conv_id, "ebay", {"listing_id": "123456789012", "state": "deleted",
                                                     "at": now.isoformat(), "candidate_id": _kwargs["candidate_id"]})
            row = db.query(MarketplaceListing).filter_by(conversation_id=conv_id, marketplace="ebay").one()
            row.state = "deleted"
            row.listing_id = None
            row.listing_url = None
            db.commit()
        return {"ebay": {"state": "deleted"}}

    launched: list[str] = []

    def fake_launch(coro):
        events.append("launch")
        launched.append("ok")
        coro.close()

    async def fake_wait(_conv_id, _market, started, **_kwargs):
        if refresh:
            with isolated_db() as db:
                assert db.get(Listing, conv_id).current_revision_id == source
                assert db.get(Job, started["job_id"]).listing_snapshot["title"] == "M Refreshed denim jacket"
        return {
            "state": "published",
            "listing_id": "999999999999",
            "listing_url": "https://www.ebay.com/itm/999999999999",
            "job_id": started.get("job_id"),
        }

    fake_client = SimpleNamespace(seller=("acct-1", "store"))
    with (
        patch.object(approved_photos, "photo_store", return_value=store),
        patch.object(approved_photos, "capture", side_effect=spy_capture),
        patch("anteroom.services.direct_preflight.gaps", return_value=[]),
        patch("anteroom.services.ebay_client.EbayClient.connect", AsyncMock(return_value=fake_client)),
        patch.object(native_marketplaces, "check_ebay_relist_readiness", AsyncMock(return_value=None)),
        patch("anteroom.services.marketplace_delist.delist", side_effect=fake_delist),
        patch.object(native_marketplaces, "_launch", side_effect=fake_launch),
        patch("anteroom.services.automation_actions.wait_for_native_result", side_effect=fake_wait),
    ):
        outcomes = asyncio.run(auto_relist.run_auto_relist(now=now, candidate=candidate))

    assert events == ["capture", "delist", "launch"]
    assert capture_calls == 1
    assert len(outcomes) == 1
    assert outcomes[0]["status"] == "completed"
    assert outcomes[0]["new_listing_id"] == "999999999999"
    # Prepared copy stays owned by the launched job (not deleted by auto_relist cleanup).
    with isolated_db() as db:
        job = db.query(Job).filter_by(conversation_id=conv_id).one()
        manifest = (job.listing_snapshot or {}).get(approved_photos.KEY) or []
        assert len(manifest) == 1
        assert manifest[0]["stored_filename"] in store.files


@pytest.mark.parametrize("mode", ["refused", "cancelled"])
def test_ebay_relist_releases_prepared_photos_on_delist_exit(isolated_db, mode):
    conv_id, now, initial_files = _seed_ebay_due_item(isolated_db, price=40.0, price_drop_percent=10.0)
    store = _MemoryPhotoStore(initial_files)

    async def fake_delist(*_args, **_kwargs):
        # Prepared copy exists before delist runs.
        assert len(store.files) == 2
        if mode == "cancelled":
            raise asyncio.CancelledError()
        return {"ebay": {"state": "failed", "error": "eBay refused to end the listing."}}

    fake_client = SimpleNamespace(seller=("acct-1", "store"))
    with (
        patch.object(approved_photos, "photo_store", return_value=store),
        patch("anteroom.services.ebay_client.EbayClient.connect", AsyncMock(return_value=fake_client)),
        patch.object(native_marketplaces, "check_ebay_relist_readiness", AsyncMock(return_value=None)),
        patch("anteroom.services.marketplace_delist.delist", side_effect=fake_delist),
    ):
        if mode == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(auto_relist.run_auto_relist(now=now))
        else:
            outcomes = asyncio.run(auto_relist.run_auto_relist(now=now))
            assert outcomes[0]["status"] == "failed"

    # Prepared copy was cleaned up; only the source photo remains.
    assert list(store.files.keys()) == ["orig/front.jpg"]
    with isolated_db() as db:
        current = db.query(Listing).filter_by(conversation_id=conv_id).one()
        rev = db.get(ListingRevision, current.current_revision_id)
        assert rev is not None
        assert auto_relist.price_for(rev.listing_json, "ebay") == 40.0


def test_ebay_relist_rejects_account_change_between_prepare_and_list(isolated_db):
    conv_id, _now, initial_files = _seed_ebay_due_item(isolated_db, price=40.0, price_drop_percent=0.0)
    store = _MemoryPhotoStore(initial_files)
    with isolated_db() as db:
        rev_id = db.query(Listing).filter_by(conversation_id=conv_id).one().current_revision_id
        # Simulate original listing already ended so list_now reaches account check.
        row = db.query(MarketplaceListing).filter_by(conversation_id=conv_id, marketplace="ebay").one()
        row.state = "deleted"
        row.listing_id = None
        row.listing_url = None
        db.commit()

    connect_mock = AsyncMock(side_effect=[
        SimpleNamespace(seller=("acct-1", "store-one")),
        SimpleNamespace(seller=("acct-2", "store-two")),
    ])
    with (
        patch.object(approved_photos, "photo_store", return_value=store),
        patch("anteroom.services.ebay_client.EbayClient.connect", connect_mock),
    ):
        prepared = asyncio.run(native_marketplaces.prepare_ebay_relist_photos(conv_id, rev_id))
        assert len(store.files) == 2
        with pytest.raises(native_marketplaces.NativeMarketplaceError, match="account changed"):
            asyncio.run(native_marketplaces.list_now(
                conv_id,
                "ebay",
                native_marketplaces.ListRequest(revision_id=rev_id, confirm=True),
                prepared_photos=prepared,
            ))

    assert list(store.files.keys()) == ["orig/front.jpg"]


@pytest.mark.parametrize("mutation", ["revision", "photos"])
def test_ebay_relist_aborts_before_delist_if_listing_or_photos_change_during_photo_prep(isolated_db, mutation):
    conv_id, now, initial_files = _seed_ebay_due_item(isolated_db, price=40.0, price_drop_percent=10.0)
    store = _MemoryPhotoStore(initial_files)
    real_capture = approved_photos.capture

    def capture_with_concurrent_seller_edit(photos):
        manifest = real_capture(photos)
        with isolated_db() as db:
            if mutation == "revision":
                listing_persistence.save_revision(
                    db,
                    conv_id,
                    {
                        "title": "Seller Updated Title",
                        "description": "Updated description",
                        "price": 45.0,
                        "brand": "Levi's",
                        "size": "M",
                        "condition": "Pre-owned - Good",
                        "direct_category_ids": {"ebay": "57988"},
                        "ebay_specifics": {"price": 45.0, "department": "Men"},
                        "selected_marketplaces": ["ebay"],
                    },
                    source="user",
                )
            else:
                photo = db.query(Photo).filter_by(conversation_id=conv_id).one()
                photo.checksum = "different-checksum-after-edit"
                db.commit()
        return manifest

    fake_client = SimpleNamespace(seller=("acct-1", "store"))
    ebay_end_mock = AsyncMock(return_value={"ok": True, "state": "deleted"})
    with (
        patch.object(approved_photos, "photo_store", return_value=store),
        patch.object(approved_photos, "capture", side_effect=capture_with_concurrent_seller_edit),
        patch("anteroom.services.ebay_client.EbayClient.connect", AsyncMock(return_value=fake_client)),
        patch.object(native_marketplaces, "check_ebay_relist_readiness", AsyncMock(return_value=None)),
        patch("anteroom.services.marketplace_delist._delete_ebay", ebay_end_mock),
    ):
        outcomes = asyncio.run(auto_relist.run_auto_relist(now=now))

    ebay_end_mock.assert_not_awaited()
    assert len(outcomes) == 1
    assert outcomes[0]["status"] == "failed"
    assert "changed while preparing" in (outcomes[0]["reason"] or "").lower()
    assert list(store.files.keys()) == ["orig/front.jpg"]
    with isolated_db() as db:
        live = db.query(MarketplaceListing).filter_by(conversation_id=conv_id, marketplace="ebay").one()
        assert live.state == "published"
        assert live.listing_id == "123456789012"
