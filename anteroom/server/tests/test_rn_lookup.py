"""A care tag's FTC RN# names the brand when the garment has no brand label (#2505)."""

from __future__ import annotations

import socket

import pytest

from anteroom.services import rn_lookup
from anteroom.services.listing_generate import require_photo_analysis
from anteroom.services.rn_lookup import apply_rn_brand, extract_rn_numbers, lookup_rn


def _evidence(*, brand="", brand_label="", rn_number="", care_tag="", uncertainties=None) -> dict:
    return {
        "brand": {"value": brand, "confidence": "low", "evidence": "no neck label visible"},
        "size": {"value": "M", "source": "tag", "confidence": "high"},
        "color": {"value": "Purple", "confidence": "high"},
        "material": {"value": "70% silk, 30% cotton", "confidence": "high"},
        "category": {"value": "Cardigan", "confidence": "high"},
        "tag_text": {"brand_label": brand_label, "size_tag": "M", "care_tag": care_tag, "rn_number": rn_number},
        "uncertainties": uncertainties or [],
    }


@pytest.mark.parametrize("text, expected", [
    ("RN# 98516", ["98516"]),
    ("RN#98516", ["98516"]),
    ("RN 98516", ["98516"]),
    ("R.N. 98516", ["98516"]),
    ("rn no. 98516", ["98516"]),
    ("RN: 098516", ["98516"]),
    ("98516", ["98516"]),
    ("70% SILK 30% COTTON RN# 98516 CA# 12345 MADE IN CHINA", ["98516"]),
    ("RN 98516 / RN 98516", ["98516"]),
    ("MADE IN CHINA 98516", []),
    ("CA# 12345", []),
    ("BRN 98516", []),
    ("RN# 12", []),
    ("", []),
])
def test_extract_rn_numbers(text, expected):
    assert extract_rn_numbers(text) == expected


def test_bundled_table_resolves_coldwater_creek():
    assert lookup_rn("98516") == "Coldwater Creek"
    assert lookup_rn("RN# 98516") == "Coldwater Creek"


def test_unknown_rn_resolves_nothing():
    assert lookup_rn("99999999") is None
    assert lookup_rn("13671") is None


def test_rn_with_several_brands_resolves_nothing(monkeypatch):
    monkeypatch.setattr(rn_lookup, "rn_table", lambda: {
        "54321": {"registrant": "Big Apparel Group", "brands": ["Brand A", "Brand B"]},
        "11111": {"registrant": "Importer Co", "brands": []},
    })
    assert lookup_rn("54321") is None
    assert lookup_rn("11111") is None


def test_care_tag_rn_fills_missing_brand():
    evidence = _evidence(brand="Unbranded", rn_number="RN# 98516",
                         uncertainties=[{"field": "brand", "issue": "no brand label visible"},
                                        {"field": "size", "issue": "faded"}])
    assert apply_rn_brand(evidence) is True
    brand = evidence["brand"]
    assert brand["value"] == "Coldwater Creek"
    assert brand["source"] == "RN lookup"
    assert "RN# 98516" in brand["evidence"]
    assert evidence["uncertainties"] == [{"field": "size", "issue": "faded"}]


def test_rn_read_from_care_tag_text_when_rn_field_is_blank():
    evidence = _evidence(brand="", care_tag="70% SILK 30% COTTON RN 98516 HAND WASH")
    assert apply_rn_brand(evidence) is True
    assert evidence["brand"]["value"] == "Coldwater Creek"


@pytest.mark.parametrize("brand, brand_label", [
    ("J.Jill", "J.Jill"),
    ("", "J.JILL"),
    ("Talbots", ""),
])
def test_brand_from_label_wins_over_rn(brand, brand_label):
    evidence = _evidence(brand=brand, brand_label=brand_label, rn_number="RN# 98516")
    assert apply_rn_brand(evidence) is False
    assert evidence["brand"]["value"] == brand


def test_unknown_rn_leaves_brand_unbranded():
    evidence = _evidence(brand="Unbranded", rn_number="RN# 424242")
    assert apply_rn_brand(evidence) is False
    assert evidence["brand"]["value"] == "Unbranded"


def test_ambiguous_rn_leaves_brand_unbranded(monkeypatch):
    monkeypatch.setattr(rn_lookup, "rn_table", lambda: {
        "54321": {"registrant": "Big Apparel Group", "brands": ["Brand A", "Brand B"]},
    })
    evidence = _evidence(brand="Unbranded", rn_number="RN# 54321")
    assert apply_rn_brand(evidence) is False
    assert evidence["brand"]["value"] == "Unbranded"


def test_two_rns_naming_different_brands_resolve_nothing(monkeypatch):
    monkeypatch.setattr(rn_lookup, "rn_table", lambda: {
        "98516": {"registrant": "Coldwater Creek", "brands": ["Coldwater Creek"]},
        "54321": {"registrant": "Other Co", "brands": ["Other"]},
    })
    evidence = _evidence(rn_number="RN# 98516", care_tag="RN 54321")
    assert apply_rn_brand(evidence) is False
    assert evidence["brand"]["value"] == ""


def test_photo_reading_carries_rn_brand_to_the_listing_writer():
    evidence, text = require_photo_analysis({"evidence": _evidence(brand="Unbranded", rn_number="RN# 98516")})
    assert evidence["brand"]["value"] == "Coldwater Creek"
    assert "- brand: Coldwater Creek (source: RN lookup)" in text
    assert 'RN "RN# 98516"' in text


def test_photo_reading_without_rn_stays_unbranded():
    evidence, text = require_photo_analysis({"evidence": _evidence(brand="Unbranded")})
    assert evidence["brand"]["value"] == "Unbranded"
    assert "RN lookup" not in text


def test_lookup_never_reaches_the_network(monkeypatch):
    rn_lookup.rn_table.cache_clear()

    def refuse(*_args, **_kwargs):
        raise AssertionError("RN lookup must stay offline")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setenv("ANTEROOM_SANDBOX", "1")
    evidence = _evidence(brand="", rn_number="98516")
    assert apply_rn_brand(evidence) is True
    assert evidence["brand"]["value"] == "Coldwater Creek"
