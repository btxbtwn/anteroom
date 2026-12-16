"""Cross-marketplace size mismatch checks in draft validation (#2507)."""
from __future__ import annotations

import copy

import pytest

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
    "sku": "A10-16",
    "weight_lb": 0,
    "weight_oz": 9,
    "package_dimensions_in": "13x10x3",
    "department": "Women",
    "condition": "Pre-Owned - Good",
    "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
}


def _size_mismatch_errors(result) -> list[dict[str, str]]:
    return [
        err for err in result.errors
        if err["field"] == "size" and "match" in err["message"].lower()
    ]


def _make_listing(**overrides) -> dict:
    listing = copy.deepcopy(BASE_LISTING)
    listing.update(overrides)
    return listing


# --- True mismatches ----------------------------------------------------------


@pytest.mark.parametrize("with_native_forms", [False, True])
def test_real_a10_16_mismatch_general_poshmark_m_vs_depop_mercari_l(with_native_forms):
    """Real draft A10-16: General M + Poshmark M vs Depop L + Mercari nativeSizeId 5 (L), eBay Size None."""
    listing = _make_listing(
        size="M",
        ebay_specifics={"Size": None},
        poshmark_specifics={
            "inventoryRows": [{"sizeSetId": "", "sizeId": "M", "quantity": 1, "sku": ""}],
        },
        depop_specifics={"size": "L"},
        mercari_specifics={"nativeSizeId": "5"},
    )
    if with_native_forms:
        listing[native_contract.KEY] = {
            "ebay": {"fields": []},
            "poshmark": {"fields": []},
            "mercari": {"fields": []},
            "depop": {"fields": []},
        }

    result = validate_listing(
        listing,
        1,
        selected_marketplaces=["ebay", "poshmark", "mercari", "depop"],
    )

    assert not result.valid
    errs = _size_mismatch_errors(result)
    assert len(errs) == 1, result.errors
    msg = errs[0]["message"]
    assert "General" in msg and "M" in msg
    assert "Poshmark" in msg
    assert "Depop" in msg and "L" in msg
    assert "Mercari" in msg and "L (12-14)" in msg
    # eBay Size was blank (None), so it must not be falsely reported as conflicting.
    assert "eBay" not in msg


@pytest.mark.parametrize(
    ("general_size", "specifics_key", "specifics", "expected_market"),
    [
        ("XS", "depop_specifics", {"size": "S"}, "Depop"),
        ("M", "ebay_specifics", {"Size": "L"}, "eBay"),
        ("M", "ebay_specifics", {"size": "L"}, "eBay"),
        ("XL", "mercari_specifics", {"nativeSizeId": "7"}, "Mercari"),  # 2XL (20-22)
        ("PS", "poshmark_specifics", {"inventoryRows": [{"sizeSetId": "", "sizeId": "MP", "quantity": 1}]}, "Poshmark"),
        ("M", "poshmark_specifics", {"size": "L"}, "Poshmark"),
        ("S/M", "depop_specifics", {"size": "L"}, "Depop"),
        ("8", "poshmark_specifics", {"inventoryRows": [{"sizeSetId": "", "sizeId": "12", "quantity": 1}]}, "Poshmark"),
        ("8", "mercari_specifics", {"nativeSizeId": "5"}, "Mercari"),  # L (12-14)
        ("9/10", "depop_specifics", {"size": "12"}, "Depop"),
        ("34x32", "depop_specifics", {"size": '36"'}, "Depop"),
        ("34x32", "ebay_specifics", {"size": "32"}, "eBay"),
        ("34x32", "ebay_specifics", {"size": "34x30"}, "eBay"),
        ("00", "poshmark_specifics", {"inventoryRows": [{"sizeSetId": "", "sizeId": "0", "quantity": 1}]}, "Poshmark"),
        ("10", "depop_specifics", {"size": "US 10.5"}, "Depop"),
        ("4T", "mercari_specifics", {"nativeSizeId": "98"}, "Mercari"),  # 5T
        ("3-6 Months", "mercari_specifics", {"nativeSizeId": "89"}, "Mercari"),  # 12-18 Months
        ("34B", "depop_specifics", {"size": "36C"}, "Depop"),
        ("One Size", "depop_specifics", {"size": "L"}, "Depop"),
        ("OS", "ebay_specifics", {"size": "M"}, "eBay"),
        ("12", "mercari_specifics", {"nativeSizeId": "4"}, "Mercari"),  # M (8-10)
        ("1X", "depop_specifics", {"size": "L"}, "Depop"),
        ("1X", "depop_specifics", {"size": "XXL"}, "Depop"),
        ("M", "ebay_specifics", {"size": None, "Size": "L"}, "eBay"),
        ("M", "poshmark_specifics", {"inventoryRows": [{"sizeSetId": "custom", "sizeId": "L", "quantity": 1}]}, "Poshmark"),
    ],
)
def test_clear_size_contradictions_are_flagged(general_size, specifics_key, specifics, expected_market):
    listing = _make_listing(
        size=general_size,
        **{specifics_key: specifics},
        **{native_contract.KEY: {"ebay": {"fields": []}, "poshmark": {"fields": []}, "mercari": {"fields": []}, "depop": {"fields": []}}},
    )

    result = validate_listing(
        listing,
        1,
        selected_marketplaces=["ebay", "poshmark", "mercari", "depop"],
    )

    assert not result.valid
    errs = _size_mismatch_errors(result)
    assert len(errs) == 1, result.errors
    assert "General" in errs[0]["message"]
    assert expected_market in errs[0]["message"]


