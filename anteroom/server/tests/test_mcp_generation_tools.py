"""``generate_listings`` over MCP: Generate for the drafts an AI assistant names, never a publish."""
from __future__ import annotations

import base64
import io
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_mcp_photo_tools import storage  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.job import Job, JobEvent, VendooDraftCache
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.mcp_token import McpAccessToken
from anteroom.routes import chat
from anteroom.services import listing_provider, mcp_http, mcp_tokens


@pytest.fixture(autouse=True)
def _clean():
    from anteroom.models.listing_evidence import ListingCorrection, SaleSnapshot
    from anteroom.models.marketplace_listing import MarketplaceListing

    with SessionLocal() as db:
        for model in (McpAccessToken, BackgroundTask, ListingCorrection, SaleSnapshot, Message, JobEvent,
                      VendooDraftCache, Job,
                      MarketplaceListing, Photo, Listing, ListingRevision, Conversation):
            db.query(model).delete()
        db.commit()
    mcp_tokens.clear_auth_failures()
    yield
    mcp_tokens.clear_auth_failures()


@pytest.fixture
def provider(monkeypatch):
    """A connected listing model; generation itself is replaced where a test starts it."""
    monkeypatch.setattr(listing_provider, "get_listing_provider", lambda: object())


@pytest.fixture
def started(monkeypatch):
    """Record each draft the Mac starts generating instead of running a model."""
    ids: list[str] = []

    async def generate(conv_id, resume=False):
        ids.append(conv_id)

    monkeypatch.setattr(chat, "generate_listing", generate)
    return ids


def _rpc(client, method, params=None, extra_headers=None):
    return client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                       headers=extra_headers or {})


def _call(client, name, arguments, extra_headers=None):
    resp = _rpc(client, "tools/call", {"name": name, "arguments": arguments}, extra_headers)
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert [item["type"] for item in result["content"]] == ["text"], result
    text = result["content"][0]["text"]
    if result["isError"]:
        return {"error": text}, True
    return json.loads(text), False


def _jpeg() -> str:
    out = io.BytesIO()
    Image.new("RGB", (64, 64), "navy").save(out, "JPEG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def _draft(client, title="A4-1", photos=1, extra_headers=None) -> str:
    made, error = _call(client, "create_draft_listing", {"title": title}, extra_headers)
    assert not error, made
    if photos:
        added, error = _call(client, "add_listing_photos", {
            "conversation_id": made["conversation_id"], "photos": [{"data": _jpeg()}] * photos,
        }, extra_headers)
        assert not error, added
    return made["conversation_id"]


def _status(conv_id, status):
    with SessionLocal() as db:
        db.get(Conversation, conv_id).status = status
        db.commit()


def test_generate_listings_is_listed_and_needs_listings_write(provider, started):
    assert "generate_listings" in {tool["name"] for tool in mcp_http.tool_definitions()}
    assert mcp_http.TOOL_PERMISSIONS["generate_listings"] == ("listings", "write")

    client = TestClient(app)
    conv_id = _draft(client)
    made = client.post("/api/settings/mcp-tokens", json={"name": "Reader", "permissions": {"listings": "read"}})
    reader = {"Authorization": f"Bearer {made.json()['token']}"}
    listed = {t["name"] for t in _rpc(client, "tools/list", extra_headers=reader).json()["result"]["tools"]}
    assert "generate_listings" not in listed
    refused, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]}, reader)
    assert error and "not allowed to use generate_listings" in refused["error"]
    assert started == []


def test_generate_listings_starts_each_draft_with_photos_and_skips_the_rest(provider, started):
    client = TestClient(app)
    first, second = _draft(client, "A4-1"), _draft(client, "A4-2")
    bare = _draft(client, "No photos", photos=0)
    live = _draft(client, "Listed")
    _status(live, "active")
    busy = _draft(client, "Busy")
    _status(busy, "in_progress")

    result, error = _call(client, "generate_listings", {
        "conversation_ids": [first, bare, live, busy, "missing", second, first],
    })
    assert not error, result
    assert result["started"] == started == [first, second]
    assert result["published"] is False and result["pushed_to_marketplaces"] is False
    reasons = {row["conversation_id"]: row["reason"] for row in result["skipped"]}
    assert set(reasons) == {bare, live, busy, "missing"}
    assert "No photos" in reasons[bare]
    assert "Not a draft" in reasons[live]
    assert reasons[busy] == "Already generating."
    assert reasons["missing"] == "Listing not found."


