"""``generate_listings`` with ``read_size_tag`` / ``read_measurements``: read first, then generate."""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from test_mcp_generation_tools import _call, _clean, _draft, _status  # noqa: F401
from test_mcp_reading_tools import FakeProvider, _found

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.conversation import Conversation
from anteroom.routes import chat
from anteroom.services import activity, listing_provider, mcp_generation_tools, mcp_http, measure_read
from anteroom.services.vendoo_import import parse_notes


@pytest.fixture
def client():
    # One event loop for the whole test, so reads started by a call keep running after it answers.
    with TestClient(app) as test_client:
        yield test_client
    mcp_generation_tools._mac_reads.clear()


@pytest.fixture
def listing_model(monkeypatch):
    """A connected listing model; generation itself is replaced by ``generated``."""
    monkeypatch.setattr(listing_provider, "get_listing_provider", lambda: object())


@pytest.fixture
def generated(monkeypatch):
    """Record each draft's Item Details at the moment its generation starts, instead of running a model."""
    seen: dict[str, dict] = {}

    async def generate(conv_id, resume=False):
        with SessionLocal() as db:
            seen[conv_id] = parse_notes(db.get(Conversation, conv_id).notes)

    monkeypatch.setattr(chat, "generate_listing", generate)
    return seen


@pytest.fixture
def photo_model(monkeypatch):
    def use(model):
        monkeypatch.setattr(listing_provider, "get_photo_provider", lambda: model)
        monkeypatch.setattr(listing_provider, "managed_task_provider", lambda _task: None)
        return model
    return use


@pytest.fixture
def yardstick(monkeypatch):
    """The measurement reader's answer, and how many times it ran."""
    calls = {"n": 0, "answer": {"photos_read": 0, "measurements": {}}, "hold": None}

    async def read(_provider, paths, garment, *, conversation_id=None):
        calls["n"] += 1
        calls["garment"] = garment
        if calls["hold"] is not None:
            await asyncio.to_thread(calls["hold"].wait, 10)
        return calls["answer"]

    monkeypatch.setattr(measure_read, "read_measurements", read)
    return calls


def _notes(conv_id) -> dict:
    with SessionLocal() as db:
        return parse_notes(db.get(Conversation, conv_id).notes)


def _set_notes(conv_id, notes: dict) -> None:
    with SessionLocal() as db:
        db.get(Conversation, conv_id).notes = json.dumps(notes)
        db.commit()


def _generation(client, conv_id) -> dict:
    listing, error = _call(client, "get_listing", {"conversation_id": conv_id})
    assert not error, listing
    return listing["generation"]


