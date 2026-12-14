"""Bottoms sizes as each marketplace lists them.

General keeps the tag. Marketplace size, fit and inseam fields use the
category's own scale and spelling.
"""

from __future__ import annotations

import re
from typing import Any

from anteroom.models.sizes import letter_size, parse_size, size_choice

_BOTTOMS_RE = re.compile(
    r"(?i)\b(jeans|pants|trousers|chinos|slacks|shorts|joggers|sweatpants|"
    r"cargos|corduroys|leggings|skirts|culottes|capris|khakis|dungarees)\b"
)
_WOMEN_RE = re.compile(r"(?i)\b(women|ladies|female|womenswear)\b")
_MEN_RE = re.compile(r"(?i)\b(men|male|menswear)\b")
_PAIR_RE = re.compile(r"(?i)^(?:w(?:aist)?\s*)?(\d{2})\s*[x×/]\s*(?:l(?:ength)?\s*)?(\d{2})$")
_PAIR_IN_TEXT = re.compile(r"(?i)(?<![\dx])(\d{2})\s*[x×/]\s*(\d{2})(?![\dx])")
_W_L_RE = re.compile(r"(?i)^w(?:aist)?\s*(\d{2})\s*l(?:ength)?\s*(\d{2})$")
_SUFFIX_PAIR_RE = re.compile(r"(?i)^(\d{2})\s*w\s*(\d{1,2})\s*l$")
_WAIST_LABEL_RE = re.compile(r'(?i)^(?:w(?:aist)?\s*(\d{2})|(\d{2})\s*(?:in\.?|inches|["”″]))$')
_TAG_RE = re.compile(r"(?i)^(?:us\s*)?(\d{1,2})\s*([jpwt])?$")
_TAG_FIT_RE = re.compile(r"(?i)\b(juniors?|petites?|plus(?: size)?|big (?:&|and) tall|tall|maternity|regular|standard)\b[:\s]*")
_INSEAM_RE = re.compile(r"(?i)\binseam\b\s*[:=]?\s*(\d{1,2})")

WOMENS_NUMERIC = ["00", "0", "2", "4", "6", "8", "10", "12", "14", "16", "18", "20", "22", "24"]
EBAY_WOMENS_SIZES = [*WOMENS_NUMERIC, *[f"{number}P" for number in WOMENS_NUMERIC]]
# eBay men's jeans list the waist by itself. Inseam is its own aspect.
EBAY_WAISTS = [str(n) for n in range(26, 61)]
EBAY_INSEAMS = [str(n) for n in range(26, 37)]
EBAY_SIZE_TYPES = ["Regular", "Petites", "Plus", "Tall", "Big & Tall", "Maternity"]
# Poshmark's live jeans catalog (catalog_v2, read 2026-10-25).
POSHMARK_WOMEN = [
    "23", "24", "25", "26", "27", "28", "29", "30", "31", "00", "0", "2", "4", "6", "8", "10", "12",
    "32", "33", "34", "14", "14W", "16", "16W", "18", "18W", "20", "20W", "22", "22W", "24", "24W",
    "26", "26W", "28", "28W", "30", "30W", "32W",
    "23P", "24P", "25P", "26P", "27P", "28P", "29P", "30P", "31P", "32P", "33P", "34P",
    "00P", "0P", "2P", "4P", "6P", "8P", "10P", "12P", "14P", "16P", "18P",
    "1", "3", "5", "7", "9", "11", "13", "15", "17",
]
POSHMARK_MEN = [f"Waist {n}" for n in list(range(28, 42)) + [42, 43, 44, 46, 48, 50, 52, 54, 56, 58, 60]]
POSHMARK_SIZE_TYPES = ["Regular", "Petite", "Plus", "Juniors", "Maternity", "Big & Tall"]
_JUNIORS_NUMBERS = {str(number) for number in range(1, 18, 2)}
MERCARI_WAISTS = [str(n) for n in range(26, 51)]
MERCARI_SIZE_TYPES = ["Regular", "Petite", "Plus", "Tall", "Juniors"]
# Depop's US bottoms sets are the number. Petite, plus and tall are the size grouping.
DEPOP_WOMEN = [*WOMENS_NUMERIC, "Other"]
DEPOP_MEN = [str(n) for n in range(26, 45)] + ["Other"]
DEPOP_GROUPING = ["Petite", "Plus size", "Tall", "Maternity"]
ETSY_WAISTS = [str(n) for n in range(26, 51)]
ETSY_COMBINED = [f"{waist}x{inseam}" for waist in range(28, 45) for inseam in (28, 30, 32, 34)]

