"""Synthetic regression cases for listing state and service boundaries in #3321."""
import asyncio
from collections import OrderedDict
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException
import httpx
import pytest
from sqlalchemy.orm import Session

from anteroom.models.catalog import CategoryFieldSchema
from anteroom.models.conversation import Conversation
from anteroom.models.listing_values import canonical_option
from anteroom.repositories.queries import ListingRepo
from anteroom.services import (
    business_assistant, category_fields, category_selection, department_review,
    depop_measurements, form_schema, listing_editor, listing_persistence, native_contract,
    native_editor, photo_edits, sell_through, seller_overrides, sourcing_catalog, validation,
)


def test_parenthesized_options_need_full_match():
    assert canonical_option("(Medium)", ["(Small)", "(Medium)"]) == "(Medium)"
    assert canonical_option("(Unknown)", ["(Small)"]) is None


def test_oversize_first_row_shows_bounded_preview():
    with closing(sqlite3.connect(":memory:")) as db:
        result = business_assistant.run_lookup(db, "select printf('sample%050000d', 1) as details")
    assert "sample" in result and "truncated" in result and "0 rows" not in result
    assert len(result) < business_assistant.LOOKUP_CHARS + 200


@pytest.mark.parametrize("release", [True, False])
def test_category_savepoint_does_not_publish_uncommitted_rows(migrated_engine, release):
    with Session(migrated_engine) as db:
        db.add(CategoryFieldSchema(marketplace="ebay", category_id="test-savepoint", fields=[{"key": "test"}]))
        db.flush()
        nested = db.begin_nested()
        if release:
            nested.commit()
        else:
            nested.rollback()
        assert category_fields.load_rows("ebay", "test-savepoint", db=db)
        db.rollback()
    with Session(migrated_engine) as db:
        assert category_fields.load_rows("ebay", "test-savepoint", db=db) is None


def test_tops_seed_requires_explicit_top_when_jeans_present():
    assert not category_selection._women_tops_intent("Women's jeans, great with any top")
    assert category_selection._women_tops_intent("Women's blouse with jeans")


def test_unisex_survives_ebay_mapping():
    listing = department_review.apply_department({}, "Unisex")
    assert listing["department"] == "Unisex"
    assert listing["ebay_specifics"]["department"] == "Men"


def test_department_review_does_not_edit_previous_revision(monkeypatch):
    old = {"ebay_specifics": {"department": "Women"}, "direct_category_ids": {"ebay": "old"}}
    monkeypatch.setattr(ListingRepo, "get_current", lambda *_: SimpleNamespace(current_revision_id="old"))
    monkeypatch.setattr(ListingRepo, "get_revision", lambda *_: SimpleNamespace(listing_json=old, id="old"))
    monkeypatch.setattr(listing_editor, "save_listing_edit", Mock())
    department_review._apply(Mock(), "draft", "Men")
    assert old == {"ebay_specifics": {"department": "Women"}, "direct_category_ids": {"ebay": "old"}}


def test_blank_measurement_is_not_a_unit():
    assert depop_measurements.measurement_inputs({"measurements": {"values": [{"id": "hip", "value": " "}]}}) == {}


def test_shared_kids_size_scales():
    assert form_schema._scale_matches(("kids", {}), "girls")
    assert form_schema._scale_matches(("boys", {}), "kids")
    assert not form_schema._scale_matches(("boys", {}), "girls")


def test_unchanged_sku_ignores_unordered_revision_history(migrated_engine, monkeypatch):
    with Session(migrated_engine) as db:
        db.add(Conversation(id="draft", title="Sample"))
        db.flush()
        listing_persistence.save_revision(db, "draft", {"sku": "current"}, "test", commit=False)
        monkeypatch.setattr(ListingRepo, "get_revisions", Mock(side_effect=AssertionError("history read")))
        listing_editor.save_listing_edit("draft", {"sku": "current"}, db, commit=False)


@pytest.mark.parametrize("existing", [False, True])
def test_validation_uses_persisted_revision(migrated_engine, monkeypatch, existing):
    with Session(migrated_engine) as db:
        db.add(Conversation(id="draft", title="Sample"))
        db.flush()
        if existing:
            listing_persistence.save_revision(db, "draft", {"title": "Old"}, "test", commit=False)
        save = listing_persistence.save_revision

        def normalize(*args, **kwargs):
            kwargs["listing_json"] = {**kwargs["listing_json"], "title": "Persisted"}
            return save(*args, **kwargs)

        monkeypatch.setattr(listing_persistence, "save_revision", normalize)
        validate = Mock(wraps=validation.validate_listing)
        monkeypatch.setattr(listing_editor, "validate_listing", validate)
        result = listing_editor.save_listing_edit("draft", {"title": "Submitted"}, db, commit=False)
        current = ListingRepo(db).get_current("draft")
        assert current.validation_status == "error"
        assert current.validation_errors == result["validation"]["errors"] + result["validation"]["warnings"]
        assert validate.call_args.args[0]["title"] == "Persisted"


