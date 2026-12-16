"""eBay item specifics: required keys, season inference, and category optional defaults."""

from __future__ import annotations

import re
from typing import Any

from anteroom.models.listing_values import (
    as_list,
    collapse_option,
    dropdown_field_options,
    infer_known_option,
    normalized_option_key,
    text_value,
)
from anteroom.models.sizes import letter_size
from anteroom.services.bottoms_sizes import WOMENS_NUMERIC
from anteroom.services.garment_fields import (
    apply_category_field_guard,
    is_bottoms_listing,
    is_top_only_field_key,
)

# Size Type is only some categories' aspect; the live schema says where eBay needs it.
REQUIRED_EBAY_KEYS = ("type", "department", "size", "brand")
EBAY_KEY_ALIASES = {
    "Size": "size",
    "Department": "department",
    "Size Type": "sizeType",
    "Type": "type",
    "Brand": "brand",
    "Season": "season",
    "Features": "features",
    "feature": "features",
    "qty": "unitQuantity",
}
VALID_EBAY_SEASONS = frozenset({"Spring", "Summer", "Fall", "Winter"})
# Stable order for scoring ties and packing multi-select values.
DEFAULT_EBAY_SEASONS = ("Spring", "Summer", "Fall", "Winter")
# Gap-fill often writes Does Not Apply; Season must always be a calendar season.
EBAY_SEASON_CLEAR = frozenset({
    "does not apply",
    "n/a",
    "na",
    "n.a",
    "n.a.",
    "none",
    "unknown",
    "-",
    "--",
    "d",
})
EBAY_SEASON_ALL_YEAR = frozenset({
    "all season",
    "all-season",
    "all seasons",
    "year round",
    "year-round",
})
# Explicit season words in copy still win; otherwise cues below pick one.
EBAY_SEASON_CUES: dict[str, tuple[str, ...]] = {
    "Winter": (
        r"\bwinter\b", r"\bwool\b", r"\bfleece\b", r"\bcashmere\b", r"\bcoat\b",
        r"\bparka\b", r"\bpuffer\b", r"\bdown\b", r"\bthermal\b", r"\bhoodie\b",
        r"\bsweater\b", r"\bpullover\b", r"\bcable\b", r"\bknit\b", r"\bcardigan\b",
        r"\bheavyweight\b", r"\binsulated\b", r"\bboot(?:s)?\b", r"\bsnow\b",
    ),
    "Summer": (
        r"\bsummer\b", r"\blinen\b", r"\btank\b", r"\bsleeveless\b", r"\bshorts?\b",
        r"\bsundress\b", r"\bcami\b", r"\bswim\b", r"\bbikini\b", r"\bshort[\s-]*sleeve\b",
        r"\bcrop(?:ped)?\s*top\b", r"\btropical\b", r"\bbeach\b", r"\bv\-?neck\s*tee\b",
        r"\bt[\s-]?shirt\b", r"\btee\b", r"\bpolo\b",
    ),
    "Fall": (
        r"\bfall\b", r"\bautumn\b", r"\bflannel\b", r"\bcorduroy\b", r"\btweed\b",
        r"\blight[\s-]*jacket\b", r"\bdenim\s*jacket\b", r"\bshacket\b",
        r"\bmidweight\b", r"\blayering\b",
    ),
    "Spring": (
        r"\bspring\b", r"\bfloral\b", r"\bflower\b", r"\bblossom\b", r"\bpastel\b",
        r"\bblouse\b", r"\bruched\b", r"\blightweight\b", r"\bchiffon\b",
        r"\bsatin\b", r"\bsilk\b", r"\btrench\b",
    ),
}
# Mirrors anteroom/src/marketplaceFields.ts EBAY_CATEGORY_OPTIONALS (minus seller store UI).
EBAY_CATEGORY_OPTIONAL_KEYS = (
    "accents",
    "character",
    "closure",
    "countryOfOrigin",
    "fabricType",
    "fabricWeight",
    "features",
    "fit",
    "garmentCare",
    "handmade",
    "mpn",
    "material",
    "neckline",
    "occasion",
    "pattern",
    "personalize",
    "season",
    "sleeveLength",
    "sleeveType",
    "strapType",
    "style",
    "theme",
    "unitQuantity",
    "unitType",
    "vintage",
    "upc",
)
# eBay's Condition Description is the same line on every listing this seller
# makes — the photos carry the condition, so it never varies per item.
EBAY_CONDITION_DESCRIPTION = "SEE PHOTOS FOR CONDITION AND MEASUREMENTS"
EBAY_OPTIONAL_FIXED_DEFAULTS = {
    "handmade": "No",
    "personalize": "No",
    "unitQuantity": "1",
    "unitType": "Unit",
    "vintage": "No",
}
# Optionals read from the listing's own words. Nothing matching leaves them empty.
EBAY_OPTIONAL_INFERRED = ("pattern", "occasion", "fit", "style", "closure", "neckline", "features")
EBAY_OCCASION_OPTIONS = (
    "Casual", "Workwear", "Formal", "Party/Cocktail", "Activewear",
    "Travel", "Everyday", "Business",
)
EBAY_APPAREL_CUES = {
    "pattern": {
        "Floral": (r"\bfloral\b", r"\bflower(?:ed|s)?\b"),
        "Striped": (r"\bstripe[ds]?\b",),
        "Plaid": (r"\bplaid\b",),
        "Graphic Print": (r"\bgraphic\b", r"\blogo\b"),
        "Solid": (r"\bsolid\b", r"\bplain\b"),
    },
    "fit": {
        "Relaxed": (r"\brelaxed\b", r"\boversized\b"),
        "Slim": (r"\bslim\b",),
        "Athletic": (r"\bathletic\b", r"\bworkout\b"),
        "Regular": (r"\bregular\b",),
        "Classic": (r"\bclassic\b",),
    },
    "style": {
        "Cropped": (r"\bcrop(?:ped)?\b",),
        "Ringer": (r"\bringer\b",),
        "Basic": (r"\bbasic\b", r"\btee\b", r"\bt[\s-]?shirt\b"),
    },
    "neckline": {
        "V-Neck": (r"\bv[\s-]*neck\b",),
        "Crew Neck": (r"\bcrew(?:\s*neck)?\b",),
        "Henley": (r"\bhenley\b",),
        "Collared": (r"\bcollar(?:ed)?\b", r"\bpolo\b"),
    },
    "closure": {
        "Pullover": (r"\bpullover\b", r"\btee\b", r"\bt[\s-]?shirt\b"),
        "Button": (r"\bbutton(?:[\s-]*up|[\s-]*down)?\b",),
        "Zip": (r"\bzip(?:per|[\s-]*up)?\b",),
    },
    "features": {
        "Lightweight": (r"\blightweight\b", r"\btee\b", r"\bt[\s-]?shirt\b", r"\bblouse\b"),
        "Heavyweight": (r"\bheavyweight\b",),
        "Hooded": (r"\bhood(?:ed|ie)?\b",),
        "Pockets": (r"\bpocket(?:s)?\b",),
        "Stretch": (r"\bstretch\b",),
        "Oversized": (r"\boversized\b",),
    },
    "occasion": {
        "Casual": (r"\bcasual\b", r"\beveryday\b", r"\btee\b"),
        "Workwear": (r"\bworkwear\b", r"\boffice\b"),
        "Formal": (r"\bformal\b", r"\bwedding\b"),
        "Party/Cocktail": (r"\bparty\b", r"\bcocktail\b"),
        "Activewear": (r"\bactivewear\b", r"\bworkout\b", r"\bgym\b"),
        "Travel": (r"\btravel\b", r"\bvacation\b"),
    },
}
# Only these may hold Does Not Apply — everything else is a real value or empty.
# Nothing writes it for them: an empty optional stays empty, and direct List
# sends Does Not Apply only where eBay requires an aspect (and MPN/UPC).
# Fabric Weight is numeric on eBay (must be > 0); DNA is rejected at list time.
EBAY_OPTIONAL_DNA_KEYS = frozenset({
    "mpn",
    "upc",
    "character",
    "characterFamily",
    "strapType",
    "theme",
    "performanceActivity",
    "accents",
    "countryOfOrigin",
    "sleeveType",
    "personalizationInstructions",
})
# Tag-evidence fields: blank stays a warning (never invent), not DNA.
# Fabric Weight: omit when unknown — eBay rejects "Does Not Apply" and requires a number > 0.
EBAY_OPTIONAL_EVIDENCE_KEYS = frozenset({"material", "fabricType", "garmentCare", "fabricWeight"})
# Free-text / DNA / Features-chip tokens that must never be submitted as Fabric Weight.
# Leave blank unless a real numeric oz/gsm value is evidenced — never invent.
EBAY_FABRIC_WEIGHT_CLEAR = frozenset({
    "does not apply",
    "n/a",
    "na",
    "n.a",
    "n.a.",
    "none",
    "unknown",
    "-",
    "--",
    "d",
    "lightweight",
    "light weight",
    "light-weight",
    "light",
    "midweight",
    "mid weight",
    "mid-weight",
    "medium",
    "medium weight",
    "medium-weight",
    "heavyweight",
    "heavy weight",
    "heavy-weight",
    "heavy",
})
EBAY_FABRIC_WEIGHT_RE = re.compile(
    r"^(\d+(?:\.\d)?)\s*(?:oz(?:/?\s*yd(?:\^?2|²)?)?|g/?m(?:\^?2|²)?|gsm)?$",
    re.I,
)