def test_cross_marketplace_mismatch_flagged_when_general_size_is_blank():
    listing = _make_listing(
        size="",
        poshmark_specifics={"inventoryRows": [{"sizeSetId": "", "sizeId": "M", "quantity": 1}]},
        depop_specifics={"size": "L"},
    )

    result = validate_listing(listing, 1, selected_marketplaces=["poshmark", "depop"])

    errs = _size_mismatch_errors(result)
    assert len(errs) == 1, result.errors
    assert "Poshmark" in errs[0]["message"]
    assert "Depop" in errs[0]["message"]


def test_cross_marketplace_numeric_mismatch_flagged_even_when_general_is_letter():
    listing = _make_listing(
        size="M",
        poshmark_specifics={"inventoryRows": [{"sizeSetId": "", "sizeId": "8", "quantity": 1}]},
        depop_specifics={"size": "12"},
    )

    result = validate_listing(listing, 1, selected_marketplaces=["poshmark", "depop"])

    errs = _size_mismatch_errors(result)
    assert len(errs) == 1, result.errors
    assert "Poshmark" in errs[0]["message"]
    assert "Depop" in errs[0]["message"]


def test_mercari_range_catches_third_marketplace_contradiction():
    listing_num = _make_listing(
        size="M",
        mercari_specifics={"nativeSizeId": "4"},  # M (8-10)
        depop_specifics={"size": "12"},
        **{native_contract.KEY: {"mercari": {"fields": []}, "depop": {"fields": []}}},
    )
    assert len(_size_mismatch_errors(validate_listing(listing_num, 1, selected_marketplaces=["mercari", "depop"]))) == 1

    listing_letter = _make_listing(
        size="8",
        mercari_specifics={"nativeSizeId": "4"},  # M (8-10)
        depop_specifics={"size": "L"},
        **{native_contract.KEY: {"mercari": {"fields": []}, "depop": {"fields": []}}},
    )
    assert len(_size_mismatch_errors(validate_listing(listing_letter, 1, selected_marketplaces=["mercari", "depop"]))) == 1


