import json

import pytest

from anteroom.providers.chat_completions import parse_evidence


def evidence():
    result = {name: {"value": "", "confidence": "low"} for name in (
        "brand", "size", "color", "material", "style", "graphic", "category", "department",
    )}
    result["size"]["source"] = "unreadable"
    result.update(condition={"value": "unknown", "photoReview": [], "visibleFlaws": []}, measurements=[], uncertainties=[],
                  tag_text={"brand_label": "", "size_tag": "", "care_tag": "", "rn_number": ""})
    return result


@pytest.mark.parametrize("field", ["tag_text", "uncertainties"])
def test_rejects_misspelled_photo_fields(field):
    reply = evidence()
    reply["misspelled_" + field] = reply.pop(field)
    result = parse_evidence(json.dumps(reply))
    assert result.get("error")
    assert result["evidence"] == {}


@pytest.mark.parametrize("field,value", [("style", "soft cotton"), ("measurements", "36 inches"),
                                         ("condition", {"value": "good", "visibleFlaws": "none"})])
def test_rejects_invalid_photo_field_types(field, value):
    reply = evidence()
    reply[field] = value
    assert parse_evidence(json.dumps(reply)).get("error")


def test_accepts_complete_unknowns_without_filling_them():
    reply = evidence()
    assert parse_evidence(json.dumps(reply)) == {"evidence": reply}


def test_accepts_evidence_wrapped_in_an_evidence_key():
    # A common reply shape; listing generation unwraps it too (normalize_evidence).
    reply = evidence()
    assert parse_evidence(json.dumps({"evidence": reply})) == {"evidence": reply}


def test_reads_numeric_sizes_and_measurements_as_text():
    reply = evidence()
    reply["size"] = {"value": 32, "source": "tag", "confidence": "high"}
    reply["measurements"] = [{"label": "pit to pit", "value": 22.5, "source": "ruler"}]
    result = parse_evidence(json.dumps(reply))
    assert not result.get("error")
    assert result["evidence"]["size"]["value"] == "32"
    assert result["evidence"]["measurements"][0]["value"] == "22.5"


def test_still_rejects_a_boolean_value():
    reply = evidence()
    reply["brand"] = {"value": True, "confidence": "low"}
    assert parse_evidence(json.dumps(reply)).get("error")


def test_accepts_null_optional_slab_label():
    # Gemini Flash Lite often sets optional slab_label to null on apparel.
    reply = evidence()
    reply["slab_label"] = None
    result = parse_evidence(json.dumps(reply))
    assert not result.get("error")
    assert "slab_label" not in result["evidence"]


def test_normalizes_near_miss_shapes_from_vision_models():
    reply = evidence()
    reply["tag_text"] = {
        "brand_label": "Levi's",
        "size_tag": None,
        "care_tag": None,
        "rn_number": 15763,
    }
    reply["slab_label"] = {
        "grader": "PSA",
        "grade": None,
        "certification_number": 90421,
    }
    reply["condition"]["visibleFlaws"] = [
        "faint ink mark near hem",
        {"description": "small pinhole", "location": "back", "count": 1, "photos": [2]},
    ]
    reply["measurements"] = [
        {"label": "waist", "value": None, "source": "unreadable"},
        {"label": "inseam", "value": 30.5, "source": None},
    ]
    reply["uncertainties"] = [
        {"field": "material", "issue": None},
    ]

    result = parse_evidence(json.dumps(reply))
    assert "error" not in result
    ev = result["evidence"]
    assert ev["tag_text"] == {
        "brand_label": "Levi's",
        "size_tag": "",
        "care_tag": "",
        "rn_number": "15763",
    }
    assert ev["slab_label"] == {
        "grader": "PSA",
        "grade": "",
        "certification_number": "90421",
    }
    assert ev["condition"]["visibleFlaws"][0] == {"description": "faint ink mark near hem"}
    assert ev["measurements"] == [
        {"label": "waist", "value": "", "source": "unreadable"},
        {"label": "inseam", "value": "30.5", "source": ""},
    ]
    assert ev["uncertainties"] == [{"field": "material", "issue": ""}]