def test_a_draft_live_on_a_marketplace_is_never_regenerated(provider, started):
    from anteroom.models.marketplace_listing import MarketplaceListing

    client = TestClient(app)
    conv_id = _draft(client)
    with SessionLocal() as db:
        db.add(MarketplaceListing(conversation_id=conv_id, marketplace="ebay", state="published"))
        db.commit()
    result, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]})
    assert not error, result
    assert result["started"] == [] and "Live on a marketplace" in result["skipped"][0]["reason"]
    assert started == []


def test_a_draft_that_cannot_start_does_not_stop_the_others(provider, monkeypatch):
    client = TestClient(app)
    bad, good = _draft(client, "Bad"), _draft(client, "Good")
    ids: list[str] = []

    async def generate(conv_id, resume=False):
        if conv_id == bad:
            raise HTTPException(400, "Connect an AI provider in Settings first.")
        ids.append(conv_id)

    monkeypatch.setattr(chat, "generate_listing", generate)
    result, error = _call(client, "generate_listings", {"conversation_ids": [bad, good]})
    assert not error, result
    assert result["started"] == ids == [good]
    assert result["skipped"] == [{"conversation_id": bad, "reason": "Connect an AI provider in Settings first."}]


def test_generate_listings_needs_a_connected_model(monkeypatch, started):
    monkeypatch.setattr(listing_provider, "get_listing_provider", lambda: None)
    client = TestClient(app)
    conv_id = _draft(client)
    refused, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]})
    assert error and "Connect an AI provider" in refused["error"]
    assert started == []


def test_generate_listings_has_no_fixed_batch_cap(provider, started):
    client = TestClient(app)
    conv_id = _draft(client)
    result, error = _call(client, "generate_listings", {"conversation_ids": [conv_id, *(f"missing-{i}" for i in range(60))]})
    assert not error, result
    assert result["started"] == started == [conv_id] and len(result["skipped"]) == 60


def test_get_listing_says_where_generation_is_on_the_mac(provider):
    client = TestClient(app)
    conv_id = _draft(client)
    listing, error = _call(client, "get_listing", {"conversation_id": conv_id})
    assert not error and listing["generation"] == {"state": "idle"}
    _status(conv_id, "in_progress")
    listing, error = _call(client, "get_listing", {"conversation_id": conv_id})
    assert not error and listing["generation"] == {"state": "running"}


def _add_analysis(conv_id: str, views: str) -> None:
    from anteroom.repositories.queries import ConversationRepo
    from anteroom.services.listing_generate import photo_fingerprint

    with SessionLocal() as db:
        photos = ConversationRepo(db).get_photos(conv_id)
        db.add(Message(
            conversation_id=conv_id, role="system",
            text=f"Photo analysis:\n- brand: Forever 21\n- photos checked for flaws: {views}",
            photo_fingerprint=photo_fingerprint(photos),
        ))
        db.commit()


def test_get_listing_validation_and_generate_listings_warn_when_cover_is_a_measurement_photo(provider, started):
    client = TestClient(app)
    conv_id = _draft(client, photos=3)
    _add_analysis(conv_id, "1 crossed yardsticks measurement shot; 2 sleeve-cuff measurement shot; 3 tag")
    listing, error = _call(client, "get_listing", {"conversation_id": conv_id})
    assert not error, listing
    warning = {"field": "photos", "message": "Add a photo of the whole item; the cover is a measurement photo"}
    assert warning in listing["validation"]["warnings"]
    assert warning not in listing["validation"]["errors"]

    generated, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]})
    assert not error, generated
    assert generated["started"] == started == [conv_id]
    assert generated["warnings"] == [{"conversation_id": conv_id, **warning}]
    assert generated["published"] is False

    # A whole-item photo later is suggested as the new cover instead.
    with SessionLocal() as db:
        message = (db.query(Message).filter(Message.conversation_id == conv_id, Message.role == "system")
                   .order_by(Message.created_at.desc()).first())
        message.text = "Photo analysis:\n- brand: Forever 21\n- photos checked for flaws: 1 measurement view; 2 front view; 3 tag"
        db.commit()
    listing, error = _call(client, "get_listing", {"conversation_id": conv_id})
    assert not error, listing
    assert {"field": "photos", "message": "Make photo 2 the cover; it shows the whole item (the cover is a measurement photo)."} in listing["validation"]["warnings"]


