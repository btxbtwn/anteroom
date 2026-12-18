"""Every marketplace operation reports failures without replaying a request."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from anteroom.services.marketplace_errors import marketplace_call, report_exception, report_result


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


def test_buyer_inbox_source_failures_avoid_error_alerts(caplog):
    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        report_result('depop', 'marketplace.buyer_inbox', {'ok': False, 'error_code': 'schema_drift'})
        report_result('mercari', 'marketplace.buyer_inbox', {'ok': False, 'error_code': 'network'})
        report_result('etsy', 'marketplace.buyer_inbox', {'ok': False, 'error_code': 'challenge'})
        report_result('depop', 'marketplace.buyer_inbox', {'ok': False, 'error_code': 'unexpected'})
        report_result('depop', 'marketplace.buyer_inbox',
                      {'ok': False, 'error_code': 'network', 'statusCode': 500})
    assert [record.levelname for record in caplog.records] == [
        'WARNING', 'INFO', 'INFO', 'ERROR', 'ERROR',
    ]


def test_buyer_inbox_background_exception_suppression_is_narrow(caplog):
    from anteroom.services.ebay_client import EbayFailure
    from anteroom.services.marketplace_errors import background_operation

    with caplog.at_level(logging.INFO, logger='anteroom.marketplaces'):
        with background_operation('marketplace.buyer_inbox'):
            report_exception('ebay', 'EbayClient.request', EbayFailure('signed out', 403))
            report_exception('etsy', 'marketplace.buyer_inbox', TimeoutError())
            report_exception('ebay', 'EbayClient.request', EbayFailure('bad details', 400))
            report_exception('etsy', 'marketplace.buyer_inbox', ValueError('unexpected'))
        report_exception('ebay', 'EbayClient.request', EbayFailure('signed out', 403))
    assert [record.levelname for record in caplog.records] == [
        'INFO', 'INFO', 'ERROR', 'ERROR', 'ERROR',
    ]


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


def test_direct_ebay_http_refusals_group_by_status_without_leaking_url_or_body(monkeypatch, caplog):
    import contextlib
    import httpx
    from anteroom.services import ebay_client
    from anteroom.services.ebay_client import EbayClient, EbayFailure
    from anteroom.services.error_alerts import build_report, render_email

    monkeypatch.setattr(ebay_client, "assert_identity", lambda _seller: None)
    calls: list[str] = []

    def send_status(status: int, path: str, payload: dict):
        class FakeClient:
            async def request(self, method, url, **kwargs):
                calls.append(url)
                return httpx.Response(status, json=payload, request=httpx.Request(method, url))

        @contextlib.asynccontextmanager
        async def fake_http():
            yield FakeClient()

        monkeypatch.setattr(ebay_client, "http_client", fake_http)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"), pytest.raises(EbayFailure) as exc_info:
            asyncio.run(EbayClient("private-ebay-token", ("seller", "connected")).request("GET", path))
        return exc_info.value, caplog.records[-1]

    exc_400_a, rec_400_a = send_status(400, "/sell/inventory/v1/offer/offer-111", {
        "errors": [{"errorId": 25004, "message": "Invalid price for listing-secret-111 req-aaa"}]
    })
    exc_400_b, rec_400_b = send_status(400, "/sell/inventory/v1/offer/offer-222", {
        "errors": [{"errorId": 25007, "message": "Invalid category for listing-secret-222 req-bbb"}]
    })
    exc_403, rec_403 = send_status(403, "/sell/marketing/v1/ad_campaign", {
        "errors": [{"errorId": 1100, "message": "Access denied vendor-body-403"}]
    })
    exc_404, rec_404 = send_status(404, "/sell/inventory/v1/offer/offer-404", {
        "errors": [{"errorId": 25713, "message": "Offer missing vendor-body-404"}]
    })

    # Request counts are unchanged: one request per call, no retries.
    assert len(calls) == 4
    assert exc_400_a.status == 400 and exc_400_a.http_status == 400
    assert exc_403.status == 403 and exc_403.http_status == 403
    assert exc_404.status == 404 and exc_404.http_status == 404

    reports = {
        400: build_report(rec_400_a),
        "400_b": build_report(rec_400_b),
        403: build_report(rec_403),
        404: build_report(rec_404),
    }
    # 400, 403, and 404 each form distinct alert groups.
    assert len({reports[400]["fingerprint"], reports[403]["fingerprint"], reports[404]["fingerprint"]}) == 3
    # Repeated 400s at the same call site group together despite different IDs and response text.
    assert reports[400]["fingerprint"] == reports["400_b"]["fingerprint"]
    # Reports carry the actual HTTP status without leaking URLs, credentials, or vendor bodies.
    for status in (400, 403, 404):
        rep = reports[status]
        assert rep["marketplace_context"]["response_status"] == status
        assert rep["exception"]["http_status"] == status
        assert f"HTTP {status}" in rep["title"]
        subject, body = render_email(rep, 0, None)
        assert f"HTTP {status}" in subject
        assert f'"response_status": {status}' in body
        for secret in ("private-ebay-token", "api.ebay.com", "/sell/", "listing-secret-", "vendor-body-", "req-aaa", "req-bbb"):
            assert secret not in str(rep)
            assert secret not in body

    # Local validation errors are NOT labeled upstream HTTP failures.
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"), pytest.raises(EbayFailure) as local_exc:
        asyncio.run(EbayClient("private-ebay-token", ("seller", "connected")).request("GET", "invalid"))
    assert local_exc.value.http_status is None
    local_report = build_report(caplog.records[-1])
    assert "response_status" not in local_report["marketplace_context"]
    assert "http_status" not in local_report["exception"]
    assert "HTTP " not in local_report["title"]
    assert "HTTP " not in local_report["message"]
    assert local_report["fingerprint"] not in {reports[400]["fingerprint"], reports[403]["fingerprint"], reports[404]["fingerprint"]}


def test_ebay_selling_limit_refusal_logs_at_info_at_transport_boundary(monkeypatch, caplog):
    import contextlib
    import httpx
    from anteroom.services import ebay_client
    from anteroom.services.ebay_client import EbayClient, EbayFailure

    monkeypatch.setattr(ebay_client, "assert_identity", lambda _seller: None)

    class FakeClient:
        async def request(self, method, url, **kwargs):
            return httpx.Response(400, json={"errors": [{
                "errorId": 25002,
                "message": "A user error has occurred. This listing would cause you to exceed the amount you can list. You can list up to USD 13.53 more in total sales this month.",
            }]}, request=httpx.Request(method, url))

    @contextlib.asynccontextmanager
    async def fake_http():
        yield FakeClient()

    monkeypatch.setattr(ebay_client, "http_client", fake_http)
    with caplog.at_level(logging.INFO, logger="anteroom.marketplaces"), pytest.raises(EbayFailure) as exc_info:
        asyncio.run(EbayClient("private-ebay-token", ("seller", "connected")).request("POST", "/sell/inventory/v1/offer/1/publish", body={}))
    assert exc_info.value.code == "rejected"
    assert exc_info.value.http_status == 400
    assert exc_info.value.account_limit is True
    assert "selling limit" in str(exc_info.value).lower()
    assert [record.levelname for record in caplog.records] == ["INFO"]


def test_native_job_failure_includes_the_marketplaces_own_refusal(migrated_engine):
    from sqlalchemy.orm import sessionmaker
    from anteroom.models.conversation import Conversation
    from anteroom.models.job import Job
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services import native_marketplaces

    Session = sessionmaker(bind=migrated_engine)
    with Session() as db:
        conv = Conversation(id="conv-refusal", title="Sweater", status="draft")
        db.add(conv)
        job = Job(id="job-refusal", conversation_id="conv-refusal", approved_revision_id="rev-1",
                  listing_snapshot={}, status="dispatched", current_step="native_mercari_publish")
        db.add(job)
        db.add(MarketplaceListing(
            conversation_id="conv-refusal", marketplace="mercari", state="draft", job_id="job-refusal",
            error="Mercari refused the listing.", error_code="rejected",
            marketplace_message="Smart Pricing floor price needs to be between $1 and $22.80.",
        ))
        db.commit()
        native_marketplaces._finish_job(db, "job-refusal", "conv-refusal", "mercari")
        db.refresh(job)
        assert job.status == "failed"
        assert job.last_error == (
            "Mercari refused the listing. Smart Pricing floor price needs to be between $1 and $22.80."
        )


def test_ebay_account_limit_classifier_accepts_appended_marketplace_message():
    from anteroom.services.ebay_client import (
        EBAY_MIN_SELLING_REQUIREMENTS_ERROR,
        EBAY_SELLING_LIMIT_ERROR,
        is_ebay_account_limit_error,
    )

    assert is_ebay_account_limit_error(EBAY_SELLING_LIMIT_ERROR)
    assert is_ebay_account_limit_error(f"{EBAY_SELLING_LIMIT_ERROR} 25002: A user error has occurred.")
    assert is_ebay_account_limit_error(f"{EBAY_MIN_SELLING_REQUIREMENTS_ERROR} Below_STD_GMV_Block")
    assert not is_ebay_account_limit_error(f"eBay needs Color. {EBAY_SELLING_LIMIT_ERROR}")
    assert not is_ebay_account_limit_error("eBay needs Color.")


def test_ebay_selling_limit_with_marketplace_message_still_logs_at_info(caplog, migrated_engine):
    from sqlalchemy.orm import sessionmaker
    from anteroom.models.conversation import Conversation
    from anteroom.models.job import Job
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services import native_marketplaces
    from anteroom.services.ebay_client import EBAY_SELLING_LIMIT_ERROR

    Session = sessionmaker(bind=migrated_engine)
    with Session() as db:
        db.add(Conversation(id="conv-limit-own", title="Item", status="draft"))
        db.add(Job(id="job-limit-own", conversation_id="conv-limit-own", approved_revision_id="rev-1",
                   listing_snapshot={}, status="dispatched", current_step="native_ebay_list"))
        db.add(MarketplaceListing(
            conversation_id="conv-limit-own", marketplace="ebay", state="draft", job_id="job-limit-own",
            error=EBAY_SELLING_LIMIT_ERROR, error_code="rejected",
            marketplace_message="25002: A user error has occurred.",
        ))
        db.commit()
        with caplog.at_level(logging.INFO, logger="anteroom.jobs"):
            native_marketplaces._finish_job(db, "job-limit-own", "conv-limit-own", "ebay")
        job = db.get(Job, "job-limit-own")
        assert job.status == "failed"
        assert job.last_error == f"{EBAY_SELLING_LIMIT_ERROR} 25002: A user error has occurred."
        assert [r.levelname for r in caplog.records if r.name == "anteroom.jobs"] == ["INFO"]


def test_ebay_selling_limit_job_and_scheduled_publish_log_at_info(caplog, migrated_engine):
    from datetime import datetime
    from sqlalchemy.orm import sessionmaker
    from anteroom.models.conversation import Conversation
    from anteroom.models.job import Job
    from anteroom.models.listing import Listing
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services import draft_scheduling, native_marketplaces
    from anteroom.services.ebay_client import EBAY_SELLING_LIMIT_ERROR

    Session = sessionmaker(bind=migrated_engine)
    with Session() as db:
        conv = Conversation(id="conv-limit", title="Item", status="draft")
        db.add(conv)
        listing = Listing(
            conversation_id="conv-limit",
            scheduled_status="publishing",
            scheduled_revision_id="rev-1",
            scheduled_publish_at=datetime(2026, 12, 13, 21, 0),
            scheduled_confirmed_at=datetime(2026, 12, 13, 20, 0),
            scheduled_marketplaces=["poshmark", "ebay"],
        )
        db.add(listing)
        job = Job(id="job-limit", conversation_id="conv-limit", approved_revision_id="rev-1",
                  listing_snapshot={}, status="dispatched", current_step="native_ebay_list")
        db.add(job)
        ml = MarketplaceListing(
            conversation_id="conv-limit",
            marketplace="ebay",
            state="draft",
            job_id="job-limit",
            error=EBAY_SELLING_LIMIT_ERROR,
            error_code="rejected",
        )
        db.add(ml)
        db.commit()

        with caplog.at_level(logging.INFO, logger="anteroom.jobs"):
            native_marketplaces._finish_job(db, "job-limit", "conv-limit", "ebay")
        db.refresh(job)
        assert job.status == "failed"
        assert job.last_error == EBAY_SELLING_LIMIT_ERROR
        assert [r.levelname for r in caplog.records if r.name == "anteroom.jobs"] == ["INFO"]

        # Non-limit eBay failures MUST still log at ERROR.
        caplog.clear()
        other_job = Job(id="job-other", conversation_id="conv-limit", approved_revision_id="rev-1",
                        listing_snapshot={}, status="dispatched", current_step="native_ebay_list")
        db.add(other_job)
        ml.job_id = "job-other"
        ml.error = "eBay needs Color."
        ml.error_code = "missing_fields"
        db.commit()
        with caplog.at_level(logging.INFO, logger="anteroom.jobs"):
            native_marketplaces._finish_job(db, "job-other", "conv-limit", "ebay")
        assert [r.levelname for r in caplog.records if r.name == "anteroom.jobs"] == ["ERROR"]

        caplog.clear()
        entry = {
            "conversation_id": "conv-limit",
            "revision_id": "rev-1",
            "marketplaces": ["poshmark", "ebay"],
            "scheduled_for": datetime(2026, 12, 13, 21, 0),
            "scheduled_confirmed_at": datetime(2026, 12, 13, 20, 0),
        }
        outcome = {
            "ok": False,
            "failed": ["ebay"],
            "errors": {"ebay": EBAY_SELLING_LIMIT_ERROR},
            "error": f"eBay didn't list: {EBAY_SELLING_LIMIT_ERROR}",
        }
        with caplog.at_level(logging.INFO, logger="anteroom.draft_scheduling"):
            settled = draft_scheduling._settle_publish(db, entry, outcome, datetime(2026, 12, 13, 21, 1))
        assert settled["status"] == "failed"
        sched_levels = [r.levelname for r in caplog.records if r.name == "anteroom.draft_scheduling"]
        assert sched_levels == ["INFO"]

        # Mixed marketplace failure (eBay limit + Depop failure) MUST remain ERROR.
        caplog.clear()
        mixed_outcome = {
            "ok": False,
            "failed": ["ebay", "depop"],
            "errors": {"ebay": EBAY_SELLING_LIMIT_ERROR, "depop": "Depop refused."},
            "error": "eBay didn't list; Depop refused.",
        }
        with caplog.at_level(logging.INFO, logger="anteroom.draft_scheduling"):
            draft_scheduling._settle_publish(db, entry, mixed_outcome, datetime(2026, 12, 13, 21, 2))
        mixed_levels = [r.levelname for r in caplog.records if r.name == "anteroom.draft_scheduling"]
        assert mixed_levels == ["ERROR"]


def test_ebay_400_classifies_selling_limits_account_restrictions_policy_and_upc():
    from anteroom.services.ebay_client import (
        EBAY_MIN_SELLING_REQUIREMENTS_ERROR,
        EBAY_SELLING_LIMIT_ERROR,
        _failure_for,
    )

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self.reason_phrase = "Bad Request"
            self.headers = {}
            self._payload = payload

        def json(self):
            return self._payload

    amount_limit = _failure_for(FakeResp(400, {"errors": [{
        "errorId": 25002,
        "message": "A user error has occurred. This listing would cause you to exceed the amount you can list. You can list up to USD 13.53 more in total sales this month. Please consider reducing the starting price or request to list more.",
    }]}))
    assert str(amount_limit) == EBAY_SELLING_LIMIT_ERROR
    assert amount_limit.code == "rejected"
    assert amount_limit.fields is None
    assert amount_limit.account_limit is True
    assert amount_limit.http_status == 400

    count_limit = _failure_for(FakeResp(400, {"errors": [{
        "errorId": 25002,
        "message": "A user error has occurred. It looks like you've reached the number of items and amount you can list. You can list up to 70 items and USD 1,300.00 in total sales this month.",
    }]}))
    assert str(count_limit) == EBAY_SELLING_LIMIT_ERROR
    assert count_limit.code == "rejected"
    assert count_limit.account_limit is True

    min_req = _failure_for(FakeResp(400, {"errors": [{
        "errorId": 25019,
        "message": "Cannot revise listing. The item cannot be listed or modified. The title and/or description may contain improper words, or the listing or seller may be in violation of eBay policy.",
        "parameters": [
            {"name": "0", "value": "The amount of items you can list is limited right now because your account doesn’t meet eBay’s minimum selling requirements."},
            {"name": "2", "value": "Below_STD_GMV_Block"},
        ],
    }]}))
    assert str(min_req) == EBAY_MIN_SELLING_REQUIREMENTS_ERROR
    assert min_req.code == "rejected"
    assert min_req.fields is None
    assert min_req.account_limit is True

    policy = _failure_for(FakeResp(400, {"errors": [{
        "errorId": 25019,
        "message": "Cannot revise listing. The title and/or description may contain improper words, or the listing or seller may be in violation of eBay policy.",
    }]}))
    assert "eBay policy" in str(policy)
    assert policy.code == "rejected"
    assert policy.fields is None
    assert policy.account_limit is False

    upc = _failure_for(FakeResp(400, {"errors": [{
        "errorId": 25002,
        "message": 'A user error has occurred. UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank.',
    }]}))
    assert "UPC" in str(upc)
    assert upc.code == "missing_fields"
    assert upc.fields == [{"field": "ebay_specifics.upc", "message": str(upc)}]
    assert upc.account_limit is False

    ean = _failure_for(FakeResp(400, {"errors": [{
        "errorId": 25002,
        "message": "EAN has an invalid value.",
    }]}))
    assert ean.code == "missing_fields"
    assert ean.fields[0]["field"] == "ebay_specifics.ean"

    isbn = _failure_for(FakeResp(400, {"errors": [{
        "errorId": 25002,
        "message": "ISBN has an invalid value.",
    }]}))
    assert isbn.code == "missing_fields"
    assert isbn.fields[0]["field"] == "ebay_specifics.isbn"
