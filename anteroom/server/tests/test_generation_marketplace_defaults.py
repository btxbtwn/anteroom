"""Generated marketplace settings follow seller policy, not model variance (#2662)."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy.orm import Session

from anteroom.database import load_models
from anteroom.models.mercari_shipping import ground_advantage
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import (
    job_snapshot,
    listing_generate,
    listing_persistence,
    mercari_form,
    pricing_rules,
    shipping_presets,
    user_settings,
    validation,
)

MISSING = object()
STALE_LABEL = "USPS Ground Advantage / 1 - 7 days / $ 6.41 / 0.5 lb"


@pytest.fixture(autouse=True)
def settings_file(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(user_settings, "settings_path", lambda: path)
    return path


@pytest.fixture
def db(migrated_engine):
    load_models()
    with Session(migrated_engine) as session:
        yield session


def _new_conversation(db) -> str:
    return ConversationRepo(db).create(title="Tee").id


def _generate(db, conv_id: str, **fields) -> dict:
    parsed = {
        "title": "Levi's M Blue Cotton Tee",
        "description": "Soft blue cotton tee.",
        "brand": "Levi's",
        "size": "M",
        "condition": "Pre-Owned - Good",
        "price": 24,
        **fields,
    }
    saved = listing_generate.persist_generated_listing(db, conv_id, "", parsed=parsed, announce=False)
    assert saved is not None
    return saved


def test_generated_mercari_shipping_payer_is_buyer_pays_int_for_every_model_spelling(db):
    outputs = [MISSING, 1, "1", 2, "2", "Yes (Recommended)", "No", "I'll pay", True, None]
    for output in outputs:
        conv_id = _new_conversation(db)
        specifics = {"shippingMethod": "MERCARI"}
        if output is not MISSING:
            specifics["shippingPayerId"] = output
        saved = _generate(db, conv_id, mercari_specifics=specifics)
        payer = saved["mercari_specifics"]["shippingPayerId"]
        assert type(payer) is int, (output, payer)
        assert payer == 1, (output, payer)
        fields = {row["path"]: row for row in mercari_form.form(saved)["fields"]}
        assert fields["mercari_specifics.shippingPayerId"]["value"] == 1
        assert type(fields["mercari_specifics.shippingPayerId"]["value"]) is int


def test_a_seller_locked_free_shipping_choice_is_kept(db):
    conv_id = _new_conversation(db)
    listing_persistence.save_revision(db, conv_id, {
        "title": "Levi's M Blue Cotton Tee",
        "price": 24,
        "mercari_specifics": {"shippingMethod": "MERCARI", "shippingPayerId": "2"},
        "seller_fields": ["mercari_specifics.shippingPayerId"],
    }, source="user_form")
    saved = _generate(db, conv_id, mercari_specifics={"shippingMethod": "MERCARI", "shippingPayerId": "1"})
    payer = saved["mercari_specifics"]["shippingPayerId"]
    assert type(payer) is int and payer == 2
    assert "mercari_specifics.shippingPayerId" in saved.get("seller_fields", [])


def test_a_seller_shipping_preset_controls_the_generated_payer(db):
    shipping_presets.save_shipping_preset({
        "name": "Seller pays", "usage_condition": "Use for heavy bundles",
        "length": 13, "width": 10, "height": 3, "weight_lb": 2, "weight_oz": 0,
        "marketplaces": {"mercari": {"shippingMethod": "MERCARI", "shippingPayerId": "2"}},
    })
    shipping_presets.save_shipping_preset({
        "name": "Buyer pays", "usage_condition": "Use for light items",
        "length": 13, "width": 10, "height": 3, "weight_lb": 0, "weight_oz": 8,
        "marketplaces": {"mercari": {"shippingMethod": "MERCARI", "shippingPayerId": "1"}},
    })
    for preset, model_payer, expected in (
        ("Seller pays", "1", 2),
        ("Buyer pays", "2", 1),
    ):
        saved = _generate(
            db, _new_conversation(db), shipping_preset=preset,
            mercari_specifics={"shippingMethod": "MERCARI", "shippingPayerId": model_payer},
        )
        payer = saved["mercari_specifics"]["shippingPayerId"]
        assert type(payer) is int and payer == expected, (preset, payer)


def test_generated_poshmark_smart_sell_follows_the_pricing_formula_across_model_outputs(db):
    outputs = [
        MISSING,
        {"enabled": False},
        {"enabled": True},
        {"enabled": True, "minimumPrice": 5},
        {"enabled": True, "minPrice": 12},
        {"enabled": "yes"},
    ]
    results = []
    for output in outputs:
        specifics = {} if output is MISSING else {"smartSell": output}
        saved = _generate(db, _new_conversation(db), price=24, poshmark_specifics=specifics)
        smart = saved["poshmark_specifics"]["smartSell"]
        results.append(smart)
        assert type(smart["minimumPrice"]) is int
    assert results == [{"enabled": True, "minimumPrice": 20}] * len(outputs)


@pytest.mark.parametrize(("price", "expected"), [
    (3, {"enabled": False}),
    (5, {"enabled": False}),
    (6, {"enabled": False}),
    (7, {"enabled": True, "minimumPrice": 3}),
])
def test_generated_poshmark_smart_sell_is_off_when_the_floor_cannot_cover_the_fee(db, price, expected):
    saved = _generate(
        db, _new_conversation(db), price=price,
        poshmark_specifics={"smartSell": {"enabled": True, "minimumPrice": 1}},
    )
    assert saved["poshmark_specifics"]["smartSell"] == expected


def test_generated_poshmark_smart_sell_uses_the_sellers_pricing_rules_price(db):
    pricing_rules.set_pricing_rules(enabled=True)
    saved = _generate(
        db, _new_conversation(db), price=24,
        poshmark_specifics={"smartSell": {"enabled": False}},
    )
    # 20% Poshmark fee rule prices a $24 item at $30 whole dollars; Minimum is $4 below.
    assert saved["poshmark_specifics"]["smartSell"] == {"enabled": True, "minimumPrice": 26}


def test_a_seller_locked_smart_sell_choice_is_kept(db):
    conv_id = _new_conversation(db)
    listing_persistence.save_revision(db, conv_id, {
        "title": "Levi's M Blue Cotton Tee",
        "price": 24,
        "poshmark_specifics": {"smartSell": {"enabled": False}},
        "seller_fields": ["poshmark_specifics.smartSell"],
    }, source="user_form")
    saved = _generate(
        db, conv_id, price=24,
        poshmark_specifics={"smartSell": {"enabled": True, "minimumPrice": 5}},
    )
    assert saved["poshmark_specifics"]["smartSell"] == {"enabled": False}


def test_generated_mercari_smart_pricing_stays_off_across_model_outputs(db):
    outputs = [MISSING, True, False, {"enabled": True}, {"enabled": True, "minimumPrice": 5},
               {"enabled": False, "minimumPrice": 10}, []]
    results = []
    for output in outputs:
        specifics = {"shippingMethod": "MERCARI"}
        if output is not MISSING:
            specifics["smartPricing"] = output
        saved = _generate(db, _new_conversation(db), mercari_specifics=specifics)
        results.append(saved["mercari_specifics"]["smartPricing"])
    assert results == [{"enabled": False}] * len(outputs)


def test_a_seller_locked_mercari_smart_pricing_choice_is_kept(db):
    conv_id = _new_conversation(db)
    listing_persistence.save_revision(db, conv_id, {
        "title": "Levi's M Blue Cotton Tee",
        "price": 24,
        "mercari_specifics": {"smartPricing": {"enabled": True, "minimumPrice": 11}},
        "seller_fields": ["mercari_specifics.smartPricing"],
    }, source="user_form")
    saved = _generate(
        db, conv_id, mercari_specifics={"smartPricing": {"enabled": False}},
    )
    assert saved["mercari_specifics"]["smartPricing"] == {"enabled": True, "minimumPrice": 11}


def test_mercari_shipping_label_is_omitted_when_shipping_class_id_answers_it(db):
    saved = _generate(
        db, _new_conversation(db), weight_lb=1, weight_oz=0,
        mercari_specifics={"shippingClassId": "2552", "shippingLabel": STALE_LABEL},
    )
    assert "shippingLabel" not in saved["mercari_specifics"]

    checked = copy.deepcopy(saved)
    job_snapshot.ensure_listing_defaults(checked)
    assert "shippingLabel" not in checked["mercari_specifics"]

    normalized = copy.deepcopy(saved)
    validation.normalize_listing_dropdowns(normalized)
    assert "shippingLabel" not in normalized["mercari_specifics"]


def test_mercari_shipping_label_follows_the_packaged_weight_without_a_class_id(db):
    expected = ground_advantage(16)[1]
    saved = _generate(
        db, _new_conversation(db), weight_lb=1, weight_oz=0,
        mercari_specifics={"shippingLabel": STALE_LABEL},
    )
    assert saved["mercari_specifics"]["shippingLabel"] == expected
    assert "1 lb" in expected

    checked = copy.deepcopy(saved)
    job_snapshot.ensure_listing_defaults(checked)
    assert checked["mercari_specifics"]["shippingLabel"] == expected

    normalized = copy.deepcopy(saved)
    validation.normalize_listing_dropdowns(normalized)
    assert normalized["mercari_specifics"]["shippingLabel"] == expected


def test_generated_batch_outputs_are_identical_for_identical_seller_settings(db):
    input_variants = [
        (MISSING, MISSING, MISSING),
        (1, {"enabled": True, "minimumPrice": 5}, {"enabled": False}),
        ("1", {"enabled": False}, {"enabled": True}),
        ("Yes (Recommended)", True, {"enabled": True, "minimumPrice": 8}),
        (2, {"enabled": False, "minimumPrice": 10}, {}),
        ("2", [], MISSING),
    ]
    generated = []
    for index in range(10):
        payer, smart_pricing, smart_sell = input_variants[index % len(input_variants)]
        mercari = {"shippingMethod": "MERCARI", "shippingClassId": "2552", "shippingLabel": STALE_LABEL}
        if payer is not MISSING:
            mercari["shippingPayerId"] = payer
        if smart_pricing is not MISSING:
            mercari["smartPricing"] = smart_pricing
        poshmark = {}
        if smart_sell is not MISSING:
            poshmark["smartSell"] = smart_sell
        saved = _generate(
            db, _new_conversation(db), price=24,
            mercari_specifics=mercari, poshmark_specifics=poshmark,
        )
        generated.append((
            saved["mercari_specifics"]["shippingPayerId"],
            saved["mercari_specifics"]["smartPricing"],
            saved["poshmark_specifics"]["smartSell"],
            saved["mercari_specifics"].get("shippingLabel"),
        ))
    expected = (1, {"enabled": False}, {"enabled": True, "minimumPrice": 20}, None)
    assert len(generated) == 10
    assert all(item == expected for item in generated), generated


def test_generation_defaults_survive_captured_native_form_contracts(db):
    from anteroom.services import mercari_form as mf
    from anteroom.services import native_contract, poshmark_form

    conv_id = _new_conversation(db)
    base = {
        "title": "Levi's M Blue Cotton Tee",
        "description": "Soft blue cotton tee.",
        "brand": "Levi's",
        "size": "M",
        "condition": "Pre-Owned - Good",
        "price": 24,
        "weight_lb": 1,
        "weight_oz": 0,
        "direct_category_ids": {
            "mercari": "303",
            "poshmark": poshmark_form.category_choices()["option_values"]["Women > Sweaters > Cardigans"],
        },
        "mercari_specifics": {
            "shippingMethod": "MERCARI",
            "shippingClassId": "2552",
            "shippingPayerId": "2",
            "smartPricing": {"enabled": True, "minimumPrice": 5},
            "shippingLabel": STALE_LABEL,
        },
        "poshmark_specifics": {"smartSell": {"enabled": False}},
    }
    quote = {"id": 2552, "fee": 812, "standardFee": 812, "etaForSeller": "1 - 7 days",
             "weightRange": {"min": 0, "max": 16}, "carrierDisplayName": "USPS Ground Advantage"}
    forms = {"mercari": mf.form(base, [quote]), "poshmark": poshmark_form.form(base)}
    seed = {**base, native_contract.KEY: native_contract.capture(base, forms, forms)}
    listing_persistence.save_revision(db, conv_id, seed, source="native_schema")

    saved = _generate(
        db, conv_id, weight_lb=1, weight_oz=0,
        direct_category_ids=base["direct_category_ids"],
        mercari_specifics={
            "shippingMethod": "MERCARI",
            "shippingClassId": "2552",
            "shippingPayerId": "2",
            "smartPricing": {"enabled": True, "minimumPrice": 5},
            "shippingLabel": STALE_LABEL,
        },
        poshmark_specifics={"smartSell": {"enabled": False}},
    )
    assert saved["mercari_specifics"]["shippingPayerId"] == 1
    assert type(saved["mercari_specifics"]["shippingPayerId"]) is int
    assert saved["mercari_specifics"]["smartPricing"] == {"enabled": False}
    assert "shippingLabel" not in saved["mercari_specifics"]
    assert saved["poshmark_specifics"]["smartSell"] == {"enabled": True, "minimumPrice": 20}


def test_generated_poshmark_smart_sell_respects_the_chosen_shipping_discount(db):
    discount = "seller-discount"
    for price, expected in ((8, {"enabled": False}), (10, {"enabled": True, "minimumPrice": 6})):
        conv_id = _new_conversation(db)
        seed = {
            "title": "Levi's M Blue Cotton Tee",
            "description": "Soft blue cotton tee.",
            "price": price,
            "_native_forms": {"poshmark": {"fields": [
                {"path": "poshmark_specifics.shippingDiscountId", "label": "Shipping discount",
                 "option_values": {"$1.50 off": discount}, "option_amounts": {discount: 1.5}},
                {"path": "poshmark_specifics.smartSell.enabled", "label": "Smart Sell"},
                {"path": "poshmark_specifics.smartSell.minimumPrice", "label": "Lowest Price",
                 "input_type": "number", "min_value": 0, "step": 1},
            ]}},
        }
        listing_persistence.save_revision(db, conv_id, seed, source="native_schema")
        saved = _generate(
            db, conv_id, price=price,
            poshmark_specifics={
                "shippingDiscountId": discount,
                "smartSell": {"enabled": True, "minimumPrice": 4},
            },
        )
        assert saved["poshmark_specifics"]["smartSell"] == expected, price


def test_contract_backed_generation_keeps_weight_derived_mercari_shipping_label(db):
    from anteroom.services import mercari_form as mf
    from anteroom.services import native_contract

    conv_id = _new_conversation(db)
    base = {
        "title": "Levi's M Blue Cotton Tee",
        "description": "Soft blue cotton tee.",
        "brand": "Levi's",
        "size": "M",
        "condition": "Pre-Owned - Good",
        "price": 24,
        "weight_lb": 1,
        "weight_oz": 0,
        "direct_category_ids": {"mercari": "303"},
        "mercari_specifics": {"shippingMethod": "MERCARI", "shippingPayerId": "2"},
    }
    forms = {"mercari": mf.form(base)}
    seed = {**base, native_contract.KEY: native_contract.capture(base, forms, forms)}
    listing_persistence.save_revision(db, conv_id, seed, source="native_schema")

    saved = _generate(
        db, conv_id, weight_lb=1, weight_oz=0,
        direct_category_ids=base["direct_category_ids"],
        mercari_specifics={"shippingMethod": "MERCARI", "shippingPayerId": "2"},
    )
    assert saved["mercari_specifics"]["shippingPayerId"] == 1
    assert type(saved["mercari_specifics"]["shippingPayerId"]) is int
    assert saved["mercari_specifics"]["shippingLabel"] == ground_advantage(16)[1]


def test_native_contract_edit_and_validation_reconcile_mercari_shipping_label(db):
    from anteroom.services import listing_editor

    previous = {
        "title": "Levi's M Blue Cotton Tee",
        "description": "Soft blue cotton tee.",
        "price": 24,
        "brand": "Levi's",
        "size": "M",
        "condition": "Pre-Owned - Good",
        "weight_lb": 1,
        "weight_oz": 0,
        "direct_category_ids": {"mercari": "303"},
        "mercari_specifics": {"shippingMethod": "MERCARI", "shippingLabel": STALE_LABEL},
        "_native_forms": {"mercari": {"fields": [
            {"path": "mercari_specifics.shippingPayerId", "label": "Offer buyers free shipping?"},
            {"path": "mercari_specifics.nativeSizeId", "label": "Size"},
        ]}},
    }
    submitted = copy.deepcopy(previous)
    submitted["weight_lb"] = 2
    updated = listing_editor.prepared_listing(previous, submitted)
    assert updated["mercari_specifics"]["shippingLabel"] == ground_advantage(32)[1]

    payload = copy.deepcopy(previous)
    payload["weight_lb"] = 2
    validation.validate_listing(payload, require_photos=False, selected_marketplaces=[])
    assert payload["mercari_specifics"]["shippingLabel"] == ground_advantage(32)[1]

    locked = copy.deepcopy(previous)
    locked["seller_fields"] = ["mercari_specifics.shippingLabel"]
    locked["mercari_specifics"]["shippingLabel"] = "Seller chosen label"
    locked_submitted = copy.deepcopy(locked)
    locked_submitted["weight_lb"] = 2
    updated_locked = listing_editor.prepared_listing(locked, locked_submitted)
    assert updated_locked["mercari_specifics"]["shippingLabel"] == "Seller chosen label"

    locked_payload = copy.deepcopy(locked)
    locked_payload["weight_lb"] = 2
    validation.validate_listing(locked_payload, require_photos=False, selected_marketplaces=[])
    assert locked_payload["mercari_specifics"]["shippingLabel"] == "Seller chosen label"
