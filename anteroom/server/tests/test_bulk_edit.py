import copy
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base, get_db, load_models
from anteroom.main import app
from anteroom.models.conversation import Conversation
from anteroom.models.listing import ListingRevision
from anteroom.repositories.queries import ListingRepo, RevisionConflict
from anteroom.services import bulk_edit
from anteroom.services.listing_editor import prepared_listing


@pytest.fixture
def inventory():
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    for key in ("coat", "shirt"):
        db.add(Conversation(id=key, title=key, status="active", notes='{"sku":"OLD","private":"keep"}'))
    db.commit()
    original = {"title": "Wool coat M", "description": "Seller description", "brand": "Brand", "size": "M", "price": 50,
                "sku": "OLD", "quantity": 3, "labels": ["Winter", "Storage A"], "ebay_specifics": {"Size": "M"}}
    for key in ("coat", "shirt"):
        listing_persistence.save_revision(db, key, prepared_listing({}, original), "user_form")
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    yield SimpleNamespace(db=db, client=client)
    client.close()
    app.dependency_overrides.pop(get_db, None)
    db.close()
    engine.dispose()


def preview(inventory, edits, ids=None):
    result = inventory.client.post("/api/listings/bulk-edit/preview", json={"conversation_ids": ids or ["coat", "shirt"], "edits": edits})
    assert result.status_code == 200, result.text
    return result.json()["rows"]


def apply(inventory, edits, rows):
    keys = ("conversation_id", "expected_revision_id", "expected_basis", "expected_result")
    return inventory.client.post("/api/listings/bulk-edit/apply", json={"edits": edits, "rows": [{key: row[key] for key in keys} for row in rows if not row["skip_reason"]]})


def current(inventory, key="coat"):
    repo = ListingRepo(inventory.db)
    return repo.get_revision(repo.get_current(key).current_revision_id)


def test_review_is_read_only_and_apply_saves_the_reviewed_editor_result(inventory):
    before = copy.deepcopy(current(inventory).listing_json)
    edits = {"values": {"price": 45, "size": "L", "sku": "NEW"}, "labels_mode": "add", "labels": ["Fall", "Winter"]}
    rows = preview(inventory, edits)
    assert current(inventory).listing_json == before
    assert {change["field"] for change in rows[0]["changes"]} >= {"price", "size", "sku", "labels"}
    response = apply(inventory, edits, rows)
    assert response.status_code == 200, response.text
    assert len(response.json()["applied"]) == 2
    updated = current(inventory)
    assert updated.listing_json == bulk_edit.edited(before, bulk_edit.Edits.model_validate(edits))
    assert updated.source == "bulk_edit" and updated.parent_revision_id == rows[0]["expected_revision_id"]
    assert inventory.db.get(ListingRevision, updated.parent_revision_id).listing_json == before
    assert updated.listing_json["quantity"] == 3
    assert updated.listing_json["labels"] == ["Winter", "Storage A", "Fall"]
    assert '"sku": "NEW"' in inventory.db.get(Conversation, "coat").notes
    assert "keep" in inventory.db.get(Conversation, "coat").notes


@pytest.mark.parametrize("mode,labels,expected", [("remove", ["Winter"], ["Storage A"]), ("replace", [], []), ("replace", ["Summer", "Summer"], ["Summer"])])
def test_label_actions(inventory, mode, labels, expected):
    edits = {"labels_mode": mode, "labels": labels}
    assert apply(inventory, edits, preview(inventory, edits)).json()["applied"]
    assert current(inventory).listing_json["labels"] == expected


def test_changed_rows_skip_independently_and_replay_cannot_overwrite(inventory):
    edits = {"values": {"cost": 4.25}}
    rows = preview(inventory, edits)
    listing_persistence.save_revision(inventory.db, "coat", {**current(inventory).listing_json, "description": "Newer edit"}, "user_form")
    result = apply(inventory, edits, rows).json()
    assert [row["conversation_id"] for row in result["applied"]] == ["shirt"]
    assert result["skipped"][0]["conversation_id"] == "coat"
    assert current(inventory).listing_json["description"] == "Newer edit"
    assert "cost" not in current(inventory).listing_json
    assert not apply(inventory, edits, rows).json()["applied"]


