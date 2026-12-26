import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from anteroom.services import (
    draft_scheduling, keychain, mcp_http, mcp_tokens, promotion_automations, recent_orders, sale_inventory, sale_quantity_sync, subscriptions,
)


def test_known_tool_key_error_is_an_internal_failure(monkeypatch):
    db = MagicMock()
    monkeypatch.setattr(subscriptions, "require_feature", Mock())
    monkeypatch.setattr(mcp_http, "_dispatch_tool", Mock(side_effect=KeyError("internal")))
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_offer_activity"}}
    with pytest.raises(KeyError, match="internal"):
        mcp_http.handle_rpc_payload(db, payload)
    db.rollback.assert_called_once()
    payload["params"]["name"] = "missing"
    assert mcp_http.handle_rpc_payload(db, payload)[0]["error"]["code"] == -32602


@pytest.mark.parametrize("source", ["offer_analytics", "offer_log"])
def test_offer_activity_does_not_turn_internal_errors_into_tool_messages(monkeypatch, source):
    monkeypatch.setattr(mcp_http, "offer_analytics", Mock(return_value={}))
    monkeypatch.setattr(mcp_http, source, Mock(side_effect=RuntimeError("internal")))
    with pytest.raises(RuntimeError, match="internal"):
        mcp_http._tool_get_offer_activity(MagicMock(), {})


def test_offer_activity_rejects_invalid_timezone():
    with pytest.raises(mcp_http.McpToolError, match="time"):
        mcp_http._tool_get_offer_activity(MagicMock(), {"timezone": "Invalid/Zone"})


@pytest.mark.parametrize("offset", [-1, 0, 1, None])
def test_scheduled_token_expiry_matches_authentication(monkeypatch, offset):
    now = datetime.now(UTC)
    monkeypatch.setattr(mcp_tokens, "_now", lambda: now)
    expires = None if offset is None else now.replace(tzinfo=None) + timedelta(seconds=offset)
    db = MagicMock()
    db.get.return_value = SimpleNamespace(revoked_at=None, expires_at=expires, permissions={"marketplaces": "publish"})
    expected = offset is None or offset > 0
    assert draft_scheduling._agent_can_publish(db, "token:example") is expected


def test_community_refusal_is_counted(monkeypatch):
    rules = promotion_automations
    rule = {"marketplace": "poshmark", "action": "share", "share_modes": ["community"]}
    started = SimpleNamespace(rule=rule, run_id="run")
    monkeypatch.setattr(rules, "claim_in_worker_session", AsyncMock(return_value=started))
    monkeypatch.setattr(rules, "run_worker_db_step", AsyncMock())
    result = {"state": "failed", "note": "refused", "stop": False}
    monkeypatch.setattr(rules.promotions, "perform_account_action", AsyncMock(return_value=result))

    async def worker(fn, *args):
        if fn is rules._prepare_round:
            return [], None, {}, {}
        if fn is rules._check_enabled:
            return True
        assert fn is rules._finish_round
        return args

    monkeypatch.setattr(rules, "in_worker_session", worker)
    _, counts, stop_note, reasons = asyncio.run(rules.run_round("rule"))
    assert counts == {"failed": 1}
    assert stop_note is None and reasons == {"refused": 1}


def test_cancelled_order_recovery_releases_claim(monkeypatch):
    monkeypatch.setattr(recent_orders, "_running", set())
    monkeypatch.setattr(recent_orders, "_due", {})
    monkeypatch.setattr(recent_orders, "sale_detection_enabled", lambda _: True)
    accounts = {"ebay": {"accountId": "seller", "connectedAt": "today"}}
    monkeypatch.setattr(keychain, "get_marketplace_accounts", lambda: accounts)
    monkeypatch.setattr(recent_orders.order_recovery, "recover", AsyncMock(side_effect=asyncio.CancelledError))
    monkeypatch.setattr(recent_orders.order_amounts, "backfill", AsyncMock())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recent_orders._refresh("ebay"))
    assert not recent_orders._running


def test_quantity_retry_first_commit_includes_pending_claim(monkeypatch):
    sync = sale_quantity_sync
    db = MagicMock()
    row = SimpleNamespace(status="failed", action="adjust_quantity", conversation_id="item", sale_id="sale",
                          target_listing_id="target")
    sale = SimpleNamespace(order_status=next(iter(sync.PAID_STATUSES)), marketplace="ebay", listing_id="sold")
    db.get.side_effect = [row, sale]
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    monkeypatch.setattr(sale_inventory, "stock_after_sale", lambda *_: {"remaining": 2})
    monkeypatch.setattr(sync, "_current_revision_and_qty", lambda *_: ("rev", 3, {"quantity": 3}))

    class StopAtCommit(Exception):
        pass

    def save(session, _conv, payload, *, commit, **kwargs):
        assert payload["quantity"] == 2
        if commit:
            session.commit()
        return SimpleNamespace(id="new")

    monkeypatch.setattr(sync.listing_persistence, "save_revision", save)
    db.commit.side_effect = StopAtCommit
    with pytest.raises(StopAtCommit):
        asyncio.run(sync.retry_sync_event("event", session_factory=factory, updater=AsyncMock()))
    assert row.status == "pending" and row.new_quantity == 2
