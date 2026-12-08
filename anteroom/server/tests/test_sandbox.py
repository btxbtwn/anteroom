from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from anteroom import sandbox
from anteroom.main import app
from anteroom.providers.sandbox import BURST_CHUNKS, BURST_REPLY, LISTING, REPLY, SandboxProvider
from anteroom.services import listing_provider
from anteroom.services.provider_deadlines import unwrap

SERVER = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path",
    [
        "/api/conversations/abc/vendoo-api/list",
        "/api/conversations/abc/vendoo-api/delist",
        "/api/vendoo-api/update",
        "/api/vendoo-api/delete",
        "/api/conversations/abc/native-marketplaces/ebay/list",
        "/api/conversations/abc/native-marketplaces/depop/update",
        "/api/conversations/abc/marketplace-listings/delist",
        "/api/listings/marketplace-actions/perform",
        "/api/ebay/actions/confirm",
        "/api/ebay-offers/send",
        "/api/promotions/p1/perform",
    ],
)
def test_refuses_every_route_that_changes_a_live_listing(path):
    assert sandbox.refusal("POST", path) == sandbox.LISTING_DETAIL


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/updates"),
        ("POST", "/api/updates/apply"),
        ("POST", "/api/desktop/chrome/connect"),
        ("POST", "/api/conversations/abc/vendoo-draft"),
        ("POST", "/api/conversations/abc/vendoo-draft/check"),
        ("POST", "/api/settings/tailscale/enable"),
        ("POST", "/api/settings/chatgpt/login"),
        ("GET", "/api/settings/claude/terminal"),
    ],
)
def test_refuses_routes_that_start_programs_reaching_outside(method, path):
    assert sandbox.refusal(method, path) == sandbox.OFFLINE_DETAIL


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/conversations"),
        ("PUT", "/api/conversations/abc/listing"),
        ("POST", "/api/conversations/abc/messages"),
        ("POST", "/api/conversations/abc/vendoo-api/save"),
        ("POST", "/api/conversations/abc/native-marketplaces/ebay/draft"),
        ("GET", "/api/conversations/abc/vendoo-api/list"),
        ("GET", "/api/status"),
    ],
)
def test_lets_local_work_through(method, path):
    assert sandbox.refusal(method, path) is None


def test_middleware_answers_403_only_in_sandbox_mode(monkeypatch):
    client = TestClient(app)
    path = "/api/conversations/abc/vendoo-api/list"

    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    response = client.post(path, json={})
    assert response.status_code == 403
    assert response.json()["detail"] == sandbox.LISTING_DETAIL

    monkeypatch.delenv(sandbox.ENV_VAR)
    assert client.post(path, json={}).status_code != 403


def test_sandbox_mode_uses_the_sandbox_provider(monkeypatch):
    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    assert isinstance(unwrap(listing_provider.get_listing_provider()), SandboxProvider)
    assert isinstance(unwrap(listing_provider.get_photo_provider()), SandboxProvider)
    assert listing_provider.provider_is_configured() is True


@pytest.mark.parametrize("cached", [False, True])
def test_sandbox_never_probes_or_exposes_the_machines_claude_account(monkeypatch, cached):
    from anteroom.services import claude_auth

    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    monkeypatch.setattr(
        claude_auth, "_status",
        claude_auth._Status(installed=True, signed_in=True, email="private@example.test", plan="max")
        if cached else None,
    )

    def forbidden_probe():
        raise AssertionError("Sandbox must not invoke the machine's Claude CLI")

    monkeypatch.setattr(claude_auth, "_read_status", forbidden_probe)
    assert claude_auth.claude_signed_in() is False
    status = claude_auth.status()
    assert status["signed_in"] is False
    assert status["email"] is None
    assert status["plan"] is None


def test_sandbox_provider_answers_the_same_way_every_time():
    provider = SandboxProvider()

    async def reply(prompt: str) -> str:
        return "".join([chunk async for chunk in provider.chat([{"role": "user", "content": prompt}])])

    listing = asyncio.run(reply("Return the listing as JSON."))
    assert json.loads(listing.removeprefix("```json\n").removesuffix("\n```")) == LISTING
    assert asyncio.run(reply("Thanks!")) == REPLY
    assert asyncio.run(provider.analyze_photos([]))["evidence"]["brand"]["value"] == "Levi's"


