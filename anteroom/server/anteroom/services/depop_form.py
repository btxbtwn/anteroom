"""Depop's captured sell page, rendered locally without Chrome or an account read."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

from anteroom.config import skills_dir
from anteroom.services.depop_measurements import measurement_inputs
from anteroom.services.seller_overrides import get_path, marketplace_text, price_for

DEPOP_CONDITIONS = frozenset({"brand_new", "used_like_new", "used_excellent", "used_good", "used_fair"})
DEPOP_COLOURS = frozenset({
    "black", "grey", "white", "brown", "tan", "cream", "yellow", "red", "burgundy",
    "pink", "purple", "blue", "navy", "green", "khaki", "orange", "silver", "gold", "multi",
})


def _condition_from_text(value: Any) -> str:
    """Depop's condition slug from a plain label, matching depop-native.js."""
    text = str(value or "").strip().lower()
    if text in DEPOP_CONDITIONS:
        return text
    for pattern, slug in (
        (r"defect|imperfection", "used_good"),
        (r"fair|poor", "used_fair"),
        (r"excellent", "used_excellent"),
        (r"like new|nwot|new without", "used_like_new"),
        (r"brand new|nwt|new with tags|^new\b", "brand_new"),
        (r"good|pre-owned|preowned|used", "used_good"),
    ):
        if re.search(pattern, text):
            return slug
    return ""


def general_condition(listing: dict) -> str:
    """The condition Depop sends when this form has none of its own, else empty."""
    form_data = listing.get("form")
    prepared = ((form_data.get("overrides") if isinstance(form_data, dict) else None) or {}).get("condition")
    return _condition_from_text(prepared) or _condition_from_text(listing.get("condition"))


def _colour_slug(value: Any) -> str:
    name = str(value or "").strip().lower().replace("gray", "grey").replace("beige", "tan")
    name = re.sub(r"^multi[- ]?colou?r(?:ed)?$", "multi", name)
    return name if name in DEPOP_COLOURS else ""


def normalize_condition(value: Any) -> str:
    """Canonical Depop condition slug, or empty string when unrecognized."""
    return _condition_from_text(value)


def normalize_listing_condition(listing: dict) -> bool:
    """Normalize ``depop_specifics.condition`` in-place to its canonical slug.

    Preserves explicit empty clears (``""``) and leaves unrecognized values
    alone so callers can surface validation errors.
    """
    if not isinstance(listing, dict):
        return False
    specifics = listing.get("depop_specifics")
    if not isinstance(specifics, dict) or "condition" not in specifics:
        return False
    raw = specifics["condition"]
    if not isinstance(raw, str) or not raw.strip():
        return False
    canonical = normalize_condition(raw)
    if not canonical or canonical == raw:
        return False
    listing["depop_specifics"] = {**specifics, "condition": canonical}
    return True


def normalize_colour(value: Any) -> str:
    """Canonical Depop colour slug, or empty string when unrecognized."""
    return _colour_slug(value)


def general_colours(listing: dict) -> list[str]:
    """Up to two Depop colour slugs from General colors, matching depop-native.js."""
    colours = list(dict.fromkeys(
        slug for raw in (listing.get("primaryColor"), listing.get("secondaryColor"))
        if (slug := _colour_slug(raw))
    ))
    return colours[:2]


def normalized_depop_fields(listing: dict) -> dict[str, Any]:
    """Server-owned canonical Depop condition and colour slugs for Chrome payloads.

    Honors explicit seller clears (``condition == ""`` or ``colour == []``) on
    ``depop_specifics`` instead of re-inheriting General values.
    """
    raw_specifics = listing.get("depop_specifics")
    specifics: dict[str, Any] = raw_specifics if isinstance(raw_specifics, dict) else {}
    out: dict[str, Any] = {}
    if "condition" in specifics and specifics["condition"] is not None:
        raw_condition = specifics["condition"]
        out["condition"] = "" if str(raw_condition).strip() == "" else normalize_condition(raw_condition)
    else:
        cond = general_condition(listing)
        if cond:
            out["condition"] = cond
    raw_colour = specifics.get("colour")
    if isinstance(raw_colour, list):
        colours = list(dict.fromkeys(
            slug for raw in raw_colour if (slug := normalize_colour(raw))
        ))
        out["colour"] = colours[:2]
    else:
        colours = general_colours(listing)
        if colours:
            out["colour"] = colours
    return out


@lru_cache(maxsize=1)
def catalog() -> dict:
    return json.loads((skills_dir() / "list-this/references/depop-native-catalog.json").read_text())


