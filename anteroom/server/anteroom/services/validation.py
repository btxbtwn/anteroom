from __future__ import annotations

import copy
import re
from functools import lru_cache

from pydantic import ValidationError

from anteroom.services.depop_fields import (
    DEPOP_CATEGORY_OPTIONAL_KEYS,
    VALID_DEPOP_GROUPING,
    VALID_DEPOP_PARCEL,
    canonical_depop_option,
    depop_offers_sizes,
    ensure_depop_category_optionals,
    infer_depop_styles,
)
from anteroom.services.ebay_fields import (
    EBAY_CATEGORY_OPTIONAL_KEYS,
    EBAY_FABRIC_WEIGHT_RE,
    EBAY_KEY_ALIASES,
    EBAY_OPTIONAL_DNA_KEYS,
    EBAY_OPTIONAL_EVIDENCE_KEYS,
    EBAY_OPTIONAL_FIXED_DEFAULTS,
    REQUIRED_EBAY_KEYS,
    ebay_optional_blank,
    ebay_optional_raw,
    ebay_season_parts,
    ensure_ebay_category_optionals,
    exact_ebay_season,
    flatten_ebay_specifics,
    infer_ebay_season,
    is_tagged_jeans_size,
    normalize_ebay_chest_size,
    normalize_ebay_fabric_weight,
    normalize_ebay_season_value,
    promote_required_ebay_specifics,
)
from anteroom.services.etsy_fields import (
    ETSY_CATEGORY_OPTIONAL_KEYS,
    ETSY_INELIGIBLE_NOTICE,
    ETSY_OPTIONAL_DNA_KEYS,
    VALID_ETSY_WHAT,
    VALID_ETSY_WHO,
    etsy_listing_type,
    etsy_what_raw,
    etsy_eligible,
    etsy_when_options,
    etsy_when_raw,
    etsy_when_to_store,
    etsy_who_raw,
    is_etsy_digital_listing,
    resolve_etsy_when,
    etsy_when_unclear_note,
)
from anteroom.models.sizes import SizeSpec, parse_size, size_subsumes_both, sizes_compatible, title_names_size
from anteroom.models.listing_values import (
    DNA_VALUE,
    ValidationResult,
    add_issue,
    allowed_match,
    as_list,
    as_mapping,
    canonical_option,
    dedupe_schema_errors,
    evidence_unknown,
    marketplace_dropdown_forms,
    text_value,
)
from anteroom.models.schema import (
    PACKAGE_DIMS_PATTERN,
    VALID_DEPOP_AGE,
    VALID_DEPOP_MATERIAL,
    VALID_DEPOP_OCCASION,
    VALID_DEPOP_SOURCE,
    VALID_DEPOP_STYLE,
    VALID_CONDITIONS,
    ListingSchema,
)
from anteroom.services.marketplaces import (
    FILLABLE_MARKETPLACES,
    MARKETPLACE_CATALOG,
    get_selected_marketplaces,
)
from anteroom.services.garment_fields import (
    apply_category_field_guard,
    is_bottoms_listing,
    is_top_only_field_key,
)

TITLE_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "of", "with", "for", "in", "on", "to",
})

VENDOO_GENERAL_COLOR_ALIASES = {
    "grey": "Gray",
    "multi": "Multicolor",
    "multi color": "Multicolor",
    "multicolour": "Multicolor",
    "navy": "Blue",
    "burgundy": "Red",
    "maroon": "Red",
    "wine": "Red",
    "khaki": "Beige",
}


def _vendoo_general_color(value: object) -> str | None:
    raw = text_value(value)
    if not raw:
        return None
    allowed = marketplace_dropdown_forms().get("vendoo", {}).get("primaryColor", [])
    exact = canonical_option(raw, allowed)
    if exact:
        return exact
    key = re.sub(r"[-_]+", " ", raw).casefold()
    return VENDOO_GENERAL_COLOR_ALIASES.get(key)


def _title_tokens(title: str) -> list[str]:
    return [part for part in re.split(r"\s+", title.strip()) if part]


def _title_follows_formula(title: str, brand: str, size: str) -> bool:
    tokens = [token.lower() for token in _title_tokens(title)]
    if len(tokens) < 4:
        return False
    if brand:
        brand_tokens = [part.lower() for part in brand.split() if part]
        if tokens[:len(brand_tokens)] != brand_tokens:
            return False
        rest = tokens[len(brand_tokens):]
    else:
        rest = tokens
    if size:
        size_tokens = [part.lower() for part in _title_tokens(size)]
        if rest[:len(size_tokens)] != size_tokens and not title_names_size(title, size):
            return False
    meaningful = [token for token in tokens if token not in TITLE_STOPWORDS]
    return len(meaningful) >= 4


def _description_follows_formula(description: str) -> bool:
    from anteroom.services.skill_formulas import (
        DESCRIPTION_BLOCKS,
        active_description_template,
        match_description_blocks,
        description_formula_markers,
    )

    text = description.strip()
    if not text:
        return False
    template = active_description_template()
    selected = match_description_blocks(template)
    if selected is not None:
        # Optional facts (including Flaws on a flawless item) can leave one block.
        template = "\n\n".join(
            block.snippet for block in DESCRIPTION_BLOCKS
            if block.id in selected and not block.optional and block.id != "flaws"
        )
    # Typed formulas retain their layout; catalog formulas require only their mandatory blocks.
    if "\n" in template and (len(text) < 40 or "\n" not in text):
        return False
    lower = text.lower()
    return all(marker in lower for marker in description_formula_markers())


def _category_issue(path: str) -> str | None:
    """Why a General category path cannot be used, or None when it is a known final category (#2075).

    A final category has no subcategories, however deep it sits.
    """
    from anteroom.services.category_tree_seed import general_category_paths

    parts = [part.strip() for part in re.split(r"\s*>\s*", path) if part.strip()]
    final = general_category_paths().get(" > ".join(parts).casefold())
    if final is None:
        return "Choose a category from the category list"
    if not final:
        return "Choose a category with no subcategories"
    return None


def _department_matches_category(department: str, category_path: str) -> bool:
    dep = department.lower()
    path = category_path.lower()
    if not dep or not path:
        return True
    if "women" in dep and "men" in path and "women" not in path:
        return False
    if dep == "men" and "women" in path:
        return False
    return True