def test_color_only_ebay_variations_and_same_size_poshmark_rows_still_validate():
    listing = _make_listing(
        size="M",
        ebay_specifics={
            "Size": "L",
            "variations": {
                "aspects": ["Color"],
                "rows": [
                    {"values": {"Color": "Red"}, "quantity": 1, "sku": "A-R", "price": "32"},
                    {"values": {"Color": "Blue"}, "quantity": 1, "sku": "A-B", "price": "32"},
                ],
            },
        },
        poshmark_specifics={
            "inventoryRows": [
                {"sizeSetId": "", "sizeId": "M", "quantity": 1, "sku": "A-R"},
                {"sizeSetId": "", "sizeId": "M", "quantity": 1, "sku": "A-B"},
            ],
        },
        **{native_contract.KEY: {"ebay": {"fields": []}, "poshmark": {"fields": []}}},
    )
    errs = _size_mismatch_errors(validate_listing(listing, 1, selected_marketplaces=["ebay", "poshmark"]))
    assert len(errs) == 1
    assert "eBay is L" in errs[0]["message"]
    assert "Poshmark is M" in errs[0]["message"]


def test_legacy_non_native_ebay_accepts_format_equivalents_and_flags_mismatches():
    for general, ebay_val in (("XXL", "2XL"), ("OS", "One Size"), ("9/10", "10"), ("PS", "SP"), ("34x32", "34")):
        listing = _make_listing(size=general, ebay_specifics={"size": ebay_val})
        result = validate_listing(listing, 1, selected_marketplaces=["ebay"])
        assert not _size_mismatch_errors(result), f"{general} vs {ebay_val}: {result.errors}"

    mismatch = _make_listing(size="M", ebay_specifics={"size": "L"})
    result = validate_listing(mismatch, 1, selected_marketplaces=["ebay"])
    errs = _size_mismatch_errors(result)
    assert len(errs) == 1
    assert "General is M" in errs[0]["message"]
    assert "eBay is L" in errs[0]["message"]


@pytest.mark.parametrize(
    ("general", "mercari_id", "depop"),
    [("16", "11", "L"), ("17", "12", "XL")],  # L (42-44), XL (46-48)
)
def test_mens_dress_shirt_neck_size_matches_letter_sizes(general, mercari_id, depop):
    """The top-level 'Shoes' in Clothing, Shoes & Accessories must not hide men's shirt sizing."""
    listing = _make_listing(
        title=f"Stafford {general} 34/35 Business Dress Shirt",
        brand="Stafford",
        size=general,
        department="Men",
        category_path="Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > Dress Shirts",
        ebay_specifics={"Size": general, "Department": "Men"},
        poshmark_specifics={"size": f"Neck {general}"},
        mercari_specifics={"nativeSizeId": mercari_id},
        depop_specifics={"size": depop},
        **{
            native_contract.KEY: {
                "ebay": {"fields": []},
                "poshmark": {"fields": []},
                "mercari": {"fields": []},
                "depop": {"fields": []},
            }
        },
    )

    result = validate_listing(listing, 1, selected_marketplaces=["ebay", "poshmark", "mercari", "depop"])

    assert not _size_mismatch_errors(result), result.errors


def test_mens_dress_shirt_real_letter_mismatch_still_flagged():
    listing = _make_listing(
        title="Stafford 16 34/35 Business Dress Shirt",
        brand="Stafford",
        size="16",
        department="Men",
        category_path="Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > Dress Shirts",
        ebay_specifics={"Size": "XL", "Department": "Men"},
        poshmark_specifics={"size": "Neck 16"},
        depop_specifics={"size": "L"},
        **{
            native_contract.KEY: {
                "ebay": {"fields": []},
                "poshmark": {"fields": []},
                "depop": {"fields": []},
            }
        },
    )

    result = validate_listing(listing, 1, selected_marketplaces=["ebay", "poshmark", "depop"])

    assert _size_mismatch_errors(result), result.errors