def test_sandbox_provider_can_take_as_long_as_a_model(monkeypatch):
    import time
    monkeypatch.setenv("ANTEROOM_SANDBOX_MODEL_SECONDS", "0.2")
    provider = SandboxProvider()

    async def answer():
        started = time.perf_counter()
        await provider.analyze_photos([])
        reply = "".join([chunk async for chunk in provider.chat([{"role": "user", "content": "hi"}])])
        return time.perf_counter() - started, reply

    elapsed, reply = asyncio.run(answer())
    assert reply == REPLY
    assert elapsed >= 0.4


def test_sandbox_slow_stream_applies_only_to_the_current_turn(monkeypatch):
    monkeypatch.setattr("anteroom.providers.sandbox.SLOW_WORD_SECONDS", 0)
    provider = SandboxProvider()
    messages = [{"role": "user", "content": "Tell me something long [sandbox:slow]"}]

    async def chunks():
        return [chunk async for chunk in provider.chat(messages)]

    streamed = asyncio.run(chunks())
    assert len(streamed) > 1
    assert "The end." in "".join(streamed)
    messages.extend([
        {"role": "assistant", "content": "Sandbox is streaming"},
        {"role": "user", "content": "And last week?"},
    ])
    assert asyncio.run(chunks()) == [REPLY]


def test_sandbox_burst_stream_sends_a_few_large_chunks(monkeypatch):
    monkeypatch.setattr("anteroom.providers.sandbox.BURST_SECONDS", 0)
    provider = SandboxProvider()
    messages = [{"role": "user", "content": "Tell me something long [sandbox:burst]"}]

    async def chunks():
        return [chunk async for chunk in provider.chat(messages)]

    streamed = asyncio.run(chunks())
    assert len(streamed) == BURST_CHUNKS
    assert "".join(streamed) == BURST_REPLY
    assert all(len(chunk) > 200 for chunk in streamed)
    messages.extend([
        {"role": "assistant", "content": "Sandbox sends this reply"},
        {"role": "user", "content": "And last week?"},
    ])
    assert asyncio.run(chunks()) == [REPLY]


def test_install_blocks_outbound_connections_but_not_loopback():
    # install() patches httpx and socket for the whole process, so it runs in its own.
    script = """
import socket, urllib.request, httpx
from anteroom import sandbox
sandbox.install()
for call in (lambda: httpx.get("https://example.com", timeout=2),
             lambda: urllib.request.urlopen("http://93.184.215.14", timeout=2)):
    try:
        call()
        print("reached")
    except Exception as exc:
        print("blocked" if sandbox.BLOCKED_DETAIL in str(exc) else f"other {exc!r}")
server = socket.socket(); server.bind(("127.0.0.1", 0)); server.listen()
client = socket.socket(); client.connect(server.getsockname()); print("loopback")
import keyring; print(type(keyring.get_keyring()).__name__)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PYTHONPATH": str(SERVER), "PATH": "/usr/bin:/bin"},
    )
    assert result.stdout.split() == ["blocked", "blocked", "loopback", "MemoryKeyring"], result.stderr


def test_hosted_image_can_import_sandbox_without_desktop_packages():
    # The hosted image installs the `hosted` extra, not `desktop`, so keyring and
    # its jaraco helpers are missing there. Choosing a provider for an Assistant
    # question imports this module on every request.
    script = """
import sys
for name in ("keyring", "jaraco", "webview", "cursor_sdk", "claude_agent_sdk"):
    sys.modules[name] = None
import anteroom.hosted
from anteroom import sandbox
from anteroom.services import listing_provider
print(sandbox.enabled())
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PYTHONPATH": str(SERVER), "PATH": "/usr/bin:/bin"},
    )
    assert result.stdout.split() == ["False"], result.stderr