_FIT = {
    "p": "Petite", "petite": "Petite", "petites": "Petites",
    "w": "Plus", "plus": "Plus", "plus size": "Plus",
    "t": "Tall", "tall": "Tall",
    "big & tall": "Big & Tall", "big and tall": "Big & Tall",
    "maternity": "Maternity", "j": "Juniors", "juniors": "Juniors", "junior": "Juniors",
    "regular": "Regular", "standard": "Regular",
}


def is_bottoms(listing: dict | None) -> bool:
    if not isinstance(listing, dict):
        return False
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        ebay = {}
    parts = [
        listing.get("category_path"), listing.get("title"), listing.get("department"),
        ebay.get("type") or ebay.get("Type"), ebay.get("department") or ebay.get("Department"),
    ]
    categories = listing.get("marketplace_categories")
    if isinstance(categories, dict):
        parts.extend(categories.values())
    return bool(_BOTTOMS_RE.search(" ".join(str(part or "") for part in parts)))


def department_kind(listing: dict) -> str:
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        ebay = {}
    text = " ".join(str(part or "") for part in (
        listing.get("department"), ebay.get("department") or ebay.get("Department"),
        listing.get("category_path"), listing.get("title"),
    ))
    if _WOMEN_RE.search(text) or re.search(r"(?i)\bjuniors?\b", text):
        return "women"
    if _MEN_RE.search(text):
        return "men"
    return ""


def _fit_name(raw: str) -> str:
    return _FIT.get(raw.strip().casefold(), "")


def _parse(listing: dict, size: str | None = None) -> dict[str, str]:
    """Waist, inseam, women's number and size type named by the draft."""
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        ebay = {}
    size = str(size if size is not None else listing.get("size") or listing.get("size_us") or listing.get("sizeUs") or "").strip()
    named_fit = _TAG_FIT_RE.search(size)
    fit = _fit_name(named_fit.group(1)) if named_fit else _fit_name(str(listing.get("sizeType") or ""))
    if named_fit:
        size = _TAG_FIT_RE.sub("", size).strip()
    waist = inseam = numeric = ""
    pair = _PAIR_RE.fullmatch(size) or _W_L_RE.fullmatch(size) or _SUFFIX_PAIR_RE.fullmatch(size)
    label = _WAIST_LABEL_RE.match(size)
    tag = _TAG_RE.match(size)
    if pair:
        waist, inseam = pair.group(1), pair.group(2)
    elif label:
        waist = label.group(1) or label.group(2)
    elif tag:
        number, suffix = tag.group(1), (tag.group(2) or "").casefold()
        kind = department_kind(listing)
        if suffix:
            fit = _fit_name(suffix)
        elif kind == "women" and number in _JUNIORS_NUMBERS and not named_fit and fit in {"", "Regular"}:
            fit = "Juniors"
        if kind != "men" and (number in WOMENS_NUMERIC or suffix or fit == "Juniors"):
            numeric = number
        elif kind != "women" and len(number) == 2 and int(number) >= 26:
            waist = number
        elif kind == "women" and number.isdigit() and int(number) >= 23:
            waist = number
        elif number in WOMENS_NUMERIC:
            numeric = number
    if not inseam and waist:
        stored = re.match(r"^\s*(\d{1,2})", str(ebay.get("inseam") or ebay.get("Inseam") or ""))
        if stored:
            inseam = stored.group(1)
        else:
            titled = _PAIR_IN_TEXT.search(str(listing.get("title") or "").replace("×", "x"))
            if titled and titled.group(1) == waist and titled.group(2) != waist:
                inseam = titled.group(2)
            else:
                measured = _INSEAM_RE.search(str(listing.get("description") or ""))
                if measured:
                    inseam = measured.group(1)
    if fit == "Petites":
        fit = "Petite"
    combined = f"{waist}x{inseam}" if waist and inseam else ""
    letter = (letter_size(size) or "") if fit else ""
    return {"waist": waist, "inseam": inseam, "numeric": numeric, "fit": fit, "combined": combined, "letter": letter}