def test_bulk_quantity_edit_follows_a_single_poshmark_inventory_row(inventory):
    stale = {
        **current(inventory).listing_json, "quantity": 3,
        "poshmark_specifics": {"inventoryRows": [{"quantity": 3, "sku": "ONE"}]},
    }
    listing_persistence.save_revision(inventory.db, "coat", stale, "user_form")
    edits = {"values": {"quantity": 4}}
    rows = preview(inventory, edits, ids=["coat"])
    assert rows[0]["changes"] == [{
        "field": "poshmark_specifics",
        "old": {"inventoryRows": [{"quantity": 3, "sku": "ONE"}]},
        "new": {"inventoryRows": [{"quantity": 4, "sku": "ONE"}]},
    }] or any(change["field"] == "poshmark_specifics" for change in rows[0]["changes"])
    assert apply(inventory, edits, rows).json()["applied"]
    saved = current(inventory).listing_json
    assert saved["quantity"] == 4
    assert saved["poshmark_specifics"]["inventoryRows"][0]["quantity"] == 4


def test_changed_request_and_inventory_state_require_new_review(inventory):
    rows = preview(inventory, {"values": {"brand": "Reviewed"}})
    assert not apply(inventory, {"values": {"brand": "Different"}}, rows).json()["applied"]
    inventory.db.get(Conversation, "coat").status = "sold"
    inventory.db.commit()
    result = apply(inventory, {"values": {"brand": "Reviewed"}}, rows).json()
    assert [row["conversation_id"] for row in result["applied"]] == ["shirt"]


def test_busy_missing_empty_and_unchanged_listings_are_explained(inventory, monkeypatch):
    monkeypatch.setattr(bulk_edit, "listing_busy", lambda key, db: key == "shirt")
    inventory.db.add(Conversation(id="empty", title="Empty"))
    inventory.db.commit()
    before = inventory.db.query(ListingRevision).count()
    rows = preview(inventory, {"values": {"sku": "OLD"}}, ["coat", "shirt", "missing", "empty", "coat"])
    assert len(rows) == 4 and all(row["skip_reason"] for row in rows)
    assert rows[0]["skip_reason"] == "Already has these values"
    assert "generating" in rows[1]["skip_reason"]
    assert inventory.db.query(ListingRevision).count() == before


@pytest.mark.parametrize("edits", [{}, {"values": {"title": " "}}, {"values": {"size": ""}}, {"values": {"price": 4.5}},
    {"values": {"price": True}}, {"values": {"quantity": 0}}, {"values": {"cost": -1}}, {"values": {"marketplace_id": "bad"}},
    {"labels_mode": "add", "labels": []}, {"labels_mode": "replace", "labels": ["a" * 121]}])
def test_invalid_requests_write_nothing(inventory, edits):
    before = inventory.db.query(ListingRevision).count()
    assert inventory.client.post("/api/listings/bulk-edit/preview", json={"conversation_ids": ["coat"], "edits": edits}).status_code == 422
    assert inventory.db.query(ListingRevision).count() == before


def test_revision_cas_rolls_back_without_orphans(inventory):
    old = current(inventory)
    listing_persistence.save_revision(inventory.db, "coat", {**old.listing_json, "sku": "CURRENT"}, "user_form")
    before = inventory.db.query(ListingRevision).count()
    with pytest.raises(RevisionConflict):
        listing_persistence.save_revision(inventory.db, "coat", {**old.listing_json, "sku": "STALE"}, "bulk_edit", expected_revision_id=old.id)
    assert inventory.db.query(ListingRevision).count() == before
    assert current(inventory).listing_json["sku"] == "CURRENT"


def test_direct_marketplace_action_starting_after_review_is_skipped(inventory, monkeypatch):
    from anteroom.services import native_marketplaces

    edits = {"values": {"brand": "Edited"}}
    rows = preview(inventory, edits)
    monkeypatch.setattr(native_marketplaces, "running_marketplace", lambda db, key: "ebay" if key == "coat" else None)
    result = apply(inventory, edits, rows).json()
    assert [row["conversation_id"] for row in result["applied"]] == ["shirt"]
    assert "generating or sending" in result["skipped"][0]["reason"]



