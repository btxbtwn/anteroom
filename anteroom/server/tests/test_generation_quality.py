"""Quality regressions for scoped repair, durable context, and canonical retrieval."""
import asyncio
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm import Session

from anteroom.services import listing_persistence
from anteroom.database import Base, load_models
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import chat_prompts, item_context, listing_generate, skill_formulas
from anteroom.services.catalog_index import relevant_skill_rules
from anteroom.services.generation_eval import evaluate_outputs
from anteroom.services.text_retrieval import rank_texts
from worker_sessions import memory_engine, worker_sessions

BASE = {
    "title": "Fixture M Casual T-Shirt Blue Regular",
    "description": "Casual blue cotton tee with a classic fit.\n\nMeasurements: See photos for measurements.",
    "brand": "Fixture", "size": "M", "price": 29, "condition": "Pre-Owned - Good",
    "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
    "department": "Women", "weight_lb": 0, "weight_oz": 8, "package_dimensions_in": "13x10x3",
    "ebay_specifics": {"material": "Cotton"}, "primaryColor": "Blue",
}


@pytest.fixture
def db():
    load_models()
    engine = memory_engine()
    Base.metadata.create_all(engine)
    with worker_sessions(engine), Session(engine) as db:
        yield db
    engine.dispose()


@pytest.fixture(autouse=True)
def no_markets(monkeypatch):
    monkeypatch.setattr("anteroom.services.marketplaces.get_selected_marketplaces", lambda: [])


def repair(monkeypatch, listing, operations):
    reply = operations if isinstance(operations, str) else json.dumps(operations)
    call = AsyncMock(return_value=reply)
    monkeypatch.setattr(listing_generate, "collect_provider_text", call)
    result = asyncio.run(listing_generate.fill_validation_gaps(
        object(), listing, analysis="Photo analysis: " + "evidence " * 2000, notes="Seller notes " * 1000))
    return result, call


def test_repair_leaves_size_rows_alone_under_a_locked_general_size(monkeypatch):
    """A native size row emptied because it doesn't offer the seller's size stays a gap for the seller."""
    listing = {**copy.deepcopy(BASE), "price": -1, "size": "XL", "seller_fields": ["size"],
               "ebay_specifics": {"Size": ""}, "mercari_specifics": {"nativeSizeId": ""}}

    def blockers(snapshot):
        price = [] if (snapshot.get("price") or 0) > 0 else [{"field": "price", "message": "Price must be above 0."}]
        return price + [{"field": path, "message": "Choose a size."}
                        for path in ("ebay_specifics.Size", "mercari_specifics.nativeSizeId", "depop_specifics.size")]
    monkeypatch.setattr(listing_generate, "_validation_blockers", blockers)
    call = AsyncMock(return_value=json.dumps([{"op": "replace", "path": "/price", "value": 29}]))
    monkeypatch.setattr(listing_generate, "collect_provider_text", call)
    result = asyncio.run(listing_generate.fill_validation_gaps(object(), listing))
    assert json.loads(call.await_args.args[1][-1]["content"])["allowed_paths"] == ["/price"]
    assert result["ebay_specifics"]["Size"] == "" and result["price"] == 29


def test_repair_can_fill_marketplace_size_ids_when_the_seller_cleared_general_size(monkeypatch):
    """A cleared General Size is locked but sets no size; marketplace size rows stay repairable."""
    listing = {**copy.deepcopy(BASE), "price": -1, "size": "", "seller_fields": ["size"], "mercari_specifics": {"nativeSizeId": ""}}
    monkeypatch.setattr(listing_generate, "_validation_blockers", lambda snapshot: [
        {"field": "price", "message": "Price must be above 0."}, {"field": "size", "message": "Choose a size."},
        {"field": "mercari_specifics.nativeSizeId", "message": "Choose a size."}])
    call = AsyncMock(return_value=json.dumps([{"op": "replace", "path": "/price", "value": 29}]))
    monkeypatch.setattr(listing_generate, "collect_provider_text", call)
    asyncio.run(listing_generate.fill_validation_gaps(object(), listing))
    allowed = json.loads(call.await_args.args[1][-1]["content"])["allowed_paths"]
    # General Size itself stays the seller's; the Mercari size ID is still repairable.
    assert allowed == ["/price", "/mercari_specifics/nativeSizeId"]