# eBay's Chest Size dropdown carries even inch sizes in this range. The
# category's own choices (when cached) still win; this keeps the fallback
# deterministic without storing a flat pit-to-pit measurement.
EBAY_CHEST_SIZE_NUMBERS = tuple(range(30, 63, 2))
_PIT_TO_PIT_RE = re.compile(
    r"(?i)\b(?:pit[\s-]*to[\s-]*pit|chest\s+width)\b\s*[:=]?\s*"
    r"(\d+\s*[- ]\s*\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d+(?:\.\d+)?)\s*"
    r"(?:inches|inch|in\.?|\"|”|″)?"
)

# Lookup keys (field_lookup_key form) for apparel optionals that must not silent-skip.
EBAY_OPTIONAL_MUST_FILL_LOOKUPS = frozenset({
    "accents",
    "character",
    "closure",
    "country of origin",
    "fabric type",
    "fabric weight",
    "features",
    "fit",
    "garment care",
    "handmade",
    "mpn",
    "material",
    "neckline",
    "occasion",
    "pattern",
    "personalize",
    "season",
    "sleeve length",
    "sleeve type",
    "strap type",
    "style",
    "theme",
    "unit quantity",
    "unit type",
    "vintage",
    "upc",
})
EBAY_OPTIONAL_DNA_LOOKUPS = frozenset({
    "mpn",
    "upc",
    "character",
    "character family",
    "strap type",
    "theme",
    "performance activity",
    "accents",
    "country of origin",
    "sleeve type",
    "personalization instructions",
})