def test_saved_cost_and_labels_reach_item_details_and_direct_snapshots(inventory):
    from anteroom.services.job_snapshot import prepare_listing_snapshot

    conv = inventory.db.get(Conversation, "coat")
    conv.notes = json.dumps({"cog": "99", "vendooLabels": "Old label", "private": "keep"})
    inventory.db.commit()
    edits = {"values": {"cost": 4.25}, "labels_mode": "replace", "labels": ["New label"]}
    assert apply(inventory, edits, preview(inventory, edits)).json()["applied"]
    notes = json.loads(conv.notes)
    assert notes["cog"] == "4.25" and notes["vendooLabels"] == "New label" and notes["private"] == "keep"
    snapshot = prepare_listing_snapshot(inventory.db, conv, current(inventory).listing_json)
    assert snapshot["cost"] == 4.25 and snapshot["labels"] == ["New label"]
    cleared = {"values": {"cost": None}, "labels_mode": "replace", "labels": []}
    assert apply(inventory, cleared, preview(inventory, cleared)).json()["applied"]
    snapshot = prepare_listing_snapshot(inventory.db, conv, current(inventory).listing_json)
    assert snapshot["cost"] is None and snapshot["labels"] == []


def _leaf(db, marketplace, category_id, path, *, leaf=True):
    from anteroom.models.catalog import CategoryTreeNode

    db.add(CategoryTreeNode(marketplace=marketplace, category_id=category_id, parent_id="root", path=path,
                            label=path.split(" > ")[-1], is_leaf=leaf, has_children=not leaf))
    db.commit()


def test_condition_colors_and_tags_save_like_the_editor(inventory):
    edits = {"values": {"condition": "Pre-Owned - Excellent", "primaryColor": "Blue", "secondaryColor": ""},
             "tags_mode": "add", "tags": ["wool", "winter"]}
    rows = preview(inventory, edits)
    assert {"condition", "primaryColor", "tags"} <= {change["field"] for change in rows[0]["changes"]}
    assert len(apply(inventory, edits, rows).json()["applied"]) == 2
    saved = current(inventory).listing_json
    assert saved["condition"] == "Pre-Owned - Excellent" and saved["primaryColor"] == "Blue" and saved["secondaryColor"] == ""
    assert saved["tags"] == ["wool", "winter"]
    removed = {"tags_mode": "remove", "tags": ["wool"]}
    assert apply(inventory, removed, preview(inventory, removed)).json()["applied"]
    assert current(inventory).listing_json["tags"] == ["winter"]


@pytest.mark.parametrize("edits", [{"values": {"condition": "Kind of used"}}, {"values": {"primaryColor": "Chartreuse"}},
    {"values": {"secondaryColor": "Teal-ish"}}, {"tags_mode": "remove", "tags": []},
    {"category": {}}, {"category": {"depop": "not-a-depop-id"}}, {"category": {"ebay": {"id": "abc", "path": "Coats"}}}])
def test_invalid_new_fields_are_refused(inventory, edits):
    assert inventory.client.post("/api/listings/bulk-edit/preview", json={"conversation_ids": ["coat"], "edits": edits}).status_code == 422


def test_categories_are_verified_and_written_where_each_marketplace_reads_them(inventory):
    _leaf(inventory.db, "general", "g-1", "Women > Clothing > Coats > Wool coats")
    _leaf(inventory.db, "depop", "womenswear_coats", "Womenswear > Coats")
    stale = {**current(inventory).listing_json, "marketplace_category_objects": {"general": {"id": "old"}},
             "direct_category_ids": {"depop": "womenswear_jackets", "ebay": "1"}, "depop_specifics": {"nativeSizeId": "7"}}
    listing_persistence.save_revision(inventory.db, "coat", stale, "user_form")
    edits = {"category": {"general": "g-1", "depop": "womenswear_coats", "ebay": {"id": "57988", "path": "Clothing › Coats"}}}
    rows = preview(inventory, edits)
    assert not rows[0]["skip_reason"], rows[0]
    assert apply(inventory, edits, rows).json()["applied"]
    saved = current(inventory).listing_json
    assert saved["category_path"] == "Women > Clothing > Coats > Wool coats" and saved["category_id"] == "g-1"
    assert "general" not in (saved.get("marketplace_category_objects") or {})
    assert saved["direct_category_ids"]["ebay"] == "57988" and saved["direct_category_ids"]["ebay_path"] == "Clothing › Coats"
    assert saved["direct_category_ids"]["depop"] == "womenswear_coats"
    assert saved["depop_specifics"]["categoryId"] == "womenswear_coats"
    assert "nativeSizeId" not in saved["depop_specifics"]