def test_logs_sanitized_schema_path_once_without_model_text(caplog):
    import logging

    reply = evidence()
    reply["brand"] = {"value": True, "confidence": "high"}
    reply["tag_text"]["brand_label"] = "PRIVATE_SELLER_LABEL_TEXT_12345"

    with caplog.at_level(logging.WARNING, logger="anteroom.providers.chat_completions"):
        result = parse_evidence(json.dumps(reply))

    assert result.get("error")
    assert result["evidence"] == {}
    records = [r for r in caplog.records if "photo evidence" in r.getMessage().lower()]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "$.brand.value" in message
    assert "type" in message
    assert "PRIVATE_SELLER_LABEL_TEXT_12345" not in message


def test_failed_generation_does_not_triple_log_operator_errors(caplog, monkeypatch):
    import asyncio
    import logging
    from types import SimpleNamespace

    from anteroom.services import background_worker
    from anteroom.services.background_loop import BackgroundLoop
    from anteroom.services.listing_generate import photo_analysis_failure

    async def fake_execute(task_id, token):
        raise background_worker._ReportedDraftTaskFailure("already emitted error event")

    finished: list[tuple[str, str, str | None]] = []

    monkeypatch.setattr(background_worker, "_execute", fake_execute)
    monkeypatch.setattr(background_worker.queue, "finish", lambda tid, tok, error=None: finished.append((tid, tok, error)))
    monkeypatch.setattr(background_worker, "for_seller", lambda owner, task_lease=None: SimpleNamespace(
        task_outcome={}, spawned_tasks=set(),
    ))
    monkeypatch.setattr(background_worker, "use", lambda ctx: _NullContext(ctx))

    loop = BackgroundLoop("test-heartbeat")
    try:
        with caplog.at_level(logging.ERROR):
            err = photo_analysis_failure("The AI returned incomplete or malformed photo evidence.")
            assert getattr(err, "logged", False) is True
            asyncio.run(background_worker.run_claimed("task-1", "seller-1", "tok-1", heartbeat_loop=loop))
    finally:
        loop.stop()

    assert finished == [("task-1", "tok-1", "The draft task stopped. Review the saved draft and try again.")]
    error_messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(error_messages) == 1
    assert "photo analysis failed" in error_messages[0]
    assert not any("Draft task failed" in msg for msg in error_messages)


def test_unexpected_draft_task_exception_still_logs_error(caplog, monkeypatch):
    import asyncio
    import logging
    from types import SimpleNamespace

    from anteroom.services import background_worker
    from anteroom.services.background_loop import BackgroundLoop

    async def fake_execute(task_id, token):
        raise ValueError("unexpected worker bug")

    finished: list[tuple[str, str, str | None]] = []

    monkeypatch.setattr(background_worker, "_execute", fake_execute)
    monkeypatch.setattr(background_worker.queue, "finish", lambda tid, tok, error=None: finished.append((tid, tok, error)))
    monkeypatch.setattr(background_worker, "for_seller", lambda owner, task_lease=None: SimpleNamespace(
        task_outcome={}, spawned_tasks=set(),
    ))
    monkeypatch.setattr(background_worker, "use", lambda ctx: _NullContext(ctx))

    loop = BackgroundLoop("test-heartbeat")
    try:
        with caplog.at_level(logging.ERROR):
            asyncio.run(background_worker.run_claimed("task-2", "seller-1", "tok-2", heartbeat_loop=loop))
    finally:
        loop.stop()

    assert finished == [("task-2", "tok-2", "The draft task stopped. Review the saved draft and try again.")]
    error_messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("Draft task failed (ValueError at " in msg for msg in error_messages)


class _NullContext:
    def __init__(self, ctx):
        self.ctx = ctx

    def __enter__(self):
        return self.ctx

    def __exit__(self, *args):
        return False