# Mirrors anteroom/src/marketplaceFields.ts ETSY_CATEGORY_OPTIONALS (+ fabricPattern alias).


def ebay_season_parts(value: Any) -> list[str]:
    """Split Season chips / comma lists into individual tokens."""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        parts: list[str] = []
        for item in value:
            parts.extend(ebay_season_parts(item))
        return parts
    text = text_value(value)
    if not text:
        return []
    folded = text.casefold()
    if folded in EBAY_SEASON_CLEAR or folded in EBAY_SEASON_ALL_YEAR:
        return [text]
    if re.fullmatch(r"all[\s-]*seasons?", folded):
        return [text]
    if not re.search(r"[,;/|]", text):
        return [text]
    return [part.strip() for part in re.split(r"[,;/|]+", text) if part.strip()]


def exact_ebay_season(part: str) -> str | None:
    needle = collapse_option(part)
    key = normalized_option_key(part)
    for option in VALID_EBAY_SEASONS:
        if needle == collapse_option(option) or key == normalized_option_key(option):
            return option
    return None


def ebay_season_haystack(listing: dict | None, ebay: dict | None = None) -> str:
    listing = listing if isinstance(listing, dict) else {}
    ebay = ebay if isinstance(ebay, dict) else {}
    if not ebay:
        raw = listing.get("ebay_specifics")
        ebay = raw if isinstance(raw, dict) else {}
    chunks = [
        listing.get("title"),
        listing.get("description"),
        listing.get("category_path"),
        listing.get("type"),
        listing.get("primaryColor"),
        listing.get("color"),
        ebay.get("type"),
        ebay.get("Type"),
        ebay.get("material"),
        ebay.get("fabricType"),
        ebay.get("sleeveLength"),
        ebay.get("style"),
        ebay.get("theme"),
        ebay.get("features"),
        ebay.get("occasion"),
    ]
    parts: list[str] = []
    for chunk in chunks:
        if chunk is None or chunk == "":
            continue
        if isinstance(chunk, (list, tuple, set)):
            parts.extend(str(item) for item in chunk if item is not None and item != "")
        else:
            parts.append(str(chunk))
    return " ".join(parts).casefold()


def infer_ebay_season(listing: dict | None = None, *, ebay: dict | None = None) -> str:
    """Pick one Spring/Summer/Fall/Winter from listing cues (never DNA / all-year)."""
    hay = ebay_season_haystack(listing, ebay)
    scores = {name: 0 for name in DEFAULT_EBAY_SEASONS}
    for season, patterns in EBAY_SEASON_CUES.items():
        for pattern in patterns:
            if re.search(pattern, hay, flags=re.I):
                scores[season] += 1
    best = max(DEFAULT_EBAY_SEASONS, key=lambda name: (scores[name], -DEFAULT_EBAY_SEASONS.index(name)))
    if scores[best] > 0:
        return best
    # Lightweight apparel defaults to Summer; cold-weather garments to Winter.
    if re.search(r"\b(?:coat|parka|puffer|sweater|hoodie|fleece|wool|boot)\b", hay):
        return "Winter"
    return "Summer"


