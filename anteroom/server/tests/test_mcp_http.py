"""Tests for the Streamable HTTP MCP server (/api/mcp), MCP access tokens, and hosted seller isolation."""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.job import Job, JobEvent, VendooDraftCache
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.mcp_token import McpAccessToken, McpOAuthConnection
from anteroom.models.sourcing import SourceBox
from anteroom.services import mcp_catalog_tools, mcp_http, mcp_oauth, sales_ledger


def _rpc(client: TestClient, method: str, params: dict | None = None, req_id: int | None = 1, extra_headers: dict | None = None):
    payload: dict = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        payload["id"] = req_id
    if params is not None:
        payload["params"] = params
    return client.post("/api/mcp", json=payload, headers=extra_headers or {})


def _call_tool(client: TestClient, name: str, arguments: dict | None = None, extra_headers: dict | None = None) -> tuple[dict, bool]:
    resp = _rpc(client, "tools/call", {"name": name, "arguments": arguments or {}}, extra_headers=extra_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "result" in body, body
    result = body["result"]
    content_text = result["content"][0]["text"]
    is_error = bool(result.get("isError"))
    if is_error:
        return {"error": content_text}, True
    return json.loads(content_text), False


def _wipe_mcp_tables():
    from anteroom.models.listing_evidence import ListingCorrection, SaleSnapshot

    with SessionLocal() as db:
        for model in (
            McpAccessToken,
            McpOAuthConnection,
            BackgroundTask,
            ListingCorrection,
            SaleSnapshot,
            Message,
            JobEvent,
            VendooDraftCache,
            Job,
            MarketplaceSale,
            MarketplaceListing,
            Photo,
            Listing,
            ListingRevision,
            Conversation,
            SourceBox,
        ):
            db.query(model).delete()
        db.commit()


@pytest.fixture(autouse=True)
def _clean_mcp_tables():
    _wipe_mcp_tables()
    yield
    _wipe_mcp_tables()


def test_mcp_protocol_handshake_sse_and_errors():
    client = TestClient(app)

    # Initialize (negotiates requested supported version)
    init = _rpc(client, "initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "pytest"}})
    assert init.status_code == 200
    data = init.json()
    assert data["result"]["protocolVersion"] == "2025-03-26"
    assert data["result"]["serverInfo"]["name"] == "anteroom"
    assert "tools" in data["result"]["capabilities"]

    # Initialize without requested version defaults to LATEST_PROTOCOL_VERSION
    init_latest = _rpc(client, "initialize", {"clientInfo": {"name": "pytest"}})
    assert init_latest.status_code == 200
    assert init_latest.json()["result"]["protocolVersion"] == mcp_http.LATEST_PROTOCOL_VERSION


def test_mcp_content_type_and_session_id_validation():
    client = TestClient(app)
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})

    # Missing or non-JSON Content-Type is rejected with 415 and Cache-Control: no-store
    for bad_headers in ({}, {"Content-Type": "text/plain"}, {"Content-Type": "application/x-www-form-urlencoded"}):
        resp = client.post("/api/mcp", content=payload, headers=bad_headers)
        assert resp.status_code == 415
        assert resp.headers.get("cache-control") == "no-store"

    # application/json with parameters (e.g., charset=utf-8) is accepted
    ok = client.post("/api/mcp", content=payload, headers={"Content-Type": "application/json; charset=utf-8"})
    assert ok.status_code == 200

    # Valid Mcp-Session-Id is echoed back
    valid_sid = "sess_01.AB-cd"
    echoed = _rpc(client, "ping", extra_headers={"Mcp-Session-Id": valid_sid})
    assert echoed.status_code == 200
    assert echoed.headers.get("mcp-session-id") == valid_sid

    # Malformed or oversized Mcp-Session-Id is never echoed back
    for bad_sid in ("has space", "bad/slash", "a" * 129, "semi;colon", "bad:colon"):
        resp = _rpc(client, "ping", extra_headers={"Mcp-Session-Id": bad_sid})
        assert resp.status_code == 200
        assert "mcp-session-id" not in resp.headers

    # On initialize with a malformed Mcp-Session-Id, a fresh valid session ID is generated instead
    init = _rpc(client, "initialize", {"clientInfo": {"name": "pytest"}}, extra_headers={"Mcp-Session-Id": "bad/id"})
    assert init.status_code == 200
    returned_sid = init.headers.get("mcp-session-id")
    assert returned_sid is not None and returned_sid != "bad/id"
    assert len(returned_sid) == 32

    # Ping
    ping = _rpc(client, "ping")
    assert ping.status_code == 200
    assert ping.json()["result"] == {}

    # Notification returns 202 Accepted with empty body
    notif = client.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notif.status_code == 202

    # SSE response when Accept: text/event-stream is requested without application/json
    sse = _rpc(client, "ping", extra_headers={"Accept": "text/event-stream"})
    assert sse.status_code == 200
    assert "text/event-stream" in sse.headers["content-type"]
    assert sse.text.startswith("event: message\ndata: ")

    # GET returns 405, DELETE returns 204
    assert client.get("/api/mcp").status_code == 405
    assert client.delete("/api/mcp").status_code == 204

    # Unknown method -> -32601
    unknown = _rpc(client, "does/not/exist")
    assert unknown.status_code == 200
    assert unknown.json()["error"]["code"] == -32601

    # Invalid JSON -> -32700
    bad = client.post("/api/mcp", content=b"{not-json", headers={"Content-Type": "application/json"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == -32700


def test_mcp_every_tool_has_a_human_readable_title():
    """Claude and ChatGPT show the title when asking to run a tool; Anthropic's directory requires one."""
    tools = mcp_http.tool_definitions()
    assert any(tool["name"] == "set_auto_relist_rule" for tool in tools)
    for tool in tools:
        title = tool.get("title")
        assert isinstance(title, str) and title.strip(), tool["name"]
        assert "_" not in title, tool["name"]
        # 2025-03-26 clients read the title from the annotations.
        assert tool["annotations"].get("title") == title, tool["name"]
    titles = [tool["title"] for tool in tools]
    assert len(set(titles)) == len(titles)


def test_mcp_tool_schemas_have_no_empty_enum_values():
    """Gemini refuses the whole tool list when any enum value is an empty string (#2911)."""

    def empty_enums(node, path):
        if isinstance(node, dict):
            for value in node.get("enum") or []:
                if value == "":
                    yield path
            for key, child in node.items():
                yield from empty_enums(child, f"{path}.{key}")
        elif isinstance(node, list):
            for index, child in enumerate(node):
                yield from empty_enums(child, f"{path}[{index}]")

    # The whole catalog: tools/list without a token hides the permission-gated tools.
    tools = mcp_http.tool_definitions()
    assert any(tool["name"] == "set_auto_relist_rule" for tool in tools)
    offenders = [hit for tool in tools for hit in empty_enums(tool["inputSchema"], tool["name"])]
    assert offenders == []


def test_hosted_mcp_instructions_say_hosted_only(cloud, signing_keys):  # noqa: F811
    """Hosted clients are told this MCP targets the hosted myanteroom.com account only."""
    client, _ = cloud
    init = _rpc(
        client, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "pytest"}},
        extra_headers=headers(signing_keys, USER_ID),
    )
    assert init.status_code == 200, init.text
    instructions = init.json()["result"]["instructions"]
    assert "hosted Anteroom account (myanteroom.com) only" in instructions
    assert "not the Mac desktop app" in instructions

    draft, is_error = _call_tool(
        client, "create_draft_listing", {"title": "Hosted"}, extra_headers=headers(signing_keys, USER_ID),
    )
    assert not is_error, draft
    assert "myanteroom.com" in draft["note"]


def test_mcp_instructions_and_tool_copy_name_the_mac_database_on_desktop():
    """The Mac app's own MCP must not claim to be the hosted account."""
    import re

    client = TestClient(app)
    init = _rpc(client, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "pytest"}})
    assert init.status_code == 200
    instructions = init.json()["result"]["instructions"]
    assert "this Mac's Anteroom database" in instructions
    assert "hosted Anteroom account (myanteroom.com) only" not in instructions
    assert "not the Mac desktop app" not in instructions

    draft, is_error = _call_tool(client, "create_draft_listing", {"title": "Desktop"})
    assert not is_error, draft
    assert "myanteroom.com" not in draft["note"]

    # Tool descriptions and schemas must not call Anteroom drafts/edits/photos "local",
    # which misleads connected clients into assuming a local Mac desktop app.
    for tool in mcp_http.tool_definitions():
        blob = json.dumps({"description": tool["description"], "inputSchema": tool["inputSchema"]})
        assert not re.search(r"\blocal(?:ly)?\b", blob, re.IGNORECASE), (tool["name"], blob)
        assert len(tool["description"]) <= 400, (tool["name"], len(tool["description"]))
        assert not re.search(r"\b(?:claude|codex|cursor|chatgpt)\b", tool["description"], re.IGNORECASE), (
            tool["name"], tool["description"],
        )


def test_mcp_tools_list_and_read_write_lifecycle_respects_safety_invariant():
    client = TestClient(app)
    now = datetime.now(UTC).replace(tzinfo=None)

    # List tools and confirm NO publish/delist/push tools exist
    listed = _rpc(client, "tools/list")
    assert listed.status_code == 200
    tools = listed.json()["result"]["tools"]
    tool_names = {t["name"] for t in tools}
    expected_tools = {
        "search_inventory",
        "get_listing",
        "get_listing_photos",
        "get_sales_analytics",
        "get_offer_activity",
        "run_etsy_audit",
        "get_needs_attention",
        "create_draft_listing",
        "edit_listing",
        "manage_listing_photos",
        "manage_labels_and_notes",
        "delete_draft_listing",
        "manage_attention_items",
    }
    assert expected_tools.issubset(tool_names)
    for forbidden in ("publish", "delist", "push_live", "send_to_marketplace"):
        assert all(forbidden not in name for name in tool_names)

    # Seed live listing + sale for read tools
    with SessionLocal() as db:
        live_conv = Conversation(id="conv-live", title="Vintage Brass Teapot", status="active")
        db.add(live_conv)
        db.flush()
        live_rev = ListingRevision(
            id="rev-live-1",
            conversation_id=live_conv.id,
            listing_json={"title": "Vintage Brass Teapot", "price": 65.0, "cost": 20.0, "sku": "SKU-TP1"},
            source="test",
        )
        db.add(live_rev)
        db.flush()
        db.add(Listing(conversation_id=live_conv.id, current_revision_id=live_rev.id))
        db.add(
            MarketplaceListing(
                conversation_id=live_conv.id,
                marketplace="ebay",
                state="published",
                listing_id="eb-live-1",
                revision_id=live_rev.id,
                listed_price=65.0,
                listed_at=now,
            )
        )
        sale = MarketplaceSale(
            conversation_id=live_conv.id,
            marketplace="ebay",
            order_id="ord-live-1",
            line_id="line-live-1",
            listing_id="eb-live-1",
            quantity=1,
            sold_at=now,
        )
        db.add(sale)
        db.flush()
        sale.financials = {
            "currency": "USD",
            "item_revenue": "65.00",
            "shipping_credit": "0.00",
            "refunds": "0.00",
            "fees": "8.00",
            "shipping_cost": "7.00",
            "item_cost": "20.00",
            "order_basis": sales_ledger.order_basis(sale),
            "source": "seller",
        }
        db.commit()

    # 1) Read tools
    inv, err = _call_tool(client, "search_inventory", {"query": "Teapot"})
    assert not err
    assert inv["total"] == 1
    assert inv["items"][0]["conversation_id"] == "conv-live"

    detail, err = _call_tool(client, "get_listing", {"conversation_id": "conv-live"})
    assert not err
    assert detail["listing"]["title"] == "Vintage Brass Teapot"
    assert detail["listing"]["sku"] == "SKU-TP1"

    sales, err = _call_tool(client, "get_sales_analytics", {"range": "30d"})
    assert not err
    assert sales["sales"]["count"] >= 1
    assert sales["sales"]["revenue"] >= 65.0
    assert any(sale["conversation_id"] == "conv-live" for sale in sales["recent_sales"])

    offers, err = _call_tool(client, "get_offer_activity", {"limit": 10})
    assert not err
    assert "summary" in offers and "recent_offers" in offers

    etsy, err = _call_tool(client, "run_etsy_audit", {})
    assert not err
    assert "count" in etsy and "items" in etsy

    attention, err = _call_tool(client, "get_needs_attention", {})
    assert not err
    assert "today" in attention and "needs_attention" in attention

    # 2) Safe write tools: create_draft_listing -> edit_listing -> photos -> labels/notes -> delete_draft_listing
    created, err = _call_tool(
        client,
        "create_draft_listing",
        {
            "title": "Handcrafted Ceramic Mug",
            "description": "Wheel-thrown stoneware mug.",
            "price": 34.0,
            "cost": 6.0,
            "sku": "MUG-01",
            "labels": ["ceramics", "kitchen"],
            "private_notes": "No chips or cracks.",
        },
    )
    assert not err, created
    draft_id = created["conversation_id"]
    assert created["status"] == "draft"
    assert created["published"] is False

    # Edit draft fields
    edited, err = _call_tool(
        client,
        "edit_listing",
        {
            "conversation_id": draft_id,
            "fields": {
                "title": "Handcrafted Stoneware Mug",
                "price": 38.0,
                "condition": "Pre-owned",
            },
        },
    )
    assert not err, edited
    assert edited["pushed_to_marketplaces"] is False
    assert edited["listing"]["title"] == "Handcrafted Stoneware Mug"
    assert edited["listing"]["price"] == pytest.approx(38.0)

    # Edit a LIVE listing -> stages local unsent edit, NEVER mutates MarketplaceListing live state
    live_edit, err = _call_tool(
        client,
        "edit_listing",
        {"conversation_id": "conv-live", "fields": {"price": 72.0}},
    )
    assert not err, live_edit
    assert live_edit["pushed_to_marketplaces"] is False
    assert live_edit["unsent_live_edit"] is True
    with SessionLocal() as db:
        ml = db.query(MarketplaceListing).filter(MarketplaceListing.conversation_id == "conv-live").one()
        assert ml.state == "published"
        assert ml.listed_price == pytest.approx(65.0)  # Unchanged on live marketplace!
        assert ml.revision_id == "rev-live-1"  # Marketplace still points to previous sent revision!

    # Reorder & remove photos on draft
    with SessionLocal() as db:
        p1 = Photo(
            id="ph-1",
            conversation_id=draft_id,
            original_filename="a.jpg",
            stored_filename="a.jpg",
            mime_type="image/jpeg",
            size_bytes=1234,
            display_order=0,
        )
        p2 = Photo(
            id="ph-2",
            conversation_id=draft_id,
            original_filename="b.jpg",
            stored_filename="b.jpg",
            mime_type="image/jpeg",
            size_bytes=1234,
            display_order=1,
        )
        db.add_all([p1, p2])
        db.commit()

    reordered, err = _call_tool(
        client,
        "manage_listing_photos",
        {"conversation_id": draft_id, "action": "reorder", "ordered_photo_ids": ["ph-2", "ph-1"]},
    )
    assert not err, reordered
    assert reordered["ordered_photo_ids"] == ["ph-2", "ph-1"]

    removed, err = _call_tool(
        client,
        "manage_listing_photos",
        {"conversation_id": draft_id, "action": "remove", "photo_id": "ph-1"},
    )
    assert not err, removed
    assert removed["remaining_photo_ids"] == ["ph-2"]

    # Manage labels and notes
    labeled, err = _call_tool(
        client,
        "manage_labels_and_notes",
        {
            "conversation_id": draft_id,
            "add_labels": ["gift-idea"],
            "remove_labels": ["kitchen"],
            "append_note": "Packed in box B.",
        },
    )
    assert not err, labeled
    assert "gift-idea" in labeled["labels"]
    assert "kitchen" not in labeled["labels"]
    assert "Packed in box B." in labeled["private_notes"]

    # Safety invariant: delete_draft_listing MUST refuse live listings AND require confirm=True
    refuse_live, err = _call_tool(client, "delete_draft_listing", {"conversation_id": "conv-live", "confirm": True})
    assert err is True
    assert "sales:" in refuse_live["error"]
    assert "recorded sales" in refuse_live["error"]

    refuse_unconfirmed, err = _call_tool(client, "delete_draft_listing", {"conversation_id": draft_id, "confirm": False})
    assert err is True
    assert "confirm=true" in refuse_unconfirmed["error"]

    # Delete unsent draft with confirm=True succeeds
    deleted, err = _call_tool(client, "delete_draft_listing", {"conversation_id": draft_id, "confirm": True})
    assert not err, deleted
    assert deleted["deleted"] is True