def closest_bottoms_size(
    listing: dict, options: list[str], *, size: str | None = None, size_type: str = "", field: str = "size",
) -> str | None:
    """Match a bottoms tag within a marketplace field's actual options."""
    if not options or not is_bottoms(listing):
        return None
    parsed = _parse(listing, size)
    fit = _fit_name(size_type) or parsed["fit"]
    if fit == "Petites":
        fit = "Petite"
    if field == "inseam":
        wanted = parsed["inseam"]
    elif field == "waist":
        wanted = parsed["waist"]
    else:
        wanted = parsed["numeric"] or parsed["waist"] or parsed["letter"]
    if not wanted:
        return None
    if field == "size" and parsed["combined"]:
        normalized_pair = parsed["combined"]
        for option in options:
            pair = parse_size(option)
            if pair and pair.inseam is not None and pair.numbers == ((float(wanted), float(wanted)),) \
                    and pair.inseam == float(parsed["inseam"]):
                return option
        match = size_choice(normalized_pair, options)
        if match:
            return match
    if field == "size" and parsed["numeric"]:
        suffix = {"Petite": "P", "Plus": "W", "Tall": "T"}.get(fit)
        if suffix and (match := size_choice(f"{wanted}{suffix}", options)):
            return match
    if match := size_choice(wanted, options):
        return match
    if not wanted.isdigit():
        return None

    # A numeric range may represent this exact tag. Keep waist measurements
    # separate from apparel numbers when the dropdown offers both scales.
    number = int(wanted)
    waist = field == "waist" or (field == "size" and bool(parsed["waist"]))
    apparel = field == "size" and bool(parsed["numeric"])
    ranks: list[tuple[float, bool, float, str]] = []
    for option in options:
        candidate = parse_size(option)
        if not candidate or candidate.system or candidate.double_zero or candidate.years or candidate.months:
            continue
        if candidate.inseam is not None and (field != "size" or not parsed["combined"]):
            continue
        tagged_option = _TAG_RE.fullmatch(option)
        option_fit = _fit_name(tagged_option.group(2) or "") if tagged_option else ""
        if apparel and fit and option_fit and option_fit != fit:
            continue
        measured = bool(_WAIST_LABEL_RE.fullmatch(option))
        inseam_gap = abs(candidate.inseam - int(parsed["inseam"])) if candidate.inseam is not None else 0
        for low, high in candidate.numbers:
            if (waist and not measured and high < 20) or (apparel and measured):
                continue
            gap = max(low - number, number - high, 0)
            # Round a gap between adjacent options up, avoiding a tighter size.
            ranks.append((gap + inseam_gap, high < number, high - low, option))
    return min(ranks)[-1] if ranks else None


def has_structured_bottoms_size(listing: dict) -> bool:
    if not is_bottoms(listing):
        return False
    parsed = _parse(listing)
    return bool(parsed["waist"] or parsed["numeric"] or parsed["letter"])


def bottoms_fit(listing: dict) -> str:
    return _parse(listing)["fit"] if is_bottoms(listing) else ""


def mens_bottoms_inseam(listing: dict) -> str:
    return _parse(listing)["inseam"] if is_bottoms(listing) and department_kind(listing) == "men" else ""


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold().replace("×", "x")


def _follows(current: Any, listing: dict, parsed: dict[str, str]) -> bool:
    text = str(current or "").strip()
    if not text:
        return True
    candidates = {
        str(listing.get("size") or "").strip(), parsed["waist"], parsed["numeric"], parsed["combined"],
    }
    return _norm(text) in {_norm(item) for item in candidates if item}


def _write(listing: dict, path: str, value: str, *, parsed: dict[str, str], previous: str) -> bool:
    if not value:
        return False
    from anteroom.services.seller_overrides import field_locked, followed_entry, get_path, is_locked, set_path

    prefix, _, name = path.partition(".")
    if is_locked(listing, path) or (name and field_locked(listing, prefix.removesuffix("_specifics"), name)):
        return False
    entry = followed_entry(listing, prefix.removesuffix("_specifics"), name) if name else None
    if entry is not None:
        path = f"{prefix}.{entry[0]}"
    current = get_path(listing, path)
    if str(current or "").strip() == value:
        return False
    if current not in (None, "", []) and not (current == previous or (
        name == "size" and (prefix == "ebay_specifics" or _follows(current, listing, parsed)
                            or str(current).casefold() == "other")
    )):
        return False
    set_path(listing, path, value)
    return True