def test_get_listing_says_how_the_last_mac_run_ended(provider):
    import asyncio

    from anteroom.services import streaming

    client = TestClient(app)
    conv_id = _draft(client)

    async def run_to_end(work, *, stop=False):
        run = streaming.start_generation(conv_id, work)
        await asyncio.sleep(0)
        if stop:
            streaming.stop_generation(conv_id)
        await asyncio.gather(run.task, return_exceptions=True)

    async def fails(run):
        run.error = "Timed out during “Analyzing photos…”. Retry generate."

    async def crashes(run):
        raise RuntimeError("provider went away")

    async def finishes(run):
        return None

    async def hangs(run):
        await asyncio.sleep(60)

    def state():
        listing, error = _call(client, "get_listing", {"conversation_id": conv_id})
        assert not error
        return listing["generation"]

    try:
        asyncio.run(run_to_end(fails))
        assert state() == {"state": "failed", "error": "Timed out during “Analyzing photos…”. Retry generate."}
        asyncio.run(run_to_end(crashes))
        assert state() == {"state": "failed", "error": "provider went away"}
        asyncio.run(run_to_end(finishes))
        assert state() == {"state": "completed"}
        asyncio.run(run_to_end(hangs, stop=True))
        assert state() == {"state": "cancelled"}
    finally:
        asyncio.run(streaming.reset_generations())
    assert state() == {"state": "idle"}


def test_a_mac_run_is_not_completed_while_its_marketplace_fields_are_still_being_prepared(provider):
    """Generation ends its stream, then fills the marketplace fields in a task of its own.

    An agent told "completed" before that task ends would read a listing without those
    fields, and an edit then would make the finish step throw its work away.
    """
    import asyncio

    from anteroom.services import activity, listing_generation, streaming

    client = TestClient(app)
    conv_id = _draft(client)

    async def streamed(run):
        return None

    async def end_stream():
        run = streaming.start_generation(conv_id, streamed)
        await asyncio.gather(run.task, return_exceptions=True)

    def state():
        listing, error = _call(client, "get_listing", {"conversation_id": conv_id})
        assert not error
        return listing["generation"]

    finishing = activity.begin(conv_id, listing_generation.FINISHING_LABEL)
    other = None
    try:
        asyncio.run(end_stream())
        assert state() == {"state": "running"}
        activity.end(finishing)
        # Other work on the listing (a chat answer, a photo edit) is not this generation.
        other = activity.begin(conv_id, "Answering…")
        assert state() == {"state": "completed"}
    finally:
        activity.end(finishing)
        if other is not None:
            activity.end(other)
        asyncio.run(streaming.reset_generations())


def test_the_mac_starts_no_more_drafts_once_the_call_ran_out_of_time(started):
    import asyncio

    from anteroom.routes import mcp as route

    result: dict = {}
    spec = {"ready": ["a", "b"], "skipped": []}
    asyncio.run(route._start_generations(result, spec, lambda: True))
    data = json.loads(result["content"][0]["text"])
    assert started == [] and data["started"] == []
    assert [row["conversation_id"] for row in data["skipped"]] == ["a", "b"]
    assert "ran out of time" in data["skipped"][0]["reason"]


def test_generate_listings_bounds_its_input(provider, started):
    client = TestClient(app)
    for arguments, message in [
        ({"conversation_ids": []}, "at least one"),
        ({"conversation_ids": [""]}, "listing ID"),
    ]:
        refused, error = _call(client, "generate_listings", arguments)
        assert error and message in refused["error"], refused


# ---------------------------------------------------------------------------
# Hosted
# ---------------------------------------------------------------------------


def _hosted_token(client, keys, seller):
    made = client.post("/api/settings/mcp-tokens", headers=headers(keys, seller),
                       json={"name": "Lister", "permissions": {"listings": "write"}})
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def test_hosted_queues_the_sellers_durable_generate_task(cloud, signing_keys, storage, provider):  # noqa: F811
    client, engine = cloud
    alice = _hosted_token(client, signing_keys, USER_ID)
    bob = _hosted_token(client, signing_keys, BOB)
    conv_id = _draft(client, extra_headers=alice)

    listing, error = _call(client, "get_listing", {"conversation_id": conv_id}, alice)
    assert not error and listing["generation"] == {"state": "idle"}
    refused, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]}, bob)
    assert not error and refused["started"] == [] and refused["skipped"][0]["reason"] == "Listing not found."

    result, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]}, alice)
    assert not error, result
    assert result["started"] == [conv_id]
    with Session(engine) as db:
        tasks = db.query(BackgroundTask).filter(BackgroundTask.conversation_id == conv_id).all()
    assert [(task.kind, task.user_id) for task in tasks] == [("generate", USER_ID)]
    # Queued leaves the listing a draft: get_listing's generation field says what is happening.
    listing, error = _call(client, "get_listing", {"conversation_id": conv_id}, alice)
    assert not error and listing["generation"]["state"] in {"queued", "running", "completed", "failed"}