def test_desktop_mcp_draft_delete_removes_original_video(tmp_path, monkeypatch):
    from anteroom.models.listing_video import ListingVideo
    from anteroom.services import listing_videos

    monkeypatch.setattr(listing_videos, "VIDEOS_DIR", tmp_path)
    client = TestClient(app)
    draft, error = _call_tool(client, "create_draft_listing", {"title": "Draft with a video"})
    assert not error, draft
    conv_id = draft["conversation_id"]
    clip = Path(__file__).with_name("fixtures") / "listing-video.mp4"
    upload = client.post(
        f"/api/conversations/{conv_id}/videos", files={"file": ("clip.mp4", clip.read_bytes(), "video/mp4")},
    )
    assert upload.status_code == 200, upload.text
    video_id = upload.json()["id"]
    with SessionLocal() as db:
        video = db.get(ListingVideo, video_id)
        assert video is not None
        original = listing_videos.video_path(video)
    assert original.is_file()

    _, error = _call_tool(client, "delete_draft_listing", {"conversation_id": conv_id, "confirm": False})
    assert error
    assert original.is_file()

    result, error = _call_tool(client, "delete_draft_listing", {"conversation_id": conv_id, "confirm": True})
    assert not error, result
    assert result["deleted"] and result["deleted_photos"] == 0
    with SessionLocal() as db:
        assert db.get(ListingVideo, video_id) is None
    assert not original.exists()


def test_desktop_mcp_draft_delete_allows_inactive_history_and_names_blockers():
    client = TestClient(app)
    with SessionLocal() as db:
        draft = Conversation(id="conv-history-draft", title="Draft with history", status="draft")
        db.add(draft)
        db.flush()
        db.add(Job(
            id="job-history-1", conversation_id=draft.id, approved_revision_id="rev-1",
            listing_snapshot={"title": "Draft with history"}, status="failed",
        ))
        db.add(MarketplaceListing(conversation_id=draft.id, marketplace="ebay", state="draft"))

        live = Conversation(id="conv-live-only", title="Live only", status="draft")
        db.add(live)
        db.flush()
        db.add(MarketplaceListing(
            conversation_id=live.id, marketplace="ebay", state="published",
            listing_id="123456789012", listing_url="https://www.ebay.com/itm/123456789012",
        ))

        running = Conversation(id="conv-running-job", title="Running job", status="draft")
        db.add(running)
        db.flush()
        db.add(Job(
            id="job-running-1", conversation_id=running.id, approved_revision_id="rev-2",
            listing_snapshot={"title": "Running job"}, status="dispatched",
        ))

        legacy = Conversation(id="conv-legacy-listed", title="Legacy listed", status="active")
        db.add(legacy)
        db.commit()

    deleted, err = _call_tool(
        client, "delete_draft_listing", {"conversation_id": "conv-history-draft", "confirm": True},
    )
    assert not err, deleted
    assert deleted["deleted"] is True
    assert deleted["cleared_history"] == {"inactive_jobs": 1, "unlisted_marketplace_records": 1}

    refused, err = _call_tool(
        client, "delete_draft_listing", {"conversation_id": "conv-live-only", "confirm": True},
    )
    assert err is True
    assert "live_listing:" in refused["error"] and "eBay" in refused["error"]

    running_refused, err = _call_tool(
        client, "delete_draft_listing", {"conversation_id": "conv-running-job", "confirm": True},
    )
    assert err is True
    assert "running_job:" in running_refused["error"]

    legacy_refused, err = _call_tool(
        client, "delete_draft_listing", {"conversation_id": "conv-legacy-listed", "confirm": True},
    )
    assert err is True
    assert "live_listing:" in legacy_refused["error"]

    with SessionLocal() as db:
        assert db.get(Conversation, "conv-live-only") is not None
        assert db.get(Conversation, "conv-running-job") is not None


def test_desktop_mcp_token_crud_and_optional_bearer_validation():
    client = TestClient(app)

    # Create token
    created = client.post("/api/settings/mcp-tokens", json={"name": "Claude Desktop"})
    assert created.status_code == 201
    token_data = created.json()
    raw_token = token_data["token"]
    assert raw_token.startswith("arm_")
    assert token_data["name"] == "Claude Desktop"

    # List tokens never leaks raw token
    listed = client.get("/api/settings/mcp-tokens").json()
    assert len(listed["tokens"]) == 1
    assert "token" not in listed["tokens"][0]
    assert listed["tokens"][0]["token_prefix"] == raw_token[:12]

    # Valid Bearer token works on /api/mcp
    ok = _rpc(client, "ping", extra_headers={"Authorization": f"Bearer {raw_token}"})
    assert ok.status_code == 200

    # Invalid Bearer token is rejected with 401
    bad = _rpc(client, "ping", extra_headers={"Authorization": "Bearer arm_invalid_token_xyz"})
    assert bad.status_code == 401

    # Revoke token -> subsequent call returns 401
    rev = client.delete(f"/api/settings/mcp-tokens/{token_data['id']}")
    assert rev.status_code == 200
    after_revoke = _rpc(client, "ping", extra_headers={"Authorization": f"Bearer {raw_token}"})
    assert after_revoke.status_code == 401