def _pack_ebay_seasons(kept: list[str]) -> Any:
    if not kept:
        return "Summer"
    if len(kept) == 1:
        return kept[0]
    order = {name: index for index, name in enumerate(DEFAULT_EBAY_SEASONS)}
    return sorted(kept, key=lambda name: order.get(name, 99))


def normalize_ebay_season_value(
    value: Any,
    *,
    listing: dict | None = None,
    ebay: dict | None = None,
) -> tuple[Any, bool]:
    """Force Season to real calendar chips; infer one when DNA / blank / all-year."""
    inferred = infer_ebay_season(listing, ebay=ebay)
    parts = ebay_season_parts(value)
    if not parts:
        return inferred, True

    kept: list[str] = []
    changed = False
    needs_inference = False
    for part in parts:
        folded = part.casefold()
        if folded in EBAY_SEASON_CLEAR or folded in EBAY_SEASON_ALL_YEAR or re.fullmatch(r"all[\s-]*seasons?", folded):
            needs_inference = True
            changed = True
            continue
        canon = exact_ebay_season(part)
        if canon:
            if canon not in kept:
                kept.append(canon)
            if part != canon:
                changed = True
            continue
        # Leave unrecognized tokens so validate_listing can still surface them.
        if part not in kept:
            kept.append(part)

    valid = [part for part in kept if exact_ebay_season(part)]
    invalid = [part for part in kept if exact_ebay_season(part) is None]
    if invalid and not valid:
        # Pure junk like "S" — keep for validation error rather than inventing seasons.
        normalized: Any = kept[0] if len(kept) == 1 else kept
        return normalized, normalized != value
    if needs_inference and not valid:
        return inferred, True
    if not valid:
        return inferred, True
    if invalid:
        changed = True
    # Prefer a single inferred season when the only signal was all-year/DNA plus
    # no explicit calendar chip; otherwise keep explicit multi-select chips.
    packed = _pack_ebay_seasons(valid)
    if packed != value:
        changed = True
    return packed, changed


def ebay_key_fold(text: Any) -> str:
    """"Fabric Weight", "fabric_weight" and "fabricWeight" all name one field."""
    return re.sub(r"[^a-z0-9]", "", str(text or "").casefold())


def ebay_optional_keys(block: Any, key: str) -> list[str]:
    """Every spelling of ``key`` a specifics block holds, in its own order.

    A value written from a form label lands under "Fabric Weight", one written
    from the listing JSON under "fabricWeight". Both are the same eBay field
    and both reach the form, so both have to be read and rewritten.
    """
    if not isinstance(block, dict):
        return []
    folded = ebay_key_fold(key)
    return [name for name in block if ebay_key_fold(name) == folded]


def ebay_optional_raw(ebay: dict, key: str) -> Any:
    """Read an optional from flat ebay_specifics or nested category_specifics."""
    if not isinstance(ebay, dict):
        return None
    if key in ebay:
        return ebay.get(key)
    title = key[:1].upper() + key[1:] if key else key
    if title in ebay:
        return ebay.get(title)
    nested = ebay.get("category_specifics")
    if isinstance(nested, dict):
        if key in nested:
            return nested.get(key)
        if title in nested:
            return nested.get(title)
    for name in ebay_optional_keys(ebay, key):
        return ebay.get(name)
    if isinstance(nested, dict):
        for name in ebay_optional_keys(nested, key):
            return nested.get(name)
    return None


# eBay aspects that take several values: two copies are one list, not a choice.
EBAY_MULTI_KEYS = frozenset({"season", "features", "occasion", "performanceactivity", "character", "theme", "accents"})


def _aspect_items(value: Any) -> list:
    return [item for item in (value if isinstance(value, list) else [value]) if not ebay_optional_blank(item)]