# ---------------------------------------------------------------------------
# Sandbox end-to-end: optional draft title and unlocking seller-locked fields (#2388)
# ---------------------------------------------------------------------------


async def _async_call(client, name: str, arguments: dict):
    resp = await client.post("/api/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert [item["type"] for item in result["content"]] == ["text"], result
    text = result["content"][0]["text"]
    if result["isError"]:
        return {"error": text}, True
    return json.loads(text), False


async def _wait_for_generation(client, conv_id: str, timeout: float = 15.0) -> dict:
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail, error = await _async_call(client, "get_listing", {"conversation_id": conv_id})
        assert not error, detail
        state = detail["generation"]["state"]
        if state == "completed":
            return detail
        if state in {"failed", "cancelled"}:
            raise AssertionError(f"Generation ended in {state}: {detail['generation']}")
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for sandbox generation to complete")


def _stub_sandbox_categories(monkeypatch, category_path: str) -> None:
    from anteroom.services import category_selection

    async def _select(*_args, **_kwargs):
        return {"general": category_path}

    monkeypatch.setattr(category_selection, "select_categories", _select)


def test_create_draft_without_title_generates_titles_across_marketplaces_in_sandbox(monkeypatch):
    """Creating a draft without a title lets generation write General and marketplace titles (#2388)."""
    import asyncio

    import httpx

    from anteroom import sandbox
    from anteroom.providers.sandbox import LISTING as SANDBOX_LISTING
    from anteroom.services import listing_generation, streaming
    from anteroom.services.seller_overrides import marketplace_text

    create_def = next(t for t in mcp_http.tool_definitions() if t["name"] == "create_draft_listing")
    assert "title" not in (create_def["inputSchema"].get("required") or [])
    desc = create_def["description"].lower()
    assert "title" in desc and "kept" in desc and "generation" in desc

    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    monkeypatch.setattr(listing_generation, "comps_search_available", lambda: False)
    _stub_sandbox_categories(monkeypatch, str(SANDBOX_LISTING["category_path"]))

    async def scenario():
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:4318",
            ) as client:
                created, error = await _async_call(client, "create_draft_listing", {
                    "sku": "A10-1", "private_notes": "Bin A10",
                })
                assert not error, created
                conv_id = created["conversation_id"]
                assert "title" not in (created["listing"].get("seller_fields") or [])
                assert "sku" in (created["listing"].get("seller_fields") or [])

                added, error = await _async_call(client, "add_listing_photos", {
                    "conversation_id": conv_id, "photos": [{"data": _jpeg()}],
                })
                assert not error, added

                started_res, error = await _async_call(client, "generate_listings", {
                    "conversation_ids": [conv_id],
                })
                assert not error, started_res
                assert started_res["started"] == [conv_id]

                detail = await _wait_for_generation(client, conv_id)
                listing = detail["listing"]
                expected_title = SANDBOX_LISTING["title"]
                assert listing["title"] == expected_title
                assert "title" not in (listing.get("seller_fields") or [])
                assert listing["sku"] == "A10-1"
                for market in ("ebay", "poshmark", "mercari", "etsy"):
                    market_title = marketplace_text(listing, market, "title")
                    assert market_title == expected_title, (market, market_title)
                    for placeholder in ("A10-1", "Draft listing", "New Listing"):
                        assert placeholder not in market_title
        finally:
            await streaming.reset_generations()

    asyncio.run(scenario())


