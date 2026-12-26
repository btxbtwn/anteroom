import asyncio
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from anteroom import sandbox
from anteroom.services import (
    activity, automation_actions, cloud_sessions, draft_scheduling, ebay_actions, ebay_listings, ebay_variations,
    keychain, marketplace_connections, marketplace_delist, marketplace_inventory, native_marketplaces, price_markdown, streaming,
)
from anteroom.services.listing_result import ListingProblem


def test_publish_refuses_when_every_target_sold(monkeypatch):
    monkeypatch.setattr(sandbox, "enabled", lambda: False)
    monkeypatch.setattr(automation_actions, "_is_sold", lambda *_: False)
    monkeypatch.setattr(marketplace_delist, "listings", lambda *_: {"ebay": {"sold_here": True}})

    async def work(fn, *args):
        return fn(None, *args)

    monkeypatch.setattr(automation_actions, "_db_work", work)
    send = AsyncMock()
    monkeypatch.setattr(automation_actions, "_list_remaining", send)
    result = asyncio.run(automation_actions.publish_revision("item", ["ebay"], "rev"))
    send.assert_not_awaited()
    assert not result["ok"] and "sold" in result["error"].lower()


def test_recovery_commits_once_and_logs_only_claims_it_settled(monkeypatch):
    db = MagicMock()
    now = datetime.now(UTC)
    rows = [SimpleNamespace(conversation_id=name, scheduled_revision_id="rev", scheduled_publish_at=now,
                            scheduled_confirmed_at=now, scheduled_marketplaces=["ebay"]) for name in ("a", "b", "c")]
    query = db.query.return_value.filter.return_value
    query.with_for_update.return_value.all.return_value = rows
    query.first.return_value = None
    db.execute.side_effect = [SimpleNamespace(rowcount=count) for count in (1, 0, 1)]
    monkeypatch.setattr(draft_scheduling, "_inspect_marketplace_outcome", lambda *_: {"ok": True})
    recovered = draft_scheduling._recover_abandoned_publishes(db, now)
    db.commit.assert_called_once()
    assert [item["conversation_id"] for item in recovered] == ["a", "c"]
    assert [call.args[0].conversation_id for call in db.add.call_args_list] == ["a", "c"]


@pytest.mark.parametrize("offer_id", ["offer", ""])
@pytest.mark.parametrize("price", ["32.0", "32.00", "20.00"])
def test_ebay_verifies_overridden_amount(monkeypatch, offer_id, price):
    snapshot = {"title": "Hat", "price": 20, "seller_fields": ["ebay_specifics.price"], "ebay_specifics": {"price": 32}}
    binding = {"ebay_offer_id": offer_id, "listing_id": "123456789012"}
    client = AsyncMock()
    client.request.side_effect = [
        {"sku": "hat", "status": "PUBLISHED", "pricingSummary": {"price": {"value": price}}},
        {"product": {"title": "Hat"}},
    ]
    monkeypatch.setattr(ebay_actions, "owned_listing", AsyncMock(return_value={"title": "Hat", "price": price}))
    check = ebay_listings._check_update(client, binding, snapshot)
    if price == "20.00":
        with pytest.raises(ValueError, match="not confirmed"):
            asyncio.run(check)
    else:
        assert asyncio.run(check)["ok"]


def test_base_sku_collision_identifies_later_row():
    with pytest.raises(ListingProblem) as error:
        ebay_variations.assign_skus({"rows": [{"sku": "other"}, {"sku": "Base"}]}, "BASE")
    assert error.value.fields[0]["field"].endswith(".rows.1.sku")


def test_malformed_mark_does_not_hide_paid_sale():
    sale = SimpleNamespace(marketplace="ebay", listing_id="123")
    notes = {"marketplaceMarks": {"ebay": "invalid"}}
    assert marketplace_delist._current_sales("item", [sale], notes, {}) == [(sale, ("item", "ebay", "123"))]