def test_mens_dress_shirt_glued_legacy_category_path_accepts_letter_sizes():
    listing = _make_listing(
        title="Stafford 16 34/35 Business Dress Shirt",
        brand="Stafford",
        size="16",
        department="Men",
        category_path="Clothing, Shoes & AccessoriesMen's ClothingShirtsDress Shirts",
        ebay_specifics={"Size": "16", "Department": "Men"},
        poshmark_specifics={"size": "Neck 16"},
        mercari_specifics={"nativeSizeId": "11"},
        depop_specifics={"size": "L"},
        **{
            native_contract.KEY: {
                "ebay": {"fields": []},
                "poshmark": {"fields": []},
                "mercari": {"fields": []},
                "depop": {"fields": []},
            }
        },
    )

    result = validate_listing(listing, 1, selected_marketplaces=["ebay", "poshmark", "mercari", "depop"])

    assert not _size_mismatch_errors(result), result.errors


def test_unselected_marketplace_does_not_block_scheduling_matching_marketplace():
    listing = _make_listing(
        size="M",
        poshmark_specifics={"inventoryRows": [{"sizeSetId": "", "sizeId": "M", "quantity": 1}]},
        depop_specifics={"size": "L"},
        **{native_contract.KEY: {"poshmark": {"fields": []}, "depop": {"fields": []}}},
    )

    posh_only = validate_listing(copy.deepcopy(listing), 1, selected_marketplaces=["poshmark"])
    assert not _size_mismatch_errors(posh_only)

    both = validate_listing(copy.deepcopy(listing), 1, selected_marketplaces=["poshmark", "depop"])
    assert len(_size_mismatch_errors(both)) == 1


# --- Legitimate cross-platform format equivalents (no false positives) --------


@pytest.mark.parametrize(
    ("label", "overrides"),
    [
        (
            "One Size / OS / One size",
            {
                "size": "One Size",
                "ebay_specifics": {"Size": "OS"},
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "OS", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "167"},  # One Size
                "depop_specifics": {"size": "One size"},
            },
        ),
        (
            "XL / XLARGE / X-Large / XL (16-18)",
            {
                "size": "XL",
                "ebay_specifics": {"Size": "X-Large"},
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "XL", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "6"},  # XL (16-18)
                "depop_specifics": {"size": "XLARGE"},
            },
        ),
        (
            "2XL / XXL / 2X / 2XL (20-22)",
            {
                "size": "2XL",
                "ebay_specifics": {"Size": "2XL"},
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "2X", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "7"},  # 2XL (20-22)
                "depop_specifics": {"size": "XXL"},
            },
        ),
        (
            "PS / SP / Petite S (4-6) / Depop S Petite",
            {
                "size": "PS",
                "sizeType": "Petites",
                "ebay_specifics": {"Size": "PS", "Size Type": "Petites"},
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "SP", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "292"},  # Petite S (4-6)
                "depop_specifics": {"size": "S", "sizeGrouping": "Petite"},
            },
        ),
        (
            "9/10 paired with 9 and 10 and M (8-10)",
            {
                "size": "9/10",
                "ebay_specifics": {"Size": "10"},
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "9", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "4"},  # M (8-10)
                "depop_specifics": {"size": "10"},
            },
        ),
        (
            "Mercari M (8-10) paired with M",
            {
                "size": "M",
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "M", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "4"},  # M (8-10)
                "depop_specifics": {"size": "M"},
            },
        ),
        (
            "Mercari M (8-10) paired with 8",
            {
                "size": "8",
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "8", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "4"},  # M (8-10)
                "depop_specifics": {"size": "8"},
            },
        ),
        (
            "Mercari M (8-10) paired with 10",
            {
                "size": "10",
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "10", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "4"},  # M (8-10)
                "depop_specifics": {"size": "10"},
            },
        ),
        (
            "Poshmark Juniors MJ paired with M and Mercari Juniors M (7-9)",
            {
                "size": "M",
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "MJ", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "353"},  # Juniors: M (7-9)
                "depop_specifics": {"size": "M"},
            },
        ),
        (
            "Waist 34x32 paired with 34 / Waist 34 / 34\" / 34 in.",
            {
                "size": "34x32",
                "ebay_specifics": {"Size": "34"},
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "34", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "25"},  # 34 in.
                "depop_specifics": {"size": '34"'},
            },
        ),
        (
            "Shoe 10 paired with US 10 and Mercari 10 (40.5)",
            {
                "size": "10",
                "ebay_specifics": {"Size": "10"},
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "10", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "72"},  # 10 (40.5)
                "depop_specifics": {"size": "US 10"},
            },
        ),
        (
            "Shoe 10.5 paired with Depop 10-10.5",
            {
                "size": "10.5",
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "10.5", "quantity": 1}]},
                "depop_specifics": {"size": "10-10.5"},
            },
        ),
        (
            "Toddler 4T paired with Poshmark 4TB, Depop 4 years, Mercari 4T",
            {
                "size": "4T",
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "4TB", "quantity": 1}]},
                "mercari_specifics": {"nativeSizeId": "97"},  # 4T
                "depop_specifics": {"size": "4 years"},
            },
        ),
        (
            "Kids L paired with Depop 14 years and Mercari L (10-12)",
            {
                "size": "L",
                "department": "Kids",
                "direct_category_ids": {"depop": "kidswear_tops"},
                "mercari_specifics": {"nativeSizeId": "104"},  # L (10-12)
                "depop_specifics": {"size": "14 years"},
            },
        ),
        (
            "European IT 48 paired with US L",
            {
                "size": "IT 48",
                "depop_specifics": {"size": "L"},
            },
        ),
        (
            "Depop Other and Mercari Not Specified are not contradictions",
            {
                "size": "M",
                "depop_specifics": {"size": "Other"},
                "mercari_specifics": {"nativeSizeId": "94"},  # Not Specified
            },
        ),
        (
            "Plus 1X paired with XL",
            {
                "size": "1X",
                "poshmark_specifics": {"inventoryRows": [{"sizeSetId": "", "sizeId": "1X", "quantity": 1}]},
                "depop_specifics": {"size": "XL"},
                "mercari_specifics": {"nativeSizeId": "6"},  # XL (16-18)
            },
        ),
    ],
)
def test_format_equivalents_do_not_produce_false_positives(label, overrides):
    listing = _make_listing(
        **overrides,
        **{native_contract.KEY: {"ebay": {"fields": []}, "poshmark": {"fields": []}, "mercari": {"fields": []}, "depop": {"fields": []}}},
    )

    result = validate_listing(
        listing,
        1,
        selected_marketplaces=["ebay", "poshmark", "mercari", "depop"],
    )

    assert not _size_mismatch_errors(result), f"{label}: {result.errors}"