def flatten_ebay_specifics(listing: dict) -> bool:
    """Keep one copy of each eBay aspect, at the top of ``ebay_specifics``.

    Generation used to write category aspects under ``category_specifics`` while
    the editor, the gap filler and Send write the top level, so one aspect could
    hold two answers. The nested copy is folded in and removed: a top-level
    answer wins, an empty or Does Not Apply one takes the nested value, and a
    multi-value aspect keeps both sets.
    """
    from anteroom.services.vendoo_specifics import is_not_applicable

    ebay = listing.get("ebay_specifics") if isinstance(listing, dict) else None
    if not isinstance(ebay, dict) or "category_specifics" not in ebay:
        return False
    flat = {key: value for key, value in ebay.items() if key != "category_specifics"}
    nested = ebay.get("category_specifics")
    for key, value in (nested.items() if isinstance(nested, dict) else ()):
        if ebay_optional_blank(value):
            continue
        name = next(iter(ebay_optional_keys(flat, key)), key)
        held = flat.get(name)
        if ebay_optional_blank(held) or (is_not_applicable(held) and not is_not_applicable(value)):
            flat[name] = value
        elif isinstance(held, list) or isinstance(value, list) or ebay_key_fold(key) in EBAY_MULTI_KEYS:
            merged: list = []
            for item in _aspect_items(held) + _aspect_items(value):
                if not is_not_applicable(item) and str(item).casefold() not in {str(seen).casefold() for seen in merged}:
                    merged.append(item)
            flat[name] = merged or held
    listing["ebay_specifics"] = flat
    return True


def is_tagged_jeans_size(category_id: str, size: str) -> bool:
    return category_id == "11554" and size in WOMENS_NUMERIC  # eBay US Women's Jeans


def ebay_size_for_type(size: Any, size_type: Any) -> str:
    """A size as eBay spells it: counted letters (2XL, not XXL), and PS/PM/PL/PXL or a numeric P suffix for petites."""
    text = text_value(size)
    if text_value(size_type).casefold() not in {"petite", "petites"}:
        return letter_size(text) or text
    token = text.upper().replace(" ", "")
    alpha = r"(?:XXS|XS|S|M|L|XL|XXL|[2-6]XL)"
    match = re.fullmatch(rf"P?({alpha})P?", token)
    if match:
        return f"P{match.group(1)}"
    if re.fullmatch(r"\d{1,2}P?", token):
        return token.rstrip("P") + "P"
    return text


def normalize_ebay_sizes(listing: dict) -> bool:
    """Keep eBay's Size paired with its petite Size Type, preserving general size."""
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        return False
    size_type = ebay_optional_raw(ebay, "sizeType") or listing.get("sizeType")
    size = ebay_optional_raw(ebay, "size") or listing.get("size")
    normalized = ebay_size_for_type(size, size_type)
    updated = dict(ebay)
    from anteroom.services.seller_overrides import field_locked

    if normalized and normalized != size and not field_locked(listing, "ebay", "size"):
        updated["size"] = normalized
    if text_value(size_type).casefold() in {"petite", "petites"}:
        updated["sizeType"] = "Petites"
    if updated == ebay:
        return False
    listing["ebay_specifics"] = updated
    return True


def _measurement_number(value: Any) -> float | None:
    from anteroom.services.general_measurements import normalize_measurement_number

    text = normalize_measurement_number(value)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _listing_pit_to_pit_inches(listing: dict) -> float | None:
    """The seller's flat pit-to-pit measurement, from structured fields or the description."""
    measurements = listing.get("measurements")
    if isinstance(measurements, str):
        match = _PIT_TO_PIT_RE.search(measurements)
        if match:
            number = _measurement_number(match.group(1))
            if number is not None and number > 0:
                return number
    if isinstance(measurements, dict):
        top = measurements.get("top")
        containers = [top] if isinstance(top, dict) else []
        containers.append(measurements)
        for container in containers:
            for key, value in container.items():
                folded = re.sub(r"[^a-z0-9]", "", str(key or "").casefold())
                if folded == "pittopit":
                    number = _measurement_number(value)
                    if number is not None and number > 0:
                        return number
    for key in ("pitToPit", "pit_to_pit", "pitToPitInches"):
        if key in listing:
            number = _measurement_number(listing.get(key))
            if number is not None and number > 0:
                return number
    description = str(listing.get("description") or "")
    from anteroom.services.listing_carryover import description_block

    block = description_block(description, "measurements?") or description
    match = _PIT_TO_PIT_RE.search(block)
    if not match:
        return None
    number = _measurement_number(match.group(1))
    if number is not None and number > 0:
        return number
    return None


def _ebay_category_id(listing: dict) -> str:
    direct = listing.get("direct_category_ids")
    if isinstance(direct, dict) and str(direct.get("ebay") or "").strip():
        return str(direct.get("ebay") or "").strip()
    ids = listing.get("marketplace_category_ids")
    if isinstance(ids, dict) and str(ids.get("ebay") or "").strip():
        return str(ids.get("ebay") or "").strip()
    ebay = listing.get("ebay_specifics")
    return str(ebay.get("categoryId") or "").strip() if isinstance(ebay, dict) else ""


