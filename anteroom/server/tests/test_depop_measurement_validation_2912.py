"""#2912: Depop measurement text is refused before List even without a captured Depop form."""
from __future__ import annotations

import copy

import pytest

from anteroom.services import depop_form, direct_preflight, native_contract
from anteroom.services.chrome_listing import depop_requirements
from anteroom.services.validation import validate_listing

SLEEVE = "depop_specifics.measurementInputs.sleeve-length"


def _shirt(sleeve: object) -> dict:
    """The hosted listing from the alert: a catalog-form Depop shirt with a sleeve style as its sleeve length."""
    return {
        "title": "Tasso Elba M Casual Button-Down Shirt Light Blue Linen",
        "description": "Linen short-sleeve button-down shirt. Pit to pit 20.5 in, length 31 in.",
        "price": 28,
        "brand": "Tasso Elba",
        "size": "M",
        "weight_lb": 0,
        "weight_oz": 8,
        "package_dimensions_in": "13x10x3",
        "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > Casual Button-Down Shirts",
        "direct_category_ids": {"depop": "menswear_shirts"},
        "seller_fields": ["depop_specifics.measurementInputs"],
        "depop_specifics": {
            "source": ["Preloved"], "age": ["Modern"], "style": ["Casual"], "occasion": ["Casual"],
            "condition": "used_good", "parcelSize": "Small", "colour": ["blue"],
            "measurementInputs": {"pit-to-pit": '20.5"', "length": '31"', "sleeve-length": sleeve},
        },
    }


def _fields(found: list[dict]) -> list[str]:
    return [item["field"] for item in found]


@pytest.mark.parametrize("value", ["Short sleeve", "٢٤ cm"])
def test_depop_preflight_refuses_invalid_sleeve_lengths(value: str):
    found = [item for item in depop_requirements(_shirt(value), direct_preflight.Context()) if item["field"] == SLEEVE]
    assert len(found) == 1
    assert found[0]["blocking"] is True
    assert value in found[0]["message"]
    assert found[0]["label"] == "Sleeve length"


def test_depop_preflight_accepts_lengths_and_empty_rows():
    for good in ("24", "24.5", '24.5"', "24 in", "61 cm", "24 1/2 in", "", None):
        assert SLEEVE not in _fields(depop_requirements(_shirt(good), direct_preflight.Context())), good


def test_depop_preflight_ignores_rows_this_category_does_not_send():
    listing = _shirt("24 in")
    listing["depop_specifics"]["measurementInputs"]["inseam"] = "Regular"
    assert "depop_specifics.measurementInputs.inseam" not in _fields(depop_requirements(listing, direct_preflight.Context()))


@pytest.mark.parametrize("value", ["Short sleeve", "٢٤ cm"])
def test_ready_to_list_validation_refuses_the_catalog_form_listing(value: str):
    bad = validate_listing(copy.deepcopy(_shirt(value)), 1, selected_marketplaces=["depop"])
    assert SLEEVE in _fields(bad.errors)
    assert not bad.valid
    good = validate_listing(copy.deepcopy(_shirt("24 in")), 1, selected_marketplaces=["depop"])
    assert SLEEVE not in _fields(good.errors)


def test_captured_form_and_catalog_check_say_it_once():
    listing = _shirt("Short sleeve")
    listing[native_contract.KEY] = native_contract.capture(listing, {"depop": depop_form.form(listing)}, ["depop"])
    found = direct_preflight.gaps(listing, "depop", direct_preflight.Context())
    assert _fields(found).count(SLEEVE) == 1