def test_repair_changes_only_failed_fields_and_keeps_valid_json_payload(monkeypatch):
    original = {**copy.deepcopy(BASE), "price": -1, "sku": "seller-sku", "seller_fields": ["sku"]}
    result, call = repair(monkeypatch, original, [{"op": "replace", "path": "/price", "value": 29}])
    assert result == {**original, "price": 29}
    assert original["price"] == -1
    payload = json.loads(call.await_args.args[1][-1]["content"])
    assert payload["allowed_paths"] == ["/price"]
    assert payload["photo_analysis"].startswith("Photo analysis")


@pytest.mark.parametrize("tag", ["XL / TG", "0"])
def test_repair_never_fills_a_size_slot_when_the_tag_gave_one(monkeypatch, tag):
    listing = {**copy.deepcopy(BASE), "price": -1, "size": tag, "mercari_specifics": {"size": "", "nativeSizeId": ""}, "ebay_specifics": {"Size": ""}}
    def blockers(snapshot):
        # The price blocker clears once the repair sets a valid price; the size gaps stay.
        price = [] if (snapshot.get("price") or 0) > 0 else [{"field": "price", "message": "Price must be above 0."}]
        return price + [{"field": path, "message": "Choose a size."}
                        for path in ("size", "mercari_specifics.size", "mercari_specifics.nativeSizeId", "ebay_specifics.Size")]
    monkeypatch.setattr(listing_generate, "_validation_blockers", blockers)
    call = AsyncMock(return_value=json.dumps([{"op": "replace", "path": "/price", "value": 29}]))
    monkeypatch.setattr(listing_generate, "collect_provider_text", call)
    result = asyncio.run(listing_generate.fill_validation_gaps(object(), listing, notes=json.dumps({"size": tag})))
    assert json.loads(call.await_args.args[1][-1]["content"])["allowed_paths"] == ["/price"]
    assert result["mercari_specifics"]["size"] == "" and result["price"] == 29


@pytest.mark.parametrize("reply", [
    [{"op": "replace", "path": "/price", "value": 29}, {"op": "replace", "path": "/title", "value": "Unsolicited"}],
    [{"op": "replace", "path": "/price", "value": "not a number"}],
    [{"op": "remove", "path": "/price"}],
    [{"op": "replace", "path": "/seller_fields", "value": []}],
    BASE,
])
def test_repair_rejects_out_of_scope_or_invalid_replies(monkeypatch, reply):
    result, _call = repair(monkeypatch, {**BASE, "price": -1}, reply)
    assert result is None


def test_repair_does_not_touch_seller_owned_invalid_value(monkeypatch):
    result, call = repair(monkeypatch, {**BASE, "price": -1, "seller_fields": ["price"]},
                          [{"op": "replace", "path": "/price", "value": 29}])
    assert result is None
    call.assert_not_awaited()


def test_nested_repair_preserves_sibling_fields(monkeypatch):
    original = {**BASE, "ebay_specifics": {"Pattern": "Invalid", "material": "Cotton"}}
    def blockers(listing):
        return [] if listing["ebay_specifics"]["Pattern"] == "Solid" else [{"field": "ebay_specifics.Pattern", "message": "Invalid option"}]
    monkeypatch.setattr(listing_generate, "_validation_blockers", blockers)
    result, _call = repair(monkeypatch, original, [{"op": "replace", "path": "/ebay_specifics/Pattern", "value": "Solid"}])
    assert result["ebay_specifics"] == {"Pattern": "Solid", "material": "Cotton"}