def _ebay_chest_size_choices(listing: dict) -> tuple[list[str], dict[str, str], str] | None:
    """Chest Size choices, stored values and preferred key from the form or category cache, when known."""
    contract = (listing.get("_native_forms") or {}).get("ebay")
    fields = contract.get("fields") if isinstance(contract, dict) else None
    for row in fields if isinstance(fields, list) else []:
        if not isinstance(row, dict):
            continue
        path = str(row.get("path") or row.get("key") or "")
        label = str(row.get("label") or "")
        if path.split("_specifics.", 1)[-1].replace(" ", "").casefold() != "chestsize" \
                and label.replace(" ", "").casefold() != "chestsize":
            continue
        options = [str(item) for item in row.get("options") or [] if str(item).strip()]
        stored = {str(key): str(value) for key, value in (row.get("option_values") or {}).items()}
        if options or stored:
            leaf = path.split("_specifics.", 1)[-1] if path.startswith("ebay_specifics.") else ""
            return options or list(stored), stored, leaf or "Chest Size"
    category_id = _ebay_category_id(listing)
    if not category_id:
        return None
    try:
        from anteroom.services.category_fields import load_fields, load_rows

        specs = load_fields("ebay", category_id)
        if specs:
            spec = next((item for item in specs.values()
                         if (item.display or item.key).replace(" ", "").casefold() == "chestsize"), None)
            if spec is not None and spec.options:
                labels = [str(value) for value in spec.options.values() if str(value).strip()]
                return labels, {}, str(spec.display or spec.key or "Chest Size")
        rows = load_rows("ebay_aspects_v3", category_id)
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("id") or "")
            if name.replace(" ", "").casefold() != "chestsize":
                continue
            labels = [str(value.get("label") or value.get("id"))
                      for value in row.get("values") or []
                      if isinstance(value, dict) and str(value.get("label") or value.get("id") or "").strip()]
            if labels:
                return labels, {}, name or "Chest Size"
    except Exception:
        return None
    return None


def _format_chest_size(target: float, original: Any) -> str:
    number = str(int(target)) if float(target).is_integer() else f"{target:g}"
    text = str(original or "").strip()
    if not text:
        return f"{number} in"
    match = re.search(r"(?i)(\s*(?:inches|inch|in\.?|[\"”″]))\s*$", text)
    return f"{number}{match.group(1)}" if match else number


def normalize_ebay_chest_size(listing: dict) -> bool:
    """Keep eBay's Chest Size a full chest circumference, never a flat pit-to-pit read.

    Only a stored flat pit-to-pit value is doubled, or a missing answer is
    filled from the seller's measurement. An existing full-chest choice is left
    alone (including seller-locked values), and a flat value whose full-chest
    answer is outside eBay's choices/range is omitted.
    """
    if not isinstance(listing, dict):
        return False
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        return False
    from anteroom.services.seller_overrides import field_locked

    if field_locked(listing, "ebay", "Chest Size"):
        return False
    keys = ebay_optional_keys(ebay, "chestSize")
    pit = _listing_pit_to_pit_inches(listing)
    config = _ebay_chest_size_choices(listing)

    def resolve(target: float) -> str | None:
        if config is not None:
            choices, stored, _key = config
            matched = next((choice for choice in choices
                            if (number := _measurement_number(choice)) is not None
                            and abs(number - target) < 1e-6), None)
            return stored.get(matched, matched) if matched is not None else None
        if float(target).is_integer() and int(target) in EBAY_CHEST_SIZE_NUMBERS:
            return _format_chest_size(target, None)
        return None

    def accepted(value: Any) -> bool:
        number = _measurement_number(value)
        if number is None:
            return False
        if config is not None:
            choices, _stored, _key = config
            return any((choice_number := _measurement_number(choice)) is not None
                       and abs(choice_number - number) < 1e-6 for choice in choices)
        return float(number).is_integer() and int(number) in EBAY_CHEST_SIZE_NUMBERS

    def remove(keys_to_remove: list[str], current: dict) -> bool:
        if not any(key in current for key in keys_to_remove):
            return False
        updated = dict(current)
        for key in keys_to_remove:
            updated.pop(key, None)
        listing["ebay_specifics"] = updated
        return True

    current = ebay.get(keys[0]) if keys else None
    if keys and not ebay_optional_blank(current):
        stored_number = _measurement_number(current)
        if stored_number is None:
            return False
        if pit is None:
            return False
        is_flat = abs(stored_number - pit) < 1e-6 or (not accepted(current) and stored_number <= pit)
        if not is_flat:
            return False
        value = resolve(pit * 2)
        if value is None:
            return remove(keys, ebay)
        updated = dict(ebay)
        for key in keys:
            updated.pop(key, None)
        updated[keys[0]] = value
        listing["ebay_specifics"] = updated
        return True

    if pit is None:
        return False
    value = resolve(pit * 2)
    if value is None:
        return remove(keys, ebay) if keys else False
    key = keys[0] if keys else (config[2] if config is not None else "Chest Size")
    if ebay.get(key) == value and len(keys) == 1:
        return False
    updated = dict(ebay)
    for other in keys:
        updated.pop(other, None)
    updated[key] = value
    listing["ebay_specifics"] = updated
    return True