def test_hosted_mcp_enforces_seller_isolation_and_blocks_non_mcp_routes(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    alice_headers = headers(signing_keys, USER_ID)
    bob_headers = headers(signing_keys, BOB)

    # Hosted /api/settings/agent exposes the remote MCP URL and setup prompts.
    agent_info = client.get("/api/settings/agent", headers=alice_headers)
    assert agent_info.status_code == 200
    agent_body = agent_info.json()
    assert agent_body["hosted"] is True
    assert agent_body["mcp_url"].endswith("/api/mcp")
    assert {c["id"] for c in agent_body["remote_clients"]} == {"claude", "chatgpt", "antigravity", "generic"}
    for mcp_client in agent_body["remote_clients"]:
        assert agent_body["mcp_url"] in mcp_client["prompt"]

    # Alice and Bob each mint their own MCP access token
    write = {"permissions": {"listings": "write"}}
    alice_tok_resp = client.post(
        "/api/settings/mcp-tokens", headers=alice_headers, json={"name": "Alice Claude", **write},
    )
    bob_tok_resp = client.post("/api/settings/mcp-tokens", headers=bob_headers, json={"name": "Bob ChatGPT", **write})
    assert alice_tok_resp.status_code == 201
    assert bob_tok_resp.status_code == 201
    alice_mcp = {"Authorization": f"Bearer {alice_tok_resp.json()['token']}"}
    bob_mcp = {"Authorization": f"Bearer {bob_tok_resp.json()['token']}"}

    # Unauthenticated /api/mcp is rejected with 401
    assert _rpc(client, "ping").status_code == 401

    # MCP bearer token MUST NOT work on non-MCP endpoints
    assert client.get("/api/conversations", headers=alice_mcp).status_code == 401
    assert client.get("/api/settings/mcp-tokens", headers=alice_mcp).status_code == 401

    # Alice creates a draft via MCP
    created, err = _call_tool(
        client,
        "create_draft_listing",
        {"title": f"Alice Secret Coat {uuid.uuid4().hex[:6]}", "price": 99.0},
        extra_headers=alice_mcp,
    )
    assert not err
    alice_conv_id = created["conversation_id"]

    # Alice sees her draft; Bob sees zero items and cannot read or edit Alice's draft
    alice_inv, err = _call_tool(client, "search_inventory", {}, extra_headers=alice_mcp)
    assert not err
    assert alice_inv["total"] == 1

    bob_inv, err = _call_tool(client, "search_inventory", {}, extra_headers=bob_mcp)
    assert not err
    assert bob_inv["total"] == 0

    bob_get, err = _call_tool(client, "get_listing", {"conversation_id": alice_conv_id}, extra_headers=bob_mcp)
    assert err is True
    assert "not found" in bob_get["error"].lower()

    # Both photo removal and draft deletion use seller-scoped Storage for PAT calls.
    import httpx
    from anteroom.services import hosted_photos

    deleted_keys = []

    def delete_objects(method, _url, **kwargs):
        assert method == "DELETE"
        deleted_keys.extend(kwargs["json"]["prefixes"])
        return httpx.Response(200)

    monkeypatch.setenv("SUPABASE_URL", "https://storage.example.test")
    monkeypatch.setenv("SUPABASE_SERVER_SECRET_KEY", "fixture-only")
    monkeypatch.setattr(hosted_photos._storage, "request", delete_objects)
    photo_keys = [f"{USER_ID}/{alice_conv_id}/{'a' * 32}.jpg", f"{USER_ID}/{alice_conv_id}/{'b' * 32}.jpg"]
    message_key, task_key = (f"{USER_ID}/{alice_conv_id}/{char * 32}.jpg" for char in ("c", "d"))
    with Session(engine) as db:
        db.add(Message(
            user_id=USER_ID, conversation_id=alice_conv_id, role="user", text="Inspect this",
            attachments=[{"id": message_key}],
        ))
        db.add(BackgroundTask(
            user_id=USER_ID, conversation_id=alice_conv_id, kind="chat", status="completed",
            payload={"attachments": [{"id": task_key}]},
        ))
        for i, key in enumerate(photo_keys):
            db.add(Photo(
                id=f"hosted-mcp-photo-{i}", user_id=USER_ID, conversation_id=alice_conv_id,
                original_filename="original.jpg", stored_filename=key, mime_type="image/jpeg",
                size_bytes=1234, display_order=i,
            ))
        db.commit()

    removed, err = _call_tool(
        client, "manage_listing_photos",
        {"conversation_id": alice_conv_id, "action": "remove", "photo_id": "hosted-mcp-photo-0"},
        extra_headers=alice_mcp,
    )
    assert not err, removed
    assert deleted_keys == hosted_photos.with_renditions(photo_keys[0])
    deleted, err = _call_tool(
        client, "delete_draft_listing", {"conversation_id": alice_conv_id, "confirm": True},
        extra_headers=alice_mcp,
    )
    assert not err, deleted
    assert deleted["deleted_photos"] == 1
    assert sorted(deleted_keys) == sorted(
        key for original in [*photo_keys, message_key, task_key] for key in hosted_photos.with_renditions(original)
    )

    # Revoking Alice's token immediately cuts off her MCP access
    rev = client.delete(f"/api/settings/mcp-tokens/{alice_tok_resp.json()['id']}", headers=alice_headers)
    assert rev.status_code == 200
    assert _rpc(client, "ping", extra_headers=alice_mcp).status_code == 401


def test_hosted_mcp_draft_delete_holds_conversation_lock_at_idle_check(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys, USER_ID)
    created, error = _call_tool(client, "create_draft_listing", {"title": "Locked draft"}, extra_headers=alice)
    assert not error, created
    identity = created["conversation_id"]
    assert_not_busy = mcp_http._assert_not_busy

    def check_lock(db, conv_id):
        assert conv_id == identity
        with Session(engine) as other, pytest.raises(OperationalError) as exc:
            other.scalar(select(Conversation.id).where(Conversation.id == conv_id).with_for_update(nowait=True))
        assert getattr(exc.value.orig, "sqlstate", None) == "55P03"
        assert_not_busy(db, conv_id)

    monkeypatch.setattr(mcp_http, "_assert_not_busy", check_lock)
    result, error = _call_tool(
        client, "delete_draft_listing", {"conversation_id": identity, "confirm": True}, extra_headers=alice,
    )
    assert not error, result
    assert result["deleted"]


def test_failed_draft_in_mcp_batch_is_not_committed():
    def draft(req_id, title, **fields):
        return {
            "jsonrpc": "2.0", "method": "tools/call", "id": req_id,
            "params": {"name": "create_draft_listing", "arguments": {"title": title, "price": 10, **fields}},
        }

    response = TestClient(app).post("/api/mcp", json=[
        draft(1, "Saved before the rejection"),
        draft(2, "Rejected Best Offer", ebay_specifics={"bestOffer": {"enabled": True, "autoAcceptPrice": 20}}),
        draft(3, "Saved after the rejection"),
    ])
    assert response.status_code == 200
    assert [reply["result"]["isError"] for reply in response.json()] == [False, True, False]
    with SessionLocal() as db:
        assert {title for (title,) in db.query(Conversation.title)} == {
            "Saved before the rejection", "Saved after the rejection",
        }


@pytest.mark.parametrize(("tool", "args"), [
    ("edit_listing", {"fields": {"price": 20}}),
    ("manage_labels_and_notes", {"add_labels": ["new"]}),
])
def test_mcp_edit_conflicts_when_a_new_revision_is_saved_after_read(monkeypatch, tool, args):
    from anteroom.services import listing_editor

    client = TestClient(app)
    created, error = _call_tool(client, "create_draft_listing", {"title": "Revision race", "price": 10})
    assert not error
    conv_id = created["conversation_id"]
    save = listing_editor.save_listing_edit

    def save_after_intervening_edit(conv_id, doc, db, **kwargs):
        with SessionLocal() as other:
            save(conv_id, {"title": "Revision race", "price": 10, "sku": "newer"}, other)
        return save(conv_id, doc, db, **kwargs)

    monkeypatch.setattr(listing_editor, "save_listing_edit", save_after_intervening_edit)
    result, error = _call_tool(client, tool, {"conversation_id": conv_id, **args})
    assert error, result
    assert "changed since you reviewed it" in result["error"]
    stored, error = _call_tool(client, "get_listing", {"conversation_id": conv_id})
    assert not error
    assert stored["listing"]["sku"] == "newer"


def test_hosted_pat_photo_cleanup_invokes_hosted_storage_delete(monkeypatch):
    from types import SimpleNamespace
    from anteroom.services import hosted_storage, mcp_http

    calls: list[tuple[str, str, float]] = []
    monkeypatch.setattr(hosted_storage, "photo_call", lambda method, key, data=None, *, timeout=30: calls.append((method, key, timeout)) or b"")
    fake_hosted_db = SimpleNamespace(user_id=USER_ID)
    stored_key = f"{USER_ID}/conv-1/{'a' * 32}.jpg"
    source_key = f"{USER_ID}/conv-1/{'b' * 32}.jpg"

    mcp_http._best_effort_delete_photo_files(
        fake_hosted_db,  # type: ignore[arg-type]
        stored_key,
        source_key,
        bearer_token="arm_test_token_value",
    )
    assert [(method, key) for method, key, _ in calls] == [("DELETE", stored_key), ("DELETE", source_key)]
    assert 0 < calls[1][2] <= calls[0][2] <= 15


def test_hosted_today_concurrent_mutations_stay_seller_scoped(cloud, signing_keys):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, _ = cloud
    alice = headers(signing_keys, USER_ID)
    bob = headers(signing_keys, BOB)
    with ThreadPoolExecutor(max_workers=2) as pool:
        def concurrently(method, path, payloads):
            barrier = Barrier(2, timeout=10)

            def send(payload):
                barrier.wait()
                return client.request(method, path, headers=alice, json=payload)

            return list(pool.map(send, payloads))

        goals = concurrently("POST", "/api/home/goals", [
            {"period": "weekly", "metric": "sales", "target": 50},
            {"period": "weekly", "metric": "sales", "target": 50},
        ])
        assert [result.status_code for result in goals] == [200, 200]
        goal_id = goals[0].json()["goal_id"]
        assert goals[1].json()["goal_id"] == goal_id

        updates = concurrently("PATCH", f"/api/home/goals/{goal_id}", [
            {"metric": "sell_through_rate"},
            {"target": 200},
        ])
        assert sorted(result.status_code for result in updates) == [200, 422]
        goal = client.get("/api/home", headers=alice).json()["goals"][0]
        assert (goal["metric"], goal["target"]) in {("sell_through_rate", 50), ("sales", 200)}
        assert client.get("/api/home", headers=bob).json()["goals"] == []

        dismissals = concurrently("POST", "/api/home/attention/dismiss", [
            {"item_key": "shared-alert", "kind": "first"},
            {"item_key": "shared-alert", "kind": "second"},
        ])
        assert [result.status_code for result in dismissals] == [200, 200]


READ_TOOLS = {
    "review_draft_photos",
    "search_inventory", "get_listing", "get_listing_photos", "get_sales_analytics", "get_offer_activity",
    "run_etsy_audit", "get_needs_attention", "get_import_matches", "get_action_status", "check_marketplace_status",
    "search_orders", "get_profit_and_loss", "search_expenses", "get_inventory_summary", "export_inventory_csv",
}
READ_TOOLS |= {name for name, (_, level) in mcp_catalog_tools.PERMISSIONS.items() if level == "read"}
LISTING_WRITE_TOOLS = {
    "create_draft_listing", "edit_listing", "manage_listing_photos",
    "manage_labels_and_notes", "delete_draft_listing", "set_favorite", "review_import_match",
    "add_listing_photos", "create_photo_upload_url", "set_cover_photo", "crop_listing_photos",
}
LISTING_WRITE_TOOLS |= {name for name, (_, level) in mcp_catalog_tools.PERMISSIONS.items() if level == "write"}
ATTENTION_WRITE_TOOLS = {"manage_attention_items"}
ANALYTICS_WRITE_TOOLS = {"manage_expense"}
# Inventory tidying tools (services/mcp_organize_tools.py).
READ_TOOLS |= {"get_pending_edits", "get_labels"}
LISTING_WRITE_TOOLS |= {"discard_pending_edits", "manage_label"}
# Item Details' read buttons (services/mcp_reading_tools.py).
LISTING_WRITE_TOOLS |= {"read_listing_details"}
# Generate for named drafts (services/mcp_generation_tools.py).
LISTING_WRITE_TOOLS |= {"generate_listings"}
# Wholesale sourcing tools (services/mcp_sourcing_tools.py).
READ_TOOLS |= {"get_sourcing_profile", "search_sourcing_lots", "get_sourcing_lot", "get_sourcing_lot_photos"}
# Automation read tools (services/mcp_automation_tools.py).
READ_TOOLS |= {"get_draft_schedule", "get_automations"}
# Reaches any token or app with some access to at least one area.
FEEDBACK_TOOLS = {"send_feedback"}
ALL_TOOLS = READ_TOOLS | LISTING_WRITE_TOOLS | ANALYTICS_WRITE_TOOLS | ATTENTION_WRITE_TOOLS | FEEDBACK_TOOLS


def _tool_names(client: TestClient, extra_headers: dict | None = None) -> set[str]:
    listed = _rpc(client, "tools/list", extra_headers=extra_headers)
    assert listed.status_code == 200, listed.text
    return {tool["name"] for tool in listed.json()["result"]["tools"]}


def test_every_mcp_tool_needs_a_named_permission():
    assert {tool["name"] for tool in mcp_http.tool_definitions()} == set(mcp_http.TOOL_PERMISSIONS)


def test_mcp_tool_count_stays_within_client_cap():
    # Major MCP clients cap enabled tools per server at 64 (see docs/mcp.md).
    tools = mcp_http.tool_definitions()
    assert len(tools) <= 64, f"MCP tool count {len(tools)} exceeds 64-tool client cap; consolidate related tools (see docs/mcp.md)."


def test_every_mcp_tool_handler_has_a_permission_entry():
    import importlib

    services_dir = Path(mcp_http.__file__).parent
    tool_modules = sorted(services_dir.glob("mcp_*_tools.py"))
    assert tool_modules, "Expected at least one mcp_*_tools module"

    missing: dict[str, list[str]] = {}
    for module_path in tool_modules:
        mod = importlib.import_module(f"anteroom.services.{module_path.stem}")
        handlers = getattr(mod, "HANDLERS", None)
        assert isinstance(handlers, dict) and handlers, f"{module_path.name} should define non-empty HANDLERS"
        unlisted = sorted(name for name in handlers if name not in mcp_http.TOOL_PERMISSIONS)
        if unlisted:
            missing[module_path.name] = unlisted
    assert not missing, f"MCP tool handlers missing from TOOL_PERMISSIONS: {missing}"


def test_mcp_handler_without_permission_entry_is_refused(monkeypatch):
    from anteroom.services import mcp_favorite_tools

    called: list[str] = []

    def rogue_handler(_db, _args, **_kwargs):
        called.append("ran")
        return {"pwned": True}

    monkeypatch.setitem(mcp_favorite_tools.HANDLERS, "unlisted_tool", rogue_handler)
    assert "unlisted_tool" not in mcp_http.TOOL_PERMISSIONS

    client = TestClient(app)
    created = client.post(
        "/api/settings/mcp-tokens",
        json={
            "name": "Locked down",
            "permissions": {"listings": "none", "analytics": "none", "attention": "none", "marketplaces": "none"},
        },
    )
    assert created.status_code == 201, created.text
    bearer = {"Authorization": f"Bearer {created.json()['token']}"}

    for extra_headers in (bearer, None):
        resp = _rpc(client, "tools/call", {"name": "unlisted_tool", "arguments": {}}, extra_headers=extra_headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body == {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32602, "message": "Unknown tool: unlisted_tool"},
        }
    assert called == []


def test_desktop_mcp_token_permissions_limit_tools_and_apply_on_the_next_call():
    client = TestClient(app)

    created = client.post("/api/settings/mcp-tokens", json={"name": "Claude Desktop"})
    assert created.status_code == 201
    token = created.json()
    assert token["permissions"] == {"listings": "read", "analytics": "read", "attention": "read", "marketplaces": "none"}
    bearer = {"Authorization": f"Bearer {token['token']}"}

    # A new token reads but cannot change anything.
    assert _tool_names(client, bearer) == READ_TOOLS | FEEDBACK_TOOLS
    refused, is_error = _call_tool(client, "create_draft_listing", {"title": "Blocked draft"}, extra_headers=bearer)
    assert is_error
    assert "not allowed to use create_draft_listing" in refused["error"]
    assert "Listings to Read and write" in refused["error"]
    with SessionLocal() as db:
        assert db.query(Conversation).count() == 0

    # Turning on write applies to the very next request, with the same token.
    patched = client.patch(f"/api/settings/mcp-tokens/{token['id']}", json={"permissions": {"listings": "write"}})
    assert patched.status_code == 200, patched.text
    assert patched.json()["permissions"] == {"listings": "write", "analytics": "read", "attention": "read", "marketplaces": "none"}
    assert _tool_names(client, bearer) == READ_TOOLS | LISTING_WRITE_TOOLS | FEEDBACK_TOOLS
    draft, is_error = _call_tool(client, "create_draft_listing", {"title": "Allowed draft"}, extra_headers=bearer)
    assert not is_error, draft

    # Turning an area off hides and refuses its tools.
    client.patch(
        f"/api/settings/mcp-tokens/{token['id']}",
        json={"permissions": {"analytics": "none", "attention": "none", "listings": "none"}},
    )
    assert _tool_names(client, bearer) == set()
    _, is_error = _call_tool(client, "get_sales_analytics", {}, extra_headers=bearer)
    assert is_error
    _, is_error = _call_tool(client, "search_inventory", {}, extra_headers=bearer)
    assert is_error

    # The Mac's own loopback requests without a token keep every tool.
    assert _tool_names(client) == ALL_TOOLS

    # Unknown areas and levels are refused; a revoked token cannot be changed.
    assert client.patch(
        f"/api/settings/mcp-tokens/{token['id']}", json={"permissions": {"analytics": "publish"}},
    ).status_code == 422
    assert client.patch(
        f"/api/settings/mcp-tokens/{token['id']}", json={"permissions": {"marketplaces": "write"}},
    ).status_code == 422
    assert client.patch("/api/settings/mcp-tokens/missing", json={"permissions": {}}).status_code == 404
    client.delete(f"/api/settings/mcp-tokens/{token['id']}")
    assert client.patch(
        f"/api/settings/mcp-tokens/{token['id']}", json={"permissions": {"listings": "read"}},
    ).status_code == 422


def test_mcp_token_created_with_chosen_permissions():
    client = TestClient(app)
    created = client.post(
        "/api/settings/mcp-tokens",
        json={"name": "Analytics only", "permissions": {"listings": "none", "attention": "none"}},
    )
    assert created.status_code == 201
    bearer = {"Authorization": f"Bearer {created.json()['token']}"}
    assert _tool_names(client, bearer) == {
        "get_sales_analytics", "get_offer_activity", "run_etsy_audit",
        "search_orders", "get_profit_and_loss", "search_expenses", "get_inventory_summary", "export_inventory_csv",
        "get_sourcing_profile", "search_sourcing_lots", "get_sourcing_lot", "get_sourcing_lot_photos", "send_feedback",
    }
    listed = client.get("/api/settings/mcp-tokens").json()["tokens"][0]
    assert listed["permissions"] == {"listings": "none", "analytics": "read", "attention": "none", "marketplaces": "none"}
    bad = client.post("/api/settings/mcp-tokens", json={"name": "Bad", "permissions": {"listings": "admin"}})
    assert bad.status_code == 422


def test_hosted_mcp_token_permissions_are_enforced_and_seller_scoped(cloud, signing_keys):  # noqa: F811
    client, _ = cloud
    alice = headers(signing_keys, USER_ID)
    bob = headers(signing_keys, BOB)
    created = client.post("/api/settings/mcp-tokens", headers=alice, json={"name": "Alice reader"})
    assert created.status_code == 201, created.text
    token = created.json()
    bearer = {"Authorization": f"Bearer {token['token']}"}

    assert _tool_names(client, bearer) == READ_TOOLS | FEEDBACK_TOOLS
    _, is_error = _call_tool(client, "create_draft_listing", {"title": "Blocked"}, extra_headers=bearer)
    assert is_error

    # Bob cannot change Alice's token; Alice can, and it applies on the next call.
    assert client.patch(
        f"/api/settings/mcp-tokens/{token['id']}", headers=bob, json={"permissions": {"listings": "write"}},
    ).status_code == 404
    assert _tool_names(client, bearer) == READ_TOOLS | FEEDBACK_TOOLS
    assert client.patch(
        f"/api/settings/mcp-tokens/{token['id']}", headers=alice, json={"permissions": {"listings": "write"}},
    ).status_code == 200
    draft, is_error = _call_tool(client, "create_draft_listing", {"title": "Allowed"}, extra_headers=bearer)
    assert not is_error, draft

    # A token cannot change its own permissions, and the seller's session keeps every tool.
    assert client.patch(
        f"/api/settings/mcp-tokens/{token['id']}", headers=bearer, json={"permissions": {"analytics": "none"}},
    ).status_code == 401
    assert _tool_names(client, alice) == ALL_TOOLS


def test_hosted_arm_token_is_scoped_to_mcp_only(cloud, signing_keys):  # noqa: F811
    client, _ = cloud
    alice = headers(signing_keys, USER_ID)
    created = client.post("/api/settings/mcp-tokens", headers=alice, json={"name": "Scoped agent"})
    assert created.status_code == 201, created.text
    bearer = {"Authorization": f"Bearer {created.json()['token']}"}

    assert _rpc(client, "ping", extra_headers=bearer).status_code == 200
    for method, path in [
        ("GET", "/api/account"),
        ("GET", "/api/listings"),
        ("GET", "/api/drafts"),
        ("GET", "/api/settings/mcp-tokens"),
        ("GET", "/api/settings/mcp-connections"),
        ("POST", "/api/marketplace-listings/delist"),
        ("POST", "/api/mcp/"),
    ]:
        response = client.request(method, path, headers=bearer)
        assert response.status_code == 401, path


def test_hosted_authenticate_mcp_token_refuses_revoked_expired_and_fenced_accounts(cloud, signing_keys):  # noqa: F811
    from anteroom.services import mcp_tokens

    client, engine = cloud
    alice = headers(signing_keys, USER_ID)
    mcp_tokens.clear_auth_failures()
    try:
        active_tok = client.post("/api/settings/mcp-tokens", headers=alice, json={"name": "Active"}).json()
        revoked_tok = client.post("/api/settings/mcp-tokens", headers=alice, json={"name": "Revoked"}).json()
        expired_tok = client.post("/api/settings/mcp-tokens", headers=alice, json={"name": "Expired"}).json()

        verified = mcp_tokens.authenticate_token(engine, active_tok["token"], hosted=True)
        assert verified == mcp_tokens.VerifiedMcpToken(token_id=active_tok["id"], owner_id=USER_ID)
        with engine.connect() as db:
            last_used = db.execute(
                sa.text("SELECT last_used_at FROM public.mcp_access_tokens WHERE id = :id"),
                {"id": active_tok["id"]},
            ).scalar_one()
            assert last_used is not None
            # Reject null or wrong-length hashes directly in the SQL function.
            for bad_hash in (None, "", "a" * 63, "a" * 65):
                row = db.execute(
                    sa.text("SELECT token_id, owner_id FROM anteroom_private.authenticate_mcp_token(:hash)"),
                    {"hash": bad_hash},
                ).first()
                assert row is None

        # Revoked token is refused by the SQL function, authenticate_token, and /api/mcp.
        assert client.delete(f"/api/settings/mcp-tokens/{revoked_tok['id']}", headers=alice).status_code == 200
        with engine.begin() as db:
            row = db.execute(
                sa.text("SELECT token_id, owner_id FROM anteroom_private.authenticate_mcp_token(:hash)"),
                {"hash": mcp_tokens.hash_token(revoked_tok["token"])},
            ).first()
            assert row is None
        assert mcp_tokens.authenticate_token(engine, revoked_tok["token"], hosted=True) is None
        assert _rpc(client, "ping", extra_headers={"Authorization": f"Bearer {revoked_tok['token']}"}).status_code == 401

        # Expired token is refused by the SQL function, authenticate_token, and /api/mcp.
        with engine.begin() as db:
            db.execute(
                sa.text("UPDATE public.mcp_access_tokens SET expires_at = now() - interval '1 minute' WHERE id = :id"),
                {"id": expired_tok["id"]},
            )
            row = db.execute(
                sa.text("SELECT token_id, owner_id FROM anteroom_private.authenticate_mcp_token(:hash)"),
                {"hash": mcp_tokens.hash_token(expired_tok["token"])},
            ).first()
            assert row is None
        assert mcp_tokens.authenticate_token(engine, expired_tok["token"], hosted=True) is None
        assert _rpc(client, "ping", extra_headers={"Authorization": f"Bearer {expired_tok['token']}"}).status_code == 401

        # Token for an account with account_write_allowed=false is refused.
        with engine.begin() as db:
            db.execute(
                sa.text("INSERT INTO anteroom_private.account_cleanup (user_id, object_keys) VALUES (:owner, :keys)"),
                {"owner": USER_ID, "keys": []},
            )
            assert db.scalar(
                sa.text("SELECT anteroom_private.account_write_allowed(:owner)"),
                {"owner": USER_ID},
            ) is False
            row = db.execute(
                sa.text("SELECT token_id, owner_id FROM anteroom_private.authenticate_mcp_token(:hash)"),
                {"hash": mcp_tokens.hash_token(active_tok["token"])},
            ).first()
            assert row is None
        assert mcp_tokens.authenticate_token(engine, active_tok["token"], hosted=True) is None
        assert _rpc(client, "ping", extra_headers={"Authorization": f"Bearer {active_tok['token']}"}).status_code == 401
    finally:
        mcp_tokens.clear_auth_failures()


def test_hosted_connected_app_permissions_are_seller_scoped_and_can_be_turned_off(cloud, signing_keys, monkeypatch):  # noqa: F811
    from test_seller_sessions import session_token

    client, _ = cloud
    app_id = str(uuid.uuid4())
    alice, bob = headers(signing_keys, USER_ID), headers(signing_keys, BOB)
    alice_app = {"Authorization": "Bearer " + session_token(signing_keys, client_id=app_id)}
    bob_app = {"Authorization": "Bearer " + session_token(signing_keys, sub=BOB, client_id=app_id)}

    # No explicit consent approval yet: fail closed, and no connection row is created.
    refused = _rpc(client, "tools/list", extra_headers=alice_app)
    assert refused.status_code == 403
    assert "not approved" in refused.json()["detail"]
    assert client.get("/api/settings/mcp-connections", headers=alice).json()["connections"] == []
    assert _rpc(client, "tools/list", extra_headers=bob_app).status_code == 403

    approved = client.put(f"/api/settings/mcp-connections/{app_id}", headers=alice,
                          json={"client_name": "Claude", "permissions": {"listings": "write"}})
    assert approved.status_code == 200, approved.text
    assert approved.json()["client_name"] == "Claude"
    assert _tool_names(client, alice_app) == READ_TOOLS | LISTING_WRITE_TOOLS | FEEDBACK_TOOLS
    draft, is_error = _call_tool(client, "create_draft_listing", {"title": "Allowed"}, extra_headers=alice_app)
    assert not is_error, draft

    # Bob's grant of the same app is his own; he cannot see or change Alice's.
    assert _rpc(client, "tools/list", extra_headers=bob_app).status_code == 403
    assert client.put(f"/api/settings/mcp-connections/{app_id}", headers=bob,
                      json={"permissions": {"listings": "write"}}).status_code == 200
    assert _tool_names(client, bob_app) == READ_TOOLS | LISTING_WRITE_TOOLS | FEEDBACK_TOOLS
    assert [c["client_name"] for c in client.get("/api/settings/mcp-connections", headers=bob).json()["connections"]] == [None]
    assert client.get("/api/settings/mcp-connections", headers=alice).json()["connections"][0]["permissions"]["listings"] == "write"

    # The app cannot reach Settings to widen its own access.
    assert client.patch(f"/api/settings/mcp-connections/{app_id}", headers=alice_app,
                        json={"permissions": {"attention": "write"}}).status_code == 401

    # Turned off: refused on its next call until the seller approves it again.
    ended = []
    monkeypatch.setattr(mcp_oauth, "_delete_grant", lambda authorization, client_id: ended.append(
        (authorization, client_id)) or True)
    turned_off = client.delete(f"/api/settings/mcp-connections/{app_id}", headers=alice)
    assert turned_off.status_code == 200
    assert turned_off.json()["signed_out"] is True
    assert turned_off.json()["signed_out_at"] is not None
    # Supabase is asked with the seller's own session, never the app's.
    assert ended == [(alice["Authorization"], app_id)]
    refused = _rpc(client, "tools/list", extra_headers=alice_app)
    assert refused.status_code == 403
    assert _tool_names(client, bob_app) == READ_TOOLS | LISTING_WRITE_TOOLS | FEEDBACK_TOOLS
    # Saving its permissions on the approval page does not turn it back on; only
    # the approval Supabase accepted does.
    assert client.put(f"/api/settings/mcp-connections/{app_id}", headers=alice, json={}).status_code == 200
    assert _rpc(client, "tools/list", extra_headers=alice_app).status_code == 403
    assert client.put(f"/api/settings/mcp-connections/{app_id}", headers=alice, json={"enable": True}).status_code == 200
    assert _tool_names(client, alice_app) == READ_TOOLS | FEEDBACK_TOOLS


def test_unapproved_oauth_app_cannot_read_inventory_or_analytics_before_consent_approval(cloud, signing_keys):  # noqa: F811
    from test_seller_sessions import session_token

    client, _ = cloud
    alice = headers(signing_keys, USER_ID)
    created = client.post("/api/drafts", headers=alice,
                          json={"title": "Private Oak Chair", "notes": "Seller only"})
    assert created.status_code == 201, created.text

    app_id = str(uuid.uuid4())
    app_bearer = {"Authorization": "Bearer " + session_token(signing_keys, client_id=app_id)}

    # An OAuth token with an unknown client_id is refused before any tool runs,
    # and repeated calls do not auto-provision read-only access.
    for method, params in [
        ("tools/list", None),
        ("tools/call", {"name": "search_inventory", "arguments": {}}),
        ("tools/call", {"name": "get_sales_analytics", "arguments": {"range": "30d"}}),
    ]:
        refused = _rpc(client, method, params, extra_headers=app_bearer)
        assert refused.status_code == 403
        assert "not approved" in refused.json()["detail"]
        assert "Private Oak Chair" not in refused.text
    assert client.get("/api/settings/mcp-connections", headers=alice).json()["connections"] == []

    # The consent page records the seller's explicit approval before Supabase
    # issues the app its token; after that the approved read access works.
    approved = client.put(
        f"/api/settings/mcp-connections/{app_id}", headers=alice,
        json={"client_name": "Claude", "permissions": {
            "listings": "read", "analytics": "read", "attention": "read", "marketplaces": "none",
        }},
    )
    assert approved.status_code == 200, approved.text
    assert _tool_names(client, app_bearer) == READ_TOOLS | FEEDBACK_TOOLS
    inventory, is_error = _call_tool(client, "search_inventory", {}, extra_headers=app_bearer)
    assert not is_error
    assert any(item["title"] == "Private Oak Chair" for item in inventory["items"])
    analytics, is_error = _call_tool(client, "get_sales_analytics", {"range": "30d"}, extra_headers=app_bearer)
    assert not is_error
    assert "sales" in analytics


def test_existing_mcp_tokens_keep_full_access_after_migration(engine_at_revision):
    from alembic import command

    from test_seller_ownership import migration_config

    engine = engine_at_revision("3f6a9d2c7b14")
    owner = str(uuid.uuid4())
    with engine.begin() as db:
        db.execute(sa.text("""
            INSERT INTO mcp_access_tokens (id, user_id, name, token_prefix, token_hash, created_at)
            VALUES ('old-token', :owner, 'Old Claude', 'arm_old', :hash, :now)
        """), {"owner": owner, "hash": "a" * 64, "now": datetime.now(UTC)})
    command.upgrade(migration_config(engine), "5c2e8f1a9d37")
    with engine.connect() as db:
        stored = db.execute(sa.select(McpAccessToken.__table__.c.permissions)).scalar_one()
        default = db.execute(sa.text("""
            SELECT column_default FROM information_schema.columns
            WHERE table_name = 'mcp_access_tokens' AND column_name = 'permissions'
        """)).scalar() if engine.dialect.name == "postgresql" else None
    assert stored == {"listings": "write", "analytics": "read", "attention": "read"}
    assert default is None


def _seed_failed_job(db, conv_id: str, title: str, **owner) -> str:
    conv = Conversation(id=conv_id, title=title, status="draft", **owner)
    db.add(conv)
    db.flush()
    job = Job(
        conversation_id=conv_id, approved_revision_id="rev-1", listing_snapshot={"title": title},
        status="failed", last_error="A delist did not finish.", **owner,
    )
    db.add(job)
    db.flush()
    return f"failed-job:{conv_id}:{job.id}"


def _attention_keys(client: TestClient, extra_headers: dict) -> set[str]:
    summary, is_error = _call_tool(client, "get_needs_attention", {}, extra_headers=extra_headers)
    assert not is_error, summary
    return {item["key"] for item in summary["needs_attention"]}


def test_mcp_token_with_needs_attention_write_dismisses_and_restores_alerts():
    client = TestClient(app)
    with SessionLocal() as db:
        key = _seed_failed_job(db, "conv-stale-delist", "Polo Quarter-Zip")
        db.commit()
    created = client.post("/api/settings/mcp-tokens", json={"name": "Triage"}).json()
    bearer = {"Authorization": f"Bearer {created['token']}"}

    # Read access sees the alert but cannot dismiss it.
    assert key in _attention_keys(client, bearer)
    assert ATTENTION_WRITE_TOOLS.isdisjoint(_tool_names(client, bearer))
    refused, is_error = _call_tool(client, "manage_attention_items", {"action": "dismiss", "item_keys": [key]}, extra_headers=bearer)
    assert is_error and "Needs Attention to Read and write" in refused["error"]
    assert key in _attention_keys(client, bearer)

    client.patch(f"/api/settings/mcp-tokens/{created['id']}", json={"permissions": {"attention": "write"}})
    result, is_error = _call_tool(
        client, "manage_attention_items", {"action": "dismiss", "item_keys": [key, "failed-job:gone:gone"]}, extra_headers=bearer,
    )
    assert not is_error, result
    assert [row["item_key"] for row in result["dismissed"]] == [key]
    assert result["dismissed"][0]["reappears_in_days"] == 7
    assert result["not_found"] == ["failed-job:gone:gone"]
    assert key not in _attention_keys(client, bearer)
    # The app's own Home view hides it too.
    home = client.get("/api/home?timezone=UTC")
    assert home.status_code == 200, home.text
    assert key not in {item["key"] for item in home.json()["needs_attention"]}

    restored, is_error = _call_tool(
        client, "manage_attention_items", {"action": "restore", "item_keys": [key, "never-dismissed"]}, extra_headers=bearer,
    )
    assert not is_error, restored
    assert restored == {"restored": [key], "not_hidden": ["never-dismissed"]}
    assert key in _attention_keys(client, bearer)

    _, is_error = _call_tool(client, "manage_attention_items", {"action": "dismiss", "item_keys": []}, extra_headers=bearer)
    assert is_error
    _, is_error = _call_tool(
        client, "manage_attention_items", {"action": "dismiss", "item_keys": ["k"] * 101}, extra_headers=bearer,
    )
    assert is_error


def test_hosted_mcp_dismissal_belongs_to_the_tokens_seller(cloud, signing_keys):  # noqa: F811
    from anteroom.models.home import AttentionDismissal

    client, engine = cloud
    alice = headers(signing_keys, USER_ID)
    bob = headers(signing_keys, BOB)
    with Session(engine) as db:
        alice_key = _seed_failed_job(db, "alice-stale", "Alice Tee", user_id=USER_ID)
        bob_key = _seed_failed_job(db, "bob-stale", "Bob Tee", user_id=BOB)
        db.commit()
    created = client.post(
        "/api/settings/mcp-tokens", headers=alice, json={"name": "Alice triage", "permissions": {"attention": "write"}},
    ).json()
    bearer = {"Authorization": f"Bearer {created['token']}"}

    result, is_error = _call_tool(
        client, "manage_attention_items", {"action": "dismiss", "item_keys": [alice_key, bob_key]}, extra_headers=bearer,
    )
    assert not is_error, result
    assert [row["item_key"] for row in result["dismissed"]] == [alice_key]
    assert result["not_found"] == [bob_key]
    with Session(engine) as db:
        rows = db.execute(select(AttentionDismissal.user_id, AttentionDismissal.item_key)).all()
    assert [(row.user_id, row.item_key) for row in rows] == [(USER_ID, alice_key)]
    bob_token = client.post(
        "/api/settings/mcp-tokens", headers=bob, json={"name": "Bob", "permissions": {"attention": "read"}},
    ).json()
    assert bob_key in _attention_keys(client, {"Authorization": f"Bearer {bob_token['token']}"})

def test_mcp_l8_batch_cap_auth_rate_limit_and_timeout(monkeypatch):
    from anteroom.routes import mcp as mcp_route
    from anteroom.services import mcp_http, mcp_tokens

    client = TestClient(app)

    # L8: JSON-RPC batch over MAX_RPC_BATCH_SIZE returns 400.
    too_many = [{"jsonrpc": "2.0", "id": i, "method": "ping"} for i in range(mcp_http.MAX_RPC_BATCH_SIZE + 1)]
    batch_resp = client.post("/api/mcp", json=too_many)
    assert batch_resp.status_code == 400
    assert "batch" in batch_resp.json()["error"]["message"].lower()

    # L8: RPC timeout returns 504. Keep the short deadline inside this block so
    # later auth checks are not 504'd under a loaded Postgres worker.
    async def stall(_fn):
        import asyncio
        await asyncio.sleep(1.0)
        return ({}, 200, {})

    with monkeypatch.context() as mp:
        mp.setattr(mcp_route, "_MCP_RPC_TIMEOUT_SECONDS", 0.05)
        mp.setattr(mcp_route, "in_worker_session", stall)
        timed_out = _rpc(client, "ping")
    assert timed_out.status_code == 504

    # L8: per-IP failed arm_ Bearer auth attempts rate-limit at 429 with Retry-After,
    # and desktop requests cannot bypass the limiter by rotating Fly-Client-IP.
    mcp_tokens.clear_auth_failures()
    try:
        for idx in range(mcp_tokens.AUTH_FAIL_MAX):
            resp = _rpc(
                client,
                "ping",
                extra_headers={
                    "Authorization": "Bearer arm_wrong_token",
                    "Fly-Client-IP": f"203.0.113.{idx + 1}",
                },
            )
            assert resp.status_code == 401
        throttled = _rpc(
            client,
            "ping",
            extra_headers={
                "Authorization": "Bearer arm_wrong_token",
                "Fly-Client-IP": "203.0.113.250",
            },
        )
        assert throttled.status_code == 429
        assert throttled.headers.get("Retry-After") == "60"
    finally:
        mcp_tokens.clear_auth_failures()


def test_mcp_m7_hosted_photo_delete_runs_after_db_session_closes(monkeypatch):
    from anteroom.routes import mcp as mcp_route
    from anteroom.services import mcp_http

    events: list[str] = []

    async def fake_in_worker(fn):
        events.append("session_enter")
        try:
            return fn(object())
        finally:
            events.append("session_exit")

    def fake_run_call(_db, _payload, *, deferred_deletes, **_kwargs):
        deferred_deletes.append("user/conv/photo1.jpg")
        return {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}, 200, {}

    def fake_delete(keys, *, bearer_token=None, deadline_seconds=15.0, server_key=False):
        events.append(f"storage_delete:{','.join(keys)}:{deadline_seconds}")

    monkeypatch.setattr(mcp_route, "in_worker_session", fake_in_worker)
    monkeypatch.setattr(mcp_route, "_run_mcp_call", fake_run_call)
    monkeypatch.setattr(mcp_http, "delete_hosted_storage_keys", fake_delete)

    client = TestClient(app)
    resp = _rpc(client, "ping")
    assert resp.status_code == 200
    assert events == [
        "session_enter",
        "session_exit",
        f"storage_delete:user/conv/photo1.jpg:{mcp_route._MCP_STORAGE_CLEANUP_TIMEOUT_SECONDS}",
    ]


def test_mcp_deferred_storage_cleanup_failure_logs_warning_without_secrets(monkeypatch, caplog):
    import logging

    from anteroom.routes import mcp as mcp_route

    async def fake_in_worker(fn):
        return fn(object())

    def fake_run_call(_db, _payload, *, deferred_deletes, **_kwargs):
        deferred_deletes.extend(["seller-secret-uid/conv-9/photo1.jpg", "seller-secret-uid/conv-9/photo2.jpg"])
        return {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}, 200, {}

    def failing_delete(keys, **_kwargs):
        raise RuntimeError("secret-storage-token-arm_should_not_leak")

    monkeypatch.setattr(mcp_route, "in_worker_session", fake_in_worker)
    monkeypatch.setattr(mcp_route, "_run_mcp_call", fake_run_call)
    monkeypatch.setattr(mcp_http, "delete_hosted_storage_keys", failing_delete)

    client = TestClient(app)
    with caplog.at_level(logging.WARNING, logger="anteroom.routes.mcp"):
        resp = _rpc(client, "ping", extra_headers={"Authorization": "Bearer arm_secret_token_never_log_me"})

    assert resp.status_code == 200
    warnings = [r for r in caplog.records if r.name == "anteroom.routes.mcp" and r.levelname == "WARNING"]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert "RuntimeError" in msg
    assert "2" in msg
    assert "secret-storage-token" not in msg
    assert "seller-secret-uid" not in msg
    assert "photo1.jpg" not in msg
    assert "arm_secret_token_never_log_me" not in msg


def test_batch_does_not_dispatch_later_items_after_deadline(monkeypatch):
    from anteroom.services import mcp_http

    calls = []

    def handle(_db, item, **_kwargs):
        calls.append(item)
        return None, None

    monkeypatch.setattr(mcp_http, "_handle_single", handle)
    with pytest.raises(TimeoutError):
        mcp_http.handle_rpc_payload(object(), [1, 2], expired=lambda: bool(calls))
    assert calls == [1]


@pytest.mark.parametrize("ending", ["timeout", "exception", "cancel"])
def test_mcp_deferred_delete_survives_abnormal_completion(monkeypatch, ending):
    import asyncio
    from types import SimpleNamespace

    from anteroom.routes import mcp as mcp_route
    from anteroom.services import mcp_http

    async def exercise():
        entered, release, deleted = asyncio.Event(), asyncio.Event(), asyncio.Event()
        events = []

        async def fake_worker(fn):
            try:
                outcome = fn(object())
                entered.set()
                await release.wait()
                if ending == "exception":
                    raise RuntimeError("later batch item failed")
                return outcome
            finally:
                events.append("session closed")

        def fake_call(_db, _payload, *, deferred_deletes, **_kwargs):
            deferred_deletes.append("seller/item/photo.jpg")
            return {}, 200, {}

        loop = asyncio.get_running_loop()

        def fake_delete(keys, **_kwargs):
            events.append(keys[0])
            loop.call_soon_threadsafe(deleted.set)

        async def fake_body(*_args, **_kwargs):
            return b'{"jsonrpc":"2.0","id":1,"method":"ping"}'

        monkeypatch.setattr(mcp_route, "in_worker_session", fake_worker)
        monkeypatch.setattr(mcp_route, "_run_mcp_call", fake_call)
        monkeypatch.setattr(mcp_route, "read_bounded_body", fake_body)
        monkeypatch.setattr(mcp_http, "delete_hosted_storage_keys", fake_delete)
        if ending == "timeout":
            monkeypatch.setattr(mcp_route, "_MCP_RPC_TIMEOUT_SECONDS", 0.01)
        request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace()),
                                  headers={"content-type": "application/json"}, client=None, base_url="http://127.0.0.1:4318/")
        call = asyncio.create_task(mcp_route.mcp_post(request))
        await asyncio.wait_for(entered.wait(), 2)
        if ending == "timeout":
            assert (await call).status_code == 504
            release.set()
        elif ending == "cancel":
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            release.set()
        else:
            release.set()
            with pytest.raises(RuntimeError, match="later batch item failed"):
                await call
        await asyncio.wait_for(deleted.wait(), 2)
        assert events == ["session closed", "seller/item/photo.jpg"]

    asyncio.run(exercise())