def ensure_poshmark_style_tags(listing: dict) -> bool:
    """Fill Poshmark style tags when empty so Additional Details is not blank."""
    if not isinstance(listing, dict):
        return False
    raw = listing.get("poshmark_specifics")
    if not isinstance(raw, dict):
        return False
    tags = as_list(raw.get("styleTags") or raw.get("style_tags"))
    if tags:
        return False
    from anteroom.services.depop_fields import infer_depop_styles
    from anteroom.services.ebay_fields import ebay_season_haystack
    from anteroom.models.listing_values import infer_known_options

    depop = listing.get("depop_specifics")
    if not isinstance(depop, dict):
        depop = {}
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        ebay = {}
    filled: list[str] = []
    for candidate in as_list(depop.get("style")):
        text_tag = text_value(candidate)
        if text_tag and text_tag not in filled and text_tag.casefold() != DNA_VALUE.casefold():
            filled.append(text_tag)
        if len(filled) >= 3:
            break
    if len(filled) < 3:
        for style in infer_depop_styles(listing, ebay=ebay, limit=3, exclude=filled):
            if style not in filled:
                filled.append(style)
            if len(filled) >= 3:
                break
    if len(filled) < 3:
        posh_options = (
            "Casual", "Streetwear", "Vintage", "Retro", "Bohemian", "Athletic",
            "Preppy", "Minimalist", "Graphic Tee", "Floral", "Oversized", "Cotton",
        )
        hay = ebay_season_haystack(listing, ebay)
        for tag in infer_known_options(
            hay,
            posh_options,
            cues={
                "Streetwear": (r"\bstreetwear\b", r"\bgraphic\b"),
                "Athletic": (r"\bathletic\b", r"\bworkout\b"),
                "Floral": (r"\bfloral\b",),
                "Oversized": (r"\boversized\b",),
                "Vintage": (r"\bvintage\b",),
                "Retro": (r"\bretro\b",),
                "Bohemian": (r"\bboho\b", r"\bbohemian\b"),
                "Graphic Tee": (r"\bgraphic\s*(?:tee|t[\s-]?shirt)\b",),
                "Cotton": (r"\bcotton\b",),
                "Casual": (r"\bcasual\b", r"\btee\b", r"\bt[\s-]?shirt\b"),
            },
            fallbacks=("Casual", "Minimalist", "Cotton"),
            limit=3,
            exclude=filled,
        ):
            if tag not in filled:
                filled.append(tag)
            if len(filled) >= 3:
                break
    while len(filled) < 3:
        for fallback in ("Casual", "Minimalist", "Cotton"):
            if fallback not in filled:
                filled.append(fallback)
            if len(filled) >= 3:
                break
    posh = dict(raw)
    posh["styleTags"] = filled[:3]
    listing["poshmark_specifics"] = posh
    return True


def ensure_mercari_shipping_label(listing: dict) -> bool:
    from anteroom.services.mercari_shipping_label import reconcile_shipping_label

    return reconcile_shipping_label(listing, create=False, force=False)


# Containers keep their own names — only leaf value keys are canonicalized.
KEY_CANONICAL_SKIP = frozenset({"category_specifics", "marketplace_specifics", "marketplaceSpecifics"})


def _squash_key(text: str) -> str:
    from anteroom.services.fill_log import squash_field_key

    return squash_field_key(text)


@lru_cache(maxsize=1)
def _canonical_by_squash() -> dict[str, str]:
    """Known JSON keys indexed by their case/separator-free form."""
    from anteroom.services.registry import LABEL_TO_JSON_KEY

    known: list[str] = [
        *ListingSchema.model_fields,
        *LABEL_TO_JSON_KEY.values(),
        *REQUIRED_EBAY_KEYS,
        *EBAY_CATEGORY_OPTIONAL_KEYS,
        *ETSY_CATEGORY_OPTIONAL_KEYS,
        *DEPOP_CATEGORY_OPTIONAL_KEYS,
    ]
    return {_squash_key(key): key for key in known if _squash_key(key)}


def _canonicalize_record_keys(record: dict, *, allowed: frozenset[str] | None = None) -> bool:
    """Rename keys that differ from the canonical JSON key only by case or separators.

    Heals listings where a gap fill wrote `sizetype` instead of `sizeType`, which reads
    as an empty required field even though the value is sitting in the JSON.
    """
    from anteroom.services.fill_log import field_lookup_key
    from anteroom.services.registry import label_to_json_key

    changed = False
    for key in list(record):
        if key in KEY_CANONICAL_SKIP or _squash_key(key) == "chestsize":
            # Chest Size keeps its eBay label spelling; normalization rewrites
            # its value rather than moving it between key spellings.
            continue
        value = record[key]
        if isinstance(value, dict):
            continue
        squashed = _squash_key(key)
        known = _canonical_by_squash()
        # Keys the app reads may be reached through label normalization; anything else
        # is only renamed when it differs from its JSON key by case or separators alone.
        canonical = known.get(squashed) or known.get(_squash_key(field_lookup_key(key)))
        if not canonical:
            canonical = label_to_json_key(field_lookup_key(key))
            if not canonical or _squash_key(canonical) != squashed:
                continue
        if canonical == key:
            continue
        if allowed is not None and canonical not in allowed:
            continue
        # Same field under two spellings: the canonical value is the one everything reads.
        if ebay_optional_blank(record.get(canonical)):
            record[canonical] = value
        record.pop(key, None)
        changed = True
    return changed


def canonicalize_listing_keys(listing: dict) -> bool:
    if not isinstance(listing, dict):
        return False
    changed = _canonicalize_record_keys(listing, allowed=frozenset(ListingSchema.model_fields))
    if flatten_ebay_specifics(listing):
        changed = True
    for marketplace in FILLABLE_MARKETPLACES:
        specifics = listing.get(f"{marketplace}_specifics")
        if not isinstance(specifics, dict):
            continue
        if _canonicalize_record_keys(specifics):
            changed = True
        nested = specifics.get("category_specifics")
        if isinstance(nested, dict) and _canonicalize_record_keys(nested):
            changed = True
    if promote_required_ebay_specifics(listing):
        changed = True
    return changed


def _ensure_general_condition(listing: dict) -> bool:
    """Put a Vendoo general condition on every physical listing.

    Loose words (`Good`, `Used`) miss the dropdown. A blank condition leaves the
    field empty, so resale listings fall back to Pre-Owned - Good.
    """
    if is_etsy_digital_listing(listing):
        return False
    raw = text_value(listing.get("condition"))
    if not raw and not any(text_value(listing.get(key)) for key in ("title", "description", "brand", "size")):
        return False
    canonical = ListingSchema.validate_condition(raw) if raw else ""
    if not canonical or canonical not in VALID_CONDITIONS:
        canonical = "Pre-Owned - Good"
    if canonical == raw:
        return False
    listing["condition"] = canonical
    return True


def _etsy_what_from_category(listing: dict) -> str:
    """Etsy's "What is it?" read from the chosen Etsy category, or "" with none.

    Etsy files supplies and tools under Craft Supplies & Tools, so the category
    answers the question: there a supply, anywhere else a finished product.
    """
    from anteroom.services.vendoo_categories import path_parts

    paths = listing.get("marketplace_categories")
    parts = path_parts(paths.get("etsy")) if isinstance(paths, dict) else []
    if not parts:
        return ""
    return "A supply or tool to make things" if parts[0].startswith("Craft Supplies") else "A finished product"