def ebay_optional_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        text = value.strip()
        if not text or text == "----" or text.casefold() in {"select", "n/a", "na"}:
            return True
    if isinstance(value, (list, tuple)) and not value:
        return True
    return False


def _infer_ebay_sleeve_length(listing: dict | None, ebay: dict | None) -> str:
    """The sleeve the listing's words name, or empty."""
    if is_bottoms_listing(listing):
        return ""
    hay = ebay_season_haystack(listing, ebay)
    if re.search(r"\b(?:sleeveless|tank|cami|halter|strapless)\b", hay):
        return "Sleeveless"
    if re.search(r"\b(?:3[\s/]*4|three[\s-]*quarter)\s*sleeve\b", hay):
        return "3/4 Sleeve"
    if re.search(r"\b(?:long[\s-]*sleeve|ls)\b", hay) or re.search(
        r"\b(?:sweater|hoodie|coat|parka|cardigan|fleece)\b", hay
    ):
        return "Long Sleeve"
    if re.search(r"\b(?:cap[\s-]*sleeve)\b", hay):
        return "Cap Sleeve"
    if re.search(r"\b(?:short[\s-]*sleeve|ss|tee|t[\s-]?shirt|polo|blouse)\b", hay):
        return "Short Sleeve"
    return ""


def _fabric_weight_word_key(text: str) -> str:
    return re.sub(r"[\s\-]+", " ", text.casefold()).strip()