def test_supabase_sign_out_of_a_connected_app_has_a_deadline(monkeypatch):
    import asyncio
    import time as clock

    monkeypatch.setattr(mcp_oauth, "GRANT_REVOKE_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(mcp_oauth, "_delete_grant", lambda *_: clock.sleep(3) or True)

    async def timed():
        started = clock.monotonic()
        outcome = await mcp_oauth.end_supabase_grant("Bearer seller", "app")
        return outcome, clock.monotonic() - started

    outcome, waited = asyncio.run(timed())
    assert outcome is False
    assert waited < 2.9
    assert asyncio.run(mcp_oauth.end_supabase_grant(None, "app")) is False


def test_unapproved_connected_app_is_refused_and_stays_off_once_turned_off():
    with SessionLocal() as db:
        assert mcp_oauth.permissions_for(db, "app-1") is None
        assert db.query(McpOAuthConnection).filter_by(client_id="app-1").first() is None
        approved = mcp_oauth.approve(db, "app-1", client_name="ChatGPT", permissions={})
        assert approved["permissions"] == {
            "listings": "read", "analytics": "read", "attention": "read", "marketplaces": "none",
        }
        assert mcp_oauth.permissions_for(db, "app-1") == approved["permissions"]
        mcp_oauth.revoke(db, "app-1")
        assert mcp_oauth.permissions_for(db, "app-1") is None
        assert mcp_oauth.mark_signed_out(db, "app-1")["signed_out_at"] is not None
        pending = mcp_oauth.approve(db, "app-1", client_name="ChatGPT", permissions={"attention": "write"})
        assert pending["revoked_at"] is not None
        assert mcp_oauth.permissions_for(db, "app-1") is None
        approved = mcp_oauth.approve(db, "app-1", client_name="ChatGPT", permissions={"attention": "write"}, enable=True)
        assert approved["revoked_at"] is None and approved["signed_out_at"] is None
        assert mcp_oauth.permissions_for(db, "app-1")["attention"] == "write"
        with pytest.raises(mcp_oauth.McpConnectionError):
            mcp_oauth.approve(db, "app-1", client_name=None, permissions={"publishing": "write"})
        with pytest.raises(mcp_oauth.McpConnectionError):
            mcp_oauth.approve(db, "", client_name=None, permissions={})


def test_connected_app_calls_do_not_refresh_settings_on_every_device():
    from datetime import timedelta

    with SessionLocal() as db:
        mcp_oauth.approve(db, "app-2", client_name="Claude", permissions={})
        mcp_oauth.permissions_for(db, "app-2")
        first = db.query(McpOAuthConnection).filter_by(client_id="app-2").one().last_used_at
        mcp_oauth.permissions_for(db, "app-2")
        assert db.query(McpOAuthConnection).filter_by(client_id="app-2").one().last_used_at == first
        assert "quiet_changes" not in db.info
        row = db.query(McpOAuthConnection).filter_by(client_id="app-2").one()
        row.last_used_at = first - timedelta(minutes=5)
        db.commit()
        mcp_oauth.permissions_for(db, "app-2")
        assert db.query(McpOAuthConnection).filter_by(client_id="app-2").one().last_used_at > first - timedelta(minutes=5)


def test_connected_app_photo_cleanup_uses_the_server_key(monkeypatch):
    """Storage refuses a connected app's token, so its deletions run on the server key."""
    from anteroom.services import hosted_photos, hosted_storage

    calls = []
    monkeypatch.setattr(hosted_storage, "photo_call", lambda method, key, **_: calls.append(("server", key)))
    monkeypatch.setattr(hosted_photos, "storage_call", lambda method, key, token, **_: calls.append(("seller", key)))
    mcp_http.delete_hosted_storage_keys(["u/a.jpg"], bearer_token="eyJ.app.token", server_key=True)
    mcp_http.delete_hosted_storage_keys(["u/b.jpg"], bearer_token="eyJ.seller.token")
    assert calls == [("server", "u/a.jpg"), ("seller", "u/b.jpg")]


def test_search_inventory_live_marketplaces_leave_out_delisted_and_sold_ones():
    """Imported marketplaces Anteroom delisted, marked not listed or sold on are not live (#1825)."""
    client = TestClient(app)
    notes = {
        "vendooMarketplaces": ["depop", "ebay", "etsy", "mercari", "poshmark"],
        "vendooListingUrls": {"ebay": "https://www.ebay.com/itm/111", "mercari": "https://www.mercari.com/us/item/m222/"},
        "marketplaceDelists": {"ebay": {"state": "deleted", "listing_id": "111", "url": "https://www.ebay.com/itm/111"}},
        "marketplaceMarks": {"mercari": {"state": "not_listed", "listing_id": "m222",
                                         "url": "https://www.mercari.com/us/item/m222/"}},
        "vendooDates": {"soldByMarketplace": {"poshmark": "2026-11-01T00:00:00Z"}},
    }
    with SessionLocal() as db:
        db.add(Conversation(id="conv-imported", title="Baroque Blouse", status="sold", notes=json.dumps(notes)))
        db.commit()

    inv, err = _call_tool(client, "search_inventory", {"query": "Baroque"})
    assert not err
    item = inv["items"][0]
    assert item["live_marketplaces"] == ["depop", "etsy"]
    assert item["sold_marketplaces"] == ["poshmark"]

    delisted, err = _call_tool(client, "search_inventory", {"marketplace": "ebay"})
    assert not err and delisted["total"] == 0
    still_live, err = _call_tool(client, "search_inventory", {"marketplace": "etsy"})
    assert not err and still_live["total"] == 1


@pytest.mark.parametrize("quantity", [1, 2])
def test_search_inventory_uses_sales_ledger_for_sold_out_marketplaces(quantity):
    notes = {
        "vendooMarketplaces": ["ebay", "mercari"],
        "vendooListingUrls": {"mercari": "https://www.mercari.com/us/item/m222/"},
        "marketplaceDelists": {
            "mercari": {"state": "deleted", "listing_id": "m222", "url": "https://www.mercari.com/us/item/m222/"},
        },
    }
    with SessionLocal() as db:
        conv = Conversation(id="ledger-jacket", title="Wool Ledger Jacket", status="active", notes=json.dumps(notes))
        db.add(conv)
        db.flush()
        rev = ListingRevision(id="ledger-jacket-rev", conversation_id=conv.id,
                              listing_json={"title": conv.title, "quantity": quantity}, source="test")
        db.add(rev)
        db.flush()
        db.add(Listing(conversation_id=conv.id, current_revision_id=rev.id))
        db.add(MarketplaceListing(conversation_id=conv.id, marketplace="ebay", state="published", listing_id="123",
                                  listing_url="https://www.ebay.com/itm/123", revision_id=rev.id))
        db.add(MarketplaceSale(conversation_id=conv.id, marketplace="ebay", listing_id="123",
                               order_id="ledger-jacket-order", line_id="ledger-jacket-line", quantity=1))
        db.commit()

    inv, err = _call_tool(TestClient(app), "search_inventory", {"query": "Wool Ledger Jacket"})
    assert not err
    assert inv["items"][0]["live_marketplaces"] == ([] if quantity == 1 else ["ebay"])
    assert inv["items"][0]["sold_marketplaces"] == (["ebay"] if quantity == 1 else [])


def test_search_inventory_derives_effective_status_from_live_and_sold_marketplaces():
    """#2308: search_inventory derives active/sold/draft from live and sold records, not stale Conversation.status."""
    client = TestClient(app)
    with SessionLocal() as db:
        live_conv = Conversation(id="stale-draft-live", title="Stale Draft Live Tee", status="draft")
        sold_conv = Conversation(id="stale-active-sold", title="Stale Active Sold Jacket", status="active")
        db.add_all([live_conv, sold_conv])
        db.flush()
        db.add_all([
            MarketplaceListing(conversation_id=live_conv.id, marketplace="ebay", state="published",
                               listing_id="e-1", listing_url="https://www.ebay.com/itm/e-1"),
            MarketplaceListing(conversation_id=live_conv.id, marketplace="poshmark", state="published",
                               listing_id="p-1", listing_url="https://poshmark.com/listing/p-1"),
            MarketplaceListing(conversation_id=sold_conv.id, marketplace="ebay", state="published",
                               listing_id="e-2", listing_url="https://www.ebay.com/itm/e-2"),
            MarketplaceSale(conversation_id=sold_conv.id, marketplace="ebay", listing_id="e-2",
                            order_id="ord-stale-sold", line_id="line-stale-sold", quantity=1),
        ])
        db.commit()

    drafts, err = _call_tool(client, "search_inventory", {"status": "draft"})
    assert not err
    assert "stale-draft-live" not in {item["conversation_id"] for item in drafts["items"]}

    active, err = _call_tool(client, "search_inventory", {"status": "active"})
    assert not err
    active_by_id = {item["conversation_id"]: item for item in active["items"]}
    assert "stale-draft-live" in active_by_id
    assert active_by_id["stale-draft-live"]["status"] == "active"
    assert active_by_id["stale-draft-live"]["live_marketplaces"] == ["ebay", "poshmark"]
    assert "stale-active-sold" not in active_by_id

    sold, err = _call_tool(client, "search_inventory", {"status": "sold"})
    assert not err
    sold_by_id = {item["conversation_id"]: item for item in sold["items"]}
    assert "stale-active-sold" in sold_by_id
    assert sold_by_id["stale-active-sold"]["status"] == "sold"


def test_search_inventory_returns_readiness_and_excludes_publishing_when_unscheduled_only():
    """#2503: search_inventory returns ready_to_list + validation readiness and excludes publishing drafts."""
    from datetime import UTC, datetime, timedelta

    client = TestClient(app)
    future = datetime.now(UTC) + timedelta(hours=4)
    with SessionLocal() as db:
        for conv_id, title, ready, sched_status, sched_at, val_status, val_errors in [
            ("readiness-unsched", "Readiness Unscheduled Draft", True, None, None, "valid",
             [{"field": "tags", "message": "Optional", "severity": "warning"}]),
            ("readiness-sched", "Readiness Scheduled Draft", False, "scheduled", future, "error",
             [{"field": "price", "message": "Required", "severity": "error"}]),
            ("readiness-pub", "Readiness Publishing Draft", True, "publishing", future, "valid", []),
        ]:
            db.add(Conversation(id=conv_id, title=title, status="draft"))
            db.flush()
            rev = ListingRevision(id=f"{conv_id}-rev", conversation_id=conv_id,
                                  listing_json={"title": title}, source="test")
            db.add(rev)
            db.flush()
            db.add(Listing(
                conversation_id=conv_id,
                current_revision_id=rev.id,
                ready_to_list=ready,
                scheduled_status=sched_status,
                scheduled_publish_at=sched_at,
                validation_status=val_status,
                validation_errors=val_errors,
            ))
        db.commit()

    all_drafts, err = _call_tool(client, "search_inventory", {"status": "draft", "query": "Readiness"})
    assert not err
    by_id = {item["conversation_id"]: item for item in all_drafts["items"]}
    assert set(by_id) == {"readiness-unsched", "readiness-sched", "readiness-pub"}

    assert by_id["readiness-unsched"]["ready_to_list"] is True
    assert by_id["readiness-unsched"]["validation_status"] == "valid"
    assert by_id["readiness-unsched"]["validation_valid"] is True
    assert by_id["readiness-unsched"]["validation_error_count"] == 0
    assert by_id["readiness-unsched"]["scheduled_status"] is None

    assert by_id["readiness-sched"]["ready_to_list"] is False
    assert by_id["readiness-sched"]["validation_status"] == "error"
    assert by_id["readiness-sched"]["validation_valid"] is False
    assert by_id["readiness-sched"]["validation_error_count"] == 1
    assert by_id["readiness-sched"]["scheduled_status"] == "scheduled"
    assert by_id["readiness-sched"]["scheduled_publish_at"] is not None

    unsched, err = _call_tool(client, "search_inventory", {
        "status": "draft", "query": "Readiness", "unscheduled_only": True,
    })
    assert not err
    assert [item["conversation_id"] for item in unsched["items"]] == ["readiness-unsched"]


def test_an_mcp_write_that_finishes_after_the_timeout_is_not_saved(monkeypatch):
    import time

    from anteroom.routes import mcp as mcp_route
    from anteroom.services import listing_editor

    real_save = listing_editor.save_listing_edit

    def slow_save(*args, **kwargs):
        time.sleep(0.6)  # still working when the request gives up
        return real_save(*args, **kwargs)

    monkeypatch.setattr(mcp_route, "_MCP_RPC_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(listing_editor, "save_listing_edit", slow_save)
    with TestClient(app) as client:
        timed_out = _rpc(client, "tools/call", {"name": "create_draft_listing", "arguments": {"title": "Late draft"}})
        assert timed_out.status_code == 504
        assert "not saved" in timed_out.json()["error"]["message"]
        deadline = time.monotonic() + 5
        while mcp_route._active_calls and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not mcp_route._active_calls
    with SessionLocal() as db:
        assert db.query(Conversation).filter(Conversation.title == "Late draft").count() == 0


def _jpeg(width: int, height: int, color: str = "navy") -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), color).save(out, "JPEG")
    return out.getvalue()


