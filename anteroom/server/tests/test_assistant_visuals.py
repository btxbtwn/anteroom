"""Tests for structured read-only visual blocks in business assistant answers."""

from __future__ import annotations

import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from anteroom.database import get_db
from anteroom.models.conversation import Conversation
from anteroom.routes import assistant as assistant_route
from anteroom.services import assistant_memory, assistant_visuals, business_assistant


@pytest.fixture
def workspace(migrated_engine):
    session_factory = sessionmaker(bind=migrated_engine, autocommit=False, autoflush=False)
    db = session_factory()
    app = FastAPI()
    app.include_router(assistant_route.router)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        yield db, client
    db.close()


def test_visuals_fence_is_held_back_during_streaming_and_peeled_cleanly():
    assert assistant_memory.visible_text("Sales rose 18%.\n```vis") == "Sales rose 18%.\n"
    assert assistant_memory.visible_text('Sales rose 18%.\n```visuals\n[{"type":"metric_strip"}]') == "Sales rose 18%.\n"

    words, memory, changes, automation, visuals = assistant_memory.peel(
        'Sales rose 18%.\n'
        '```visuals\n[{"type": "metric_strip", "metrics": [{"label": "Revenue", "value": "$1,420"}]}]\n```\n'
        '```memory\n[{"op": "add", "text": "Tracks monthly revenue."}]\n```'
    )
    assert words == "Sales rose 18%."
    assert changes is None
    assert automation is None
    assert visuals is not None and json.loads(visuals)[0]["type"] == "metric_strip"
    assert memory is not None and json.loads(memory)[0]["op"] == "add"


def test_parse_validates_all_block_types_and_strips_unknown_listing_ids(workspace):
    db, _client = workspace
    real = Conversation(id="listing-real-1", title="Patagonia Fleece")
    db.add(real)
    db.commit()

    payload = json.dumps([
        {
            "type": "metric_strip",
            "title": "Last month",
            "metrics": [
                {"label": "Revenue", "value": "$1,420", "change": "+18%", "tone": "positive", "hint": "28 sales"},
                {"label": "Margin", "value": "46%", "tone": "invalid-tone"},
                {"label": "Missing value"},
            ],
        },
        {
            "type": "bar_chart",
            "title": "Profit by brand",
            "unit": "currency",
            "note": "Sales with cost recorded",
            "bars": [
                {"label": "Patagonia", "value": 420.5, "detail": "12 sales", "listing_id": "listing-real-1"},
                {"label": "Clearance", "value": -15.25, "listing_id": "listing-invented"},
                {"label": "Bad bool", "value": True},
                {"label": "Bad NaN", "value": "NaN"},
            ],
        },
        {
            "type": "listing_table",
            "title": "Longest listed",
            "columns": ["Title", "Asking", "Days"],
            "rows": [
                {"listing_id": "listing-real-1", "cells": ["Patagonia Fleece", "$48", "142d", "extra"]},
                {"listing_id": "listing-fake", "cells": ["Mystery Jacket", "$30"]},
            ],
        },
    ])

    blocks = assistant_visuals.parse(db, payload)
    assert blocks is not None
    assert len(blocks) == 3

    metric_strip = blocks[0]
    assert metric_strip["type"] == "metric_strip"
    assert len(metric_strip["metrics"]) == 2
    assert metric_strip["metrics"][0]["tone"] == "positive"
    assert metric_strip["metrics"][1]["tone"] == "neutral"

    bar_chart = blocks[1]
    assert bar_chart["type"] == "bar_chart"
    assert bar_chart["unit"] == "currency"
    assert len(bar_chart["bars"]) == 2
    assert bar_chart["bars"][0]["listing_id"] == "listing-real-1"
    assert "listing_id" not in bar_chart["bars"][1]
    assert bar_chart["bars"][1]["value"] == -15.25

    table = blocks[2]
    assert table["type"] == "listing_table"
    assert table["rows"][0] == {"listing_id": "listing-real-1", "cells": ["Patagonia Fleece", "$48", "142d"]}
    assert table["rows"][1] == {"cells": ["Mystery Jacket", "$30", ""]}