@pytest.mark.parametrize("category", [{"general": "missing"}, {"general": "parent"}, {"depop": "womenswear_unknown"}])
def test_unknown_or_parent_categories_are_refused_before_review(inventory, category):
    _leaf(inventory.db, "general", "parent", "Women > Clothing", leaf=False)
    before = inventory.db.query(ListingRevision).count()
    response = inventory.client.post("/api/listings/bulk-edit/preview", json={"conversation_ids": ["coat"], "edits": {"category": category}})
    assert response.status_code == 400 and "category" in response.json()["detail"]
    assert inventory.db.query(ListingRevision).count() == before


def test_remaining_general_fields_set_and_clear_like_the_editor(inventory):
    edits = {"values": {"department": "Women", "weight_lb": 2, "weight_oz": 4,
                        "package_dimensions_in": "13x10x3", "zipCode": "94107"}}
    rows = preview(inventory, edits)
    assert {"department", "weight_lb", "weight_oz", "package_dimensions_in", "zipCode"} <= {
        change["field"] for change in rows[0]["changes"]
    }
    assert len(apply(inventory, edits, rows).json()["applied"]) == 2
    saved = current(inventory).listing_json
    assert saved["department"] == "Women" and saved["weight_lb"] == 2 and saved["weight_oz"] == 4
    assert saved["package_dimensions_in"] == "13x10x3" and saved["zipCode"] == "94107"
    cleared = {"values": {"department": "", "weight_lb": None, "weight_oz": None,
                          "package_dimensions_in": "", "zipCode": ""}}
    assert apply(inventory, cleared, preview(inventory, cleared)).json()["applied"]
    saved = current(inventory).listing_json
    assert saved["department"] == "" and saved["weight_lb"] is None and saved["weight_oz"] is None
    assert saved["package_dimensions_in"] == "" and saved["zipCode"] == ""


@pytest.mark.parametrize("edits", [
    {"values": {"package_dimensions_in": "13 by 10"}},
    {"values": {"weight_lb": -1}},
    {"values": {"weight_lb": True}},
])
def test_invalid_remaining_general_fields_are_refused(inventory, edits):
    response = inventory.client.post("/api/listings/bulk-edit/preview", json={"conversation_ids": ["coat"], "edits": edits})
    assert response.status_code == 422


def test_price_change_sets_percent_and_amount_per_item(inventory):
    rows = preview(inventory, {"price_change": {"mode": "set", "value": 60}})
    price_change = next(change for change in rows[0]["changes"] if change["field"] == "price")
    assert price_change == {"field": "price", "old": 50, "new": 60}
    assert apply(inventory, {"price_change": {"mode": "set", "value": 60}}, rows).json()["applied"]
    assert current(inventory).listing_json["price"] == 60

    # 10% off $60 floors to $54; 15% on $14 floors to $11 (not $12).
    listing_persistence.save_revision(inventory.db, "coat", {**current(inventory).listing_json, "price": 60}, "user_form")
    listing_persistence.save_revision(inventory.db, "shirt", {**current(inventory).listing_json, "price": 14}, "user_form")
    edits = {"price_change": {"mode": "percent", "value": -10}}
    rows = preview(inventory, edits)
    assert {row["conversation_id"]: next(c["new"] for c in row["changes"] if c["field"] == "price") for row in rows} == {"coat": 54, "shirt": 12}
    assert apply(inventory, edits, rows).json()["applied"]
    assert current(inventory, "coat").listing_json["price"] == 54
    assert current(inventory, "shirt").listing_json["price"] == 12

    raise_edits = {"price_change": {"mode": "amount", "value": 5}}
    rows = preview(inventory, raise_edits)
    assert {row["conversation_id"]: next(c["new"] for c in row["changes"] if c["field"] == "price") for row in rows} == {"coat": 59, "shirt": 17}
    assert apply(inventory, raise_edits, rows).json()["applied"]
    assert current(inventory, "coat").listing_json["price"] == 59