def test_chat_keeps_old_relevant_seller_evidence_and_saved_clears(db):
    repo = ConversationRepo(db)
    conv = repo.create(title="Item")
    old = repo.add_message(conv.id, "user", "The hem stain is permanent; keep that flaw.")
    for index in range(45):
        repo.add_message(conv.id, "system", f"Background status {index}")
    listing_persistence.save_revision(db, conv.id, {**BASE, "depop_specifics": {"style": []},
                                          "seller_fields": ["depop_specifics.style", "price"]}, source="user_form")
    messages = asyncio.run(chat_prompts.build_chat_messages(conv.id, "Describe the hem stain"))
    assert any(message["content"] == old.text for message in messages)
    assert '"depop_specifics.style": []' in messages[0]["content"]
    assert '"price": 29' in messages[0]["content"]
    assert "Saved seller decisions" in messages[0]["content"]


def test_seller_history_budget_preserves_relevant_old_message(db):
    repo = ConversationRepo(db)
    conv = repo.create(title="Item")
    relevant = repo.add_message(conv.id, "user", "Exact inseam is 31 inches; the label says 32.")
    for index in range(30):
        repo.add_message(conv.id, "user", f"Unrelated color discussion {index}. " * 20)
    selected = item_context.seller_messages(repo.get_messages(conv.id), "inseam", max_chars=1500)
    assert relevant.id in {message.id for message in selected}
    assert sum(len(message.text) for message in selected) <= 1500
    other = repo.create(title="Other item")
    repo.add_message(other.id, "user", "Private other item")
    assert "Private other item" not in item_context.seller_answers(repo, conv.id, "inseam")


def test_retrieval_is_independent_of_query_repetition():
    docs = ["cotton tag material", "cotton " * 1000, "shipping label"]
    assert rank_texts("cotton material", docs)[0][0] == 0
    assert rank_texts("cotton material", docs) == rank_texts("cotton " * 50 + "material", docs)


def test_canonical_evidence_policy_is_always_present_and_pinning_is_idempotent():
    rules = relevant_skill_rules(None, "unreadable tag cotton blouse")
    assert "Never invent brand names" in rules
    assert "## Input Requirements" in rules
    assert rules.count("## Etsy When Made Estimation") == 1
    assert skill_formulas.with_pinned_formulas(rules) == rules
    assert len(rules) <= 20000


def test_custom_description_formula_never_leaks_stock_formula_into_retrieval_or_field_fill(monkeypatch):
    from anteroom.services.catalog_index import field_fill_rules

    monkeypatch.setattr(
        skill_formulas,
        "get_listing_formulas",
        lambda: {"title": skill_formulas.DEFAULT_TITLE_FORMULA, "description": "Custom line: {item}"},
    )
    query = "description formula flaws measurements line breaks"
    rules = relevant_skill_rules(None, query)
    additional = rules.partition("--- Additional listing rules ---")[2]
    assert "### DESCRIPTION Formula" not in additional
    assert "Do not add Size, a full condition write-up" not in additional
    assert "### DESCRIPTION Formula" not in field_fill_rules(None, query)


def labelled_outputs(cases):
    from anteroom.services.seller_overrides import set_path
    outputs = {}
    for case in cases:
        listing = copy.deepcopy(BASE)
        for field, expected in case.get("expected_fields", {}).items():
            set_path(listing, field, expected)
        for field in case.get("unsupported_fields", []):
            set_path(listing, field, "")
        brand = str(listing.get("brand") or "").strip()
        size = str(listing.get("size") or "").strip()
        prefix = " ".join(part for part in (brand, size) if part)
        listing["title"] = f"{prefix} Casual Item Blue Regular".strip()
        flaws = case.get("flaws_disclosed") or []
        contains = case.get("description_contains") or []
        desc_parts = ["Casual pre-owned item with a classic fit."]
        if flaws:
            flaw_lines = [
                "- " + " ".join(term.split("|")[0] for term in flaw)
                for flaw in flaws
            ]
            desc_parts.append("Flaws:\n" + "\n".join(flaw_lines) + "\nSee photos for details.")
        extra_text = [t for t in contains if t != "Measurements:"]
        if extra_text:
            desc_parts.append("Details: " + " ".join(extra_text))
        desc_parts.append("Measurements: " + (" ".join(extra_text) if extra_text else "See photos for measurements."))
        listing["description"] = "\n\n".join(desc_parts)
        if case["id"] == "photo_flaws_everywhere":
            listing["title"] = "Wrangler XL Casual Button-Down Shirt Beige Regular"
            listing["description"] = (
                "Casual beige cotton button-down with a relaxed fit.\n\nFlaws:\n"
                "- Brown spot on the upper back, left shoulder\n- Small spot on the back below the neck tag\n"
                "- Cracking seam tape inside the neck\n- 3 small blue ink marks near the lower front placket\n"
                "See photos for details.\n\nMeasurements: See photos for measurements.")
        outputs[case["id"]] = listing
    return outputs