def _settled(client, conv_id, generated, timeout=10.0) -> dict:
    """The generation field once this draft's reads have settled and its generation started."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        state = _generation(client, conv_id)
        if state["state"] != "reading" and (conv_id in generated or state["state"] == "failed"):
            return state
        time.sleep(0.05)
    raise AssertionError(f"reads for {conv_id} did not settle: {_generation(client, conv_id)}")


def test_the_read_toggles_are_offered_and_off_by_default():
    tool = next(t for t in mcp_http.tool_definitions() if t["name"] == "generate_listings")
    props = tool["inputSchema"]["properties"]
    assert props["read_size_tag"]["default"] is False and props["read_measurements"]["default"] is False
    assert props["garment"]["enum"] == ["top", "pants", "skirt"]
    assert tool["inputSchema"]["required"] == ["conversation_ids"]


def test_without_the_toggles_nothing_is_read(client, listing_model, generated, photo_model, yardstick):
    model = photo_model(FakeProvider([]))
    conv_id = _draft(client)
    result, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]})
    assert not error and result["started"] == [conv_id]
    assert conv_id in generated
    assert model.calls == 0 and yardstick["n"] == 0
    assert "reads" not in _generation(client, conv_id)
    assert READING_NOT_RUNNING(conv_id)


def READING_NOT_RUNNING(conv_id) -> bool:  # noqa: N802 - reads as a sentence in the assertions
    from anteroom.services.mcp_reading_tools import READING_LABEL

    return READING_LABEL not in activity.running(conv_id)


def test_reads_fill_blank_item_details_before_generation_starts(
    client, listing_model, generated, photo_model, yardstick,
):
    photo_model(FakeProvider([_found("M"), _found("M")]))
    yardstick["answer"] = {"photos_read": 1, "measurements": {
        "pitToPit": {"status": "accepted", "value": 21.0},
        "length": {"status": "disagree", "reads": [27, 29]},
    }}
    conv_id = _draft(client)
    _set_notes(conv_id, {"sku": "A4-1"})

    result, error = _call(client, "generate_listings", {
        "conversation_ids": [conv_id], "read_size_tag": True, "read_measurements": True,
    })
    assert not error and result["started"] == [conv_id] and result["published"] is False
    state = _settled(client, conv_id, generated)

    # Generation started only once both reads were saved, and saw them.
    assert generated[conv_id]["size"] == "M"
    assert generated[conv_id]["measurements"]["top"] == {"pitToPit": "21"}
    assert generated[conv_id]["sku"] == "A4-1"
    assert yardstick["garment"] == "top"
    reads = state["reads"]
    assert reads["size_tag"]["outcome"] == "read" and reads["size_tag"]["saved"] is True
    assert reads["measurements"]["outcome"] == "read" and reads["measurements"]["saved"] == {"pitToPit": "21"}
    # A measurement the reads disagreed on is left for the seller, never guessed.
    assert reads["measurements"]["measure_by_hand"] == ["Length", "Sleeve"]
    assert "length" not in _notes(conv_id)["measurements"]["top"]
    assert READING_NOT_RUNNING(conv_id)


def test_the_toggles_are_independent(client, listing_model, generated, photo_model, yardstick):
    model = photo_model(FakeProvider([_found("S"), _found("S")]))
    conv_id = _draft(client)
    _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_size_tag": True})
    state = _settled(client, conv_id, generated)
    assert set(state["reads"]) == {"size_tag"} and model.calls == 2 and yardstick["n"] == 0

    generated.clear()
    yardstick["answer"] = {"photos_read": 1, "measurements": {"waist": {"status": "accepted", "value": 16.0}}}
    other = _draft(client, "Levi's 505 jeans")
    _call(client, "generate_listings", {"conversation_ids": [other], "read_measurements": True, "garment": "pants"})
    state = _settled(client, other, generated)
    assert set(state["reads"]) == {"measurements"} and yardstick["garment"] == "pants" and model.calls == 2
    assert _notes(other)["measurements"]["pants"] == {"waist": "16"}


def test_measurements_wait_for_the_tag_size_so_an_implausible_read_is_flagged(
    client, listing_model, generated, photo_model, monkeypatch,
):
    """A fresh listing has no Item Details size; the tag read must save it before the measurement check."""
    from anteroom.services import mcp_reading_tools, size_tag_read

    photo_model(FakeProvider([]))
    measurement_saved = threading.Event()

    async def read_tag(_provider, _paths):
        # In the old concurrent path the measurement read finishes and saves first;
        # in the fixed order this times out only because measurements have not started.
        deadline = time.monotonic() + 0.25
        while not measurement_saved.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        return {"status": "accepted", "size": "8", "sizes": ["8"]}

    async def read_once(_provider, _photos, _garment, _measures):
        return {"pit_to_pit": 12.5}

    original_fold = mcp_reading_tools._fold_measurements

    def fold(db, conv, garment, reading, save):
        result = original_fold(db, conv, garment, reading, save)
        measurement_saved.set()
        return result

    monkeypatch.setattr(size_tag_read, "read_size_tag", read_tag)
    monkeypatch.setattr(measure_read, "_search_photos", lambda _paths, _workdir: [{"number": 1}])
    monkeypatch.setattr(measure_read, "_read_once", read_once)
    monkeypatch.setattr(mcp_reading_tools, "_fold_measurements", fold)

    conv_id = _draft(client)
    result, error = _call(client, "generate_listings", {
        "conversation_ids": [conv_id], "read_size_tag": True, "read_measurements": True,
    })
    assert not error and result["started"] == [conv_id]
    state = _settled(client, conv_id, generated)

    assert state["reads"]["size_tag"]["outcome"] == "read" and state["reads"]["size_tag"]["saved"] is True
    measurements = state["reads"]["measurements"]
    assert measurements["outcome"] == "ambiguous"
    assert measurements["saved"] == {} and measurements["read"] == {}
    assert measurements["readings"]["pitToPit"]["status"] == "check_by_hand"
    assert measurements["readings"]["pitToPit"]["value"] == 12.5
    assert "below the usual" in measurements["readings"]["pitToPit"]["reason"]
    assert "Check by hand: Pit to Pit — read 12.5 in" in measurements["note"]
    assert generated[conv_id]["size"] == "8"
    assert "measurements" not in _notes(conv_id)


def test_manual_fields_stay_and_a_conflicting_tag_writes_nothing(
    client, listing_model, generated, photo_model, yardstick,
):
    photo_model(FakeProvider([_found("M"), _found("M"), _found("8"), _found("6")]))
    yardstick["answer"] = {"photos_read": 1, "measurements": {"pitToPit": {"status": "accepted", "value": 19.0}}}
    typed = _draft(client, "Typed")
    _set_notes(typed, {"size": "L", "measurements": {"top": {"pitToPit": "22"}}, "garment": "top"})
    _call(client, "generate_listings", {"conversation_ids": [typed], "read_size_tag": True, "read_measurements": True})
    state = _settled(client, typed, generated)
    # The seller's size and measurement stay, and the reading says the tag disagrees.
    assert _notes(typed) == {"size": "L", "measurements": {"top": {"pitToPit": "22"}}, "garment": "top"}
    assert state["reads"]["size_tag"]["saved"] is False and "tag reads M" in state["reads"]["size_tag"]["note"]
    assert state["reads"]["measurements"]["saved"] == {}

    conflicted = _draft(client, "Two tags")
    _call(client, "generate_listings", {"conversation_ids": [conflicted], "read_size_tag": True})
    state = _settled(client, conflicted, generated)
    assert state["reads"]["size_tag"]["outcome"] == "ambiguous"
    assert not _notes(conflicted).get("size")
    # Generation still runs from what Item Details hold.
    assert conflicted in generated


def test_a_failed_read_is_reported_and_generation_still_runs(
    client, listing_model, generated, photo_model, yardstick,
):
    class Stalled:
        name = "openrouter"

        async def vision_chat(self, messages):
            raise RuntimeError("OpenRouter stopped answering while looking at the photos.")
            yield ""  # pragma: no cover

    photo_model(Stalled())
    conv_id = _draft(client)
    _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_size_tag": True, "read_measurements": True})
    state = _settled(client, conv_id, generated)
    assert state["reads"]["size_tag"]["outcome"] == "failed"
    assert "OpenRouter stopped answering" in state["reads"]["size_tag"]["note"]
    assert state["reads"]["measurements"]["outcome"] == "not_found"
    assert conv_id in generated and not _notes(conv_id).get("size")


def test_no_photo_model_fails_the_read_not_the_draft(client, listing_model, generated, photo_model, yardstick):
    photo_model(None)
    conv_id = _draft(client)
    _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_size_tag": True})
    state = _settled(client, conv_id, generated)
    assert state["reads"]["size_tag"] == {"outcome": "failed", "note": "Connect a model in Settings to read size tags from photos."}
    assert conv_id in generated


def test_while_reading_the_draft_says_so_and_is_not_started_twice(
    client, listing_model, generated, photo_model, yardstick,
):
    photo_model(FakeProvider([]))
    hold = threading.Event()
    yardstick["hold"] = hold
    yardstick["answer"] = {"photos_read": 1, "measurements": {"pitToPit": {"status": "accepted", "value": 20.0}}}
    conv_id = _draft(client)
    try:
        _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_measurements": True})
        end = time.monotonic() + 5
        while yardstick["n"] == 0 and time.monotonic() < end:
            time.sleep(0.02)
        assert _generation(client, conv_id) == {"state": "reading"}
        again, error = _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_measurements": True})
        assert not error and again["started"] == [] and again["skipped"][0]["reason"] == "Already generating."
        assert conv_id not in generated
    finally:
        hold.set()
    _settled(client, conv_id, generated)
    assert yardstick["n"] == 1 and generated[conv_id]["measurements"]["top"] == {"pitToPit": "20"}


def test_the_toggles_are_checked(client, listing_model, generated):
    conv_id = _draft(client)
    for arguments, message in [
        ({"read_size_tag": "yes"}, "read_size_tag must be true or false"),
        ({"read_measurements": True, "garment": "hat"}, "garment must be one of"),
        ({"garment": "top"}, "only used with read_measurements"),
    ]:
        refused, error = _call(client, "generate_listings", {"conversation_ids": [conv_id], **arguments})
        assert error and message in refused["error"], refused
    assert generated == {}


def test_a_draft_that_is_not_ready_is_skipped_before_anything_is_read(
    client, listing_model, generated, photo_model, yardstick,
):
    model = photo_model(FakeProvider([]))
    bare = _draft(client, "No photos", photos=0)
    live = _draft(client, "Listed")
    _status(live, "active")
    result, error = _call(client, "generate_listings", {
        "conversation_ids": [bare, live], "read_size_tag": True, "read_measurements": True,
    })
    assert not error and result["started"] == [] and len(result["skipped"]) == 2
    assert model.calls == 0 and yardstick["n"] == 0 and generated == {}


# ---------------------------------------------------------------------------
# Hosted: the reads run inside the seller's durable generate task
# ---------------------------------------------------------------------------

from test_hosted_drafts import BOB, cloud, headers  # noqa: E402, F401
from test_mcp_photo_tools import storage  # noqa: E402, F401
from test_seller_ownership import migration_engine  # noqa: E402, F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: E402, F401


def test_the_hosted_worker_reads_then_generates_and_journals_the_outcome(
    cloud, signing_keys, storage, listing_model, photo_model, yardstick, monkeypatch,  # noqa: F811
):
    from types import SimpleNamespace

    from sqlalchemy.orm import Session

    from anteroom.models.background_task import BackgroundTask
    from anteroom.services import background_tasks as queue, background_worker
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    client, engine = cloud
    made = client.post("/api/settings/mcp-tokens", headers=headers(signing_keys, USER_ID),
                       json={"name": "Lister", "permissions": {"listings": "write"}})
    alice = {"Authorization": f"Bearer {made.json()['token']}"}
    conv_id = _draft(client, extra_headers=alice)
    photo_model(FakeProvider([_found("M"), _found("M")]))
    yardstick["answer"] = {"photos_read": 1, "measurements": {"pitToPit": {"status": "accepted", "value": 21.0}}}

    result, error = _call(client, "generate_listings", {
        "conversation_ids": [conv_id], "read_size_tag": True, "read_measurements": True,
    }, alice)
    assert not error and result["started"] == [conv_id]
    with Session(engine) as db:
        task = db.query(BackgroundTask).filter(BackgroundTask.conversation_id == conv_id).one()
        assert task.payload["reads"] == {"size_tag": True, "measurements": True, "garment": None}
    listing, _ = _call(client, "get_listing", {"conversation_id": conv_id}, alice)
    assert listing["generation"]["state"] == "queued" and "reads" not in listing["generation"]

    seen = {}

    async def generate(conversation_id, resume=False):
        with Session(engine) as db:
            seen["notes"] = parse_notes(db.get(Conversation, conversation_id).notes)

        async def frames():
            yield "data: [DONE]\n\n"
        return SimpleNamespace(body_iterator=frames())

    monkeypatch.setattr(chat, "generate_listing", generate)
    task_id, owner, token = queue.claim(engine)
    assert owner == USER_ID
    with use(for_seller(owner, task_lease=(task_id, token))):
        assert asyncio.run(background_worker._execute(task_id, token)) is False

    # Generation started after both reads were saved, from the seller's own private photos.
    assert seen["notes"]["size"] == "M" and seen["notes"]["measurements"]["top"] == {"pitToPit": "21"}
    listing, _ = _call(client, "get_listing", {"conversation_id": conv_id}, alice)
    reads = listing["generation"]["reads"]
    assert reads["size_tag"]["outcome"] == "read" and reads["measurements"]["outcome"] == "read"
    # Another seller never sees this draft's task.
    other = client.post("/api/settings/mcp-tokens", headers=headers(signing_keys, BOB),
                        json={"name": "Other", "permissions": {"listings": "write"}})
    refused, error = _call(client, "get_listing", {"conversation_id": conv_id},
                           {"Authorization": f"Bearer {other.json()['token']}"})
    assert error and "not found" in refused["error"].lower()


# ---------------------------------------------------------------------------
# Stopped work never saves; later runs report their own outcome
# ---------------------------------------------------------------------------


def test_a_stop_while_reading_on_the_mac_saves_nothing_and_says_cancelled(
    client, listing_model, generated, photo_model, yardstick,
):
    from anteroom.services import streaming

    photo_model(FakeProvider([]))
    hold = threading.Event()
    yardstick["hold"] = hold
    yardstick["answer"] = {"photos_read": 1, "measurements": {"pitToPit": {"status": "accepted", "value": 20.0}}}
    conv_id = _draft(client)
    _set_notes(conv_id, {"sku": "A4-1"})

    async def finished_run(run):
        return None

    async def earlier_run():
        run = streaming.start_generation(conv_id, finished_run)
        await run.task

    try:
        # An earlier generation finished: its "completed" must not stand in for the stopped one.
        client.portal.call(earlier_run)
        assert _generation(client, conv_id)["state"] == "completed"
        _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_measurements": True})
        end = time.monotonic() + 5
        while yardstick["n"] == 0 and time.monotonic() < end:
            time.sleep(0.02)
        assert _generation(client, conv_id) == {"state": "reading"}
        assert client.post(f"/api/conversations/{conv_id}/stop").status_code == 200
        end = time.monotonic() + 5
        while _generation(client, conv_id)["state"] == "reading" and time.monotonic() < end:
            time.sleep(0.02)
        assert _generation(client, conv_id) == {"state": "cancelled"}
        # The read that was still running when Stop came finishes, and must save nothing.
        hold.set()
        time.sleep(0.3)
        assert _generation(client, conv_id) == {"state": "cancelled"}
        assert conv_id not in generated
        assert _notes(conv_id) == {"sku": "A4-1"}
    finally:
        hold.set()
        client.portal.call(streaming.reset_generations)


def test_a_save_asked_to_stop_commits_nothing():
    from time import monotonic

    from anteroom.services import mcp_reading_tools

    client = TestClient(app)
    conv_id = _draft(client, photos=0)
    reading = {"photos_read": 1, "status": "accepted", "size": "M", "sizes": ["M"]}
    with SessionLocal() as db, pytest.raises(TimeoutError):
        mcp_reading_tools._settle(
            db, conv_id, lambda db, conv: mcp_reading_tools._fold_size(db, conv, reading, True),
            monotonic() + 60, lambda: True)
    assert not _notes(conv_id).get("size")


def test_a_later_generation_reports_its_own_outcome_not_an_old_read_failure(
    client, listing_model, photo_model, yardstick, monkeypatch,
):
    from fastapi import HTTPException

    from anteroom.services import streaming

    photo_model(FakeProvider([_found("M"), _found("M")]))

    async def refuses(conv_id, resume=False):
        raise HTTPException(400, "Connect an AI provider in Settings first.")

    monkeypatch.setattr(chat, "generate_listing", refuses)
    conv_id = _draft(client)
    _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_size_tag": True})
    end = time.monotonic() + 5
    while _generation(client, conv_id)["state"] in ("reading", "idle") and time.monotonic() < end:
        time.sleep(0.02)
    failed = _generation(client, conv_id)
    assert failed["state"] == "failed" and failed["error"] == "Connect an AI provider in Settings first."
    assert failed["reads"]["size_tag"]["outcome"] == "read"

    async def finished_run(run):
        return None

    async def generate_in_anteroom():
        run = streaming.start_generation(conv_id, finished_run)
        await run.task

    try:
        # The seller presses Generate in Anteroom afterwards and it completes.
        client.portal.call(generate_in_anteroom)
        assert _generation(client, conv_id) == {"state": "completed"}

        # And generate_listings without reads forgets the earlier reads too.
        _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_size_tag": True})
        end = time.monotonic() + 5
        while _generation(client, conv_id).get("error") is None and time.monotonic() < end:
            time.sleep(0.02)
        assert "reads" in _generation(client, conv_id)
        recorded = []

        async def starts(conv_id, resume=False):
            recorded.append(conv_id)

        monkeypatch.setattr(chat, "generate_listing", starts)
        result, error = _call(client, "generate_listings", {"conversation_ids": [conv_id]})
        assert not error and result["started"] == [conv_id] == recorded
        assert "reads" not in _generation(client, conv_id)
    finally:
        client.portal.call(streaming.reset_generations)


def test_a_hosted_stop_while_reading_saves_nothing(
    cloud, signing_keys, storage, listing_model, photo_model, yardstick, monkeypatch,  # noqa: F811
):
    from sqlalchemy.orm import Session

    from anteroom.services import background_tasks as queue, background_worker
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.hosted_database import SellerDatabaseSession
    from anteroom.services.service_context import use

    client, engine = cloud
    made = client.post("/api/settings/mcp-tokens", headers=headers(signing_keys, USER_ID),
                       json={"name": "Lister", "permissions": {"listings": "write"}})
    alice = {"Authorization": f"Bearer {made.json()['token']}"}
    conv_id = _draft(client, extra_headers=alice)
    photo_model(FakeProvider([]))
    yardstick["answer"] = {"photos_read": 1, "measurements": {"pitToPit": {"status": "accepted", "value": 21.0}}}
    _call(client, "generate_listings", {"conversation_ids": [conv_id], "read_measurements": True}, alice)
    task_id, owner, token = queue.claim(engine)

    async def stopped_while_reading(_provider, paths, garment, *, conversation_id=None):
        # The seller presses Stop while the photos are being read.
        with SellerDatabaseSession(user_id=owner, bind=engine) as db:
            queue.cancel(db, task_id)
        return yardstick["answer"]

    monkeypatch.setattr(measure_read, "read_measurements", stopped_while_reading)
    generated = []

    async def generate(conversation_id, resume=False):
        generated.append(conversation_id)
        raise AssertionError("a stopped task must not generate")

    monkeypatch.setattr(chat, "generate_listing", generate)
    with use(for_seller(owner, task_lease=(task_id, token))), pytest.raises(queue.TaskLeaseExpired):
        asyncio.run(background_worker._execute(task_id, token))
    assert generated == []
    with Session(engine) as db:
        notes = parse_notes(db.get(Conversation, conv_id).notes)
    assert "measurements" not in notes
    listing, _ = _call(client, "get_listing", {"conversation_id": conv_id}, alice)
    assert "reads" not in listing["generation"]


def test_mac_read_outcomes_are_bounded(monkeypatch):
    monkeypatch.setattr(mcp_generation_tools, "_MAC_READS_KEEP", 2)
    mcp_generation_tools._mac_reads.clear()
    try:
        for conv_id in ("conv-r1", "conv-r2", "conv-r3"):
            mcp_generation_tools.record_mac_reads(conv_id, {"conv": conv_id})
        assert list(mcp_generation_tools._mac_reads) == ["conv-r2", "conv-r3"]
        mcp_generation_tools.forget_mac_reads("conv-r2")
        assert list(mcp_generation_tools._mac_reads) == ["conv-r3"]
    finally:
        mcp_generation_tools._mac_reads.clear()