def _poshmark_size(parsed: dict[str, str], kind: str) -> str:
    fit = parsed["fit"]
    if kind == "men" and parsed["waist"]:
        label = f"Waist {parsed['waist']}"
        return label if label in POSHMARK_MEN else parsed["waist"]
    if kind == "women":
        number = parsed["numeric"] or parsed["waist"]
        if not number:
            return ""
        if fit == "Petite":
            petite = f"{number}P"
            return petite if petite in POSHMARK_WOMEN else number
        if fit == "Plus" and f"{number}W" in POSHMARK_WOMEN:
            return f"{number}W"
        return number
    return parsed["waist"] or parsed["numeric"]


def _market_size(listing: dict, parsed: dict[str, str], marketplace: str) -> str:
    kind = department_kind(listing) or ("men" if parsed["waist"] else "women" if parsed["numeric"] else "")
    base = parsed["numeric"] or parsed["waist"] or parsed["letter"]
    if not base:
        return ""
    if marketplace == "poshmark":
        return _poshmark_size(parsed, kind) or base
    if marketplace == "ebay":
        from anteroom.services.ebay_fields import ebay_optional_raw, ebay_size_for_type
        from anteroom.services.listing_generate import ebay_size_choices
        from anteroom.services.seller_overrides import field_locked

        raw = listing.get("ebay_specifics")
        block = raw if isinstance(raw, dict) else {}
        own_type = str(ebay_optional_raw(block, "sizeType") or "")
        size_type = own_type if field_locked(listing, "ebay", "sizeType") else parsed["fit"] or own_type
        return closest_bottoms_size(listing, ebay_size_choices(listing), size_type=size_type) or (
            ebay_size_for_type(base, own_type) if own_type and own_type == size_type else base
        )
    if marketplace == "depop":
        from anteroom.services.depop_fields import depop_category_id, depop_size_for
        from anteroom.services.depop_form import size_options

        options = size_options(depop_category_id(listing)) or (DEPOP_WOMEN if parsed["numeric"] else DEPOP_MEN)
        return closest_bottoms_size(listing, options) or depop_size_for(base, listing)
    return base


def _targets(listing: dict, parsed: dict[str, str]) -> dict[str, str]:
    fit = parsed["fit"]
    targets: dict[str, str] = {}
    if parsed["inseam"]:
        targets["ebay_specifics.inseam"] = parsed["inseam"]
        targets["etsy_specifics.inseam"] = parsed["inseam"]
    if parsed["waist"]:
        targets["ebay_specifics.waistSize"] = parsed["waist"]
    for market in ("ebay", "poshmark", "mercari", "depop", "etsy"):
        targets[f"{market}_specifics.size"] = _market_size(listing, parsed, market)
    if fit:
        ebay_fit = "Petites" if fit == "Petite" else fit
        if ebay_fit in EBAY_SIZE_TYPES:
            targets["ebay_specifics.sizeType"] = ebay_fit
        if fit in POSHMARK_SIZE_TYPES:
            targets["poshmark_specifics.sizeType"] = fit
        if fit in MERCARI_SIZE_TYPES:
            targets["mercari_specifics.sizeType"] = fit
        targets["sizeType"] = ebay_fit
    grouping = {"Petite": "Petite", "Plus": "Plus size", "Tall": "Tall", "Big & Tall": "Tall", "Maternity": "Maternity"}.get(fit, "")
    if grouping:
        targets["depop_specifics.sizeGrouping"] = grouping
    return {path: value for path, value in targets.items() if value}


def apply_bottoms_sizes(listing: dict, *, previous_size: str | None = None) -> bool:
    """Fill each marketplace's bottoms size from the draft. A size the seller set stays."""
    if not is_bottoms(listing):
        return False
    parsed = _parse(listing)
    if not any(parsed.values()):
        return False
    changed = False
    previous = {**listing, "size": previous_size} if previous_size and previous_size != listing.get("size") else None
    old_targets = _targets(previous, _parse(previous)) if previous is not None else {}
    for path, value in _targets(listing, parsed).items():
        if _write(listing, path, value, parsed=parsed, previous=old_targets.get(path, "")):
            changed = True
    return changed


def mapped_bottoms_size(listing: dict, marketplace: str) -> str:
    if not has_structured_bottoms_size(listing):
        return ""
    return _market_size(listing, _parse(listing), marketplace)