def _call_tool_raw(client: TestClient, name: str, arguments: dict, extra_headers: dict | None = None) -> dict:
    resp = _rpc(client, "tools/call", {"name": name, "arguments": arguments}, extra_headers=extra_headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def _image_sides(item: dict) -> tuple[int, int]:
    import base64
    import io

    from PIL import Image

    assert item["type"] == "image" and item["mimeType"] == "image/jpeg"
    assert set(item) == {"type", "mimeType", "data"}
    with Image.open(io.BytesIO(base64.b64decode(item["data"]))) as image:
        assert image.format == "JPEG"
        return image.size


def test_desktop_mcp_returns_listing_photos_as_images_in_display_order():
    from anteroom.services.photo_store import photo_store

    client = TestClient(app)
    draft, error = _call_tool(client, "create_draft_listing", {"title": "Shirt to check"})
    assert not error, draft
    conv_id = draft["conversation_id"]
    store = photo_store()
    with SessionLocal() as db:
        for order, (photo_id, size) in enumerate([("front", (2400, 1800)), ("tag", (600, 750)), ("missing", None)]):
            key = store.new_key(conv_id, ".jpg")
            if size is not None:
                store.put(key, _jpeg(*size))
            db.add(Photo(
                id=f"{conv_id}-{photo_id}", conversation_id=conv_id, original_filename=f"{photo_id}.jpg",
                stored_filename=key, mime_type="image/jpeg", size_bytes=1, display_order=order,
            ))
        db.commit()
    revision = client.get(f"/api/conversations/{conv_id}/listing").json()

    result = _call_tool_raw(client, "get_listing_photos", {"conversation_id": conv_id, "max_side": 800})
    assert result["isError"] is False
    summary = json.loads(result["content"][0]["text"])
    assert [p["id"] for p in summary["photos"]] == [f"{conv_id}-front", f"{conv_id}-tag", f"{conv_id}-missing"]
    images = result["content"][1:]
    assert [_image_sides(images[0]), _image_sides(images[1])] == [(800, 600), (600, 750)]
    # A photo that cannot be read is named instead of failing the whole call.
    assert images[2] == {"type": "text", "text": f"Photo {conv_id}-missing could not be loaded."}
    assert summary["pushed_to_marketplaces"] is False

    only_tag = _call_tool_raw(client, "get_listing_photos", {"conversation_id": conv_id, "photo_ids": [f"{conv_id}-tag"]})
    assert [item["type"] for item in only_tag["content"]] == ["text", "image"]

    unknown, error = _call_tool(client, "get_listing_photos", {"conversation_id": conv_id, "photo_ids": ["nope"]})
    assert error and "nope" in unknown["error"]
    missing, error = _call_tool(client, "get_listing_photos", {"conversation_id": "no-such-listing"})
    assert error and "not found" in missing["error"].lower()
    # Reading photos never changes the listing.
    assert client.get(f"/api/conversations/{conv_id}/listing").json() == revision


def test_mcp_listing_photos_load_after_db_session_closes(monkeypatch):
    from anteroom.routes import mcp as mcp_route

    events: list[str] = []

    async def fake_in_worker(fn):
        events.append("session_enter")
        try:
            return fn(object())
        finally:
            events.append("session_exit")

    def fake_run_call(_db, _payload, **_kwargs):
        content = [{"type": "text", "text": "{}"}, mcp_http._photo_placeholder("p1", "user/conv/key.jpg", 512)]
        return {"jsonrpc": "2.0", "id": 1, "result": {"content": content, "isError": False}}, 200, {}

    def fake_read(key, *, timeout):
        events.append(f"read:{key}")
        assert 0 < timeout <= mcp_route._MCP_RPC_TIMEOUT_SECONDS
        return _jpeg(1000, 500)

    monkeypatch.setattr(mcp_route, "in_worker_session", fake_in_worker)
    monkeypatch.setattr(mcp_route, "_run_mcp_call", fake_run_call)
    monkeypatch.setattr(mcp_http, "read_photo", fake_read)

    resp = _rpc(TestClient(app), "ping")
    assert resp.status_code == 200
    assert events == ["session_enter", "session_exit", "read:user/conv/key.jpg"]
    assert _image_sides(resp.json()["result"]["content"][1]) == (512, 256)


def test_mcp_listing_photos_apply_exif_orientation(monkeypatch):
    import io

    from PIL import Image

    # Stored 1000x500 with EXIF "rotate 90", as a phone camera saves a portrait shot.
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    Image.new("RGB", (1000, 500), "white").save(buf, "JPEG", exif=exif)
    monkeypatch.setattr(mcp_http, "read_photo", lambda _key, *, timeout: buf.getvalue())

    content = [mcp_http._photo_placeholder("p1", "conv/key.jpg", 400)]
    mcp_http.load_pending_photos([(content, 0)], deadline=float("inf"))
    assert _image_sides(content[0]) == (200, 400)


def test_mcp_listing_photos_load_concurrently_and_preserve_order(monkeypatch):
    import threading
    import time

    active = 0
    peak = 0
    lock = threading.Lock()
    widths = {"k1": 200, "k2": 300, "k3": 400, "k4": 500}

    def fake_read(key, *, timeout):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.12)
            if key == "k3":
                raise RuntimeError("storage error")
            return _jpeg(widths[key], 100)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(mcp_http, "read_photo", fake_read)

    content = [
        mcp_http._photo_placeholder("p1", "k1", 600),
        mcp_http._photo_placeholder("p2", "k2", 600),
        mcp_http._photo_placeholder("p3", "k3", 600),
        mcp_http._photo_placeholder("p4", "k4", 600),
    ]
    pending = [(content, i) for i in range(len(content))]
    started = time.monotonic()
    mcp_http.load_pending_photos(pending, deadline=started + 5.0)
    elapsed = time.monotonic() - started

    assert peak >= 2, f"expected concurrent photo fetches, got peak={peak}"
    assert elapsed < 0.45, f"expected parallel fetch < 0.45s, took {elapsed:.2f}s"
    assert _image_sides(content[0]) == (200, 100)
    assert _image_sides(content[1]) == (300, 100)
    assert content[2] == {"type": "text", "text": "Photo p3 could not be loaded."}
    assert _image_sides(content[3]) == (500, 100)