def test_multisize_ebay_variations_and_poshmark_inventory_rows_do_not_false_positive():
    ebay_var_listing = _make_listing(
        size="M",
        ebay_specifics={
            "variations": {
                "aspects": ["Size"],
                "rows": [
                    {"values": {"Size": "S"}, "quantity": 1, "sku": "A-S", "price": "32"},
                    {"values": {"Size": "M"}, "quantity": 2, "sku": "A-M", "price": "32"},
                    {"values": {"Size": "L"}, "quantity": 1, "sku": "A-L", "price": "32"},
                ],
            },
        },
        depop_specifics={"size": "L"},
        **{native_contract.KEY: {"ebay": {"fields": []}, "depop": {"fields": []}}},
    )
    assert not _size_mismatch_errors(
        validate_listing(ebay_var_listing, 1, selected_marketplaces=["ebay", "depop"])
    )

    posh_multi_listing = _make_listing(
        size="S",
        poshmark_specifics={
            "multiItem": True,
            "inventoryRows": [
                {"sizeSetId": "", "sizeId": "S", "quantity": 1, "sku": ""},
                {"sizeSetId": "", "sizeId": "M", "quantity": 2, "sku": ""},
            ],
        },
        depop_specifics={"size": "M"},
        **{native_contract.KEY: {"poshmark": {"fields": []}, "depop": {"fields": []}}},
    )
    assert not _size_mismatch_errors(
        validate_listing(posh_multi_listing, 1, selected_marketplaces=["poshmark", "depop"])
    )