def test_folder_placeholder_titles_are_not_locked_or_kept_by_generation(monkeypatch):
    """Folder/bin placeholder titles never lock or reach marketplace titles (#2301, #2388)."""
    import asyncio

    import httpx

    from anteroom import sandbox
    from anteroom.providers.sandbox import LISTING as SANDBOX_LISTING
    from anteroom.services import listing_generation, streaming
    from anteroom.services.seller_overrides import marketplace_text

    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    monkeypatch.setattr(listing_generation, "comps_search_available", lambda: False)
    _stub_sandbox_categories(monkeypatch, str(SANDBOX_LISTING["category_path"]))

    async def scenario():
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:4318",
            ) as client:
                created, error = await _async_call(client, "create_draft_listing", {
                    "title": "A7-1", "labels": ["A7"], "sku": "SKU-ONE",
                })
                assert not error, created
                first_id = created["conversation_id"]
                assert created["listing"].get("title") == "A7-1"
                assert "title" not in (created["listing"].get("seller_fields") or [])

                bare, error = await _async_call(client, "create_draft_listing", {
                    "labels": ["A7"], "sku": "SKU-TWO",
                })
                assert not error, bare
                second_id = bare["conversation_id"]
                # Even a placeholder locked by an edit is dropped before generation.
                edited, error = await _async_call(client, "edit_listing", {
                    "conversation_id": second_id, "fields": {"title": "A7-2"},
                })
                assert not error, edited
                assert "title" in (edited["listing"].get("seller_fields") or [])
                from anteroom.services.item_context import item_decisions_prompt

                with SessionLocal() as db:
                    assert "A7-1" not in item_decisions_prompt(db, first_id)
                    assert "A7-2" not in item_decisions_prompt(db, second_id)

                for conv_id in (first_id, second_id):
                    added, error = await _async_call(client, "add_listing_photos", {
                        "conversation_id": conv_id, "photos": [{"data": _jpeg()}],
                    })
                    assert not error, added

                started, error = await _async_call(client, "generate_listings", {
                    "conversation_ids": [first_id, second_id],
                })
                assert not error and started["started"] == [first_id, second_id]
                expected_title = SANDBOX_LISTING["title"]
                for conv_id, placeholder in ((first_id, "A7-1"), (second_id, "A7-2")):
                    detail = await _wait_for_generation(client, conv_id)
                    listing = detail["listing"]
                    assert listing["title"] == expected_title
                    assert "title" not in (listing.get("seller_fields") or [])
                    for market in ("ebay", "poshmark", "mercari", "etsy"):
                        market_title = marketplace_text(listing, market, "title")
                        assert market_title == expected_title, (market, market_title)
                        assert placeholder not in market_title
        finally:
            await streaming.reset_generations()

    asyncio.run(scenario())