@lru_cache(maxsize=1)
def _parcel_reference() -> dict[str, Any]:
    """Depop's parcel choices: labels, native IDs, and the weight limit under each."""
    shipping = json.loads(
        (skills_dir() / "list-this/references/anteroom-dropdown-options.json").read_text()
    )["forms"]["depop"]
    labels = [str(label) for label in shipping.get("parcelSize") or []]
    notes = shipping.get("parcelSizeNotes") or {}
    limits = {}
    for label in labels:
        note = str(notes.get(label) or "").strip()
        limits[label] = re.split(r"\s+[—–-]\s+", note, maxsplit=1)[0].strip() if note else ""
    by_label = dict(catalog().get("us_parcel_ids") or {})
    by_id = {str(value): str(label) for label, value in by_label.items()}
    return {"labels": labels, "limits": limits, "by_label": by_label, "by_id": by_id}


@lru_cache(maxsize=1)
def fixed_options() -> dict:
    return {**catalog()["fixed_options"], "parcelSize": list(_parcel_reference()["labels"])}


def parcel_choice_help() -> dict[str, str]:
    """The weight limit Depop shows under each parcel size label."""
    return dict(_parcel_reference()["limits"])


def _parcel_choice_text(label: str, limit: str = "") -> str:
    text = str(limit or "").strip()
    if text and text.casefold() not in label.casefold():
        return f"{label} ({text})"
    return label


def parcel_choices(listing: dict | None = None) -> list[dict[str, str]]:
    """The parcel size choices this listing's form actually offers, with weight limits."""
    from anteroom.services.seller_region import seller_region

    reference = _parcel_reference()
    listing = listing if isinstance(listing, dict) else {}
    contract_fields = ((listing.get("_native_forms") or {}).get("depop") or {}).get("fields") or []
    row = next(
        (item for item in contract_fields if isinstance(item, dict) and item.get("path") == "depop_specifics.parcelSize"),
        None,
    )
    if isinstance(row, dict) and (row.get("options") or row.get("option_values")):
        raw_values = row.get("option_values")
        raw_help = row.get("option_help")
        option_values: dict[str, object] = raw_values if isinstance(raw_values, dict) else {}
        option_help: dict[str, object] = raw_help if isinstance(raw_help, dict) else {}
        labels = [str(label) for label in row.get("options") or []] or [str(label) for label in option_values]
        choices = []
        for label in labels:
            limit = str(option_help.get(label) or "").strip() or reference["limits"].get(label, "")
            choices.append({
                "label": label,
                "value": str(option_values.get(label, label)),
                "limit": limit,
                "text": _parcel_choice_text(label, limit),
            })
        if choices:
            return choices
    region = seller_region()
    category_id = str((listing.get("direct_category_ids") or {}).get("depop") or "")
    quote = (catalog().get("us_parcel_quotes") or {}).get(category_id, {}) if region.country == "US" else {}
    choices = []
    for label in quote.get("options") or reference["labels"]:
        label = str(label)
        limit = reference["limits"].get(label, "")
        choices.append({
            "label": label,
            "value": str(reference["by_label"].get(label, label)),
            "limit": limit,
            "text": _parcel_choice_text(label, limit),
        })
    return choices


def _reference_parcel_choices() -> list[dict[str, str]]:
    reference = _parcel_reference()
    return [
        {
            "label": label,
            "value": str(reference["by_label"].get(label, label)),
            "limit": reference["limits"].get(label, ""),
            "text": _parcel_choice_text(label, reference["limits"].get(label, "")),
        }
        for label in reference["labels"]
    ]


def parcel_choice_display(value: Any, choices: list[dict[str, str]] | None = None) -> str | None:
    """A stored parcel size as its Depop label and weight limit, or None when unmatched."""
    raw = str(value or "").strip()
    if not raw:
        return None
    reference = _parcel_reference()
    offered = choices if choices is not None else parcel_choices()
    for choice in offered:
        if choice["label"] == raw:
            return choice["text"]
    for choice in offered:
        if choice.get("value") == raw:
            return choice["text"]
    lowered = raw.casefold()
    if lowered not in reference["by_id"]:
        for choice in offered:
            if choice["label"].casefold() == lowered:
                return choice["text"]
        for label in reference["labels"]:
            if label.casefold() == lowered:
                return _parcel_choice_text(label, reference["limits"].get(label, ""))
    label = reference["by_id"].get(raw)
    if label:
        return _parcel_choice_text(label, reference["limits"].get(label, ""))
    key = re.sub(r"[^a-z0-9]+", "", lowered)
    for label in reference["labels"]:
        limit = reference["limits"].get(label, "")
        if key and key == re.sub(r"[^a-z0-9]+", "", limit.casefold()):
            return _parcel_choice_text(label, limit)
    return None