@pytest.fixture
def sandbox_db(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from anteroom.database import Base, load_models

    load_models()
    engine = create_engine(f"sqlite:///{tmp_path / 'sandbox.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr("anteroom.database.SessionLocal", factory)
    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_live_item(db, *, title="Vintage Jacket", price=40.0, marketplace="poshmark", days=45):
    from datetime import timedelta

    from anteroom.models.conversation import Conversation, utcnow
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services import listing_persistence

    conv = Conversation(title=title, status="active")
    db.add(conv)
    db.commit()
    db.refresh(conv)
    rev = listing_persistence.save_revision(
        db,
        conv.id,
        {"title": title, "description": "Clean jacket", "price": price, "condition": "Good"},
        source="generated",
    )
    db.add(
        MarketplaceListing(
            conversation_id=conv.id,
            marketplace=marketplace,
            state="published",
            listing_id="5f0000000000000000000001",
            listing_url="https://poshmark.com/listing/5f0000000000000000000001",
            listed_at=utcnow().replace(tzinfo=None) - timedelta(days=days),
            listed_price=price,
        )
    )
    db.commit()
    return conv, rev


def test_sandbox_refuses_set_price_push_without_saving_or_calling_marketplace(sandbox_db, monkeypatch):
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services import native_marketplaces

    conv, rev = _seed_live_item(sandbox_db, price=40.0)

    async def forbidden_update(*_args, **_kwargs):
        raise AssertionError("Sandbox must not call native_marketplaces.update_live")

    monkeypatch.setattr(native_marketplaces, "update_live", forbidden_update)
    client = TestClient(app)
    response = client.post(
        f"/api/conversations/{conv.id}/set-price",
        json={"price": 32.0, "marketplace": "poshmark", "push": True, "confirm": True},
    )
    assert response.status_code == 403
    assert response.json()["detail"] == sandbox.LISTING_DETAIL
    sandbox_db.expire_all()
    current = ListingRepo(sandbox_db).get_current(conv.id)
    assert current is not None and current.current_revision_id == rev.id
    saved_rev = ListingRepo(sandbox_db).get_revision(current.current_revision_id)
    assert saved_rev is not None and saved_rev.listing_json["price"] == 40.0


def test_sandbox_allows_local_set_price_without_push(sandbox_db, monkeypatch):
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services import native_marketplaces

    conv, rev = _seed_live_item(sandbox_db, price=40.0)

    async def forbidden_update(*_args, **_kwargs):
        raise AssertionError("Local set-price must not call native_marketplaces.update_live")

    monkeypatch.setattr(native_marketplaces, "update_live", forbidden_update)
    client = TestClient(app)
    response = client.post(
        f"/api/conversations/{conv.id}/set-price",
        json={"price": 32.0, "push": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["price"] == 32.0
    assert body["pushed"] == []
    sandbox_db.expire_all()
    current = ListingRepo(sandbox_db).get_current(conv.id)
    assert current is not None and current.current_revision_id != rev.id
    saved_rev = ListingRepo(sandbox_db).get_revision(current.current_revision_id)
    assert saved_rev is not None and saved_rev.listing_json["price"] == 32.0


@pytest.mark.parametrize("action", ["publish", "delist", "relist"])
def test_sandbox_refuses_automation_approval_without_claiming_or_calling_marketplace(sandbox_db, monkeypatch, action):
    from anteroom.models.automation import Automation, AutomationApproval
    from anteroom.services import automation_actions, automations, marketplace_delist, native_marketplaces

    conv, rev = _seed_live_item(sandbox_db)
    automation = Automation(
        name="Test automation",
        prompt="Relist stale items",
        timezone="UTC",
        schedule={"kind": "daily", "time": "09:00"},
        filters={},
        actions=[{"type": "relist"}],
        marketplaces=["poshmark"],
        status="active",
    )
    sandbox_db.add(automation)
    sandbox_db.commit()
    approval = automations.enqueue_approval(
        sandbox_db,
        automation,
        None,
        {"conversation_id": conv.id, "title": conv.title},
        rev.id if action != "delist" else None,
        ["poshmark"],
        action=action,
    )

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("Sandbox must not execute marketplace actions")

    monkeypatch.setattr(native_marketplaces, "list_now", forbidden)
    monkeypatch.setattr(native_marketplaces, "update_live", forbidden)
    monkeypatch.setattr(marketplace_delist, "delist", forbidden)
    monkeypatch.setattr(automation_actions, "publish_revision", forbidden)
    monkeypatch.setattr(automation_actions, "perform", forbidden)

    client = TestClient(app)
    response = client.post(
        f"/api/automations/approvals/{approval.id}/approve",
        json={
            "confirm": True,
            "action": action,
            "marketplaces": ["poshmark"],
            "revision_id": approval.revision_id,
            "review_token": automations.approval_token(approval),
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"] == sandbox.LISTING_DETAIL
    sandbox_db.expire_all()
    row = sandbox_db.get(AutomationApproval, approval.id)
    assert row is not None and row.status == "pending"


def test_sandbox_refuses_auto_relist_run_even_without_enabled_rules(sandbox_db, monkeypatch):
    from anteroom.services import marketplace_delist, native_marketplaces

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("Sandbox must not execute auto-relist marketplace calls")

    monkeypatch.setattr(marketplace_delist, "delist", forbidden)
    monkeypatch.setattr(native_marketplaces, "list_now", forbidden)

    client = TestClient(app)
    for payload in ({}, {"dry_run": False}):
        response = client.post("/api/automations/auto-relist/run", json=payload)
        assert response.status_code == 403, payload
        assert response.json()["detail"] == sandbox.LISTING_DETAIL


def test_sandbox_refuses_auto_relist_run_with_eligible_rule_and_allows_dry_run(sandbox_db, monkeypatch):
    from anteroom.models.automation import MarketplaceRelistLog
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services import auto_relist, marketplace_delist, native_marketplaces

    conv, rev = _seed_live_item(sandbox_db, price=40.0, marketplace="poshmark", days=45)
    auto_relist.save_rule(
        sandbox_db,
        "poshmark",
        {"enabled": True, "min_age_days": 30, "daily_cap": 10, "price_adjust_mode": "amount", "price_adjust_value": 5},
        confirm=True,
    )

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("Sandbox must not execute auto-relist marketplace calls")

    monkeypatch.setattr(marketplace_delist, "delist", forbidden)
    monkeypatch.setattr(native_marketplaces, "list_now", forbidden)

    client = TestClient(app)
    refused = client.post("/api/automations/auto-relist/run", json={"marketplace": "poshmark", "dry_run": False})
    assert refused.status_code == 403
    assert refused.json()["detail"] == sandbox.LISTING_DETAIL
    sandbox_db.expire_all()
    assert sandbox_db.query(MarketplaceRelistLog).count() == 0
    current = ListingRepo(sandbox_db).get_current(conv.id)
    assert current is not None and current.current_revision_id == rev.id

    preview = client.post("/api/automations/auto-relist/run", json={"marketplace": "poshmark", "dry_run": True})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["ok"] is True
    assert body["dry_run"] is True
    assert len(body["outcomes"]) == 1
    assert body["outcomes"][0]["conversation_id"] == conv.id
    assert body["outcomes"][0]["status"] == "dry_run"
    assert body["outcomes"][0]["new_price"] == 35.0


def test_sandbox_guards_live_listing_service_entry_points(sandbox_db, monkeypatch):
    from anteroom.services import auto_relist, automation_actions, marketplace_delist, native_marketplaces
    from anteroom.services.auto_relist import AutoRelistError
    from anteroom.services.automations import AutomationError
    from anteroom.services.marketplace_delist import DelistError
    from anteroom.services.native_marketplaces import ListRequest, NativeMarketplaceError

    req = ListRequest(revision_id="r1", confirm=True)

    with pytest.raises(NativeMarketplaceError) as exc_info:
        asyncio.run(native_marketplaces.list_now("c1", "ebay", req))
    assert exc_info.value.status_code == 403
    assert str(exc_info.value) == sandbox.LISTING_DETAIL

    with pytest.raises(NativeMarketplaceError) as exc_info:
        asyncio.run(native_marketplaces.update_live("c1", "ebay", req))
    assert exc_info.value.status_code == 403
    assert str(exc_info.value) == sandbox.LISTING_DETAIL

    with pytest.raises(DelistError) as exc_info:
        asyncio.run(marketplace_delist.delist("c1", ["ebay"], True))
    assert exc_info.value.status_code == 403
    assert str(exc_info.value) == sandbox.LISTING_DETAIL

    with pytest.raises(AutomationError) as exc_info:
        asyncio.run(automation_actions.publish_revision("c1", ["ebay"], "r1"))
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == sandbox.LISTING_DETAIL

    with pytest.raises(AutomationError) as exc_info:
        asyncio.run(automation_actions.update_revision("c1", ["ebay"], "r1"))
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == sandbox.LISTING_DETAIL

    for action_type in ("delist", "relist"):
        with pytest.raises(AutomationError) as exc_info:
            asyncio.run(
                automation_actions.perform(
                    {"conversation_id": "c1"}, {"type": action_type}, ["ebay"], "r1", confirm=True
                )
            )
        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == sandbox.LISTING_DETAIL

    with pytest.raises(AutoRelistError) as exc_info:
        asyncio.run(auto_relist.run_auto_relist(dry_run=False))
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == sandbox.LISTING_DETAIL

    # Local-only actions still run in sandbox mode.
    assert asyncio.run(auto_relist.run_auto_relist(dry_run=True)) == []

    async def fake_regenerate(_conv_id: str) -> dict:
        return {"ok": True}

    monkeypatch.setattr(automation_actions, "_regenerate", fake_regenerate)
    assert asyncio.run(
        automation_actions.perform({"conversation_id": "c1"}, {"type": "regenerate"}, ["ebay"], None)
    ) == {"ok": True}


def _flatten_app_routes(routes, prefix: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for route in routes:
        if hasattr(route, "original_router"):
            include_ctx = getattr(route, "include_context", None)
            sub_prefix = prefix + (getattr(include_ctx, "prefix", "") or "")
            found.extend(_flatten_app_routes(route.original_router.routes, sub_prefix))
        elif hasattr(route, "path"):
            methods = sorted((getattr(route, "methods", set()) or set()) - {"HEAD", "OPTIONS"})
            for method in methods:
                found.append((method, prefix + route.path))
    return found


def test_sandbox_route_table_sweep_refuses_mutating_marketplace_price_and_automation_routes(monkeypatch):
    """Route-table sweep over main.app under ANTEROOM_SANDBOX=1 asserting 403 refusal."""
    import re

    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    client = TestClient(app, base_url="http://127.0.0.1:4318", raise_server_exceptions=False)
    headers = {"Origin": "http://127.0.0.1:4318"}

    all_routes = _flatten_app_routes(app.routes)
    assert len(all_routes) > 200, f"Expected full route table, saw {len(all_routes)}"

    def _sample(template: str) -> str:
        return re.sub(r"\{[^}]+\}", "sandbox-sweep-id", template)

    # 1. Every route matched by sandbox.refusal() must return HTTP 403 through middleware.
    refused_routes = [
        (method, template)
        for method, template in all_routes
        if sandbox.refusal(method, _sample(template)) is not None
    ]
    assert len(refused_routes) >= 20, f"Expected >=20 sandbox-refused routes, found {len(refused_routes)}"
    failures: list[str] = []
    for method, template in refused_routes:
        resp = client.request(method, _sample(template), json={}, headers=headers)
        if resp.status_code != 403:
            failures.append(f"{method} {template} -> {resp.status_code}: {resp.text[:120]}")
    assert not failures, "Sandbox-refused routes did not return 403:\n" + "\n".join(failures)

    # 2. Mutating push/run endpoints that allow local-only mode must refuse live execution with 403.
    live_push_cases = [
        (
            "POST",
            "/api/conversations/sandbox-sweep-id/set-price",
            {"price": 25.0, "marketplace": "ebay", "push": True, "confirm": True},
        ),
        (
            "POST",
            "/api/automations/auto-relist/run",
            {"dry_run": False},
        ),
    ]
    for method, path, payload in live_push_cases:
        resp = client.request(method, path, json=payload, headers=headers)
        assert resp.status_code == 403, f"{method} {path} with live payload returned {resp.status_code}: {resp.text}"
        assert resp.json().get("detail") == sandbox.LISTING_DETAIL
