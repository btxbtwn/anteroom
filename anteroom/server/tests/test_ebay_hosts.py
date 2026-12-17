"""Tests for deployment-wide eBay environment switch and sandbox connection policy (#2563)."""
from __future__ import annotations

import asyncio
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anteroom.database import Base, load_models
from anteroom.models.marketplace_connection import MarketplaceConnection
from anteroom.services import ebay_api, ebay_client, ebay_hosts, ebay_listings, marketplace_connections, marketplace_identity


def test_ebay_env_defaults_to_production_and_switches_to_sandbox(monkeypatch):
    monkeypatch.delenv("ANTEROOM_EBAY_ENV", raising=False)
    assert ebay_hosts.ebay_env() == "production"
    assert ebay_hosts.is_sandbox() is False
    assert ebay_client.api_host("/sell/inventory/v1/offer") == "https://api.ebay.com"
    assert ebay_client.api_host("/sell/finances/v1/payout") == "https://apiz.ebay.com"
    assert ebay_client.api_host("/commerce/media/v1_beta/image") == "https://apim.ebay.com"
    assert ebay_api._api_url() == "https://api.ebay.com"
    assert ebay_listings._listing_url("1234567890") == "https://www.ebay.com/itm/1234567890"
    assert marketplace_identity.public_listing_url("ebay", "1234567890") == "https://www.ebay.com/itm/1234567890"
    assert marketplace_identity.listing_reference("ebay", "https://www.sandbox.ebay.com/itm/1234567890") is None

    monkeypatch.setenv("ANTEROOM_EBAY_ENV", "sandbox")
    assert ebay_hosts.ebay_env() == "sandbox"
    assert ebay_hosts.is_sandbox() is True
    assert ebay_client.api_host("/sell/inventory/v1/offer") == "https://api.sandbox.ebay.com"
    assert ebay_client.api_host("/sell/finances/v1/payout") == "https://apiz.sandbox.ebay.com"
    assert ebay_client.api_host("/commerce/media/v1_beta/image") == "https://apim.sandbox.ebay.com"
    assert ebay_api._api_url() == "https://api.sandbox.ebay.com"
    assert ebay_listings._listing_url("1234567890") == "https://www.sandbox.ebay.com/itm/1234567890"
    assert marketplace_identity.public_listing_url("ebay", "1234567890") == "https://www.sandbox.ebay.com/itm/1234567890"
    assert marketplace_identity.listing_reference("ebay", "https://www.sandbox.ebay.com/itm/1234567890") == (
        "1234567890",
        "https://www.sandbox.ebay.com/itm/1234567890",
    )


@pytest.mark.parametrize("bad_env", ["", "staging", "prod", "SANDBOX_2"])
def test_unknown_ebay_env_fails_closed(monkeypatch, bad_env):
    monkeypatch.setenv("ANTEROOM_EBAY_ENV", bad_env)
    with pytest.raises(ValueError, match="Invalid ANTEROOM_EBAY_ENV"):
        ebay_hosts.ebay_env()


def test_verify_relay_environment_refuses_mismatch(monkeypatch):
    def _mock_client(payload: dict, status: int = 200):
        transport = httpx.MockTransport(lambda _req: httpx.Response(status, json=payload))
        return lambda: httpx.AsyncClient(transport=transport)

    # Matching production succeeds.
    monkeypatch.setenv("ANTEROOM_EBAY_ENV", "production")
    monkeypatch.setattr(ebay_hosts, "http_client", _mock_client({"ok": True, "ebayEnv": "production"}))
    assert asyncio.run(ebay_hosts.verify_relay_environment(relay_url="https://relay.example")) == "production"

    # Production backend + sandbox relay fails closed.
    monkeypatch.setattr(ebay_hosts, "http_client", _mock_client({"ok": True, "ebayEnv": "sandbox"}))
    with pytest.raises(RuntimeError, match="eBay environment mismatch"):
        asyncio.run(ebay_hosts.verify_relay_environment(relay_url="https://relay.example"))

    # Sandbox backend + production relay fails closed.
    monkeypatch.setenv("ANTEROOM_EBAY_ENV", "sandbox")
    monkeypatch.setattr(ebay_hosts, "http_client", _mock_client({"ok": True, "ebayEnv": "production"}))
    with pytest.raises(RuntimeError, match="eBay environment mismatch"):
        asyncio.run(ebay_hosts.verify_relay_environment(relay_url="https://relay.example"))

    # Sandbox backend + relay missing ebayEnv fails closed.
    monkeypatch.setattr(ebay_hosts, "http_client", _mock_client({"ok": True}))
    with pytest.raises(RuntimeError, match="did not report ebayEnv"):
        asyncio.run(ebay_hosts.verify_relay_environment(relay_url="https://relay.example"))

    # Sandbox backend + empty relay URL fails closed.
    with pytest.raises(RuntimeError, match="ANTEROOM_RELAY_URL is empty"):
        asyncio.run(ebay_hosts.verify_relay_environment(relay_url=""))

    # Matching sandbox succeeds.
    monkeypatch.setattr(ebay_hosts, "http_client", _mock_client({"ok": True, "ebayEnv": "sandbox"}))
    assert asyncio.run(ebay_hosts.verify_relay_environment(relay_url="https://relay.example")) == "sandbox"


def test_second_ebay_connection_refused_in_both_environments(monkeypatch, tmp_path):
    load_models()
    engine = create_engine(f"sqlite:///{tmp_path / 'ebay_env.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    try:
        with Session() as db:
            # Production: second distinct eBay seller is refused.
            monkeypatch.setenv("ANTEROOM_EBAY_ENV", "production")
            first = marketplace_connections.record_sign_in(
                db, "ebay", {"accountId": "prod-seller-1", "label": "Seller 1", "connectedAt": 100},
            )
            assert first.status == "active"
            with pytest.raises(marketplace_connections.DifferentSellerError):
                marketplace_connections.record_sign_in(
                    db, "ebay", {"accountId": "prod-seller-2", "label": "Seller 2", "connectedAt": 200},
                )

            # Sandbox: still refuses a second active distinct seller until per-account routing exists.
            monkeypatch.setenv("ANTEROOM_EBAY_ENV", "sandbox")
            with pytest.raises(marketplace_connections.DifferentSellerError):
                marketplace_connections.record_sign_in(
                    db, "ebay", {"accountId": "sandbox-seller-2", "label": "Sandbox 2", "connectedAt": 300},
                )
            active_ids = {
                row.account_id
                for row in db.query(MarketplaceConnection).filter(
                    MarketplaceConnection.marketplace == "ebay",
                    MarketplaceConnection.status == "active",
                )
            }
            assert active_ids == {"prod-seller-1"}

            # Etsy remains single-connection even in eBay sandbox mode.
            marketplace_connections.record_sign_in(
                db, "etsy", {"accountId": "111", "label": "Etsy 1", "connectedAt": 100},
            )
            with pytest.raises(marketplace_connections.DifferentSellerError):
                marketplace_connections.record_sign_in(
                    db, "etsy", {"accountId": "222", "label": "Etsy 2", "connectedAt": 200},
                )
    finally:
        engine.dispose()