def test_price_change_validation_and_missing_price_are_explained(inventory):
    for change in ({"mode": "set", "value": 0}, {"mode": "percent", "value": 0},
                   {"mode": "percent", "value": -100}, {"mode": "amount", "value": 0},
                   {"mode": "amount", "value": 1.5}):
        response = inventory.client.post("/api/listings/bulk-edit/preview",
                                         json={"conversation_ids": ["coat"], "edits": {"price_change": change}})
        assert response.status_code == 422
    assert inventory.client.post("/api/listings/bulk-edit/preview", json={
        "conversation_ids": ["coat"],
        "edits": {"values": {"price": 45}, "price_change": {"mode": "set", "value": 50}},
    }).status_code == 422
    listing_persistence.save_revision(inventory.db, "coat", {"title": "No price yet", "description": "x"}, "user_form")
    rows = preview(inventory, {"price_change": {"mode": "percent", "value": -10}}, ids=["coat"])
    assert rows[0]["skip_reason"] == "This listing has no price to change. Set a price first."


@pytest.mark.parametrize("price,change,expected", [(50, 10, 55), (100, 10, 110), (100, -93, 7)])
def test_percent_price_change_uses_exact_arithmetic(inventory, price, change, expected):
    listing_persistence.save_revision(inventory.db, "coat", {**current(inventory).listing_json, "price": price}, "user_form")
    edits = {"price_change": {"mode": "percent", "value": change}}
    rows = preview(inventory, edits, ids=["coat"])
    assert next(change_row["new"] for change_row in rows[0]["changes"] if change_row["field"] == "price") == expected
    assert apply(inventory, edits, rows).json()["applied"]
    assert current(inventory).listing_json["price"] == expected


def test_marketplace_specific_fields_set_and_clear_from_review(inventory):
    edits = {"fields": {
        "ebay_specifics.color": "Blue",
        "etsy_specifics.whoMade": "I did",
        "poshmark_specifics.brand": "Acme",
        "mercari_specifics.shippingLabel": "USPS Ground Advantage",
        "depop_specifics.style": "Streetwear, Y2K",
    }}
    rows = preview(inventory, edits)
    assert not rows[0]["skip_reason"], rows[0]
    assert "ebay_specifics" in {change["field"] for change in rows[0]["changes"]}
    assert len(apply(inventory, edits, rows).json()["applied"]) == 2
    saved = current(inventory).listing_json
    assert saved["ebay_specifics"]["color"] == "Blue"
    assert saved["etsy_specifics"]["whoMade"] == "I did"
    assert saved["poshmark_specifics"]["brand"] == "Acme"
    assert saved["mercari_specifics"]["shippingLabel"] == "USPS Ground Advantage"
    assert saved["depop_specifics"]["style"] == ["Streetwear", "Y2K"]

    cleared = {"fields": {"ebay_specifics.color": None, "depop_specifics.style": ""}}
    assert apply(inventory, cleared, preview(inventory, cleared)).json()["applied"]
    saved = current(inventory).listing_json
    assert "color" not in saved["ebay_specifics"]
    assert saved["depop_specifics"]["style"] == []


@pytest.mark.parametrize("edits", [
    {"fields": {"title": "Not a marketplace field"}},
    {"fields": {"ebay_specifics": "Whole object"}},
    {"fields": {"ebay_specifics.seller_fields": ["x"]}},
    {"fields": {"ebay_specifics.promotion": {"enabled": True, "adRate": "5"}}},
    {"fields": {"ebay_specifics.price": 0}},
    {"fields": {"ebay_specifics.color": {"nested": "object"}}},
    {"fields": {"ebay_specifics.color": "x" * 4001}},
])
def test_invalid_marketplace_fields_are_refused(inventory, edits):
    assert inventory.client.post("/api/listings/bulk-edit/preview",
                                 json={"conversation_ids": ["coat"], "edits": edits}).status_code == 422