_POSH_WOMENS_TOPS = "000e8975d97b4e80ef00a955/00108975d97b4e80ef00a955"
_POSH_WOMENS_TOPS_STANDARD = "0100579fd97b4e26a60056e3"


@pytest.mark.parametrize("size_set_id", [_POSH_WOMENS_TOPS_STANDARD, ""])
def test_poshmark_uk_size_compares_through_its_us_equivalent(size_set_id):
    """Poshmark UK 8 is US 2 in the catalog: it matches General 2 and conflicts with General 8."""
    def listing(general: str) -> dict:
        return _make_listing(
            size=general,
            direct_category_ids={"poshmark": _POSH_WOMENS_TOPS},
            poshmark_specifics={
                "sizeSystem": "uk",
                "inventoryRows": [{"sizeSetId": size_set_id, "sizeId": "8UK", "quantity": 1}],
            },
            **{native_contract.KEY: {"poshmark": {"fields": []}}},
        )

    assert not _size_mismatch_errors(validate_listing(listing("2"), 1, selected_marketplaces=["poshmark"]))

    errs = _size_mismatch_errors(validate_listing(listing("8"), 1, selected_marketplaces=["poshmark"]))
    assert len(errs) == 1
    assert "Poshmark is 8 UK" in errs[0]["message"]


def test_poshmark_uk_size_without_size_set_uses_the_drafts_category():
    """UK 8 is US 4 in this category's groups, not the US 2 another category maps it to."""
    def listing(general: str) -> dict:
        return _make_listing(
            size=general,
            direct_category_ids={"poshmark": "000e8975d97b4e80ef00a955/001a8975d97b4e80ef00a955"},
            poshmark_specifics={
                "sizeSystem": "uk",
                "inventoryRows": [{"sizeSetId": "", "sizeId": "8UK", "quantity": 1}],
            },
            **{native_contract.KEY: {"poshmark": {"fields": []}}},
        )

    assert not _size_mismatch_errors(validate_listing(listing("4"), 1, selected_marketplaces=["poshmark"]))
    assert len(_size_mismatch_errors(validate_listing(listing("2"), 1, selected_marketplaces=["poshmark"]))) == 1


def test_poshmark_uk_size_without_category_is_skipped_when_groups_disagree():
    from anteroom.services import poshmark_form

    assert poshmark_form.size_us_label("8UK", size_system="uk") == ("8 UK", "")


def test_unselected_multisize_marketplaces_do_not_hide_a_selected_mismatch():
    listing = _make_listing(
        size="M",
        ebay_specifics={
            "variations": {
                "aspects": ["Size"],
                "rows": [
                    {"values": {"Size": "S"}, "quantity": 1, "sku": "A-S", "price": "32"},
                    {"values": {"Size": "L"}, "quantity": 1, "sku": "A-L", "price": "32"},
                ],
            },
        },
        poshmark_specifics={
            "inventoryRows": [
                {"sizeSetId": "", "sizeId": "S", "quantity": 1, "sku": ""},
                {"sizeSetId": "", "sizeId": "M", "quantity": 2, "sku": ""},
            ],
        },
        mercari_specifics={"nativeSizeId": "5"},  # L (12-14)
        depop_specifics={"size": "S"},
        **{native_contract.KEY: {"mercari": {"fields": []}, "depop": {"fields": []}}},
    )
    errs = _size_mismatch_errors(validate_listing(listing, 1, selected_marketplaces=["mercari", "depop"]))
    assert len(errs) == 1, errs


def test_listing_with_no_size_anywhere_does_not_produce_mismatch_error():
    listing = _make_listing(
        size="",
        ebay_specifics={},
        poshmark_specifics={},
        mercari_specifics={},
        depop_specifics={},
        **{native_contract.KEY: {"ebay": {"fields": []}, "poshmark": {"fields": []}, "mercari": {"fields": []}, "depop": {"fields": []}}},
    )

    result = validate_listing(
        listing,
        1,
        selected_marketplaces=["ebay", "poshmark", "mercari", "depop"],
    )

    assert not _size_mismatch_errors(result)