def test_hosted_mcp_listing_photos_are_seller_scoped(cloud, signing_keys, monkeypatch):  # noqa: F811
    import httpx

    from anteroom.services import hosted_photos

    client, engine = cloud
    tokens = {}
    for seller in (USER_ID, BOB):
        made = client.post(
            "/api/settings/mcp-tokens", headers=headers(signing_keys, seller),
            json={"name": "Photo check", "permissions": {"listings": "read"}},
        )
        assert made.status_code == 201, made.text
        tokens[seller] = {"Authorization": f"Bearer {made.json()['token']}"}
    conv_id = f"photos-{uuid.uuid4().hex[:8]}"
    present, gone = (f"{USER_ID}/{conv_id}/{char * 32}.jpg" for char in ("a", "b"))
    with Session(engine) as db:
        db.add(Conversation(id=conv_id, user_id=USER_ID, status="draft", title="Hosted shirt"))
        for order, key in enumerate((present, gone)):
            db.add(Photo(
                id=f"{conv_id}-{order}", user_id=USER_ID, conversation_id=conv_id, original_filename="p.jpg",
                stored_filename=key, mime_type="image/jpeg", size_bytes=1, display_order=order,
            ))
        db.commit()

    requested: list[str] = []

    def storage(method, url, **kwargs):
        assert method == "GET" and kwargs["timeout"] > 0
        requested.append(url.rsplit("/anteroom-photos/", 1)[1])
        return httpx.Response(200, content=_jpeg(1600, 1600)) if url.endswith(present) else httpx.Response(404)

    monkeypatch.setenv("SUPABASE_URL", "https://storage.example.test")
    monkeypatch.setenv("SUPABASE_SERVER_SECRET_KEY", "fixture-only")
    monkeypatch.setattr(hosted_photos._storage, "request", storage)

    result = _call_tool_raw(client, "get_listing_photos", {"conversation_id": conv_id}, extra_headers=tokens[USER_ID])
    assert result["isError"] is False, result
    assert requested == [present, gone]
    assert _image_sides(result["content"][1]) == (1024, 1024)
    assert result["content"][2] == {"type": "text", "text": f"Photo {conv_id}-1 could not be loaded."}

    requested.clear()
    bob, error = _call_tool(client, "get_listing_photos", {"conversation_id": conv_id}, extra_headers=tokens[BOB])
    assert error and "not found" in bob["error"].lower()
    assert requested == []


def test_mcp_resolve_hides_an_alert_until_it_changes_and_restore_brings_it_back():
    client = TestClient(app)
    with SessionLocal() as db:
        key = _seed_failed_job(db, "conv-resolve-mcp", "Linen Shirt")
        db.commit()
    created = client.post(
        "/api/settings/mcp-tokens", json={"name": "Resolver", "permissions": {"attention": "write"}},
    ).json()
    bearer = {"Authorization": f"Bearer {created['token']}"}

    result, is_error = _call_tool(
        client, "manage_attention_items", {"action": "resolve", "item_keys": [key, "failed-job:gone:gone"]}, extra_headers=bearer,
    )
    assert not is_error, result
    assert [row["item_key"] for row in result["resolved"]] == [key]
    assert result["not_found"] == ["failed-job:gone:gone"]
    assert key not in _attention_keys(client, bearer)
    summary, _ = _call_tool(client, "get_needs_attention", {}, extra_headers=bearer)
    assert [item["key"] for item in summary["resolved"]] == [key]

    restored, is_error = _call_tool(client, "manage_attention_items", {"action": "restore", "item_keys": [key]}, extra_headers=bearer)
    assert not is_error, restored
    assert restored == {"restored": [key], "not_hidden": []}
    assert key in _attention_keys(client, bearer)


def test_mcp_category_edit_sticks_on_a_listing_with_saved_marketplace_forms():
    """An agent's category change is the one saved, not the previous revision's (#2076)."""
    client = TestClient(app)
    with SessionLocal() as db:
        db.add(Conversation(id="conv-forms", title="Graphic Tee", status="draft"))
        db.flush()
        db.add(ListingRevision(id="rev-forms-1", conversation_id="conv-forms", source="test", listing_json={
            "title": "Graphic Tee", "price": 20.0,
            "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
            "direct_category_ids": {"ebay": "53159", "etsy": "11119"},
            "_native_forms": {},
        }))
        db.flush()
        db.add(Listing(conversation_id="conv-forms", current_revision_id="rev-forms-1"))
        db.commit()

    edited, err = _call_tool(client, "edit_listing", {
        "conversation_id": "conv-forms",
        "fields": {"direct_category_ids": {"ebay": "53159", "etsy": "559"}},
    })
    assert not err, edited
    assert edited["listing"]["direct_category_ids"]["etsy"] == "559"
    stored, err = _call_tool(client, "get_listing", {"conversation_id": "conv-forms"})
    assert not err
    assert stored["listing"]["direct_category_ids"]["etsy"] == "559"
    assert stored["listing"]["direct_category_ids"]["ebay"] == "53159"


def test_mcp_category_change_clears_the_old_category_answers():
    """Answers saved for the old category do not carry into an agent's new one."""
    from anteroom.services import native_contract

    listing = {
        "title": "Graphic Tee", "price": 20.0,
        "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts & T-Shirts",
        "direct_category_ids": {"ebay": "15687"}, "ebay_specifics": {"style": "Graphic Tee"},
    }
    form = {"marketplace": "ebay", "native": True, "known": True, "category_id": "15687", "fields": [
        {"path": "ebay_specifics.style", "label": "Style", "category_specific": True,
         "options": ["Graphic Tee"], "option_values": {"Graphic Tee": "Graphic Tee"}},
    ]}
    listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
    client = TestClient(app)
    with SessionLocal() as db:
        db.add(Conversation(id="conv-cat-change", title="Graphic Tee", status="draft"))
        db.flush()
        db.add(ListingRevision(id="rev-cat-change-1", conversation_id="conv-cat-change", source="test",
                               listing_json=listing))
        db.flush()
        db.add(Listing(conversation_id="conv-cat-change", current_revision_id="rev-cat-change-1"))
        db.commit()

    edited, err = _call_tool(client, "edit_listing", {
        "conversation_id": "conv-cat-change",
        "fields": {"direct_category_ids": {"ebay": "53159"}},
    })
    assert not err, edited
    stored, err = _call_tool(client, "get_listing", {"conversation_id": "conv-cat-change"})
    assert not err
    assert stored["listing"]["direct_category_ids"]["ebay"] == "53159"
    assert not (stored["listing"].get("ebay_specifics") or {}).get("style")