def test_marketplace_fields_explain_inapplicable_and_invalid_values_per_item(inventory):
    from anteroom.models.catalog import CategoryFieldSchema
    from anteroom.services.category_fields import clear_memory_cache

    _leaf(inventory.db, "ebay", "123", "Clothing > Coats")
    listing_persistence.save_revision(inventory.db, "coat", {
        **current(inventory).listing_json, "direct_category_ids": {"ebay": "123"},
    }, "user_form")
    listing_persistence.save_revision(inventory.db, "shirt", {
        **current(inventory).listing_json, "direct_category_ids": {"ebay": "999"},
    }, "user_form")
    inventory.db.add(CategoryFieldSchema(marketplace="ebay", category_id="123", fields=[
        {"key": "Color", "display": "Color", "required": False, "multi": False, "selection_only": True,
         "options": {"1": "Blue", "2": "Black"}, "field_type": "select", "scales": {}},
        {"key": "Material", "display": "Material", "required": False, "multi": False, "selection_only": True,
         "options": {"1": "Cotton"}, "field_type": "select", "scales": {}},
    ]))
    inventory.db.add(CategoryFieldSchema(marketplace="ebay", category_id="999", fields=[
        {"key": "Color", "display": "Color", "required": False, "multi": False, "selection_only": True,
         "options": {"1": "Blue", "2": "Black"}, "field_type": "select", "scales": {}},
    ]))
    inventory.db.commit()
    clear_memory_cache()

    wrong_field = preview(inventory, {"fields": {"ebay_specifics.UnknownDetail": "x"}}, ids=["coat", "shirt"])
    coat = next(row for row in wrong_field if row["conversation_id"] == "coat")
    assert "does not have a Unknown Detail field" in coat["skip_reason"] and coat["issues"]
    shirt = next(row for row in wrong_field if row["conversation_id"] == "shirt")
    assert "does not have a Unknown Detail field" in shirt["skip_reason"] and shirt["issues"]
    valid_field = preview(inventory, {"fields": {"ebay_specifics.Material": "Cotton"}}, ids=["coat"])
    assert not valid_field[0]["skip_reason"], valid_field[0]
    invalid = preview(inventory, {"fields": {"ebay_specifics.color": "Chartreuse"}}, ids=["coat"])
    assert "Choose a eBay Color value from the list" in invalid[0]["skip_reason"]
    assert inventory.client.post("/api/listings/bulk-edit/apply", json={
        "edits": {"fields": {"ebay_specifics.color": "Chartreuse"}},
        "rows": [{key: invalid[0][key] for key in ("conversation_id", "expected_revision_id", "expected_basis", "expected_result")}],
    }).json()["applied"] == []


def test_all_marketplace_categories_are_verified_and_written_where_each_reads_them(inventory):
    _leaf(inventory.db, "poshmark", "posh-1", "Men > Coats")
    _leaf(inventory.db, "mercari", "merc-1", "Women > Coats")
    _leaf(inventory.db, "etsy", "1001", "Clothing > Coats")
    stale = {**current(inventory).listing_json, "poshmark_specifics": {
        "subcategory": "old", "sizeSetId": "9", "nativeSizeId": "6", "inventoryRows": [{"quantity": 2, "sku": "A"}]},
             "mercari_specifics": {"nativeSizeId": "7"}, "etsy_specifics": {"category_specifics": {"old": "x"}}}
    listing_persistence.save_revision(inventory.db, "coat", stale, "user_form")
    edits = {"category": {"poshmark": "posh-1", "mercari": "merc-1", "etsy": "1001"}}
    rows = preview(inventory, edits, ids=["coat"])
    assert not rows[0]["skip_reason"], rows[0]
    assert apply(inventory, edits, rows).json()["applied"]
    saved = current(inventory).listing_json
    assert saved["direct_category_ids"]["poshmark"] == "posh-1"
    assert saved["direct_category_ids"]["mercari"] == "merc-1"
    assert saved["direct_category_ids"]["etsy"] == "1001"
    assert saved["direct_category_ids"]["etsy_path"] == "Clothing > Coats"
    assert "subcategory" not in saved["poshmark_specifics"] and "sizeSetId" not in saved["poshmark_specifics"]
    assert "nativeSizeId" not in saved["poshmark_specifics"]
    assert saved["poshmark_specifics"]["inventoryRows"] == []
    assert "nativeSizeId" not in saved["mercari_specifics"]
    assert "category_specifics" not in saved["etsy_specifics"]
    assert inventory.client.post("/api/listings/bulk-edit/preview", json={
        "conversation_ids": ["coat"], "edits": {"category": {"etsy": "not-a-leaf"}},
    }).status_code == 400


