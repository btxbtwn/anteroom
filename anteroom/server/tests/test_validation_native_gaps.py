"""Native-form gaps keep their blocking/warning severity in listing validation."""
from __future__ import annotations

import copy

from anteroom.services import native_contract
from anteroom.services.validation import validate_listing

BASE_LISTING: dict = {
    "title": "Free People M Boho Tunic Top Cream Cotton",
    "description": (
        "Boho tunic top in cream cotton.\n\n"
        "Flaws: none noted.\n\n"
        "Measurements: Pit to pit: 20\"; Length: 27\""
    ),
    "price": 32,
    "brand": "Free People",
    "size": "M",
    "weight_lb": 0,
    "weight_oz": 9,
    "package_dimensions_in": "13x10x3",
    "department": "Women",
    "condition": "Pre-Owned - Good",
    "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
    native_contract.KEY: {"depop": {"fields": []}},
}


def _gap(blocking: bool) -> dict:
    return {
        "field": "depop_specifics.legacy_extra",
        "message": "This field is not provided by the selected marketplace form.",
        "blocking": blocking,
    }


def _validate(monkeypatch, blocking: bool):
    monkeypatch.setattr(native_contract, "gaps", lambda listing, market: [_gap(blocking)])
    return validate_listing(copy.deepcopy(BASE_LISTING), 1, selected_marketplaces=["depop"])


def test_non_blocking_native_form_gap_is_a_warning(monkeypatch):
    result = _validate(monkeypatch, blocking=False)

    assert result.valid, result.errors
    assert result.errors == []
    assert [warning["field"] for warning in result.warnings] == ["depop_specifics.legacy_extra"]


def test_blocking_native_form_gap_is_an_error(monkeypatch):
    result = _validate(monkeypatch, blocking=True)

    assert not result.valid
    assert [error["field"] for error in result.errors] == ["depop_specifics.legacy_extra"]
    assert result.warnings == []