def normalize_ebay_fabric_weight(value: Any) -> tuple[Any, bool]:
    """Keep an evidenced numeric oz/gsm value; clear DNA, Features chips, and other junk."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return "", False
    if ebay_optional_blank(value):
        return "", True
    text = text_value(value)
    if _fabric_weight_word_key(text) in EBAY_FABRIC_WEIGHT_CLEAR:
        return "", True
    match = EBAY_FABRIC_WEIGHT_RE.fullmatch(text)
    if match:
        num = match.group(1)
        if float(num) > 0:
            return num, num != text
    # Non-numeric junk must not reach eBay — leave blank rather than invent.
    return "", True


def _infer_ebay_fabric_type(listing: dict | None, ebay: dict | None) -> str | None:
    ebay = ebay if isinstance(ebay, dict) else {}
    materials = as_list(ebay_optional_raw(ebay, "material") or (listing or {}).get("material"))
    if materials:
        return materials[0]
    hay = ebay_season_haystack(listing, ebay)
    for pattern, label in (
        (r"\bdenim\b", "Denim"),
        (r"\bfleece\b", "Fleece"),
        (r"\bflannel\b", "Flannel"),
        (r"\bcorduroy\b", "Corduroy"),
        (r"\bsatin\b", "Satin"),
        (r"\bchiffon\b", "Chiffon"),
        (r"\blinen\b", "Linen"),
        (r"\bknit\b", "Knit"),
        (r"\bjersey\b", "Jersey"),
        (r"\bcotton\b", "Cotton"),
    ):
        if re.search(pattern, hay):
            return label
    return None


def ensure_ebay_category_optionals(listing: dict) -> bool:
    """Fill eBay Show-Optional-Fields rows: fixed defaults, and values the listing's words show."""
    if not isinstance(listing, dict):
        return False
    changed = flatten_ebay_specifics(listing)
    if normalize_ebay_chest_size(listing):
        changed = True
    if apply_category_field_guard(listing):
        changed = True
    raw = listing.get("ebay_specifics")
    if not isinstance(raw, dict):
        return changed
    ebay = dict(raw)
    bottoms = is_bottoms_listing(listing)

    def set_key(key: str, value: Any) -> None:
        nonlocal changed
        if value and ebay_optional_blank(ebay_optional_raw(ebay, key)):
            ebay[key] = value
            changed = True

    for key, default in EBAY_OPTIONAL_FIXED_DEFAULTS.items():
        set_key(key, default)

    hay = ebay_season_haystack(listing, ebay)
    field_option_names = {
        "pattern": ("Pattern", "pattern"),
        "fit": ("fit", "Fit"),
        "style": ("Style", "style"),
        "neckline": ("Neckline", "neckline"),
        "closure": ("closure", "Closure"),
        "features": ("Features", "features"),
    }
    for key in EBAY_OPTIONAL_INFERRED:
        if bottoms and is_top_only_field_key(key):
            continue
        if not ebay_optional_blank(ebay_optional_raw(ebay, key)):
            continue
        if key == "occasion":
            options = list(EBAY_OCCASION_OPTIONS)
        else:
            options = dropdown_field_options("ebay", *field_option_names.get(key, (key,)))
        set_key(key, infer_known_option(hay, options, cues=EBAY_APPAREL_CUES.get(key)))

    # Condition Description is fixed, not a default: whatever a model wrote or
    # an import carried over is replaced.
    if ebay.get("conditionDescription") != EBAY_CONDITION_DESCRIPTION:
        ebay["conditionDescription"] = EBAY_CONDITION_DESCRIPTION
        changed = True

    if ebay_optional_blank(ebay_optional_raw(ebay, "season")) and ebay_optional_blank(
        ebay_optional_raw(ebay, "Season")
    ):
        set_key("season", infer_ebay_season(listing, ebay=ebay))
    else:
        normalized, season_changed = normalize_ebay_season_value(
            ebay_optional_raw(ebay, "season") or ebay_optional_raw(ebay, "Season"),
            listing=listing,
            ebay=ebay,
        )
        if season_changed or "Season" in ebay:
            ebay["season"] = normalized
            ebay.pop("Season", None)
            changed = True

    if not bottoms and ebay_optional_blank(ebay_optional_raw(ebay, "sleeveLength")):
        set_key("sleeveLength", _infer_ebay_sleeve_length(listing, ebay))

    fabric = _infer_ebay_fabric_type(listing, ebay)
    if fabric and ebay_optional_blank(ebay_optional_raw(ebay, "fabricType")):
        set_key("fabricType", fabric)

    # Vintage follows the item's era, never style words: a "Y2K" or "vintage-style"
    # tee made in the 2010s is not vintage. A modern Etsy When Made forces No.
    from anteroom.services.etsy_fields import etsy_when_is_modern, etsy_when_raw

    etsy = listing.get("etsy_specifics")
    when_made = etsy_when_raw(etsy if isinstance(etsy, dict) else {}, {**listing, "ebay_specifics": ebay})
    if when_made and etsy_when_is_modern(when_made):
        if text_value(ebay_optional_raw(ebay, "vintage")).casefold() != "no":
            ebay["vintage"] = "No"
            ebay.pop("Vintage", None)
            changed = True

    # Fabric Weight: keep evidenced numerics only; clear DNA / Lightweight / other junk.
    # Never invent a weight — blank when unknown.
    raw_weight = ebay_optional_raw(ebay, "fabricWeight")
    if not ebay_optional_blank(raw_weight):
        normalized_weight, weight_changed = normalize_ebay_fabric_weight(raw_weight)
        if weight_changed or text_value(normalized_weight) != text_value(raw_weight):
            # Rewrite every spelling the listing holds — a word left under
            # "Fabric Weight" reaches the form just as one under "fabricWeight".
            for name in ebay_optional_keys(ebay, "fabricWeight") or ["fabricWeight"]:
                ebay[name] = normalized_weight
            changed = True

    # Material: copy fabricType fiber when material empty and fabric looks like a fiber.
    # A present blank is the seller's clear, not permission to refill it.
    if not ebay_optional_keys(ebay, "material"):
        fabric_val = text_value(ebay_optional_raw(ebay, "fabricType"))
        if fabric_val and fabric_val.casefold() not in {
            "knit", "jersey", "woven", "canvas", "twill", "microfiber",
        }:
            set_key("material", fabric_val)

    if changed:
        listing["ebay_specifics"] = ebay
    return changed


def promote_required_ebay_specifics(listing: dict) -> bool:
    """Fill required eBay keys from the matching general values."""
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        return False
    changed = False
    for key in REQUIRED_EBAY_KEYS:
        if not ebay_optional_blank(ebay.get(key)):
            continue
        value = listing.get(key) if key in {"brand", "department", "size"} else None
        if ebay_optional_blank(value):
            continue
        ebay[key] = value
        changed = True
    return changed
