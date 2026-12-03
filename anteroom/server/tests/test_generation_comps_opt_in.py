"""Sold and live comps during generation are an opt-in, off by default (#2631)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import jwks, signing_keys  # noqa: F401
from anteroom.database import Base, load_models
from anteroom.main import app
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import chat_prompts, listing_persistence, user_settings
from worker_sessions import memory_engine, worker_sessions

ROUTE = "/api/settings/generation-comps"


@pytest.fixture
def mac_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(user_settings, "settings_path", lambda: tmp_path / "settings.json")
    return tmp_path / "settings.json"


def test_mac_switch_is_off_until_the_seller_turns_it_on(mac_settings):
    client = TestClient(app)
    assert client.get(ROUTE).json() == {"ok": True, "enabled": False, "available": True, "unavailable_reason": None}
    assert user_settings.generation_comps_enabled() is False
    assert client.put(ROUTE, json={"enabled": True}).json()["enabled"] is True
    assert user_settings.generation_comps_enabled() is True
    assert client.put(ROUTE, json={"enabled": False}).json()["enabled"] is False
    assert user_settings.generation_comps_enabled() is False
    assert client.put(ROUTE, json={"enabled": "yes"}).status_code == 422


def test_hosted_seller_cannot_turn_on_paid_comps_without_a_reviewed_rate(monkeypatch):
    # A hosted seller with a value saved by any earlier build still gets no comps.
    stored = {user_settings.GENERATION_COMPS_KEY: True}
    context = SimpleNamespace(settings=SimpleNamespace(read=lambda: stored, update=pytest.fail))
    monkeypatch.setattr("anteroom.services.service_context.current", lambda: context)
    assert user_settings.generation_comps_enabled() is False
    assert user_settings.get_generation_comps()["available"] is False
    with pytest.raises(ValueError, match="not available on hosted plans"):
        user_settings.set_generation_comps(True)


def test_hosted_route_reports_unavailable_and_refuses_to_enable(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    for auth in (headers(signing_keys), headers(signing_keys, BOB)):
        state = client.get(ROUTE, headers=auth).json()
        assert state["enabled"] is False and state["available"] is False
        assert "Smart Credits" in state["unavailable_reason"]
        refused = client.put(ROUTE, headers=auth, json={"enabled": True})
        assert refused.status_code == 409
        assert client.put(ROUTE, headers=auth, json={"enabled": False}).json()["enabled"] is False
    assert client.get(ROUTE).status_code == 401


@pytest.fixture
def db():
    load_models()
    engine = memory_engine()
    Base.metadata.create_all(engine)
    with worker_sessions(engine), Session(engine) as db:
        yield db
    engine.dispose()


@pytest.mark.parametrize("saved", [None, False, True])
def test_first_chat_photo_read_searches_comps_only_when_turned_on(db, mac_settings, monkeypatch, saved):
    if saved is not None:
        user_settings.set_generation_comps(saved)
    monkeypatch.setattr("anteroom.services.marketplaces.get_selected_marketplaces", lambda: [])
    repo = ConversationRepo(db)
    conv = repo.create(title="Item")
    listing_persistence.add_photo(db, conv.id, "a.jpg", "a.jpg", "image/jpeg", 10)
    monkeypatch.setattr(chat_prompts, "get_photo_provider", lambda: object())
    monkeypatch.setattr(chat_prompts, "photo_store", lambda: SimpleNamespace(local_paths=lambda names: names))
    monkeypatch.setattr(chat_prompts, "analyze_photos_with_tag_retry", AsyncMock(return_value={}))
    monkeypatch.setattr(chat_prompts, "require_photo_analysis", lambda _result: ({}, "Photo analysis:\n- brand: Fixture\n- category: T-Shirt"))
    comps = AsyncMock(return_value="Sold comps:\n- Similar tees sold $12-$18")
    monkeypatch.setattr(chat_prompts, "research_sold_comps", comps)

    messages = asyncio.run(chat_prompts.build_chat_messages(conv.id, "What is this?"))

    prompt = "\n".join(str(message["content"]) for message in messages)
    stored = [message.text for message in repo.get_messages(conv.id)]
    if saved:
        comps.assert_awaited_once()
        assert "Similar tees sold $12-$18" in prompt
        assert any(text.startswith("Sold comps:") for text in stored)
    else:
        comps.assert_not_awaited()
        assert "Sold comps" not in prompt
        assert not any(text.startswith("Sold comps:") for text in stored)