def normalize_listing_dropdowns(listing: dict) -> bool:
    """Rewrite dropdown values to the current Vendoo options."""
    if not isinstance(listing, dict):
        return False
    changed = canonicalize_listing_keys(listing)
    # Poshmark original price is always 0. A compare-at or previous asking
    # price is not shown.
    poshmark = listing.get("poshmark_specifics")
    if isinstance(poshmark, dict) and poshmark.get("originalPrice") != 0:
        poshmark["originalPrice"] = 0
        changed = True
    if _ensure_general_condition(listing):
        changed = True

    # Root colors feed Vendoo General. Keep them in that form's exact
    # vocabulary; marketplace-specific color names are mapped during fill.
    for key in ("primaryColor", "secondaryColor"):
        raw_color = text_value(listing.get(key))
        color = _vendoo_general_color(raw_color)
        if color and color != raw_color:
            listing[key] = color
            changed = True

    # Shipping weight often lands only under marketplace specifics — promote it.
    if "weight_lb" not in listing and "weight_oz" not in listing:
        ebay = listing.get("ebay_specifics")
        if not isinstance(ebay, dict):
            ebay = {}
        pounds = ebay.get("pounds") if isinstance(ebay, dict) else None
        ounces = ebay.get("ounces") if isinstance(ebay, dict) else None
        if pounds is None and ounces is None:
            for key in ("mercari_specifics", "etsy_specifics", "depop_specifics"):
                block = listing.get(key)
                if isinstance(block, dict):
                    if pounds is None and block.get("pounds") is not None:
                        pounds = block.get("pounds")
                    if ounces is None and block.get("ounces") is not None:
                        ounces = block.get("ounces")
        try:
            lb = int(pounds or 0)
            oz = int(ounces or 0)
        except (TypeError, ValueError):
            lb, oz = 0, 0
        if lb > 0 or oz > 0:
            listing["weight_lb"] = lb
            listing["weight_oz"] = oz
            changed = True
    elif "weight_lb" not in listing:
        listing["weight_lb"] = 0
        changed = True
    elif "weight_oz" not in listing:
        listing["weight_oz"] = 0
        changed = True

    ebay = listing.get("ebay_specifics")
    if isinstance(ebay, dict):
        raw_season = ebay.get("season")
        if raw_season in (None, "") and ebay.get("Season") not in (None, ""):
            raw_season = ebay.get("Season")
        missing = raw_season in (None, "", [], ()) and "season" not in ebay and "Season" not in ebay
        if missing:
            ebay = dict(ebay)
            ebay["season"] = infer_ebay_season(listing, ebay=ebay)
            ebay.pop("Season", None)
            listing["ebay_specifics"] = ebay
            changed = True
        else:
            normalized_season, season_changed = normalize_ebay_season_value(
                raw_season,
                listing=listing,
                ebay=ebay,
            )
            if season_changed or ("Season" in ebay and ebay.get("Season") != normalized_season):
                ebay = dict(ebay)
                ebay["season"] = (
                    infer_ebay_season(listing, ebay=ebay)
                    if normalized_season is None
                    else normalized_season
                )
                ebay.pop("Season", None)
                listing["ebay_specifics"] = ebay
                changed = True

    if ensure_ebay_category_optionals(listing):
        changed = True
    if apply_category_field_guard(listing):
        changed = True
    if ensure_depop_category_optionals(listing):
        changed = True
    if ensure_poshmark_style_tags(listing):
        changed = True
    if ensure_mercari_shipping_label(listing):
        changed = True

    depop = listing.get("depop_specifics")
    if isinstance(depop, dict):
        depop = dict(depop)
        depop_changed = False
        from anteroom.services.chrome_catalog import KNOWN_PARCEL_IDS
        from anteroom.services.depop_form import normalize_condition

        raw_condition = depop.get("condition")
        if isinstance(raw_condition, str) and raw_condition.strip():
            canonical_condition = normalize_condition(raw_condition)
            if canonical_condition and canonical_condition != raw_condition:
                depop["condition"] = canonical_condition
                depop_changed = True

        raw = text_value(depop.get("parcelSize") or depop.get("parcel_size"))
        canonical = None if raw in KNOWN_PARCEL_IDS else (canonical_option(raw, VALID_DEPOP_PARCEL) if raw else None)
        if canonical and canonical != raw:
            depop["parcelSize"] = canonical
            if "parcel_size" in depop:
                depop["parcel_size"] = canonical
            depop_changed = True
        for key, allowed in (("source", VALID_DEPOP_SOURCE), ("age", VALID_DEPOP_AGE)):
            # Depop's Source and Age are multi-selects: the form and field fill
            # store a list of labels or codes. Keep that shape; only collapse a
            # single string when the listing already held a scalar.
            raw_value = depop.get(key)
            values = as_list(raw_value)
            if not values:
                continue
            canonical_values: list[str] = []
            for item in values:
                hit = canonical_depop_option(item, key, allowed)
                if hit and hit not in canonical_values:
                    canonical_values.append(hit)
            if not canonical_values:
                continue
            new_value: object = (
                canonical_values
                if isinstance(raw_value, list) or len(canonical_values) > 1
                else canonical_values[0]
            )
            if new_value != raw_value:
                depop[key] = new_value
                depop_changed = True
        styles = as_list(depop.get("style"))
        mapped: list[str] = []
        had_invalid = False
        for style in styles:
            hit = canonical_depop_option(style, "style", VALID_DEPOP_STYLE)
            if hit:
                if hit not in mapped:
                    mapped.append(hit)
            elif str(style or "").strip():
                had_invalid = True
        from anteroom.services.seller_overrides import is_locked

        if styles:
            if had_invalid:
                if not is_locked(listing, "depop_specifics.style"):
                    if len(mapped) < 3:
                        inferred = infer_depop_styles(listing, limit=3, exclude=mapped)
                        for style in inferred:
                            if style not in mapped:
                                mapped.append(style)
                            if len(mapped) >= 3:
                                break
                    mapped = mapped[:3]
                    if mapped != styles:
                        depop["style"] = mapped
                        depop_changed = True
            elif mapped != styles:
                depop["style"] = mapped
                depop_changed = True
        if depop_changed:
            listing["depop_specifics"] = depop
            changed = True

    etsy = listing.get("etsy_specifics")
    if isinstance(etsy, dict):
        etsy = dict(etsy)
        who = etsy_who_raw(etsy)
        what = etsy_what_raw(etsy) or _etsy_what_from_category(listing)
        when_raw = etsy_when_raw(etsy, listing)
        if who and text_value(etsy.get("who_made")) != who:
            etsy["who_made"] = who
            changed = True
        if what and text_value(etsy.get("what_is")) != what:
            etsy["what_is"] = what
            changed = True
        canonical_when = etsy_when_to_store(when_raw, listing, etsy_when_options()) if when_raw else ""
        if canonical_when and text_value(etsy.get("when_made")) != canonical_when:
            etsy["when_made"] = canonical_when
            if "whenMade" in etsy:
                etsy["whenMade"] = canonical_when
            changed = True
        listing["etsy_specifics"] = etsy

    return changed


_CROSS_SIZE_MARKETPLACES: tuple[tuple[str, str], ...] = (
    ("ebay", "eBay"),
    ("poshmark", "Poshmark"),
    ("mercari", "Mercari"),
    ("depop", "Depop"),
)


def _ebay_size_raw(ebay: dict) -> object:
    nested = ebay.get("category_specifics")
    containers = (ebay, nested) if isinstance(nested, dict) else (ebay,)
    for container in containers:
        for key in ("size", "Size"):
            val = container.get(key)
            if not ebay_optional_blank(val):
                return val
        for key, val in container.items():
            if str(key).strip().casefold() == "size" and not ebay_optional_blank(val):
                return val
    return None