def parcel_choices_text(choices: list[dict[str, str]]) -> str:
    texts = [choice["text"] for choice in choices if choice.get("text")]
    if len(texts) <= 1:
        return "".join(texts)
    return ", ".join(texts[:-1]) + f" or {texts[-1]}"


def parcel_choice_matches(value: Any, choices: list[dict[str, str]]) -> bool:
    """Whether a stored parcel value is one of the actual choices this form offers."""
    raw = str(value or "").strip()
    if not raw:
        return False
    if raw in {choice["label"] for choice in choices} or raw in {choice["value"] for choice in choices}:
        return True
    # A native ID must match the form's own IDs; its spelling may coincide with
    # another choice's label ("medium" is Large, while Medium is "under_1lb").
    if raw in _parcel_reference()["by_id"]:
        return False
    key = re.sub(r"[^a-z0-9]+", "", raw.casefold())
    return bool(key) and any(
        key == re.sub(r"[^a-z0-9]+", "", choice["label"].casefold()) for choice in choices
    )


def humanize_parcel_error(message: Any) -> str:
    """Replace raw Depop parcel codes in a saved error with labels and weight limits."""
    text = str(message or "")
    if not text:
        return text
    choices = _reference_parcel_choices()

    def shown(raw: str) -> str | None:
        choice = parcel_choice_display(raw, choices)
        return choice

    text = re.sub(
        r"\(it does not offer\s+([^)]+)\)",
        lambda match: (
            f"(it does not offer {shown(match.group(1))})"
            if shown(match.group(1)) else "; choose a valid package size"
        ),
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r'does not offer\s+["“]?([^"”.,;)]+)["”]?\s+as a (?:parcel|package) size',
        lambda match: (
            f"does not offer {shown(match.group(1))} as a package size"
            if shown(match.group(1))
            else "does not offer a valid package size; choose one Depop offers"
        ),
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r'["“](under_[a-z0-9]+|evri_[a-z0-9_]+)["”]',
        lambda match: f"“{shown(match.group(1))}”" if shown(match.group(1)) else "a valid package size",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(under_[a-z0-9]+|evri_[a-z0-9_]+)\b",
        lambda match: shown(match.group(1)) or "the saved package size",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", re.sub(r"\.\s*\.", ".", text)).strip()


def parcel_size_message(
    listing: dict | None,
    value: Any,
    *,
    missing: bool = False,
    choices: list[dict[str, str]] | None = None,
) -> str:
    """Seller-facing package size error using Depop's offered labels and weight limits."""
    offered = choices if choices is not None else parcel_choices(listing)
    offered_text = parcel_choices_text(offered)
    if missing or not str(value or "").strip():
        base = "Depop needs a package size."
        return f"{base} Choose one Depop offers: {offered_text}." if offered_text else base
    old = parcel_choice_display(value, offered)
    offered_texts = {choice["text"] for choice in offered}
    if old and old not in offered_texts:
        base = f"Depop does not offer {old} as a package size for this item."
    elif old:
        base = "Depop does not offer the saved package size as written."
    else:
        base = "Depop does not offer the saved package size for this item."
    if offered_text:
        return f"{base} Choose one Depop offers: {offered_text}."
    return f"{base} Choose a valid package size."


@lru_cache(maxsize=1)
def category_choices() -> dict:
    """Depop's category picker, the same for every listing."""
    rows = catalog()["categories"]
    return {"options": [row["path"] for row in rows], "option_values": {row["path"]: row["id"] for row in rows}}


@lru_cache(maxsize=1)
def brand_choices() -> dict:
    """Depop's brand picker, the same for every listing."""
    return {"options": list(catalog()["brands"])}


@lru_cache(maxsize=1)
def _brands_by_fold() -> dict[str, str]:
    return {brand.strip().casefold(): brand for brand in catalog()["brands"]}


def listed_brand(name: str) -> str:
    """The Depop brand a brand name posts as, the way the extension picks it.

    A listed brand, or the one listed brand the name starts ("Columbia" is
    Columbia Sportswear). Unbranded, and anything Depop does not list, is Other.
    """
    wanted = str(name or "").strip().casefold()
    if not wanted:
        return ""
    if wanted in {"unbranded", "no brand"}:
        return "Other"
    brands = _brands_by_fold()
    if wanted in brands:
        return brands[wanted]
    if " by " in wanted:
        without_by = re.sub(r"\s+by\s+", " ", wanted).strip()
        if without_by in brands:
            return brands[without_by]
    starts = [brand for fold, brand in brands.items() if fold.startswith(wanted + " ")]
    return starts[0] if len(starts) == 1 else "Other"


@lru_cache(maxsize=1)
def _by_id() -> dict:
    return {row["id"]: row for row in catalog()["categories"]}


def size_options(category_id: str) -> list[str]:
    """Depop's size labels for this category, or empty when the catalog has none."""
    if not category_id:
        return []
    category = _by_id().get(category_id) or {}
    return list(next((row["options"] for row in category.get("fields") or [] if row["id"] == "variants"), []) or [])


def size_label(category_id: str, size) -> str:
    """The size as this category's own list spells it, else the size as written.

    Depop lists a man's waist as 36", a top's as XL and a kid's as 16 years,
    while the tag says 36, XL or 16. The form offers the page's spelling, so a
    size is stored as the choice the page shows instead of a value its list
    never carries.
    """
    from anteroom.models.sizes import size_choice

    written = str(size or "").strip()
    if not written or not category_id:
        return written
    return size_choice(written, size_options(category_id)) or written


def form(listing: dict) -> dict:
    """Keep native rows and order; resolve labels to posting IDs only at publication."""
    from anteroom.services.native_editor import field
    from anteroom.services.seller_region import seller_region

    region = seller_region()
    currency = "US$" if region.country == "US" else region.currency
    carriers = {"US": "USPS", "GB": "Evri", "AU": "Australia Post"}
    carrier = carriers.get(region.country)
    specifics = listing.get("depop_specifics") or {}
    category_id = str((listing.get("direct_category_ids") or {}).get("depop") or "")
    category = _by_id().get(category_id)
    fixed = fixed_options()
    quote = catalog()["us_parcel_quotes"].get(category_id, {}) if region.country == "US" else {}

    parcel_options = quote.get("options", fixed["parcelSize"])
    parcel_notes = parcel_choice_help()

    def value(path: str, default: Any = "") -> Any:
        found = get_path(listing, path)
        return default if found is None else found

    def text(name):
        return marketplace_text(listing, "depop", name)

    def choice(path, label, options, section="Info", *, shared_options: bool = False, **extra):
        return field(path, label, value(path, [] if extra.get("multi") else ""), selection_only=True,
                     options=options if shared_options else list(options), options_source="marketplace",
                     section=section, **extra)

    category_picker = category_choices()
    rows = [
        field("marketplace_photos.depop", "", [], input_type="photos", section="Photos",
              help="Add up to 8 photos in JPEG or PNG format.", accept="image/jpeg,image/png,.jpg,.jpeg,.png",
              slot_labels=["Cover photo", "Front", "Back", "Side", "Label", "Detail", "Flaw"]),
        field("depop_specifics.description", "Description", text("description"), required=True, max_length=1000,
              section="Description", placeholder="eg. small grey Nike t-shirt, only worn a few times", counter=True, hashtag_max=5),
        field("direct_category_ids.depop", "Category", category_id, required=True, selection_only=True,
              options=category_picker["options"], option_values=category_picker["option_values"],
              options_source="marketplace", section="Info",
              clears=["depop_specifics.size", "depop_specifics.nativeSizeId", "depop_specifics.type", "depop_specifics.attributes"]),
    ]
    fixed_keys = {"source": "source", "age": "age", "style": "style", "colour": "primaryColor", "condition": "condition"}
    for captured in category["fields"] if category else catalog()["common_fields"]:
        key, label = captured["id"], captured["label"]
        if key.startswith("attributes."):
            path = "depop_specifics." + key
            maximum = captured["max_values"]
            rows.append(choice(path, label, captured["options"], multi=True, max_values=maximum,
                               category_specific=True, help=f"Select up to {maximum}"))
        elif key == "brand":
            row = choice("depop_specifics.brand", label, brand_choices()["options"], shared_options=True)
            row["value"] = listed_brand(text("brand"))
            rows.append(row)
        elif key in fixed_keys:
            enhance = key in {"source", "age", "style"}
            extra = {"multi": True, "max_values": captured.get("max_values") or 1} if key != "condition" else {"required": True}
            row = choice("depop_specifics." + key, label, fixed[fixed_keys[key]],
                         section="Enhance your listing" if enhance else "Info", **extra)
            row["option_values"] = dict(catalog()["fixed_option_values"][key])
            if key == "condition":
                if "condition" not in specifics:
                    row["value"] = general_condition(listing)
                elif isinstance(specifics["condition"], str) and specifics["condition"].strip():
                    row["value"] = normalize_condition(specifics["condition"]) or specifics["condition"]
            elif key == "colour":
                if "colour" not in specifics:
                    row["value"] = general_colours(listing)
                row["help"] = "Select up to two colors"
            elif key == "source":
                row["help"] = f"What kind of item is this? Add up to {row['max_values']}"
            elif key == "age":
                row["help"] = f"Do you know when this item was made? Add up to {row['max_values']}"
            elif key == "style":
                row["help"] = f"Pick relevant tags to describe this item's style. Add up to {row['max_values']}"
            rows.append(row)
        elif key == "variants":
            row = choice("depop_specifics.size", label, captured["options"], required=True,
                         category_specific=True, width="quarter")
            # The general size follows until this form sets its own, as brand and
            # description do, and it is the page's own spelling of that size.
            from anteroom.services.bottoms_sizes import closest_bottoms_size
            from anteroom.services.seller_overrides import field_locked

            written = size_label(category_id, text("size"))
            if "size" not in specifics or (written not in captured["options"] and not field_locked(listing, "depop", "size")):
                written = closest_bottoms_size(listing, captured["options"]) or written
            row["value"] = written
            rows.append(row)
        elif key == "quantity":
            inputs = measurement_inputs(specifics)
            for measurement in catalog()["product_measurements"].get(category_id.partition("_")[2], []):
                rows.append(field(f"depop_specifics.measurementInputs.{measurement}", catalog()["measurement_labels"][measurement],
                                  inputs.get(measurement), section="Info", placeholder="Inches or cm, e.g. 14 in"))
            rows.append(field("quantity", label, listing.get("quantity", 1), input_type="number", min_value=1,
                              step=1, section="Info", width="quarter"))
        elif key == "SKU":
            rows.extend([field("depop.note.sku", "Learn more about SKUs", "", input_type="note", section="Info"),
                         field("depop_specifics.sku", label, specifics.get("sku", listing.get("sku", "")),
                               max_length=50, section="Info", width="half")])
        elif key not in {"priceAmount", "shippingMethods"}:
            raise ValueError(f"Unmapped Depop field: {key}")
    # A category must be chosen before its dependent rows can be built.
    rows.extend([
        field("price", "Item price", price_for(listing, "depop"), required=True, input_type="number", min_value=1,
              max_value=9999999999.99, step=0.01, prefix=currency, section="Item price"),
        field("depop.note.fees", "No selling fees.", "", input_type="note", section="Item price"),
        field("depop.note.boost", "Learn more about boosting", "", input_type="note", section="Boost your listing"),
        field("depop_specifics.boost", "Promote your item in search to help it sell faster. Pay an extra 12% fee, only if you sell.",
              specifics.get("boost") is True, input_type="boolean", section="Boost your listing"),
        *([field("depop.note.carrier", f"Depop Shipping (via {carrier})", "", input_type="note", section="Shipping",
                 help="Use the shipping label Depop provides for your order.")] if carrier else []),
        field("depop_specifics.shipFrom", "Shipping from", specifics.get("shipFrom", ""), input_type="textarea",
              locked=True, section="Shipping", help="Your Depop account's shipping address is checked when you publish."),
        *([choice("depop_specifics.parcelSize", "Package size", parcel_options,
                  option_values={size: catalog()["us_parcel_ids"][size] for size in parcel_options} if region.country == "US" else {},
                  option_help={size: parcel_notes[size] for size in parcel_options if parcel_notes.get(size)},
                  section="Shipping", required=True, **({
                      "option_groups": {size: "Suggested" if size == quote["suggested"] else "Change size" for size in quote["options"]},
                      "help": f"Depop suggests {quote['suggested']} for this item.",
                  } if quote else {}))]
           if carrier else [field("depop_specifics.domesticShippingPrice", "Domestic shipping", value("depop_specifics.domesticShippingPrice"),
                                   input_type="number", required=True, min_value=0, step=0.01, prefix=currency, section="Shipping")]),
        field("depop_specifics.worldwideShipping.enabled", "Offer worldwide shipping",
              value("depop_specifics.worldwideShipping.enabled", False), input_type="boolean", section="Shipping"),
        field("depop_specifics.worldwideShipping.price", "Worldwide Shipping", value("depop_specifics.worldwideShipping.price"),
              input_type="number", required=value("depop_specifics.worldwideShipping.enabled", False) is True,
              min_value=0, max_value=99.99, step=0.01, prefix=currency, section="Shipping"),
    ])
    notes = []
    if category_id and not category:
        notes.append("This Depop category's fields are not in the captured catalog. Its form data is still needed.")
    return {"marketplace": "depop", "native": True, "known": not category_id or category is not None, "page_labels": True,
            "category_id": category_id if category else "", "fields": rows, "notes": notes}