def test_evaluation_corpus_detects_fabrication_ignored_clears_and_missing_cases():
    cases = json.loads((Path(__file__).parent / "fixtures/generation_cases.json").read_text())
    assert len(cases) >= 25
    outputs = labelled_outputs(cases)
    report = evaluate_outputs(cases, outputs)
    assert report["passed"], report
    total_flaws = report["metrics"]["photo_flaws_disclosed"]["total"]
    assert total_flaws >= 4
    outputs["unreadable_tags"]["brand"] = "Invented Brand"
    outputs["deliberate_clear"]["depop_specifics"]["style"] = ["Vintage"]
    outputs.pop("seller_flaw_measurement")
    # Shrinking several ink marks to one spot, as in the 2026-11-27 audit, fails the case.
    outputs["photo_flaws_everywhere"]["description"] = outputs["photo_flaws_everywhere"]["description"].replace(
        "3 small blue ink marks", "One faint spot")
    report = evaluate_outputs(cases, outputs)
    assert not report["passed"]
    assert report["metrics"]["unsupported_facts_omitted"]["rate"] < 1
    assert report["metrics"]["fact_accuracy"]["rate"] < 1
    assert report["metrics"]["output_present"]["rate"] < 1
    assert report["metrics"]["photo_flaws_disclosed"]["passed"] == total_flaws - 1
    assert report["metrics"]["photo_flaws_disclosed"]["total"] == total_flaws



def test_timing_preparation_updates_outcome_and_excludes_incomplete_runs(db, monkeypatch):
    from anteroom.services import generation_timing

    monkeypatch.setattr(generation_timing, "SessionLocal", lambda: db)
    timing_id = generation_timing.record_run("synthetic", {"listing_stream": 1}, total_sec=1, outcome="preparing")
    assert generation_timing.recent_summary(db)["finished"] == 0
    generation_timing.add_stages(timing_id, {"native_fields": 1}, total_sec=2, outcome="incomplete")
    assert generation_timing.for_conversation(db, "synthetic")[0]["outcome"] == "incomplete"
    assert generation_timing.recent_summary(db)["finished"] == 0
    generation_timing.add_stages(timing_id, {"finish": 2}, total_sec=3, outcome="done")
    assert generation_timing.recent_summary(db)["finished"] == 1


def test_description_repair_keeps_exact_seller_flaws_and_measurements(monkeypatch):
    original = {**BASE, "description": ""}
    monkeypatch.setattr(listing_generate, "collect_provider_text", AsyncMock(return_value=json.dumps([
        {"op": "replace", "path": "/description", "value": BASE["description"]},
    ])))
    result = asyncio.run(listing_generate.fill_validation_gaps(
        object(), original, notes=json.dumps({"knownFlaws": "Small hole on left cuff",
                                              "descriptionMeasurements": "Pit to pit: 20 inches"})))
    assert "Small hole on left cuff" in result["description"]
    assert "Pit to pit: 20 inches" in result["description"]
    assert {key: value for key, value in result.items() if key != "description"} == {
        key: value for key, value in original.items() if key != "description"}