def test_unlocking_placeholder_title_via_edit_listing_lets_regeneration_replace_it(monkeypatch):
    """Unlocking a seller-locked title via edit_listing lets generate_listings overwrite it (#2388)."""
    import asyncio
    from threading import Event

    import httpx
    from test_native_field_fill import EBAY

    from anteroom import sandbox
    from anteroom.providers.sandbox import LISTING as SANDBOX_LISTING
    from anteroom.services import activity, listing_generation, native_field_fill, streaming
    from anteroom.services.item_context import item_decisions_prompt
    from anteroom.services.seller_overrides import marketplace_text

    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    monkeypatch.setattr(listing_generation, "comps_search_available", lambda: False)
    _stub_sandbox_categories(monkeypatch, str(SANDBOX_LISTING["category_path"]))

    async def scenario():
        draft_restored = asyncio.Event()
        sampled = Event()
        filling = Event()
        release_fill = asyncio.Event()
        written_revisions = []
        worker_session = listing_generation.in_worker_session
        running = activity.running

        async def pause_after_draft_write(func, *args, **kwargs):
            result = await worker_session(func, *args, **kwargs)
            if func is listing_generation._set_draft and not draft_restored.is_set():
                draft_restored.set()
                assert await asyncio.to_thread(sampled.wait, 8)
            return result

        def sample_activity(conv_id):
            labels = running(conv_id)
            if draft_restored.is_set() and not sampled.is_set():
                assert listing_generation.FINISHING_LABEL not in labels
                sampled.set()
                # The status worker keeps this snapshot through the pump-to-finisher handoff.
                assert filling.wait(8)
            return labels

        def write_form(db, conv_id):
            current = native_field_fill._revision_data(db, conv_id)
            assert current is not None
            revision_id, saved = current
            native_field_fill._record_forms(db, conv_id, revision_id, saved, {"ebay": EBAY}, ("ebay",))
            return revision_id, listing_generation._current_revision_id(db, conv_id)

        async def fill_fields(conv_id, *_args, **_kwargs):
            if not filling.is_set():
                filling.set()
                await asyncio.wait_for(release_fill.wait(), 8)
                written_revisions.append(await worker_session(write_form, conv_id))

        monkeypatch.setattr(listing_generation, "in_worker_session", pause_after_draft_write)
        monkeypatch.setattr(activity, "running", sample_activity)
        monkeypatch.setattr(native_field_fill, "fill_native_fields", fill_fields)

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:4318",
            ) as client:
                created, error = await _async_call(client, "create_draft_listing", {"title": "Vintage Denim Jacket"})
                assert not error, created
                conv_id = created["conversation_id"]
                assert "title" in (created["listing"].get("seller_fields") or [])

                added, error = await _async_call(client, "add_listing_photos", {
                    "conversation_id": conv_id, "photos": [{"data": _jpeg()}],
                })
                assert not error, added

                started_res, error = await _async_call(client, "generate_listings", {
                    "conversation_ids": [conv_id],
                })
                assert not error and started_res["started"] == [conv_id]

                await asyncio.wait_for(draft_restored.wait(), 15)
                handoff, error = await _async_call(client, "get_listing", {"conversation_id": conv_id})
                assert not error, handoff
                assert handoff["generation"]["state"] == "running"
                release_fill.set()

                first = await _wait_for_generation(client, conv_id)
                [(previous_revision, written_revision)] = written_revisions
                assert written_revision != previous_revision
                # Seller-locked title was preserved on the first generation.
                assert first["listing"]["title"] == "Vintage Denim Jacket"
                assert "title" in (first["listing"].get("seller_fields") or [])

                # Unlock the title lock and clear the placeholder.
                unlocked, error = await _async_call(client, "edit_listing", {
                    "conversation_id": conv_id,
                    "fields": {"title": ""},
                    "unlock_fields": ["title"],
                })
                assert not error, unlocked
                assert "title" not in (unlocked["listing"].get("seller_fields") or [])
                assert unlocked["listing"].get("title", "") == ""

                # Neither seller_fields nor recorded corrections should feed the placeholder back to the model.
                with SessionLocal() as db:
                    prompt = item_decisions_prompt(db, conv_id)
                assert "Vintage Denim Jacket" not in prompt

                # Regenerate: generation now writes the real title everywhere.
                started_again, error = await _async_call(client, "generate_listings", {
                    "conversation_ids": [conv_id],
                })
                assert not error and started_again["started"] == [conv_id]

                second = await _wait_for_generation(client, conv_id)
                listing = second["listing"]
                expected_title = SANDBOX_LISTING["title"]
                assert listing["title"] == expected_title
                assert "title" not in (listing.get("seller_fields") or [])
                for market in ("ebay", "poshmark", "mercari", "etsy"):
                    market_title = marketplace_text(listing, market, "title")
                    assert market_title == expected_title, (market, market_title)
                    assert "Vintage Denim Jacket" not in market_title
        finally:
            await streaming.reset_generations()

    asyncio.run(scenario())


def test_mcp_generation_runs_no_comps_by_default(monkeypatch, tmp_path):
    """An agent's generate_listings makes no comps calls unless the seller turned comps on (#2631)."""
    import asyncio
    from unittest.mock import AsyncMock

    import httpx

    from anteroom import sandbox
    from anteroom.providers.sandbox import LISTING as SANDBOX_LISTING
    from anteroom.services import listing_generation, streaming, user_settings

    monkeypatch.setenv(sandbox.ENV_VAR, "1")
    monkeypatch.setattr(user_settings, "settings_path", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(listing_generation, "comps_search_available", lambda: True)
    calls = {name: AsyncMock(side_effect=AssertionError(name))
             for name in ("quick_identity_read", "research_comps_for_fields", "research_sold_comps")}
    for name, mock in calls.items():
        monkeypatch.setattr(listing_generation, name, mock)
    _stub_sandbox_categories(monkeypatch, str(SANDBOX_LISTING["category_path"]))

    async def scenario():
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:4318",
            ) as client:
                created, error = await _async_call(client, "create_draft_listing", {"sku": "C1"})
                assert not error, created
                conv_id = created["conversation_id"]
                _added, error = await _async_call(client, "add_listing_photos", {
                    "conversation_id": conv_id, "photos": [{"data": _jpeg()}],
                })
                assert not error
                started, error = await _async_call(client, "generate_listings", {"conversation_ids": [conv_id]})
                assert not error and started["started"] == [conv_id], started
                detail = await _wait_for_generation(client, conv_id)
                assert detail["listing"]["title"] == SANDBOX_LISTING["title"]
        finally:
            await streaming.reset_generations()

    asyncio.run(scenario())
    for mock in calls.values():
        mock.assert_not_awaited()