def _ebay_is_multisize(ebay: dict) -> bool:
    variations = ebay.get("variations")
    if isinstance(variations, dict):
        rows = variations.get("rows")
        if isinstance(rows, list) and rows:
            aspects = [str(aspect or "").strip().casefold() for aspect in (variations.get("aspects") or [])]
            if any("size" in aspect for aspect in aspects):
                return True
            row_sizes: set[str] = set()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                values = row.get("values")
                if not isinstance(values, dict):
                    continue
                for key, val in values.items():
                    if "size" in str(key or "").casefold():
                        cleaned = text_value(val)
                        if cleaned:
                            row_sizes.add(cleaned.casefold())
            if len(row_sizes) > 1:
                return True
    raw = _ebay_size_raw(ebay)
    if isinstance(raw, (list, tuple)):
        distinct = {text_value(item).casefold() for item in raw if text_value(item)}
        if len(distinct) > 1:
            return True
    return False


def _poshmark_size_info(payload: dict, poshmark: dict) -> tuple[str, str, bool]:
    """Return ``(display_size, us_size, is_multisize)`` from Poshmark specifics.

    UK, EU and AU sizes compare through the catalog's US equivalent.
    """
    from anteroom.services import poshmark_form

    direct_cats = as_mapping(payload.get("direct_category_ids")) or {}
    category_id = str(direct_cats.get("poshmark") or "")
    size_system = str(poshmark.get("sizeSystem") or "us")
    rows = poshmark.get("inventoryRows")
    if isinstance(rows, list):
        resolved: list[tuple[str, str]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            sid = text_value(row.get("sizeId"))
            if not sid:
                continue
            display, us_label = poshmark_form.size_us_label(
                sid,
                size_set_id=row.get("sizeSetId"),
                category_id=category_id,
                size_system=size_system,
            )
            if us_label:
                resolved.append((display, us_label))
        if resolved:
            distinct_labels = {us_label.casefold() for _display, us_label in resolved}
            if len(distinct_labels) > 1:
                # Multiple inventory rows with distinct sizes represent a multi-size listing.
                return "", "", True
            return resolved[0][0], resolved[0][1], False
    native_id = text_value(poshmark.get("nativeSizeId"))
    if native_id:
        display, us_label = poshmark_form.size_us_label(
            native_id,
            size_set_id=poshmark.get("sizeSetId"),
            category_id=category_id,
            size_system=size_system,
        )
        return display, us_label, False
    size = text_value(poshmark.get("size"))
    return size, size, False


def _is_women_apparel(payload: dict) -> bool:
    """True when the listing is women's clothing (not shoes or bras)."""
    dept = text_value(payload.get("department")).casefold()
    category = text_value(payload.get("category_path")).casefold()
    ebay = as_mapping(payload.get("ebay_specifics")) or {}
    ebay_dept = text_value(ebay.get("Department")).casefold()
    if not (dept.startswith("women") or ebay_dept.startswith("women") or "women" in category):
        return False
    non_root_segments = [seg.strip() for seg in category.split(">") if "clothing" not in seg]
    if any(
        word in seg
        for seg in non_root_segments
        for word in ("shoe", "sneaker", "boot", "sandal", "heel", "bra", "intimates")
    ):
        return False
    return True


_WOMEN_WAIST_EQUIVALENTS: dict[int, tuple[tuple[int, int], frozenset[str]]] = {
    23: ((0, 0), frozenset({"XXS", "XS"})),
    24: ((0, 1), frozenset({"XXS", "XS"})),
    25: ((0, 2), frozenset({"XS"})),
    26: ((2, 4), frozenset({"XS", "S"})),
    27: ((4, 6), frozenset({"S"})),
    28: ((6, 8), frozenset({"S", "M"})),
    29: ((6, 9), frozenset({"M"})),
    30: ((8, 11), frozenset({"M", "L"})),
    31: ((10, 13), frozenset({"L"})),
    32: ((12, 14), frozenset({"L"})),
    33: ((12, 15), frozenset({"L", "XL"})),
    34: ((14, 16), frozenset({"L", "XL"})),
}
_MENS_NECK_LETTER_EQUIVALENTS: dict[float, frozenset[str]] = {
    14.0: frozenset({"S"}),
    14.5: frozenset({"S"}),
    15.0: frozenset({"M"}),
    15.5: frozenset({"M"}),
    16.0: frozenset({"L"}),
    16.5: frozenset({"L"}),
    17.0: frozenset({"XL"}),
    17.5: frozenset({"XL", "2XL"}),
    18.0: frozenset({"2XL"}),
    18.5: frozenset({"2XL", "3XL"}),
}


def _is_women_bottoms(payload: dict) -> bool:
    """True when the listing is women's jeans, pants, shorts, or skirts."""
    if not _is_women_apparel(payload):
        return False
    direct = as_mapping(payload.get("direct_category_ids")) or {}
    haystack = " ".join(
        text_value(v).casefold()
        for v in (
            payload.get("category_path"),
            direct.get("ebay_path"),
            direct.get("depop"),
            direct.get("poshmark"),
            direct.get("mercari"),
        )
        if v
    )
    return any(word in haystack for word in ("pant", "jean", "short", "trouser", "capri", "skirt", "legging", "bottom"))


def _is_mens_shirt(payload: dict) -> bool:
    """True when the listing is a men's shirt (not bottoms or shoes)."""
    dept = text_value(payload.get("department")).casefold()
    category = text_value(payload.get("category_path")).casefold()
    ebay = as_mapping(payload.get("ebay_specifics")) or {}
    ebay_dept = text_value(ebay.get("Department") or ebay.get("department")).casefold()
    is_men = (
        dept.startswith("men")
        or ebay_dept.startswith("men")
        or ("men" in category and "women" not in category)
    )
    if not is_men:
        return False
    direct = as_mapping(payload.get("direct_category_ids")) or {}

    def without_department_prefix(value) -> str:
        # Saved legacy paths may glue the root directly to the next segment.
        return text_value(value).casefold().removeprefix("clothing, shoes & accessories")

    haystack = " ".join(
        without_department_prefix(v)
        for v in (category, direct.get("ebay_path"), direct.get("depop"))
        if v
    )
    if any(word in haystack for word in ("pant", "jean", "short", "shoe", "sneaker", "boot")):
        return False
    return "shirt" in haystack or "top" in haystack


def _women_bottoms_sizes_compatible(spec_a: SizeSpec, spec_b: SizeSpec) -> bool:
    """True when one side is a women's waist-inch size (23-34) and the other is its US numeric/letter equivalent."""
    for waist_spec, other_spec in ((spec_a, spec_b), (spec_b, spec_a)):
        if waist_spec.letters or len(waist_spec.numbers) != 1:
            continue
        lo, hi = waist_spec.numbers[0]
        if lo != hi or not lo.is_integer():
            continue
        equiv = _WOMEN_WAIST_EQUIVALENTS.get(int(lo))
        if equiv is None:
            continue
        num_range, letters = equiv
        if other_spec.letters and (other_spec.letters & letters):
            return True
        if other_spec.numbers and any(a <= num_range[1] and num_range[0] <= b for a, b in other_spec.numbers):
            return True
    return False


def _mens_neck_letter_compatible(spec_a: SizeSpec, spec_b: SizeSpec) -> bool:
    """True when one side is a men's dress-shirt neck size (14-18.5) and the other is its letter equivalent."""
    for neck_spec, other_spec in ((spec_a, spec_b), (spec_b, spec_a)):
        if neck_spec.letters or len(neck_spec.numbers) != 1 or not other_spec.letters:
            continue
        lo, hi = neck_spec.numbers[0]
        if lo != hi:
            continue
        letters = _MENS_NECK_LETTER_EQUIVALENTS.get(lo)
        if letters and (other_spec.letters & letters):
            return True
    return False


def _eu_women_sizes_compatible(raw_a: str, spec_a: SizeSpec, raw_b: str, spec_b: SizeSpec) -> bool:
    """True when one side is an EU women's numeric size (32-48) and the other is its US equivalent."""
    from anteroom.models.sizes import eu_women_size_equivalents

    for raw, other_spec in ((raw_a, spec_b), (raw_b, spec_a)):
        equiv = eu_women_size_equivalents(raw, allow_bare=True)
        if equiv is None:
            continue
        us_num, us_letter = equiv
        if sizes_compatible(parse_size(us_num), other_spec) and sizes_compatible(parse_size(us_letter), other_spec):
            return True
    return False


def _check_cross_marketplace_sizes(
    result: ValidationResult,
    payload: dict,
    raw_specifics: dict[str, dict],
    selected_set: set[str],
) -> None:
    """Flag clear size contradictions across General and populated marketplace specifics (#2507)."""
    from anteroom.services import mercari_form
    from anteroom.services.depop_fields import depop_is_kids, depop_size_for

    raw_ebay = raw_specifics.get("ebay")
    if "ebay" in selected_set and raw_ebay and _ebay_is_multisize(raw_ebay):
        return
    raw_poshmark = raw_specifics.get("poshmark")
    poshmark_display = poshmark_us = ""
    if "poshmark" in selected_set and raw_poshmark:
        poshmark_display, poshmark_us, posh_multisize = _poshmark_size_info(payload, raw_poshmark)
        if posh_multisize:
            return

    entries: list[tuple[str, str, SizeSpec]] = []
    from anteroom.services.bottoms_sizes import mapped_bottoms_size

    general_raw = text_value(payload.get("size") or payload.get("size_us"))
    general_spec = parse_size(general_raw)
    if general_spec is not None:
        entries.append(("General", general_raw, general_spec))

    # Letter and numeric scales aren't generally comparable. An observed numeric
    # jeans tag is different: it is evidence for this item's General size, not
    # a conversion inferred from another marketplace's answer.
    evidence = as_mapping(payload.get("_generation_size")) or {}
    category_ids = as_mapping(payload.get("direct_category_ids")) or {}
    tag = text_value(evidence.get("value"))
    if ("ebay" in selected_set and evidence.get("source") == "tag"
            and is_tagged_jeans_size(text_value(category_ids.get("ebay")), tag.upper().removesuffix("P"))
            and general_spec is not None):
        tag_spec = parse_size(tag)
        if (tag_spec is not None
                and (not (general_spec.numbers or general_spec.double_zero) or not sizes_compatible(general_spec, tag_spec))):
            add_issue(result, "size", f"General size must match the confirmed jeans tag size {tag}.")
            return

    for market, label in _CROSS_SIZE_MARKETPLACES:
        if market not in selected_set:
            continue
        block = raw_specifics.get(market)
        if not block:
            continue
        if market == "ebay":
            raw_val = _ebay_size_raw(block)
            if isinstance(raw_val, (list, tuple)):
                non_empty = [text_value(item) for item in raw_val if text_value(item)]
                display = non_empty[0] if non_empty else ""
            else:
                display = text_value(raw_val)
        elif market == "poshmark":
            display = poshmark_display
        elif market == "mercari":
            native_id = text_value(block.get("nativeSizeId"))
            display = mercari_form.size_label(native_id) if native_id else text_value(block.get("size"))
        else:
            display = text_value(block.get("size"))
        spec = parse_size(poshmark_us if market == "poshmark" else display)
        if spec is None:
            continue
        if general_spec is not None and not sizes_compatible(general_spec, spec):
            expected = mapped_bottoms_size(payload, market)
            if expected and display.casefold() == expected.casefold():
                # The marketplace offered a neighboring size for this exact tag.
                spec = general_spec
        entries.append((label, display, spec))

    if len(entries) < 2:
        return

    kids_depop = depop_is_kids(payload)
    women_apparel = _is_women_apparel(payload)
    women_bottoms = _is_women_bottoms(payload)
    mens_shirt = _is_mens_shirt(payload)
    conflict = False
    for i in range(len(entries)):
        label_i, raw_i, spec_i = entries[i]
        for j in range(i + 1, len(entries)):
            label_j, raw_j, spec_j = entries[j]
            if (
                label_i == "General"
                and label_j == "Depop"
                and kids_depop
                and depop_size_for(raw_i, payload).casefold() == raw_j.casefold()
            ):
                continue
            if sizes_compatible(spec_i, spec_j):
                continue
            if women_apparel and _eu_women_sizes_compatible(raw_i, spec_i, raw_j, spec_j):
                continue
            if women_bottoms and _women_bottoms_sizes_compatible(spec_i, spec_j):
                continue
            if mens_shirt and _mens_neck_letter_compatible(spec_i, spec_j):
                continue
            if general_spec is not None and i > 0 and size_subsumes_both(general_spec, spec_i, spec_j):
                continue
            conflict = True
            break
        if conflict:
            break

    if conflict:
        summary = ", ".join(f"{label} is {display}" for label, display, _ in entries)
        add_issue(result, "size", f"Sizes do not match across marketplaces: {summary}.")


def _raw_field_value(block: dict, name: str) -> tuple[bool, object]:
    """Whether ``block`` names ``name`` in any spelling, and the first value it holds."""
    folded = name.replace(" ", "").casefold()
    found = False
    for key, value in block.items():
        if str(key).replace(" ", "").casefold() == folded:
            found = True
            blank = value is None or value == [] or value == {} or (
                isinstance(value, str) and not value.strip()
            )
            if not blank:
                return True, value
    return found, None


def _check_required_marketplace_sizes(
    result: ValidationResult,
    payload: dict,
    raw_specifics: dict[str, dict],
    selected_set: set[str],
) -> None:
    """Block selected marketplaces whose own required size answer is empty.

    Captured native forms are checked by ``native_contract.gaps`` (including
    shared answers and optional/inapplicable rows), so only legacy drafts without
    a captured contract are handled here. Those mirror the same shared answers.
    """
    def add(field: str, message: str) -> None:
        if not any(error["field"] == field for error in result.errors):
            add_issue(result, field, message)

    contracts = payload.get("_native_forms")
    if not isinstance(contracts, dict):
        contracts = {}

    def raw_view() -> dict:
        view = copy.deepcopy(payload)
        for market, _label in _CROSS_SIZE_MARKETPLACES:
            if market in raw_specifics:
                view[f"{market}_specifics"] = copy.deepcopy(raw_specifics[market])
            else:
                view.pop(f"{market}_specifics", None)
        return view

    def shared_answer(market: str, path: str, row: dict | None = None) -> object:
        from anteroom.services.native_contract import shared_answer as resolve_shared

        return resolve_shared(raw_view(), row or {"path": path}, market, path)

    if "ebay" in selected_set:
        raw_ebay = raw_specifics.get("ebay")
        if isinstance(raw_ebay, dict) and not isinstance(contracts.get("ebay"), dict):
            nested = raw_ebay.get("category_specifics")
            containers = [raw_ebay] + ([nested] if isinstance(nested, dict) else [])
            has_key = False
            has_value = False
            for container in containers:
                found, value = _raw_field_value(container, "Size")
                has_key = has_key or found
                has_value = has_value or found and value is not None
            if has_value:
                pass
            elif has_key:
                add("ebay_specifics.Size", "eBay Size is required.")
            elif shared_answer("ebay", "ebay_specifics.Size") in (None, "", [], {}):
                add("ebay_specifics.Size", "eBay Size is required.")
    if "poshmark" in selected_set:
        raw_poshmark = raw_specifics.get("poshmark")
        if isinstance(raw_poshmark, dict) and not isinstance(contracts.get("poshmark"), dict):
            from anteroom.services.native_contract import inventory_has_size

            found, value = _raw_field_value(raw_poshmark, "inventoryRows")
            if found:
                if not inventory_has_size(value):
                    add("poshmark_specifics.inventoryRows", "Poshmark size is required.")
            else:
                path = "poshmark_specifics.inventoryRows"
                view = raw_view()
                row = {"path": path, "required": True}
                try:
                    from anteroom.services import poshmark_form

                    form = poshmark_form.form(view)
                    row = next((item for item in form.get("fields") or []
                                if item.get("path") == path), row)
                except Exception:
                    pass
                if not inventory_has_size(shared_answer("poshmark", path, row)):
                    add("poshmark_specifics.inventoryRows", "Poshmark size is required.")
    if "mercari" in selected_set:
        raw_mercari = raw_specifics.get("mercari")
        if isinstance(raw_mercari, dict) and not isinstance(contracts.get("mercari"), dict):
            found, value = _raw_field_value(raw_mercari, "nativeSizeId")
            if found:
                if value is None:
                    add("mercari_specifics.nativeSizeId", "Mercari size is required.")
            else:
                size_found, size_value = _raw_field_value(raw_mercari, "size")
                if size_found:
                    if size_value is None:
                        add("mercari_specifics.nativeSizeId", "Mercari size is required.")
                elif (
                    shared_answer("mercari", "mercari_specifics.nativeSizeId") in (None, "", [], {})
                    and not str(payload.get("size") or "").strip()
                ):
                    add("mercari_specifics.nativeSizeId", "Mercari size is required.")
    if "depop" in selected_set:
        raw_depop = raw_specifics.get("depop")
        if isinstance(raw_depop, dict) and not isinstance(contracts.get("depop"), dict):
            found, value = _raw_field_value(raw_depop, "size")
            if found:
                if value is None:
                    add("depop_specifics.size", "Depop size is required.")
            else:
                native_found, native_value = _raw_field_value(raw_depop, "nativeSizeId")
                if native_found:
                    if native_value is None:
                        add("depop_specifics.size", "Depop size is required.")
                elif shared_answer("depop", "depop_specifics.size") in (None, "", [], {}):
                    add("depop_specifics.size", "Depop size is required.")


def validate_listing(
    data: dict,
    required_photo_count: int | None = None,
    *,
    require_photos: bool = True,
    selected_marketplaces: list[str] | None = None,
    photo_roles: list[str] | None = None,
) -> ValidationResult:
    result = ValidationResult(valid=True)
    payload = data if isinstance(data, dict) else {}
    flatten_ebay_specifics(payload)
    apply_category_field_guard(payload)
    bottoms = is_bottoms_listing(payload)
    raw_size_specifics = {
        market: copy.deepcopy(block)
        for market, _label in _CROSS_SIZE_MARKETPLACES
        if isinstance((block := payload.get(f"{market}_specifics")), dict)
    }
    native_blocks = {market: copy.deepcopy(payload.get(f"{market}_specifics") or {})
                     for market in payload.get("_native_forms") or {}}
    normalize_listing_dropdowns(payload)
    for market, block in native_blocks.items():
        payload[f"{market}_specifics"] = block
    from anteroom.services.mercari_shipping_label import reconcile_shipping_label
    from anteroom.services.seller_overrides import preserving_locks

    reconcile_shipping_label(payload)
    preserving_locks(payload, normalize_ebay_chest_size)
    selected = list(selected_marketplaces) if selected_marketplaces is not None else get_selected_marketplaces()
    selected_set = {item.lower() for item in selected}
    digital_listing = is_etsy_digital_listing(payload)

    schema_errors: list[dict[str, str]] = []
    try:
        ListingSchema.model_validate(payload)
    except ValidationError as exc:
        result.valid = False
        for err in exc.errors():
            field = ".".join(str(loc) for loc in err["loc"])
            message = err["msg"]
            schema_errors.append({
                "field": field,
                "message": f"{field}: {message}" if field else message,
            })

    required_fields = [
        ("title", "Title is required"),
        ("description", "Description is required"),
        ("price", "Price is required"),
        ("brand", "Brand is required"),
    ]
    if not digital_listing:
        required_fields.append(("size", "Size is required"))
    for field, message in required_fields:
        if field in {err["field"] for err in schema_errors}:
            continue
        value = payload.get(field)
        missing = value is None or (isinstance(value, str) and not value.strip())
        if missing:
            add_issue(result, field, message)

    for err in dedupe_schema_errors(schema_errors):
        field = err["field"]
        if field in {"title", "description", "price"} and any(item["field"] == field for item in result.errors):
            continue
        result.errors.append(err)

    title = text_value(payload.get("title"))
    description = text_value(payload.get("description"))
    if title and len(title) > 80 and not any(err["field"] == "title" for err in result.errors):
        add_issue(result, "title", "Title must be 80 characters or less")
    if digital_listing and description and "instant download" not in description.lower() and "no physical item" not in description.lower():
        add_issue(
            result,
            "description",
            "Digital listings must state instant download and that no physical item will be shipped",
            warning=True,
        )

    if not digital_listing:
        if "weight_lb" not in payload and "weight_oz" not in payload:
            add_issue(result, "weight_oz", "Weight is required")
        else:
            try:
                pounds = int(payload.get("weight_lb") or 0)
                ounces = int(payload.get("weight_oz") or 0)
            except (TypeError, ValueError):
                pounds, ounces = 0, 0
            if pounds <= 0 and ounces <= 0:
                add_issue(result, "weight_oz", "Weight is required")

        package = text_value(payload.get("package_dimensions_in"))
        if package and not re.match(PACKAGE_DIMS_PATTERN, package, re.I):
            add_issue(result, "package_dimensions_in", "Package dimensions must use LxWxH inches, such as 13x10x3")
        elif not package:
            add_issue(result, "package_dimensions_in", "Package dimensions are required")
    else:
        package = text_value(payload.get("package_dimensions_in"))
        if package and not re.match(PACKAGE_DIMS_PATTERN, package, re.I):
            add_issue(result, "package_dimensions_in", "Package dimensions must use LxWxH inches, such as 13x10x3")

    category_path = text_value(payload.get("category_path"))
    if not category_path:
        add_issue(result, "category_path", "Category is required")
    elif category_issue := _category_issue(category_path):
        add_issue(result, "category_path", category_issue)
    department = text_value(payload.get("department"))
    if department and category_path and not _department_matches_category(department, category_path):
        add_issue(result, "department", "Department does not match the selected category")

    if require_photos and required_photo_count is not None and required_photo_count == 0:
        add_issue(result, "photos", "At least one product photo is required")
    if require_photos and photo_roles:
        from anteroom.services.photo_roles import warning_for_roles

        if photo_warning := warning_for_roles(photo_roles):
            # A cover that is a measurement or tag shot loses clicks; warn, never block.
            add_issue(result, "photos", photo_warning, warning=True)

    ebay = as_mapping(payload.get("ebay_specifics"))
    if payload.get("ebay_specifics") is not None and ebay is None:
        add_issue(result, "ebay_specifics", "eBay specifics must be an object")
        ebay = {}
    ebay = ebay or {}
    if "ebay" in selected_set and "ebay" not in native_blocks:
        for key in REQUIRED_EBAY_KEYS:
            if not text_value(ebay.get(key)):
                add_issue(result, f"ebay_specifics.{key}", f"eBay field '{key}' is required")
        for alias, canonical in EBAY_KEY_ALIASES.items():
            if alias in ebay and canonical not in ebay:
                add_issue(result, f"ebay_specifics.{canonical}", f"eBay key '{alias}' must be '{canonical}'")
        season = ebay.get("season")
        season_parts = ebay_season_parts(season)
        if not season_parts or any(exact_ebay_season(part) is None for part in season_parts):
            add_issue(
                result,
                "ebay_specifics.season",
                "eBay Season must be Spring, Summer, Fall, and/or Winter",
            )
        for key in EBAY_CATEGORY_OPTIONAL_KEYS:
            if key == "season" or (bottoms and is_top_only_field_key(key)):
                continue
            value = ebay_optional_raw(ebay, key)
            if ebay_optional_blank(value):
                # Empty is an answer: eBay takes the listing without it, and a
                # value nothing shows would be invented.
                if key in EBAY_OPTIONAL_FIXED_DEFAULTS:
                    add_issue(result, f"ebay_specifics.{key}", f"eBay optional '{key}' must be filled")
                elif key not in EBAY_OPTIONAL_EVIDENCE_KEYS and key not in EBAY_OPTIONAL_DNA_KEYS:
                    add_issue(
                        result,
                        f"ebay_specifics.{key}",
                        f"eBay optional '{key}' is empty. Fill it when the photos or tags show it.",
                        warning=True,
                    )
                continue
            text = text_value(value) if not isinstance(value, (list, tuple)) else ",".join(str(v) for v in value)
            is_dna = text.casefold() in {
                DNA_VALUE.casefold(), "n/a", "na", "none", "does not apply",
            }
            if is_dna and key not in EBAY_OPTIONAL_DNA_KEYS:
                add_issue(
                    result,
                    f"ebay_specifics.{key}",
                    (
                        "eBay Fabric Weight must be left blank unless a numeric value "
                        "(greater than 0, up to 1 decimal) is evidenced — never Does Not Apply"
                        if key == "fabricWeight"
                        else f"eBay '{key}' applies to this item — use a real value"
                    ),
                )
                continue
            if key == "fabricWeight" and text:
                normalized, _ = normalize_ebay_fabric_weight(text)
                match = EBAY_FABRIC_WEIGHT_RE.fullmatch(text_value(normalized) or text)
                if not match or float(match.group(1)) <= 0:
                    add_issue(
                        result,
                        "ebay_specifics.fabricWeight",
                        "eBay Fabric Weight must be a number greater than 0 with at most 1 decimal place",
                    )
        from anteroom.services.vendoo_marketplace_fields import best_offer_error

        offer_problem = best_offer_error(payload)
        if offer_problem:
            add_issue(result, "ebay_specifics.bestOffer.minimumOfferPrice", offer_problem)
        care = text_value(ebay.get("garmentCare"))
        if care and evidence_unknown(description, "care tag is not shown", "garment care", "unverified"):
            if "unknown" in description.lower() or "not shown" in description.lower() or "unverified" in description.lower():
                add_issue(result, "ebay_specifics.garmentCare", "Do not invent garment care when the care tag is not shown")
        material = text_value(ebay.get("material") or ebay_optional_raw(ebay, "material"))
        if material and evidence_unknown(
            description,
            "material tag is not shown",
            "fiber composition is unknown",
            "material is unknown",
        ):
            add_issue(result, "ebay_specifics.material", "Do not invent material composition without tag evidence")
        elif not material:
            add_issue(
                result,
                "ebay_specifics.material",
                "Material evidence is missing. Keep material blank and state the gap in the description.",
                warning=True,
            )

    depop = as_mapping(payload.get("depop_specifics"))
    if payload.get("depop_specifics") is not None and depop is None:
        add_issue(result, "depop_specifics", "Depop specifics must be an object")
        depop = {}
    depop = depop or {}
    if "depop" in selected_set and "depop" not in native_blocks:
        sources = as_list(depop.get("source"))
        if sources:
            for source in sources:
                if not canonical_depop_option(source, "source", VALID_DEPOP_SOURCE):
                    add_issue(result, "depop_specifics.source", "Depop source is not a current dropdown value")
                    break
        else:
            add_issue(result, "depop_specifics.source", "Depop source is required")
        ages = as_list(depop.get("age"))
        if ages:
            for age in ages:
                if not canonical_depop_option(age, "age", VALID_DEPOP_AGE):
                    add_issue(result, "depop_specifics.age", "Depop age is not a current dropdown value")
                    break
        else:
            add_issue(result, "depop_specifics.age", "Depop age is required")
        styles = as_list(depop.get("style"))
        if not styles:
            add_issue(result, "depop_specifics.style", "Depop style tags are required")
        elif len(styles) > 3:
            add_issue(result, "depop_specifics.style", "Depop allows only 3 style tags")
        for style in styles:
            if not canonical_depop_option(style, "style", VALID_DEPOP_STYLE):
                add_issue(result, "depop_specifics.style", f"Depop style '{style}' is not a current dropdown value")
                break
        occasions = as_list(depop.get("occasion"))
        if not occasions:
            add_issue(result, "depop_specifics.occasion", "Depop occasion tags are required")
        for occasion in occasions:
            if not allowed_match(occasion, VALID_DEPOP_OCCASION):
                add_issue(result, "depop_specifics.occasion", f"Depop occasion '{occasion}' is not a current dropdown value")
                break
        from anteroom.services.chrome_catalog import KNOWN_PARCEL_IDS

        parcel = text_value(depop.get("parcelSize") or depop.get("parcel_size"))
        if parcel and parcel not in KNOWN_PARCEL_IDS and not allowed_match(parcel, VALID_DEPOP_PARCEL):
            add_issue(result, "depop_specifics.parcelSize", "Depop parcel size is not a current dropdown value")
        elif not parcel:
            add_issue(result, "depop_specifics.parcelSize", "Depop parcel size is required")
        from anteroom.services.depop_fields import invalid_depop_size
        from anteroom.services.depop_measurements import invalid_measurements

        for row in invalid_measurements(payload):
            add_issue(result, row["field"], row["message"])
        tag_size = text_value(payload.get("size"))
        other_size_issue = False
        if (text_value(depop.get("size")).casefold() == "other" and tag_size
                and tag_size.casefold() not in {"other", "one size", "os"} and depop_offers_sizes(payload)):
            from anteroom.services.depop_fields import listed_depop_size

            mapped = listed_depop_size(tag_size, payload)
            hint = f"Choose {mapped}." if mapped else "Choose the Depop size that matches it."
            add_issue(result, "depop_specifics.size",
                      f'Depop size "Other" hides the tag size {tag_size}. {hint}')
            other_size_issue = True
        if not other_size_issue and (size_issue := invalid_depop_size(payload)):
            add_issue(result, size_issue["field"], size_issue["message"])
        grouping = text_value(depop.get("sizeGrouping") or depop.get("size_grouping"))
        size_type = text_value(payload.get("sizeType"))
        if grouping:
            if grouping.casefold() in {DNA_VALUE.casefold(), "n/a", "na", "none"}:
                pass
            elif grouping not in VALID_DEPOP_GROUPING:
                add_issue(result, "depop_specifics.sizeGrouping", "Regular items must not use a Depop size grouping")
            elif size_type.lower() == "regular":
                add_issue(result, "depop_specifics.sizeGrouping", "Regular items must not use a Depop size grouping")
        elif size_type.lower() in {"petite", "plus", "plus size", "tall", "maternity"}:
            add_issue(result, "depop_specifics.sizeGrouping", "Depop size grouping is required for non-regular sizing")
        depop_attrs = as_mapping(depop.get("attributes")) or {}
        materials = as_list(depop.get("material")) or as_list(depop_attrs.get("material"))
        for material in materials:
            if material not in VALID_DEPOP_MATERIAL:
                add_issue(result, "depop_specifics.material", f"Depop material '{material}' is not a current dropdown value")
                break
        if not materials:
            add_issue(
                result,
                "depop_specifics.material",
                "Depop material evidence is missing. Leave material blank until confirmed from a tag.",
                warning=True,
            )

    etsy = as_mapping(payload.get("etsy_specifics"))
    if payload.get("etsy_specifics") is not None and etsy is None:
        add_issue(result, "etsy_specifics", "Etsy specifics must be an object")
        etsy = {}
    etsy = etsy or {}
    if "etsy" in selected_set and not etsy_eligible(payload):
        # Send leaves the Etsy form empty for these, so nothing on it can
        # block the send — the seller only needs to know why Etsy is skipped.
        add_issue(
            result,
            "etsy_specifics.when_made",
            f"{ETSY_INELIGIBLE_NOTICE}. Etsy only takes vintage (20+ years), handmade, craft-supply, or digital items.",
            warning=True,
        )
    elif "etsy" in selected_set:
        who = etsy_who_raw(etsy)
        what = etsy_what_raw(etsy)
        if not who:
            add_issue(result, "etsy_specifics.who_made", "Etsy who-made is required")
        elif who not in VALID_ETSY_WHO:
            add_issue(result, "etsy_specifics.who_made", "Etsy who-made is not a current dropdown value")
        if not what:
            add_issue(result, "etsy_specifics.what_is", "Etsy what-is is required")
        elif what not in VALID_ETSY_WHAT:
            add_issue(result, "etsy_specifics.what_is", "Etsy what-is is not a current dropdown value")
        when_options = etsy_when_options()
        when = etsy_when_raw(etsy, payload)
        dropdown_when = resolve_etsy_when(when, when_options) if when else ""
        if dropdown_when and dropdown_when != when:
            etsy = dict(etsy)
            etsy["when_made"] = dropdown_when
            payload["etsy_specifics"] = etsy
            when = dropdown_when
        if not when:
            add_issue(result, "etsy_specifics.when_made", "Etsy when-made is required")
        elif not dropdown_when:
            # A range across the vintage line resolves to nothing: the seller picks the range.
            add_issue(result, "etsy_specifics.when_made",
                      etsy_when_unclear_note(when) or "Etsy when-made is not a current dropdown value")
        tags = as_list(etsy.get("tags"))
        if len(tags) > 13:
            add_issue(result, "etsy_specifics.tags", "Etsy allows at most 13 tags")
        materials = as_list(etsy.get("materials"))
        if len(materials) > 10:
            add_issue(result, "etsy_specifics.materials", "Etsy allows at most 10 materials")
        digital_item = "digital" in etsy_listing_type(etsy).lower() or "digital" in what.lower()
        if not digital_item:
            for key in ETSY_CATEGORY_OPTIONAL_KEYS:
                if key == "pattern":
                    # fabricPattern is the Vendoo fill key; pattern is an alias.
                    if not ebay_optional_blank(ebay_optional_raw(etsy, "fabricPattern")):
                        continue
                if key == "fabricPattern":
                    if not ebay_optional_blank(ebay_optional_raw(etsy, "pattern")):
                        continue
                value = ebay_optional_raw(etsy, key)
                if ebay_optional_blank(value):
                    # Optional answers stay empty until the seller or agent supplies evidence.
                    continue
                text = text_value(value) if not isinstance(value, (list, tuple)) else ",".join(str(v) for v in value)
                is_dna = text.casefold() in {
                    DNA_VALUE.casefold(), "n/a", "na", "none", "does not apply", "----",
                }
                if is_dna and key not in ETSY_OPTIONAL_DNA_KEYS:
                    add_issue(
                        result,
                        f"etsy_specifics.{key}",
                        f"Etsy '{key}' applies to this item — use a real value",
                    )

    if not digital_listing:
        _check_cross_marketplace_sizes(result, payload, raw_size_specifics, selected_set)

    from anteroom.services.native_contract import gaps as native_form_gaps

    for market in payload.get("_native_forms") or {}:
        if market not in selected_set:
            continue
        if market == "etsy" and not etsy_eligible(payload):
            continue
        name = next((label for key, label, _fillable in MARKETPLACE_CATALOG if key == market), market)
        for item in native_form_gaps(payload, market):
            blocking = item.get("blocking", True)
            bucket = result.errors if blocking else result.warnings
            if not any(existing["field"] == item["field"] for existing in bucket):
                # General's checks cover every marketplace at once; say which form refused.
                add_issue(result, item["field"], f"{name}: {item['message']}", warning=not blocking)
    _check_required_marketplace_sizes(result, payload, raw_size_specifics, selected_set)
    from anteroom.services.buyer_text import buyer_text_fields, internal_note_text

    for field, text in buyer_text_fields(payload):
        market = field.split("_specifics.", 1)[0] if "_specifics." in field else ""
        if market and market not in selected_set:
            continue
        marker = internal_note_text(text)
        if marker:
            add_issue(
                result,
                field,
                f"{field}: Remove the seller-only note ({marker}) before listing; buyers can see this field.",
            )
    from anteroom.services.user_settings import get_listing_warnings

    if not str(payload.get("sku") or "").strip() and get_listing_warnings()["missing_sku"]:
        # The seller asked to be told; a SKU is never required to send.
        add_issue(result, "sku", "This item has no SKU.", warning=True)
    return result