def test_parse_enforces_caps_and_drops_malformed_blocks(workspace):
    db, _client = workspace
    assert assistant_visuals.parse(db, "not json") is None
    assert assistant_visuals.parse(db, json.dumps([{"type": "unknown"}])) is None
    # A bar chart with fewer than 2 valid bars is dropped.
    assert assistant_visuals.parse(db, json.dumps([
        {"type": "bar_chart", "bars": [{"label": "Only one", "value": 10}]}
    ])) is None

    # Caps at MAX_BLOCKS even when an invalid block appears earlier.
    many = [{"type": "unknown"}] + [
        {"type": "metric_strip", "metrics": [{"label": f"M{i}", "value": str(i)}]}
        for i in range(5)
    ]
    blocks = assistant_visuals.parse(db, json.dumps(many))
    assert blocks is not None
    assert len(blocks) == assistant_visuals.MAX_BLOCKS


def test_visuals_persist_and_return_in_message_view(workspace):
    db, client = workspace
    visuals = [
        {"type": "metric_strip", "metrics": [{"label": "Revenue", "value": "$900", "tone": "neutral"}]}
    ]
    saved = business_assistant.add_message(db, "assistant", "Revenue was $900.", visuals=visuals)
    view = business_assistant.message_view(saved)
    assert view["visuals"] == visuals

    response = client.get("/api/assistant/messages")
    assert response.status_code == 200
    assert response.json()[-1]["visuals"] == visuals


def test_streaming_answer_peels_visuals_and_never_leaks_raw_json():
    import asyncio

    class FakeProvider:
        async def chat(self, _messages, stream=True):
            chunks = [
                "Last month ",
                "was up 18%.\n```vis",
                'uals\n[{"type": "metric_strip", "metrics": [{"label": "Revenue", "value": "$1,420"}]}]\n```',
            ]
            for chunk in chunks:
                yield chunk

    shop = business_assistant.Shop(brief="", tables={})

    async def collect():
        return [item async for item in business_assistant.answer(FakeProvider(), [], shop)]

    events = asyncio.run(collect())
    text_out = "".join(text for kind, text in events if kind == "text")
    visual_events = [text for kind, text in events if kind == "visuals"]
    assert text_out.strip() == "Last month was up 18%."
    assert "```" not in text_out
    assert len(visual_events) == 1
    assert json.loads(visual_events[0])[0]["type"] == "metric_strip"


def test_visuals_only_reply_saves_with_fallback_note(workspace, monkeypatch):
    import asyncio
    from anteroom.services.streaming import GenerationRun

    db, _client = workspace

    class VisualsOnlyProvider:
        name = "test"
        listing_model = "test-model"

        async def chat(self, _messages, stream=True):
            yield '```visuals\n[{"type": "metric_strip", "metrics": [{"label": "Revenue", "value": "$500"}]}]\n```'

    monkeypatch.setattr(assistant_route, "SessionLocal", lambda: db)
    # Keep the fixture session open when _prepare/_parse_visuals/_save_answer finish.
    monkeypatch.setattr(db, "close", lambda: None)

    run = GenerationRun()
    error = asyncio.run(assistant_route._answer(run, VisualsOnlyProvider(), "Show revenue"))
    assert error is None

    saved = business_assistant.list_messages(db)[-1]
    assert saved.role == "assistant"
    assert "**Revenue:** $500" in saved.text
    assert saved.visuals == [
        {"type": "metric_strip", "metrics": [{"label": "Revenue", "value": "$500", "tone": "neutral"}]}
    ]


def test_saved_visuals_are_included_in_follow_up_conversation_history(workspace):
    db, _client = workspace
    real = Conversation(id="listing-hist-1", title="Patagonia Fleece")
    db.add(real)
    db.commit()

    thread = business_assistant.create_thread(db)
    business_assistant.add_message(db, "user", "Show my oldest listings", thread_id=thread.id)
    business_assistant.add_message(
        db,
        "assistant",
        "Here are your oldest items.",
        visuals=[
            {
                "type": "listing_table",
                "title": "Longest listed",
                "columns": ["Title", "Days"],
                "rows": [{"listing_id": "listing-hist-1", "cells": ["Patagonia Fleece", "142d"]}],
            }
        ],
        thread_id=thread.id,
    )
    business_assistant.add_message(db, "user", "Explain the first item", thread_id=thread.id)

    shop = business_assistant.Shop(brief="", tables={})
    messages = business_assistant.build_messages(db, "Explain the first item", shop, thread.id)
    assistant_turn = next(msg for msg in messages if msg["role"] == "assistant")
    assert "Patagonia Fleece" in assistant_turn["content"]
    assert "#listing-listing-hist-1" in assistant_turn["content"]
    assert "142d" in assistant_turn["content"]