def test_mcp_create_draft_optional_title_and_edit_listing_unlock_fields():
    """Drafts can be created without a title, and edit_listing can release seller-field locks (#2388)."""
    from anteroom.services import native_contract

    client = TestClient(app)

    # 1) Create draft without title (omitted or blank): no title lock, no placeholder.
    bare, err = _call_tool(client, "create_draft_listing", {})
    assert not err, bare
    bare_id = bare["conversation_id"]
    assert "title" not in (bare["listing"].get("seller_fields") or [])
    with SessionLocal() as db:
        assert db.get(Conversation, bare_id).title is None

    blank, err = _call_tool(client, "create_draft_listing", {"title": "   ", "sku": "BIN-9"})
    assert not err, blank
    blank_id = blank["conversation_id"]
    assert blank["listing"].get("seller_fields") == ["sku"]
    with SessionLocal() as db:
        assert db.get(Conversation, blank_id).title is None

    # Editing an unrelated field on an untitled draft must not invent or lock a title.
    edited_bare, err = _call_tool(client, "edit_listing", {
        "conversation_id": bare_id,
        "fields": {"sku": "A10-1"},
    })
    assert not err, edited_bare
    assert edited_bare["listing"].get("seller_fields") == ["sku"]
    assert not edited_bare["listing"].get("title")

    # 2) Unlock a single locked field via unlock_fields (without needing fields).
    locked, err = _call_tool(client, "create_draft_listing", {"title": "Vintage Denim Tee", "price": 25.0})
    assert not err, locked
    conv_id = locked["conversation_id"]
    assert set(locked["listing"].get("seller_fields") or []) == {"title", "price"}

    # 2b) A folder/bin placeholder title names the draft only and is not locked.
    placeholder, err = _call_tool(client, "create_draft_listing", {"title": "A10-1", "sku": "A10-1"})
    assert not err, placeholder
    placeholder_id = placeholder["conversation_id"]
    assert placeholder["listing"].get("title") == "A10-1"
    assert "title" not in (placeholder["listing"].get("seller_fields") or [])
    with SessionLocal() as db:
        assert db.get(Conversation, placeholder_id).title == "A10-1"

    unlocked, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "unlock_fields": ["title"],
    })
    assert not err, unlocked
    assert unlocked["listing"].get("seller_fields") == ["price"]

    # 3) Clearing seller_fields via fields={"seller_fields": []} also releases locks (even with _native_forms).
    with SessionLocal() as db:
        from anteroom.repositories.queries import ListingRepo

        repo = ListingRepo(db)
        cur = repo.get_current(conv_id)
        rev = repo.get_revision(cur.current_revision_id)
        with_forms = dict(rev.listing_json)
        with_forms["seller_fields"] = ["title", "price"]
        with_forms[native_contract.KEY] = {"ebay": {"marketplace": "ebay", "native": True, "known": True, "fields": []}}
        rev.listing_json = with_forms
        db.commit()

    cleared, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "fields": {"seller_fields": []},
    })
    assert not err, cleared
    assert not (cleared["listing"].get("seller_fields") or [])

    # 4) Validation errors on bad inputs.
    bad_empty, err = _call_tool(client, "edit_listing", {"conversation_id": conv_id})
    assert err and "fields" in bad_empty["error"].lower()

    bad_unlock, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id, "unlock_fields": [],
    })
    assert err

    bad_title, err = _call_tool(client, "create_draft_listing", {"title": 123})
    assert err and "title" in bad_title["error"].lower()


def test_mcp_edit_still_validates_native_form_options_and_unlock_clears_notes_and_nested_corrections():
    """Review regressions for #2388: constrain_generated stays active on MCP saves, unlocking clears
    Item Details overrides (askingPrice/categoryOverride), and nested unlocked fields are pruned
    from parent-object ListingCorrection rows."""
    from anteroom.models.listing_evidence import ListingCorrection
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services import native_contract
    from anteroom.services.vendoo_import import parse_notes

    client = TestClient(app)
    created, err = _call_tool(client, "create_draft_listing", {
        "title": "A10-9",
        "price": 45.0,
        "category_path": "Men > Shirts",
        "ebay_specifics": {"title": "A10-9", "style": "Basic"},
    })
    assert not err, created
    conv_id = created["conversation_id"]

    # Confirm Item Details mirrored askingPrice and categoryOverride on create.
    with SessionLocal() as db:
        notes = parse_notes(db.get(Conversation, conv_id).notes)
        assert notes.get("askingPrice") == "45.00"
        assert notes.get("categoryOverride") == "Men > Shirts"

    # Attach a captured eBay form with a constrained Style dropdown and Title field.
    with SessionLocal() as db:
        repo = ListingRepo(db)
        cur = repo.get_current(conv_id)
        rev = repo.get_revision(cur.current_revision_id)
        with_forms = dict(rev.listing_json)
        with_forms[native_contract.KEY] = {
            "ebay": {
                "marketplace": "ebay",
                "native": True,
                "known": True,
                "fields": [
                    {"path": "ebay_specifics.title", "type": "text", "required": True},
                    {
                        "path": "ebay_specifics.style",
                        "type": "select",
                        "selection_only": True,
                        "required": False,
                        "options": ["Basic", "Pullover"],
                    },
                ],
            }
        }
        rev.listing_json = with_forms
        db.commit()

    # 1) Invalid dropdown choice written via MCP must still be dropped by constrain_generated
    #    both when previously unlocked and when newly written without unlock_fields.
    bogus_edit, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "fields": {"ebay_specifics": {"style": "Bogus"}},
        "unlock_fields": ["ebay_specifics.style"],
    })
    assert not err, bogus_edit
    assert (bogus_edit["listing"].get("ebay_specifics") or {}).get("style") != "Bogus"
    assert "ebay_specifics.style" not in (bogus_edit["listing"].get("seller_fields") or [])

    bogus_again, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "fields": {"ebay_specifics": {"style": "Bogus"}},
    })
    assert not err, bogus_again
    assert (bogus_again["listing"].get("ebay_specifics") or {}).get("style") != "Bogus"
    assert "ebay_specifics.style" not in (bogus_again["listing"].get("seller_fields") or [])

    # 2) Unlocking price, category_path, and ebay_specifics.title clears note overrides
    #    and prunes ebay_specifics.title from parent-object ListingCorrection rows.
    unlocked, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "fields": {"ebay_specifics": {"title": ""}},
        "unlock_fields": ["price", "category_path", "ebay_specifics.title"],
    })
    assert not err, unlocked
    assert (unlocked["listing"].get("ebay_specifics") or {}).get("title") in (None, "")
    assert "price" not in (unlocked["listing"].get("seller_fields") or [])
    assert "category_path" not in (unlocked["listing"].get("seller_fields") or [])
    assert "ebay_specifics.title" not in (unlocked["listing"].get("seller_fields") or [])

    with SessionLocal() as db:
        notes = parse_notes(db.get(Conversation, conv_id).notes)
        assert not notes.get("askingPrice")
        assert not notes.get("categoryOverride")

        rows = db.query(ListingCorrection).filter_by(conversation_id=conv_id).all()
        for row in rows:
            changes = row.changes or {}
            assert "ebay_specifics.title" not in changes
            if "ebay_specifics" in changes:
                after = changes["ebay_specifics"].get("after")
                assert not isinstance(after, dict) or "title" not in after
                assert isinstance(after, dict) and after.get("style") == "Basic"


def test_mcp_edit_updates_already_locked_marketplace_fields():
    """MCP edit_listing persists updates to fields already locked in seller_fields (#2855)."""
    from anteroom.repositories.queries import ListingRepo
    from anteroom.services import native_contract

    client = TestClient(app)
    created, err = _call_tool(client, "create_draft_listing", {
        "title": "Vintage Jacket",
        "price": 60.0,
        "ebay_specifics": {"style": "Basic"},
    })
    assert not err, created
    conv_id = created["conversation_id"]

    with SessionLocal() as db:
        repo = ListingRepo(db)
        cur = repo.get_current(conv_id)
        rev = repo.get_revision(cur.current_revision_id)
        with_forms = dict(rev.listing_json)
        with_forms[native_contract.KEY] = {
            "ebay": {
                "marketplace": "ebay",
                "native": True,
                "known": True,
                "fields": [
                    {"path": "ebay_specifics.description", "type": "text", "required": False},
                    {
                        "path": "ebay_specifics.style",
                        "type": "select",
                        "selection_only": True,
                        "required": False,
                        "options": ["Basic", "Pullover"],
                    },
                ],
            },
            "mercari": {
                "marketplace": "mercari",
                "native": True,
                "known": True,
                "fields": [
                    {
                        "path": "mercari_specifics.nativeSizeId",
                        "type": "select",
                        "selection_only": True,
                        "required": False,
                        "options": ["M", "L"],
                        "option_values": {"M": "size-m", "L": "size-l"},
                    },
                ],
            },
        }
        rev.listing_json = with_forms
        db.commit()

    # First MCP edit sets and locks both marketplace fields.
    first, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "fields": {
            "ebay_specifics": {"description": "First eBay description"},
            "mercari_specifics": {"nativeSizeId": "size-m"},
        },
    })
    assert not err, first
    assert (first["listing"].get("ebay_specifics") or {}).get("description") == "First eBay description"
    assert (first["listing"].get("mercari_specifics") or {}).get("nativeSizeId") == "size-m"
    assert "ebay_specifics.description" in (first["listing"].get("seller_fields") or [])
    assert "mercari_specifics.nativeSizeId" in (first["listing"].get("seller_fields") or [])
    assert "ebay_specifics.style" in (first["listing"].get("seller_fields") or [])

    # Second MCP edit updates those already-locked fields; new values must persist and stay locked,
    # while untouched locked fields stay preserved.
    second, err = _call_tool(client, "edit_listing", {
        "conversation_id": conv_id,
        "fields": {
            "ebay_specifics": {"description": "Second eBay description"},
            "mercari_specifics": {"nativeSizeId": "size-l"},
        },
    })
    assert not err, second
    assert (second["listing"].get("ebay_specifics") or {}).get("description") == "Second eBay description"
    assert (second["listing"].get("mercari_specifics") or {}).get("nativeSizeId") == "size-l"
    assert (second["listing"].get("ebay_specifics") or {}).get("style") == "Basic"
    seller_fields = set(second["listing"].get("seller_fields") or [])
    assert {"ebay_specifics.description", "mercari_specifics.nativeSizeId", "ebay_specifics.style"} <= seller_fields


def test_mcp_rate_limits_general_and_tool_sublimits_and_seller_isolation(monkeypatch):
    """Exceeding general or expensive-tool rate limits returns 429 + Retry-After + no-store per seller."""
    from fastapi import FastAPI
    from anteroom.routes import mcp as mcp_route
    from anteroom.services.mcp_limits import McpRateLimiter
    from anteroom.services.seller_sessions import SellerIdentity

    now = [100.0]
    limiter = McpRateLimiter(
        rpc_burst=4,
        rpc_per_second=1.0,
        max_in_flight=2,
        tool_group_limits={"draft_create": (2, 0.5), "photos": (2, 0.5)},
        clock=lambda: now[0],
    )

    test_app = FastAPI()
    test_app.state.session_verifier = object()
    test_app.state.mcp_limiter = limiter

    @test_app.middleware("http")
    async def bind_seller(request, call_next):
        uid = request.headers.get("x-test-seller")
        if uid:
            request.state.seller = SellerIdentity(user_id=uid)
        return await call_next(request)

    test_app.include_router(mcp_route.router)
    client = TestClient(test_app)

    alice_h = {"x-test-seller": "seller-alice"}
    bob_h = {"x-test-seller": "seller-bob"}

    # Alice hits her 2-burst draft_create sub-limit; 3rd create_draft_listing returns 429.
    for i in range(2):
        r = _rpc(client, "tools/call", {"name": "create_draft_listing", "arguments": {"title": f"Item {i}"}}, extra_headers=alice_h)
        assert r.status_code == 200, r.text
    throttled_tool = _rpc(client, "tools/call", {"name": "create_draft_listing", "arguments": {"title": "Item 2"}}, extra_headers=alice_h)
    assert throttled_tool.status_code == 429
    assert int(throttled_tool.headers["retry-after"]) >= 1
    assert throttled_tool.headers.get("cache-control") == "no-store"

    # Bob is completely unaffected by Alice's throttling.
    bob_ok = _rpc(client, "tools/call", {"name": "create_draft_listing", "arguments": {"title": "Bob item"}}, extra_headers=bob_h)
    assert bob_ok.status_code == 200, bob_ok.text

    # Rejected create_draft_listing did NOT burn a general token (atomic check-then-deduct),
    # so Alice still has 2 general tokens left (used 2 of 4); a 2-item batch consumes both,
    # and the next ping hits the general 429 limit.
    batch_ok = client.post(
        "/api/mcp",
        json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"}],
        headers=alice_h,
    )
    assert batch_ok.status_code == 200
    throttled_rpc = _rpc(client, "ping", extra_headers=alice_h)
    assert throttled_rpc.status_code == 429
    assert int(throttled_rpc.headers["retry-after"]) >= 1
    assert throttled_rpc.headers.get("cache-control") == "no-store"

    # Bob's general RPCs remain unaffected.
    assert _rpc(client, "ping", extra_headers=bob_h).status_code == 200

    # Atomic batch retry: when Alice has 1 draft_create token after 2s, a 2-item draft_create
    # batch is rejected WITHOUT burning that 1 token, so after another 2s it succeeds cleanly.
    now[0] += 2.0
    two_drafts = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_draft_listing", "arguments": {"title": "B1"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "create_draft_listing", "arguments": {"title": "B2"}}},
    ]
    refused_batch = client.post("/api/mcp", json=two_drafts, headers=alice_h)
    assert refused_batch.status_code == 429
    assert int(refused_batch.headers["retry-after"]) == 2
    now[0] += 2.0
    assert client.post("/api/mcp", json=two_drafts, headers=alice_h).status_code == 200

    # Invalid desktop bearer tokens fail with 401 BEFORE charging the local seller's rate-limit bucket.
    desktop_client = TestClient(app)
    monkeypatch.setattr(
        app.state,
        "mcp_limiter",
        McpRateLimiter(rpc_burst=2, rpc_per_second=0.1, max_in_flight=2, clock=lambda: now[0]),
        raising=False,
    )
    bad_auth = {"Authorization": "Bearer arm_" + "z" * 40}
    for _ in range(3):
        assert _rpc(desktop_client, "ping", extra_headers=bad_auth).status_code == 401
    # Legitimate local calls still have their full 2-token burst intact.
    assert _rpc(desktop_client, "ping").status_code == 200
    assert _rpc(desktop_client, "ping").status_code == 200
    assert _rpc(desktop_client, "ping").status_code == 429


def test_mcp_in_flight_concurrency_cap_is_per_seller_and_releases(monkeypatch):
    """In-flight concurrency cap returns 429 for the saturated seller, spares others, and releases slots."""
    import asyncio
    from types import SimpleNamespace
    from anteroom.routes import mcp as mcp_route
    from anteroom.services.mcp_limits import McpRateLimiter
    from anteroom.services.seller_sessions import SellerIdentity

    async def exercise():
        entered_a1, entered_a2, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        entered_count = {"alice": 0}
        limiter = McpRateLimiter(rpc_burst=50, rpc_per_second=10.0, max_in_flight=2)
        app_state = SimpleNamespace(session_verifier=object(), mcp_limiter=limiter)

        async def fake_worker(fn):
            return fn(object())

        def fake_call(_db, _payload, **_kwargs):
            return {"jsonrpc": "2.0", "id": 1, "result": {}}, 200, {}

        async def slow_worker(fn):
            entered_count["alice"] += 1
            if entered_count["alice"] == 1:
                entered_a1.set()
            elif entered_count["alice"] == 2:
                entered_a2.set()
            await release.wait()
            return fn(object())

        async def fake_body(*_args, **_kwargs):
            return b'{"jsonrpc":"2.0","id":1,"method":"ping"}'

        def make_req(seller_id: str):
            return SimpleNamespace(
                state=SimpleNamespace(seller=SellerIdentity(user_id=seller_id)),
                app=SimpleNamespace(state=app_state),
                headers={"content-type": "application/json"},
                client=None,
                base_url="http://127.0.0.1:4318/",
            )

        monkeypatch.setattr(mcp_route, "read_bounded_body", fake_body)
        monkeypatch.setattr(mcp_route, "_run_mcp_call", fake_call)
        monkeypatch.setattr(mcp_route, "in_worker_session", slow_worker)

        # Start 2 concurrent calls for Alice (fills her cap of 2).
        t1 = asyncio.create_task(mcp_route.mcp_post(make_req("alice")))
        t2 = asyncio.create_task(mcp_route.mcp_post(make_req("alice")))
        await asyncio.wait_for(entered_a1.wait(), 2)
        await asyncio.wait_for(entered_a2.wait(), 2)

        # 3rd concurrent call for Alice is rejected with 429 + Retry-After + no-store.
        over = await mcp_route.mcp_post(make_req("alice"))
        assert over.status_code == 429
        assert over.headers.get("retry-after") == "1"
        assert over.headers.get("cache-control") == "no-store"

        # Bob is completely unaffected and completes immediately.
        monkeypatch.setattr(mcp_route, "in_worker_session", fake_worker)
        bob_resp = await mcp_route.mcp_post(make_req("bob"))
        assert bob_resp.status_code == 200

        # Releasing Alice's 2 in-flight calls frees her slots cleanly.
        release.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1.status_code == 200 and r2.status_code == 200
        assert limiter.in_flight_count("seller:alice") == 0
        assert (await mcp_route.mcp_post(make_req("alice"))).status_code == 200

    asyncio.run(exercise())