def test_inventory_account_lookup_off_event_loop(monkeypatch):
    caller = threading.get_ident()

    def accounts():
        assert threading.get_ident() != caller
        return {"ebay": {"label": "seller"}}

    monkeypatch.setattr(marketplace_inventory.EbayClient, "connect", AsyncMock(return_value=SimpleNamespace(seller="seller")))
    monkeypatch.setattr(marketplace_inventory, "assert_identity", Mock())
    monkeypatch.setattr(keychain, "get_marketplace_accounts", accounts)
    info = {"id": "123", "seller": "seller", "status": "Ended"}
    monkeypatch.setattr(marketplace_inventory.ebay_workspace, "listing", AsyncMock(return_value=info))
    assert asyncio.run(marketplace_inventory._ebay("123"))["state"] == "ended"


def test_failed_launch_restores_published_record(monkeypatch):
    native = native_marketplaces
    prior = {"state": "published", "revision_id": "old", "job_id": "previous", "operation_id": "op"}
    busy = {"state": "updating", "job_id": "new", "previous_revision_id": "old"}

    async def worker(fn, *args):
        if fn is native._check_start:
            return {}, [], False
        if fn is native._after_preview:
            return {}
        return fn(MagicMock(), *args)

    def fail(coro):
        coro.close()
        raise RuntimeError("launch failed")

    monkeypatch.setattr(sandbox, "enabled", lambda: False)
    monkeypatch.setattr(native, "in_worker_session", worker)
    monkeypatch.setattr(native, "_capture_approved_photos", AsyncMock(return_value=[]))
    monkeypatch.setattr(native, "_launch", fail)
    monkeypatch.setattr(native, "release_api_job", Mock())
    monkeypatch.setattr(native, "start_gate", MagicMock())
    monkeypatch.setattr(native, "blocking_job", Mock(return_value=None))
    monkeypatch.setattr(native, "claim_api_job", Mock())
    monkeypatch.setattr(marketplace_connections, "active_connection_id", Mock(return_value=None))
    monkeypatch.setattr(cloud_sessions, "has_active_write_session", Mock(return_value=False))
    live = {"mercari": {"state": "live", "listing_id": "123"}}
    monkeypatch.setattr(marketplace_delist, "listings", Mock(return_value=live))
    monkeypatch.setattr(native, "_record", Mock(side_effect=[prior, busy]))
    store = Mock(return_value=busy)
    monkeypatch.setattr(native, "_store", store)
    repo = MagicMock()
    repo.return_value.create.return_value.id = "new"
    monkeypatch.setattr(native, "JobRepo", repo)
    with pytest.raises(RuntimeError, match="launch failed"):
        asyncio.run(native._start("item", "mercari", SimpleNamespace(confirm=True, revision_id="rev"), "update"))
    restored = store.call_args.args[3]
    assert all(restored[field] == value for field, value in prior.items())


@pytest.mark.parametrize("source", ["generation", "activity", "job"])
def test_single_price_drop_checks_all_active_work(monkeypatch, source):
    db = MagicMock()
    db.scalar.side_effect = ["item", None]
    monkeypatch.setattr(streaming, "active_generation", lambda _: source == "generation")
    monkeypatch.setattr(activity, "running", lambda _: source == "activity")
    jobs = MagicMock()
    jobs.return_value.list_by_conversation.return_value = [SimpleNamespace(status="dispatched")] if source == "job" else []
    monkeypatch.setattr(price_markdown, "JobRepo", jobs)
    monkeypatch.setattr(price_markdown, "current_listing", Mock(side_effect=AssertionError("read busy listing")))
    with pytest.raises(price_markdown.PriceDropError, match=price_markdown.BUSY) as error:
        price_markdown.apply_price_drop("item", 10, db, expected_revision_id="rev")
    assert error.value.status == 409


def test_replaced_claim_keeps_actual_dispatch_history():
    db = MagicMock()
    db.execute.return_value.rowcount = 0
    now = datetime.now(UTC)
    entry = {"conversation_id": "item", "revision_id": "old", "marketplaces": ["ebay"],
             "scheduled_confirmed_at": now, "scheduled_for": now}
    draft_scheduling._settle_publish(db, entry, {"ok": True}, now)
    db.commit.assert_called_once()
    db.add.assert_called_once()
    assert db.add.call_args.args[0].revision_id == "old"