def test_invalid_populated_required_choice_is_missing():
    path = "ebay_specifics.color"
    row = native_editor.field(path, "Color", "Blue", required=True, selection_only=True, options=["Red"])
    assert native_contract.resolve_form_row({}, "ebay", row, {path: row}, [row])["missing_required"]


def test_placeholder_inventory_uses_general_size():
    path = "poshmark_specifics.inventoryRows"
    groups = [{"id": "standard", "label": "Standard", "sizes": [{"id": "medium", "label": "M"}]}]
    row = native_editor.field(path, "Sizes", [], required=True, input_type="inventory", inventory_groups=groups)
    listing = {"size": "M", "poshmark_specifics": {"inventoryRows": [{"sizeId": ""}]}}
    listing[native_contract.KEY] = native_contract.capture(listing, {"poshmark": {"fields": [row]}}, ["poshmark"])
    assert not native_contract.gaps(listing, "poshmark")
    assert native_contract.editor_form(listing, "poshmark")["fields"][0]["value"][0]["sizeId"] == "medium"
    resolved = native_contract.resolve_form_row(listing, "poshmark", row, {path: row}, [row])
    assert resolved["filled_by_list"] and not resolved["missing_required"]
    listing["seller_fields"] = [path]
    assert native_contract.gaps(listing, "poshmark")[0]["blocking"]


def test_corrupt_inventory_cannot_be_hidden_by_general_size():
    path = "poshmark_specifics.inventoryRows"
    row = native_editor.field(path, "Sizes", [], required=True, input_type="inventory")
    listing = {"size": "M", "poshmark_specifics": {"inventoryRows": "invalid"}}
    listing[native_contract.KEY] = native_contract.capture(listing, {"poshmark": {"fields": [row]}}, ["poshmark"])
    assert native_contract.gaps(listing, "poshmark")[0]["blocking"]


def test_unchanged_mercari_notice_skips_revision(monkeypatch):
    form = {"shipping_label_notice": "Notice", "fields": [native_editor.field("title", "Title", "Sample")]}
    listing = {"form": {"mercari_shipping_label_notice": "Notice"}}
    listing[native_contract.KEY] = native_contract.capture(listing, {"mercari": form}, ["mercari"])
    monkeypatch.setattr(ListingRepo, "get_current", lambda *_: SimpleNamespace(current_revision_id="old"))
    monkeypatch.setattr(ListingRepo, "get_revision", lambda *_: SimpleNamespace(listing_json=listing, id="old"))
    save = Mock()
    monkeypatch.setattr(listing_persistence, "save_revision", save)
    native_editor.save_refreshed_form(Mock(), "draft", "mercari", "old", form)
    save.assert_not_called()


def test_render_missing_studio_result(monkeypatch):
    store = Mock()
    store.local_path.side_effect = HTTPException(404)
    monkeypatch.setattr(photo_edits, "photo_store", lambda: store)
    with pytest.raises(ValueError, match="AI Studio result is missing"):
        photo_edits.render("sample", SimpleNamespace(studio=SimpleNamespace(key="missing")))


def test_uncommitted_outcomes_cannot_evict_cached_results(monkeypatch):
    cache = OrderedDict()
    monkeypatch.setattr(sell_through, "_outcome_cache", cache)
    sell_through._remember(("seller",), None, [])
    assert not cache


@pytest.mark.parametrize("path", ["material", "ebay_specifics.type", "depop_specifics.material"])
def test_only_depop_multiselects_split_and_clear_as_lists(path):
    listing = {}
    multi = path.startswith("depop_specifics.")
    seller_overrides.apply_field_updates(listing, [{"path": path, "value": "A, B"}])
    assert seller_overrides.get_path(listing, path) == (["A", "B"] if multi else "A, B")
    seller_overrides.apply_field_updates(listing, [{"path": path, "clear": True}])
    assert seller_overrides.get_path(listing, path) == ([] if multi else None)


def test_retry_after_cannot_extend_page_deadline():
    client = SimpleNamespace(get=AsyncMock(return_value=httpx.Response(429, headers={"Retry-After": "10"})))

    async def run():
        with pytest.raises(TimeoutError):
            await sourcing_catalog._fetch_raghouse_page(client, 1, timeout=0.05)

    asyncio.run(asyncio.wait_for(run(), timeout=1))
    client.get.assert_awaited_once()


def test_invalid_depop_grouping_explains_choice():
    result = validation.validate_listing({"depop_specifics": {"sizeGrouping": "bad"}},
                                         selected_marketplaces=["depop"])
    issue = next(error for error in result.errors if error["field"] == "depop_specifics.sizeGrouping")
    assert "dropdown" in issue["message"]