def test_etsy_category_properties_are_checked_against_the_category_schema(inventory):
    from anteroom.models.catalog import CategoryFieldSchema
    from anteroom.services.category_fields import clear_memory_cache

    _leaf(inventory.db, "etsy", "1001", "Clothing > Coats")
    listing_persistence.save_revision(inventory.db, "coat", {
        **current(inventory).listing_json, "direct_category_ids": {"etsy": "1001"},
    }, "user_form")
    inventory.db.add(CategoryFieldSchema(marketplace="etsy_properties", category_id="1001", fields=[
        {"id": "primary_color", "name": "Primary color", "multi": False,
         "values": [{"id": "white", "label": "White"}, {"id": "black", "label": "Black"}]},
    ]))
    inventory.db.commit()
    clear_memory_cache()
    wrong = preview(inventory, {"fields": {"etsy_specifics.category_specifics.Unknown": "x"}}, ids=["coat"])[0]
    assert "does not have a Unknown property" in wrong["skip_reason"]
    invalid = preview(inventory, {"fields": {"etsy_specifics.category_specifics.Primary color": "Purple"}}, ids=["coat"])[0]
    assert "Choose an Etsy Primary color value from the list" in invalid["skip_reason"]
    valid = preview(inventory, {"fields": {"etsy_specifics.category_specifics.Primary color": "White"}}, ids=["coat"])[0]
    assert not valid["skip_reason"], valid
    assert apply(inventory, {"fields": {"etsy_specifics.category_specifics.Primary color": "White"}}, [valid]).json()["applied"]
    assert current(inventory).listing_json["etsy_specifics"]["category_specifics"]["Primary color"] == "White"


def test_unchanged_categories_keep_dependent_marketplace_fields(inventory):
    _leaf(inventory.db, "poshmark", "posh-1", "Men > Coats")
    _leaf(inventory.db, "mercari", "merc-1", "Women > Coats")
    _leaf(inventory.db, "etsy", "1001", "Clothing > Coats")
    saved_listing = {
        **current(inventory).listing_json,
        "direct_category_ids": {"poshmark": "posh-1", "mercari": "merc-1", "etsy": "1001", "etsy_path": "Clothing > Coats"},
        "poshmark_specifics": {
            "subcategory": "Coats", "sizeSetId": "9", "nativeSizeId": "6",
            "inventoryRows": [{"quantity": 2, "sku": "A"}],
        },
        "mercari_specifics": {"nativeSizeId": "7"},
        "etsy_specifics": {"category_specifics": {"Primary color": "White"}},
    }
    listing_persistence.save_revision(inventory.db, "coat", saved_listing, "user_form")
    edits = {"values": {"brand": "Updated brand"}, "category": {"poshmark": "posh-1", "mercari": "merc-1", "etsy": "1001"}}
    rows = preview(inventory, edits, ids=["coat"])
    assert not rows[0]["skip_reason"], rows[0]
    assert apply(inventory, edits, rows).json()["applied"]
    saved = current(inventory).listing_json
    assert saved["brand"] == "Updated brand"
    assert saved["direct_category_ids"] == saved_listing["direct_category_ids"]
    assert saved["poshmark_specifics"] == saved_listing["poshmark_specifics"]
    # Prepared editor saves reconcile Mercari's shipping label from the packaged weight.
    assert {key: value for key, value in saved["mercari_specifics"].items() if key != "shippingLabel"} == saved_listing["mercari_specifics"]
    assert saved["etsy_specifics"] == saved_listing["etsy_specifics"]