def test_generate_listings_prepass_uses_constant_sql_queries_for_5_vs_25_drafts(provider):
    """Readiness and photo-role pre-pass runs in O(1) SQL queries regardless of batch size."""
    from sqlalchemy import event

    from anteroom.database import engine
    from anteroom.services import mcp_generation_tools

    def _run(n: int) -> tuple[int, list[str]]:
        with SessionLocal() as db:
            ids: list[str] = []
            for i in range(n):
                cid = f"batch-{n}-{i}"
                db.add(Conversation(id=cid, title=f"Draft {i}", status="draft"))
                db.add(Photo(
                    conversation_id=cid,
                    original_filename="front.jpg",
                    stored_filename=f"batch-{n}-{i}.jpg",
                    mime_type="image/jpeg",
                    size_bytes=123,
                    display_order=0,
                ))
                ids.append(cid)
            db.commit()

        selects: list[str] = []

        def _count(_conn, _cursor, statement, _parameters, _context, _executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                selects.append(statement)

        event.listen(engine, "before_cursor_execute", _count)
        try:
            with SessionLocal() as db:
                result = mcp_generation_tools._generate_listings(db, {"conversation_ids": ids})
        finally:
            event.remove(engine, "before_cursor_execute", _count)
        ready = result["_after"][0]["_anteroom_generation"]["ready"]
        return len(selects), ready

    count_5, ready_5 = _run(5)
    count_25, ready_25 = _run(25)
    assert len(ready_5) == 5
    assert len(ready_25) == 25
    assert count_5 == count_25 == 4


def test_generate_listings_ignores_marketplace_only_photos_and_preserves_order(provider, started):
    """Marketplace-specific photos never count as item photos or skew cover warnings, and input order is preserved."""
    from anteroom.models.marketplace_listing import MarketplaceListing

    client = TestClient(app)
    warn_first = _draft(client, "Warn First", photos=2)
    _add_analysis(warn_first, "1 measurement shot; 2 front view")
    # Add a marketplace-specific photo to warn_first; it must NOT change its item-photo fingerprint or cover index.
    with SessionLocal() as db:
        db.add(Photo(
            conversation_id=warn_first,
            marketplace="ebay",
            original_filename="ebay_only.jpg",
            stored_filename="ebay_only_warn.jpg",
            mime_type="image/jpeg",
            size_bytes=123,
            display_order=0,
        ))
        db.commit()

    market_only = _draft(client, "Market Photo Only", photos=0)
    with SessionLocal() as db:
        db.add(Photo(
            conversation_id=market_only,
            marketplace="ebay",
            original_filename="ebay_only.jpg",
            stored_filename="ebay_only.jpg",
            mime_type="image/jpeg",
            size_bytes=123,
            display_order=0,
        ))
        db.commit()

    clean_mid = _draft(client, "Clean Mid", photos=1)
    live_item = _draft(client, "Live Item", photos=1)
    with SessionLocal() as db:
        db.add(MarketplaceListing(conversation_id=live_item, marketplace="ebay", state="published"))
        db.commit()

    warn_last = _draft(client, "Warn Last", photos=2)
    _add_analysis(warn_last, "1 tag; 2 front view")

    result, error = _call(client, "generate_listings", {
        "conversation_ids": [warn_first, market_only, clean_mid, "missing-id", live_item, warn_last, warn_first],
    })
    assert not error, result
    assert result["started"] == started == [warn_first, clean_mid, warn_last]
    assert [row["conversation_id"] for row in result["skipped"]] == [market_only, "missing-id", live_item]
    assert "No photos" in result["skipped"][0]["reason"]
    assert result["skipped"][1]["reason"] == "Listing not found."
    assert "Live on a marketplace" in result["skipped"][2]["reason"]
    assert [w["conversation_id"] for w in result["warnings"]] == [warn_first, warn_last]
    assert "Make photo 2 the cover" in result["warnings"][0]["message"]
    assert "Make photo 2 the cover" in result["warnings"][1]["message"]