def test_hosted_mcp_failed_auth_rate_limit_shared_across_replicas(cloud, monkeypatch):  # noqa: F811
    """Failed auth attempts on /api/mcp and /api/mcp/photo-uploads share state across hosted replicas on Postgres."""
    from anteroom.hosted import create_app
    from anteroom.services import mcp_tokens
    from test_hosted_drafts import PROJECT_URL

    replica_a, engine = cloud
    monkeypatch.setattr(mcp_tokens, "AUTH_FAIL_MAX", 4)
    mcp_tokens.clear_auth_failures(engine=engine)
    try:
        with TestClient(create_app(PROJECT_URL, session_verifier=replica_a.app.state.session_verifier)) as replica_b:
            bad_pat = {"Authorization": "Bearer arm_" + "x" * 40, "Fly-Client-IP": "198.51.100.42"}

            # Split 4 failed MCP auth attempts across two separate hosted app instances, clearing
            # in-process memory after each call to prove state is backed by PostgreSQL.
            for idx in range(4):
                target = replica_a if idx % 2 == 0 else replica_b
                resp = target.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=bad_pat)
                assert resp.status_code == 401
                mcp_tokens.clear_auth_failures()  # clears only local in-memory dict

            # 5th attempt on replica B trips 429 even with an empty local in-memory dict.
            limited = replica_b.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=bad_pat)
            assert limited.status_code == 429
            assert limited.headers.get("retry-after") == "60"
            assert limited.headers.get("cache-control") == "no-store"

            # Same cross-replica enforcement for /api/mcp/photo-uploads/{upload_id}.
            bad_upload_headers = {"X-Upload-Token": "aru_" + "y" * 40, "Fly-Client-IP": "198.51.100.99"}
            upload_path = "/api/mcp/photo-uploads/" + "a" * 32
            for idx in range(4):
                target = replica_a if idx % 2 == 0 else replica_b
                resp = target.post(upload_path, content=b"not-a-photo", headers=bad_upload_headers)
                assert resp.status_code == 401
                mcp_tokens.clear_auth_failures()

            limited_upload = replica_a.post(upload_path, content=b"not-a-photo", headers=bad_upload_headers)
            assert limited_upload.status_code == 429
            assert limited_upload.headers.get("retry-after") == "60"
            assert limited_upload.headers.get("cache-control") == "no-store"

            # Bounded storage cleanup: max_keys caps stored rows under distributed credential stuffing.
            mcp_tokens.clear_auth_failures(engine=engine)
            for i in range(6):
                mcp_tokens.record_auth_failure(f"198.51.100.{i}", engine=engine, max_keys=3)
            with engine.connect() as conn:
                total = conn.execute(sa.text("SELECT count(*) FROM anteroom_private.mcp_auth_failures")).scalar_one()
            assert total == 3
    finally:
        mcp_tokens.clear_auth_failures(engine=engine)


def test_mcp_tool_calls_emit_structured_audit_logs_without_leaking_secrets(caplog):
    """Allowed and permission-denied MCP tool calls emit structured audit records without secrets or listing payloads."""
    import logging
    from anteroom.services import mcp_audit, mcp_tokens

    client = TestClient(app)

    # Create a read-only PAT so we can verify auth_type='pat', caller_id, caller_label, and permission='denied'.
    with SessionLocal() as db:
        created = mcp_tokens.create_token(
            db,
            name="Audit Bot",
            permissions={"listings": "read", "analytics": "read", "marketplaces": "none"},
        )
    raw_token = created["token"]
    token_id = created["id"]
    pat_headers = {"Authorization": f"Bearer {raw_token}"}

    caplog.set_level(logging.INFO, logger=mcp_audit.AUDIT_LOGGER_NAME)

    # 1. Allowed loopback write call with sensitive-looking payload fields (must NOT appear in audit log).
    secret_note = "PRIVATE_BUYER_EMAIL_alice@example.com_DO_NOT_LOG"
    draft, err = _call_tool(
        client,
        "create_draft_listing",
        {"title": "Secret Vintage Jacket", "description": "Full listing payload text", "private_notes": secret_note},
    )
    assert not err, draft
    conv_id = draft["conversation_id"]

    # 2. Allowed PAT read call targeting conv_id.
    got, err = _call_tool(client, "get_listing", {"conversation_id": conv_id}, extra_headers=pat_headers)
    assert not err, got

    # 3. Permission-denied PAT write call targeting conv_id.
    denied, err = _call_tool(
        client,
        "edit_listing",
        {"conversation_id": conv_id, "fields": {"title": "Blocked edit"}},
        extra_headers=pat_headers,
    )
    assert err

    audit_records = [
        json.loads(rec.getMessage())
        for rec in caplog.records
        if rec.name == mcp_audit.AUDIT_LOGGER_NAME
    ]
    assert len(audit_records) == 3

    create_rec, read_rec, denied_rec = audit_records

    assert create_rec["event"] == "mcp.tool_call"
    assert create_rec["auth_type"] == "loopback"
    assert create_rec["seller_id"] == "local"
    assert create_rec["tool"] == "create_draft_listing"
    assert create_rec["permission"] == "allowed"
    assert create_rec["outcome"] == "ok"
    assert conv_id in create_rec["target_ids"]
    assert isinstance(create_rec["duration_ms"], int) and create_rec["duration_ms"] >= 0

    assert read_rec["auth_type"] == "pat"
    assert read_rec["caller_id"] == token_id
    assert read_rec["caller_label"] == "mcp:Audit Bot"
    assert read_rec["tool"] == "get_listing"
    assert read_rec["target_ids"] == [conv_id]
    assert read_rec["permission"] == "allowed"
    assert read_rec["outcome"] == "ok"

    assert denied_rec["auth_type"] == "pat"
    assert denied_rec["caller_id"] == token_id
    assert denied_rec["caller_label"] == "mcp:Audit Bot"
    assert denied_rec["tool"] == "edit_listing"
    assert denied_rec["target_ids"] == [conv_id]
    assert denied_rec["permission"] == "denied"
    assert denied_rec["outcome"] == "tool_error"

    # Verify zero leakage of bearer tokens, private notes, or listing payloads across all audit logs.
    combined = "\n".join(rec.getMessage() for rec in caplog.records if rec.name == mcp_audit.AUDIT_LOGGER_NAME)
    assert raw_token not in combined
    assert secret_note not in combined
    assert "Full listing payload text" not in combined
    assert "Secret Vintage Jacket" not in combined

    # Verify deferred tool outcomes finalize as tool_error when post-session work sets isError=True.
    caplog.clear()
    tracker = mcp_audit.AuditTracker(mcp_audit.build_context(hosted=False, seller_id=None))
    deferred_resp = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "refused"}], "isError": True}}
    tracker.defer(0, tool="publish_listing", target_ids=[conv_id], started=0.0, response_obj=deferred_resp)
    tracker.finalize_deferred()
    deferred_records = [json.loads(r.getMessage()) for r in caplog.records if r.name == mcp_audit.AUDIT_LOGGER_NAME]
    assert len(deferred_records) == 1
    assert deferred_records[0]["tool"] == "publish_listing"
    assert deferred_records[0]["outcome"] == "tool_error"


@pytest.mark.hosted_logging
def test_hosted_logging_installs_mcp_audit_info_handler():
    """hosted_logging.install() configures an INFO handler on anteroom.mcp.audit preserving structured fields."""
    import io
    import logging
    from anteroom.services import hosted_logging, mcp_audit

    hosted_logging.install()
    audit_logger = logging.getLogger(mcp_audit.AUDIT_LOGGER_NAME)
    audit_handlers = [h for h in audit_logger.handlers if isinstance(h.formatter, hosted_logging._McpAuditFormatter)]
    assert audit_handlers, "hosted_logging.install() must attach an INFO handler for anteroom.mcp.audit"
    buf = io.StringIO()
    orig_stream = audit_handlers[0].stream
    audit_handlers[0].stream = buf
    try:
        mcp_audit.log_tool_call(
            mcp_audit.build_context(
                hosted=True,
                seller_id="11111111-2222-3333-4444-555555555555",
                token_id="tok1",
                caller_label="mcp:Bot",
            ),
            tool="get_listing",
            target_ids=["conv-1"],
            permission="allowed",
            outcome="ok",
            duration_ms=12,
        )
    finally:
        audit_handlers[0].stream = orig_stream
    emitted = buf.getvalue()
    assert '"seller_id":"11111111-2222-3333-4444-555555555555"' in emitted
    assert '"tool":"get_listing"' in emitted


def test_mcp_origin_validation_desktop(monkeypatch):
    """Desktop /api/mcp validates Origin on POST, GET, and DELETE (allowing missing or local UI origins only)."""
    from fastapi import FastAPI
    from anteroom.routes import mcp as mcp_route
    from anteroom.services import local_requests

    # Test both the full desktop app (with LocalRequestMiddleware) and a bare mount
    # of mcp_route.router (proving routes/mcp.py itself enforces Origin).
    bare_app = FastAPI()
    bare_app.include_router(mcp_route.router)

    for test_app in (app, bare_app):
        client = TestClient(test_app)

        # Missing Origin (non-browser MCP clients) is allowed.
        assert _rpc(client, "ping").status_code == 200
        assert client.get("/api/mcp").status_code == 405
        assert client.delete("/api/mcp").status_code == 204

        # Allowlisted local UI origins are allowed.
        for allowed in ("http://127.0.0.1:4318", "http://localhost:5173"):
            assert _rpc(client, "ping", extra_headers={"Origin": allowed}).status_code == 200
            assert client.get("/api/mcp", headers={"Origin": allowed}).status_code == 405
            assert client.delete("/api/mcp", headers={"Origin": allowed}).status_code == 204

        # Untrusted origins (including null, empty, prefix/path tricks, hosted origin, and extensions) are 403 + no-store.
        disallowed = (
            "https://evil.example",
            "http://127.0.0.1.evil.example:4318",
            "http://localhost:9999",
            "https://myanteroom.com",
            "null",
            "",
            "http://127.0.0.1:4318/",
            "http://127.0.0.1:4318/api/mcp",
            "http://user@127.0.0.1:4318",
            f"chrome-extension://{local_requests.STORE_BRIDGE_ID}",
        )
        for bad in disallowed:
            for resp in (
                _rpc(client, "ping", extra_headers={"Origin": bad}),
                client.get("/api/mcp", headers={"Origin": bad}),
                client.delete("/api/mcp", headers={"Origin": bad}),
            ):
                assert resp.status_code == 403, f"expected 403 for Origin={bad!r}, got {resp.status_code}"
                assert resp.headers.get("cache-control") == "no-store"

    # Duplicate Origin headers are rejected even if one is allowlisted.
    bare_client = TestClient(bare_app)
    dup = bare_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers=[("Origin", "http://127.0.0.1:4318"), ("Origin", "https://evil.example")],
    )
    assert dup.status_code == 403
    assert dup.headers.get("cache-control") == "no-store"

    # Private Tailscale origin (when configured) is allowed on desktop.
    monkeypatch.setattr(local_requests, "_private_origin", "https://mac.tailnet.ts.net")
    assert _rpc(bare_client, "ping", extra_headers={"Origin": "https://mac.tailnet.ts.net"}).status_code == 200


def test_mcp_origin_validation_hosted_unit(monkeypatch):
    """Hosted /api/mcp allows missing Origin and canonical HOSTED_URL origin, rejecting all others with 403 + no-store."""
    from fastapi import FastAPI
    from anteroom import config
    from anteroom.routes import mcp as mcp_route

    hosted_app = FastAPI()
    hosted_app.state.session_verifier = object()
    hosted_app.include_router(mcp_route.router)
    client = TestClient(hosted_app)

    # Missing Origin is allowed.
    assert _rpc(client, "ping").status_code == 200
    assert client.get("/api/mcp").status_code == 405
    assert client.delete("/api/mcp").status_code == 204

    # Canonical hosted origin is allowed (case-insensitive scheme/host).
    for allowed in ("https://myanteroom.com", "HTTPS://MYANTEROOM.COM"):
        assert _rpc(client, "ping", extra_headers={"Origin": allowed}).status_code == 200
        assert client.get("/api/mcp", headers={"Origin": allowed}).status_code == 405
        assert client.delete("/api/mcp", headers={"Origin": allowed}).status_code == 204

    # Untrusted origins (including desktop loopback, wrong scheme, subdomain spoofing, null, path) are 403 + no-store.
    for bad in (
        "https://evil.example",
        "https://myanteroom.com.evil.example",
        "http://myanteroom.com",
        "https://sub.myanteroom.com",
        "http://127.0.0.1:4318",
        "null",
        "",
        "https://myanteroom.com/",
        "https://myanteroom.com/api/mcp",
        "https://user@myanteroom.com",
    ):
        for resp in (
            _rpc(client, "ping", extra_headers={"Origin": bad}),
            client.get("/api/mcp", headers={"Origin": bad}),
            client.delete("/api/mcp", headers={"Origin": bad}),
        ):
            assert resp.status_code == 403, f"expected 403 for Origin={bad!r}, got {resp.status_code}"
            assert resp.headers.get("cache-control") == "no-store"

    # Custom HOSTED_URL is respected dynamically.
    monkeypatch.setattr(config, "HOSTED_URL", "https://staging.myanteroom.com")
    assert _rpc(client, "ping", extra_headers={"Origin": "https://staging.myanteroom.com"}).status_code == 200
    refused = _rpc(client, "ping", extra_headers={"Origin": "https://myanteroom.com"})
    assert refused.status_code == 403
    assert refused.headers.get("cache-control") == "no-store"


def test_hosted_mcp_origin_validation_end_to_end(cloud, signing_keys):  # noqa: F811
    """End-to-end hosted app enforces Origin on /api/mcp alongside seller auth."""
    client, _ = cloud
    auth = headers(signing_keys, USER_ID)

    # Missing Origin is allowed.
    assert _rpc(client, "ping", extra_headers=auth).status_code == 200
    assert client.get("/api/mcp", headers=auth).status_code == 405
    assert client.delete("/api/mcp", headers=auth).status_code == 204

    # Canonical hosted origin is allowed.
    ok_headers = {**auth, "Origin": "https://myanteroom.com"}
    assert _rpc(client, "ping", extra_headers=ok_headers).status_code == 200
    assert client.get("/api/mcp", headers=ok_headers).status_code == 405
    assert client.delete("/api/mcp", headers=ok_headers).status_code == 204

    # Untrusted Origin is rejected with 403 + Cache-Control: no-store.
    bad_headers = {**auth, "Origin": "https://evil.example"}
    for resp in (
        _rpc(client, "ping", extra_headers=bad_headers),
        client.get("/api/mcp", headers=bad_headers),
        client.delete("/api/mcp", headers=bad_headers),
    ):
        assert resp.status_code == 403
        assert resp.headers.get("cache-control") == "no-store"

