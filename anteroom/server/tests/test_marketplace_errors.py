"""Every marketplace operation reports failures without replaying a request."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from anteroom.services.marketplace_errors import marketplace_call, report_result


@pytest.mark.parametrize("marketplace", ["ebay", "etsy", "poshmark", "mercari", "depop", "sellwild"])
@pytest.mark.parametrize("operation", ["list", "update", "delist", "save_draft", "import", "sales", "inspect", "offer"])
def test_all_marketplace_operations_report_scrubbed_failures(caplog, marketplace, operation):
    result = {"ok": False, "error": "Request rejected token=private-value", "error_code": "rejected",
              "marketplace_message": "HTTP 400 code 1003 Bearer private-token", "photos": ["private-photo"]}
    with caplog.at_level(logging.ERROR, logger="anteroom.marketplaces"):
        report_result(marketplace, operation, result)
    assert marketplace in caplog.text and operation in caplog.text
    assert "1003" in caplog.text and "rejected" in caplog.text
    assert not any(value in caplog.text for value in ("private-value", "private-token", "private-photo"))


def test_nested_and_partial_failures_are_reported_but_success_and_pending_are_quiet(caplog):
    with caplog.at_level(logging.ERROR, logger="anteroom.marketplaces"):
        report_result("ebay", "update", {"responses": [{"statusCode": 400, "errors": [{"message": "Invalid inventory"}]}]})
        report_result("depop", "result", {"finished": True, "result": {"state": "unknown"}})
        report_result("mercari", "sales", {"ok": True, "orders": [{"error": "private order data"}]})
        report_result("depop", "result", {"finished": False, "known": False})
    assert len(caplog.records) == 2
    assert "Invalid inventory" in caplog.text
    assert "private order data" not in caplog.text


def test_caught_exception_is_reported_and_never_retried(caplog):
    calls = []

    @marketplace_call("etsy")
    async def read():
        calls.append(True)
        raise RuntimeError("Network failed token=private-value")

    with caplog.at_level(logging.ERROR, logger="anteroom.marketplaces"), pytest.raises(RuntimeError):
        asyncio.run(read())
    assert calls == [True]
    assert "Network failed" in caplog.text


def test_cancellation_is_not_reported_as_a_marketplace_failure(caplog):
    @marketplace_call("ebay")
    async def cancelled():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancelled())
    assert not caplog.records


def test_chrome_operation_reports_error_reply_and_preserves_result(monkeypatch, caplog):
    from anteroom.services import browser_bridge

    result = {"ok": False, "error": "Mercari refused update", "error_code": "rejected"}
    call = AsyncMock(return_value=result)
    monkeypatch.setattr(browser_bridge, "_request", call)
    with caplog.at_level(logging.ERROR, logger="anteroom.marketplaces"):
        assert asyncio.run(browser_bridge.request(SimpleNamespace(id="job"), "marketplace.execute", {"marketplace": "mercari"})) is result
    assert "mercari marketplace.execute" in caplog.text
    call.assert_awaited_once()


def test_hosted_read_reports_failure_even_when_caller_handles_it(monkeypatch, caplog):
    from anteroom.services.hosted_browser_relay import BrowserRelay

    relay = BrowserRelay()
    call = AsyncMock(return_value={"ok": False, "error": "Poshmark sales read rejected"})
    monkeypatch.setattr(relay, "_read", call)
    with caplog.at_level(logging.ERROR, logger="anteroom.marketplaces"):
        result = asyncio.run(relay.read("marketplace.orders", {"marketplace": "poshmark"}, 1))
    assert result["ok"] is False
    assert "poshmark marketplace.orders" in caplog.text
    call.assert_awaited_once()


def test_ebay_caught_api_failure_reaches_alert_report(caplog):
    from anteroom.services.ebay_client import EbayClient, EbayFailure
    from anteroom.services.error_alerts import build_report

    with caplog.at_level(logging.ERROR, logger="anteroom.marketplaces"), pytest.raises(EbayFailure):
        asyncio.run(EbayClient("private-token", ("seller", "connected")).request("GET", "invalid"))
    report = build_report(caplog.records[-1])
    assert "ebay EbayClient.request" in report["message"]
    assert "private-token" not in str(report)
    assert report["exception"]["type"].endswith("EbayFailure")


def test_etsy_caught_api_failure_reaches_alert_report(monkeypatch, caplog):
    from anteroom.services import marketplace_accounts
    from anteroom.services.error_alerts import build_report

    token = AsyncMock(side_effect=RuntimeError("Etsy network error token=private-token"))
    monkeypatch.setattr(marketplace_accounts, "access_token", token)
    with caplog.at_level(logging.ERROR, logger="anteroom.marketplaces"), pytest.raises(RuntimeError):
        asyncio.run(marketplace_accounts.etsy_api("GET", "shops/1/receipts"))
    report = build_report(caplog.records[-1])
    assert "etsy etsy_api" in report["message"]
    assert "private-token" not in str(report)
    token.assert_awaited_once()


def _cooldown_reply(**overrides):
    return {'ok': False, 'error': 'Mercari refused the request.', 'error_code': 'rejected', 'safe_to_retry': True,
            'marketplace_message': 'You can make an offer again in 46 hours. (once every 3 days)', **overrides}


@pytest.mark.parametrize('marketplace,operation,action', [
    ('mercari', 'marketplace.promote', 'offer'), ('mercari', 'marketplace.promotion_result', 'offer'),
    ('mercari', 'marketplace.execute', 'offer'), ('mercari', 'marketplace.orders', 'offer'),
    ('mercari', 'marketplace.promotion_check', 'share'), ('mercari', 'marketplace.promotion_check', 'publish'),
    ('mercari', 'marketplace.promotion_check', 'delist'), ('mercari', 'marketplace.promotion_check', None),
    *[(market, 'marketplace.promotion_check', 'offer') for market in ('poshmark', 'depop', 'ebay', 'etsy', 'sellwild')],
])
def test_cooldown_words_in_other_contexts_remain_transport_errors(monkeypatch, caplog, marketplace, operation, action):
    from anteroom.services import browser_bridge
    result = _cooldown_reply()
    request = AsyncMock(return_value=result)
    monkeypatch.setattr(browser_bridge, '_request', request)
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        assert asyncio.run(browser_bridge.request(SimpleNamespace(id='fixture'), operation,
                         {'marketplace': marketplace, 'action': action})) is result
    assert [record.levelname for record in caplog.records] == ['ERROR']
    request.assert_awaited_once()


@pytest.mark.parametrize('result,levels', [
    ({'safe_to_retry': True, 'result': _cooldown_reply()}, ['ERROR']),
    ({'safe_to_retry': True, 'result': _cooldown_reply(safe_to_retry=None)}, ['ERROR']),
    ({'ok': True, 'safe_to_retry': True, 'responses': [_cooldown_reply(),
      {'ok': False, 'error_code': 'signed_out', 'error': 'Sign in again'}]}, ['ERROR', 'ERROR']),
    (_cooldown_reply(result={'state': 'unknown', 'error': 'Unconfirmed send'}), ['INFO', 'ERROR']),
    (_cooldown_reply(results=[{'ok': False, 'error': 'Other listing refused', 'safe_to_retry': False},
                             {'state': 'unknown'}]), ['INFO', 'ERROR', 'ERROR']),
])
def test_cooldown_transport_classification_does_not_leak_into_nested_envelopes(monkeypatch, caplog, result, levels):
    from copy import deepcopy
    from anteroom.services import browser_bridge
    before = deepcopy(result)
    request = AsyncMock(return_value=result)
    monkeypatch.setattr(browser_bridge, '_request', request)
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        assert asyncio.run(browser_bridge.request(SimpleNamespace(id='fixture'), 'marketplace.promotion_check',
                         {'marketplace': 'mercari', 'action': 'offer'})) is result
    assert [record.levelname for record in caplog.records] == levels
    assert result == before
    request.assert_awaited_once()
    if result.get('result', {}).get('state') == 'unknown':
        assert 'safe_to_retry' not in caplog.records[-1].marketplace_context


def test_cooldown_transport_classifier_does_not_trust_spoofed_outer_context(caplog):
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        report_result('mercari', 'marketplace.promote', _cooldown_reply(), context={
            'operation': 'marketplace.promotion_check', 'action': 'offer', 'safe_to_retry': True})
        report_result('mercari', 'marketplace.promotion_check', _cooldown_reply(safe_to_retry=None), context={
            'operation': 'marketplace.promotion_check', 'action': 'offer', 'safe_to_retry': True})
    assert [record.levelname for record in caplog.records] == ['ERROR', 'ERROR']


def test_hosted_cooldown_read_preserves_evidence_at_info(monkeypatch, caplog):
    from anteroom.services.hosted_browser_relay import BrowserRelay
    relay = BrowserRelay()
    result = _cooldown_reply()
    request = AsyncMock(return_value=result)
    monkeypatch.setattr(relay, '_read', request)
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        assert asyncio.run(relay.read('marketplace.promotion_check', {'marketplace': 'mercari', 'action': 'offer'}, 90)) is result
    assert [record.levelname for record in caplog.records] == ['INFO']
    assert result['marketplace_message'] in caplog.text
    request.assert_awaited_once()


def test_sign_in_required_logs_at_info_not_error(monkeypatch, caplog):
    from anteroom.services import marketplace_accounts
    from anteroom.services.marketplace_accounts import SignInRequired

    monkeypatch.setattr(marketplace_accounts, "access_token", AsyncMock(side_effect=SignInRequired("Etsy isn't connected.")))
    with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"), pytest.raises(SignInRequired):
        asyncio.run(marketplace_accounts.etsy_api("GET", "seller-taxonomy/nodes"))
    assert [record.levelname for record in caplog.records] == ["INFO"]
    assert "Etsy isn't connected." in caplog.text


def test_etsy_allow_not_found_returns_none_without_error_alert(monkeypatch, caplog):
    import httpx
    from anteroom.services import marketplace_accounts, marketplace_delist

    request = httpx.Request("GET", "https://relay.anteroom.workers.dev/studio/etsy/v3/application/listings/4537501374")
    not_found = httpx.Response(404, request=request)
    monkeypatch.setattr(marketplace_accounts, "access_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(marketplace_accounts, "relay_request", AsyncMock(return_value=not_found))
    monkeypatch.setattr(marketplace_accounts, "relay_refused", lambda _resp: False)

    with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"):
        assert asyncio.run(marketplace_accounts.etsy_api("GET", "listings/4537501374", allow_not_found=True)) is None
    assert caplog.records == []

    # Default allow_not_found=False still raises HTTPStatusError and logs ERROR.
    with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"), pytest.raises(httpx.HTTPStatusError):
        asyncio.run(marketplace_accounts.etsy_api("GET", "listings/4537501374"))
    assert [record.levelname for record in caplog.records] == ["ERROR"]

    # Real delist and removal-check absence reads treat 404 as already deleted with zero ERROR logs.
    caplog.clear()
    monkeypatch.setattr("anteroom.services.etsy_listings.connected_shop_id", lambda: "42")
    monkeypatch.setattr("anteroom.services.keychain.get_marketplace_accounts", lambda: {})
    with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"):
        outcome = asyncio.run(marketplace_delist._delete_etsy("4537501374"))
        checked = asyncio.run(marketplace_delist._check_removal(SimpleNamespace(id="job-1"), "etsy", {"listing_id": "4537501374"}, False))
    assert outcome == {"ok": True, "state": "deleted", "already": True}
    assert checked == "deleted"
    assert caplog.records == []


def test_marketplace_operation_names_are_not_redacted_as_tokens(caplog):
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        report_result('depop', 'marketplace.promotion_check', {'ok': False, 'error': 'Unexpected failure', 'error_code': 'rejected'})
        report_result('depop', 'marketplace.sales_history', {'ok': False, 'error': 'schema_drift'})
    assert len(caplog.records) == 2
    assert 'depop marketplace.promotion_check failed' in caplog.records[0].getMessage()
    assert 'depop marketplace.sales_history failed' in caplog.records[1].getMessage()
    assert '[redacted]' not in caplog.text


def test_transient_background_feed_network_failures_avoid_error_alerts(caplog):
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        report_result(
            'depop',
            'marketplace.like_events',
            {'ok': False, 'error': 'Depop did not answer.', 'error_code': 'network', 'safe_to_retry': True},
        )
        report_result(
            'depop',
            'marketplace.sales_history',
            {'ok': False, 'error': 'network'},
        )
        report_result(
            'depop',
            'marketplace.sales_history',
            {'ok': False, 'error': 'Depop did not answer.', 'error_code': 'network', 'safe_to_retry': True},
        )
    assert [record.levelname for record in caplog.records] == ['INFO', 'WARNING', 'WARNING']
    assert 'depop marketplace.sales_history failed (network): network' in caplog.records[1].getMessage()


@pytest.mark.parametrize('operation,result', [
    ('marketplace.like_events', {'ok': False, 'error': 'Feed changed', 'error_code': 'schema_drift', 'safe_to_retry': True}),
    ('marketplace.like_events', {'ok': False, 'error': 'Depop did not answer.', 'error_code': 'network', 'safe_to_retry': False}),
    ('marketplace.sales_history', {'ok': False, 'error': 'schema_drift'}),
    ('marketplace.sales_history', {'ok': False, 'error': 'network', 'safe_to_retry': False}),
    ('marketplace.execute', {'ok': False, 'error': 'Depop did not answer.', 'error_code': 'network', 'safe_to_retry': True}),
    ('marketplace.like_events', {'ok': True, 'result': {'ok': False, 'error': 'Depop did not answer.', 'error_code': 'network', 'safe_to_retry': True}}),
])
def test_non_transient_or_nested_feed_failures_stay_errors(caplog, operation, result):
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        report_result('depop', operation, result)
    assert [record.levelname for record in caplog.records] == ['ERROR']
