"""Etsy listing attributes: when/who/what made and category optional defaults."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from functools import lru_cache
from typing import Any

from anteroom.services.ebay_fields import (
    ebay_optional_blank,
    ebay_optional_keys,
    ebay_optional_raw,
    ebay_season_haystack,
)
from anteroom.models.listing_values import (
    as_mapping,
    canonical_option,
    collapse_option,
    dropdown_field_options,
    dropdown_options,
    infer_known_option,
    normalized_option_key,
    text_value,
)
from anteroom.models.schema import EBAY_YEAR_KEYS, _scalar_text

# Etsy OpenAPI: tags may contain letters, numbers, whitespace, -, ', ™, ©, ®.
# Help center: max 13 tags, max 20 chars each; cannot start with - or '.
ETSY_TAG_LIMIT = 13
ETSY_TAG_MAX_LENGTH = 20
_ETSY_TAG_KEEP_EXTRA = frozenset("-'™©®")
_ETSY_TAG_SPACE_CHARS = str.maketrans({
    "_": " ",
    "/": " ",
    "#": " ",
    "&": " ",
    "+": " ",
    ".": " ",
    ",": " ",
    ";": " ",
    ":": " ",
    "!": " ",
    "?": " ",
    "(": " ",
    ")": " ",
    "[": " ",
    "]": " ",
    "{": " ",
    "}": " ",
    "*": " ",
    "%": " ",
    "@": " ",
    '"': " ",
    "\u201c": " ",
    "\u201d": " ",
    "\u2018": "'",
    "\u2019": "'",
    "\u2013": "-",
    "\u2014": "-",
})


def sanitize_etsy_tag(raw: Any) -> str:
    """Strip characters Etsy rejects in a single tag string."""
    text = str(raw or "").translate(_ETSY_TAG_SPACE_CHARS)
    if not text.strip():
        return ""
    chars: list[str] = []
    for ch in text:
        if ch.isalpha() or ch.isdigit() or ch in _ETSY_TAG_KEEP_EXTRA:
            chars.append(ch)
        elif ch.isspace():
            chars.append(" ")
    cleaned = re.sub(r"\s+", " ", "".join(chars)).strip()
    # Cannot start or end with hyphen/apostrophe.
    return cleaned.strip("-'").strip()


def sanitize_etsy_tags(
    tags: Any,
    *,
    limit: int = ETSY_TAG_LIMIT,
    max_length: int = ETSY_TAG_MAX_LENGTH,
) -> list[str]:
    """Return Etsy-safe tags: valid chars, ≤20 chars, ≤13 unique values."""
    if isinstance(tags, str):
        raw_tags = [part.strip() for part in tags.split(",") if part.strip()]
    elif isinstance(tags, list):
        raw_tags = [str(part).strip() for part in tags if str(part or "").strip()]
    else:
        raw_tags = []
    out: list[str] = []
    seen: set[str] = set()
    for tag in raw_tags:
        cleaned = sanitize_etsy_tag(tag)
        if not cleaned or len(cleaned) > max_length:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= limit:
            break
    return out

ETSY_CATEGORY_OPTIONAL_KEYS = (
    "clothingStyle",
    "sleeveLength",
    "neckline",
    "closure",
    "graphic",
    "collarStyle",
    "holiday",
    "occasion",
    "pattern",
    "fabricPattern",
    "sustainability",
)
ETSY_OPTIONAL_ALWAYS_DEFAULTS = {
    "clothingStyle": "Minimalist",
    "neckline": "Crew",
    "closure": "Pullover",
    "pattern": "Solid",
    "fabricPattern": "Solid",
}
ETSY_APPAREL_CUES = {
    "clothingStyle": {
        "Streetwear": (r"\bstreetwear\b", r"\bgraphic\s*(?:tee|t[\s-]?shirt)\b", r"\bskate\b"),
        "Athletic": (r"\bathletic\b", r"\bworkout\b", r"\bactivewear\b", r"\bgym\b"),
        "Boho & hippie": (r"\bboho\b", r"\bbohemian\b", r"\bhippie\b", r"\bfloral\b"),
        "Gothic": (r"\bgoth(?:ic)?\b",),
        "Preppy": (r"\bpreppy\b", r"\bpolo\b"),
        "Rave": (r"\brave\b", r"\bfestival\b"),
        "Rocker": (r"\brocker\b", r"\bpunk\b"),
        "Utility": (r"\butility\b", r"\bcargo\b"),
        "Military": (r"\bmilitary\b",),
        "Minimalist": (r"\bminimalist\b", r"\bminimal\b", r"\bplain\b", r"\bbasic\b"),
    },
    "neckline": {"V-neck": (r"\bv[\s-]*neck\b",), "Henley": (r"\bhenley\b",), "Crew": (r"\bcrew(?:\s*neck)?\b", r"\btee\b")},
    "closure": {"Pullover": (r"\bpullover\b", r"\btee\b", r"\bt[\s-]?shirt\b"), "Button": (r"\bbutton(?:[\s-]*up|[\s-]*down)?\b",), "Zipper": (r"\bzip(?:per|[\s-]*up)?\b",)},
    "pattern": {"Floral": (r"\bfloral\b",), "Striped": (r"\bstripe[ds]?\b",), "Plaid": (r"\bplaid\b",), "Solid": (r"\bsolid\b", r"\bplain\b")},
    "holiday": {"Christmas": (r"\bchristmas\b", r"\bxmas\b"), "Halloween": (r"\bhalloween\b",), "Thanksgiving": (r"\bthanksgiving\b",), "Valentine's Day": (r"\bvalentine\b",), "Easter": (r"\beaster\b",)},
    "occasion": {"Wedding": (r"\bwedding\b",), "Birthday": (r"\bbirthday\b",), "Graduation": (r"\bgraduation\b",), "Engagement": (r"\bengagement\b",), "Bachelor party": (r"\bbachelor\b",), "Baby shower": (r"\bbaby\s*shower\b",), "Anniversary": (r"\banniversary\b",), "LGBTQ pride": (r"\bpride\b",)},
}
# Event/theme attributes — DNA unless the item literally matches.
ETSY_OPTIONAL_DNA_KEYS = frozenset({
    "graphic",
    "collarStyle",
    "holiday",
    "occasion",
    "sustainability",
})
ETSY_OPTIONAL_MUST_FILL_LOOKUPS = frozenset({
    "clothing style",
    "sleeve length",
    "neckline",
    "closure",
    "graphic",
    "collar style",
    "holiday",
    "occasion",
    "pattern",
    "fabric pattern",
    "sustainability",
})
ETSY_OPTIONAL_DNA_LOOKUPS = frozenset({
    "graphic",
    "collar style",
    "holiday",
    "occasion",
    "sustainability",
})

# Mirrors anteroom/src/marketplaceFields.ts DEPOP_CATEGORY_OPTIONALS.

VALID_ETSY_WHO = frozenset({
    "Another company or person",
    "A member of my shop",
    "I did",
})
VALID_ETSY_WHAT = frozenset({
    "A finished product",
    "A supply or tool to make things",
})
VALID_ETSY_RENEWAL = frozenset({
    "Automatic",
    "Manual",
})
DEFAULT_ETSY_RENEWAL = "Manual"

MODERN_ETSY_WHEN = (
    "made to order",
    "not yet made",
    "2020",
    "2010 - 2019",
    "2007 - 2009",
    "recently",
)
ETSY_WHEN_ALIASES = (
    ("made to order", "Made To Order (Not Yet Made)"),
    ("not yet made", "Made To Order (Not Yet Made)"),
    ("2020 - 2026", "2020 - 2026 (Recently)"),
    ("2020s", "2020 - 2026 (Recently)"),
    ("2010 - 2019", "2010 - 2019 (Recently)"),
    ("2010s", "2010 - 2019 (Recently)"),
    ("2007 - 2009", "2007 - 2009 (Recently)"),
    ("2000 - 2006", "2000 - 2006 (Vintage)"),
    ("before 2007", "Before 2007 (Vintage)"),
    ("1990s", "1990s (Vintage)"),
    ("1980s", "1980s (Vintage)"),
    ("1970s", "1970s (Vintage)"),
    ("1960s", "1960s (Vintage)"),
    ("1950s", "1950s (Vintage)"),
    ("1940s", "1940s (Vintage)"),
    ("1930s", "1930s (Vintage)"),
    ("1920s", "1920s (Vintage)"),
    ("1910s", "1910s (Vintage)"),
    ("1900 - 1909", "1900 - 1909 (Vintage)"),
    ("1800s", "1800s (Vintage)"),
    ("1700s", "1700s (Vintage)"),
    ("before 1700", "Before 1700 (Vintage)"),
    ("vintage", "Before 2007 (Vintage)"),
)
DEFAULT_ETSY_WHEN = "2010 - 2019 (Recently)"
UNKNOWN_ETSY_WHEN = frozenset({
    "unknown", "does not apply", "n/a", "na", "n.a.", "not sure", "not shown",
    "select", "----", "-", "d", "none", "modern",
})
_NON_VINTAGE_WHEN = re.compile(r"\b(?:not|non)\s+vintage\b|\bnonvintage\b")


def _is_non_vintage_phrase(text: str) -> bool:
    """'Non-vintage' contains the word vintage, but it is the opposite claim."""
    return bool(_NON_VINTAGE_WHEN.search(_normalize_when_text(text)))


def _is_made_to_order_when(text: str) -> bool:
    folded = _normalize_when_text(text)
    return bool(folded) and ("made to order" in folded or "not yet made" in folded)


def modern_etsy_year_range(options: list[str] | None = None) -> str:
    """A recent production range. Made To Order is not one."""
    choices = list(options or [])
    for candidate in (DEFAULT_ETSY_WHEN, "2020 - 2026 (Recently)", "2007 - 2009 (Recently)"):
        if not choices:
            return candidate
        hit = canonical_option(candidate, choices)
        if hit:
            return hit
    for option in choices:
        if _is_made_to_order_when(option):
            continue
        if any(token in option for token in ("2010", "2020", "2007")):
            return option
    return DEFAULT_ETSY_WHEN


def etsy_when_options() -> list[str]:
    forms = (dropdown_options().get("forms") or {}).get("etsy") or {}
    values = forms.get("whenMade") or []
    return [str(item) for item in values if str(item).strip()]


def _when_code(codes: tuple[str, ...], match) -> str:
    return next((code for code in codes if match(code)), "")


def etsy_when_made_codes(today: date | None = None) -> tuple[str, ...]:
    """Etsy's when_made values this year.

    Vintage stays 20 years old, so the edges move every January. In 2026 the
    recent edges are 2020_2026, 2007_2009, before_2007 and 2000_2006. The band
    under 2010 disappears in 2029, when 2010 is the first year that is not
    vintage. Once 2010 itself is vintage the 2010s band shrinks, and once 2020
    is vintage the open band starts at the first recent year.
    """
    year = (today or datetime.now(UTC).date()).year
    first_recent = year - 19
    bands = ["made_to_order"]
    open_start = max(2020, first_recent)
    if open_start <= year:
        bands.append(f"{open_start}_{year}")
    if first_recent <= 2010:
        bands.append("2010_2019")
    elif first_recent <= 2019:
        bands.append(f"{first_recent}_2019")
    if first_recent <= 2009:
        bands.append(f"{first_recent}_2009")
    bands.append(f"before_{first_recent}")
    vintage_end = first_recent - 1
    if vintage_end >= 2000:
        bands.append(f"2000_{vintage_end}")
    bands.extend(f"19{decade}0s" for decade in range(9, -1, -1))
    bands.extend(("1800s", "1700s", "before_1700"))
    return tuple(bands)


def etsy_when_made_code(label: str, today: date | None = None) -> str:
    """Etsy's when_made value for a dropdown label, moved onto this year's ranges, or "" when there is none."""
    text = re.sub(r"\s*\([^)]*\)\s*$", "", str(label or "")).strip().lower()
    codes = etsy_when_made_codes(today)
    span = re.fullmatch(r"(\d{4})\s*[-_]\s*(\d{4})", text)
    before = re.fullmatch(r"before[ _](\d{4})", text)
    year = (today or datetime.now(UTC).date()).year
    recent_before = _when_code(codes, lambda code: code.startswith("before_") and code != "before_1700")
    if text == "made to order":
        code = "made_to_order"
    elif span and span[1] == "2020":
        code = _when_code(codes, lambda code: code.startswith("2020_")) or _when_code(
            codes, lambda code: code.endswith(f"_{year}") and code[:4].isdigit())
    elif span and span[1] == "2000":
        code = _when_code(codes, lambda code: code.startswith("2000_"))
    elif span and span[2] == "2009" and span[1] > "2000":
        code = _when_code(codes, lambda code: code.endswith("_2009") and not code.startswith("2000_")) or recent_before
    elif span and span[1] == "2010" and span[2] == "2019":
        code = _when_code(codes, lambda code: code.endswith("_2019")) or recent_before
    elif span and span[1] == "1900":
        code = "1900s"
    elif span:
        code = f"{span[1]}_{span[2]}"
    elif before and before[1] > "1700":
        code = recent_before
    elif before:
        code = f"before_{before[1]}"
    else:
        code = text
    return code if code in codes else ""


def _normalize_when_text(text: str) -> str:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    spaced = re.sub(r"[–—]", "-", spaced)
    spaced = re.sub(r"[_-]+", " ", spaced)
    return re.sub(r"\s+", " ", spaced).strip().lower()


def _first_recent_year(today: date | None = None) -> int:
    """The first year Etsy does not call vintage (20 years old): 2007 in 2026."""
    return (today or datetime.now(UTC).date()).year - 19


# A start year or decade, a separator, then a year, a decade, a two-digit year
# or "now": "2000-2009", "1990s to 2010s", "between 1995 and 2010", "2000-09",
# "1999-present". Built from fixed pieces only; no input reaches the pattern.
_WHEN_SPAN = re.compile(
    r"(?P<start>1[7-9]\d{2}|20\d{2})(?P<start_s>['’]?s)?\s*"
    r"(?:-|–|—|/|\bto\b|\bthrough\b|\bthru\b|\buntil\b|\btill\b|\band\b)\s*"
    r"(?:(?P<end>1[7-9]\d{2}|20\d{2})(?P<end_s>['’]?s)?|(?P<short>\d{2})(?![-/.]\d)|(?P<now>present|now|today))\b",
    re.IGNORECASE,
)
_WHEN_DECADE = re.compile(r"\b(1[7-9]\d|20\d)0['’]?s\b", re.IGNORECASE)


def _decade_end(year: int, plural: str | None) -> int:
    """The last year a "1990s" covers; a bare year covers itself."""
    return year + 9 if plural and year % 10 == 0 else year


def _when_spans(text: str, today: date | None = None) -> list[tuple[int, int]]:
    spans = []
    for match in _WHEN_SPAN.finditer(text):
        first = int(match["start"])
        if match["end"]:
            last = _decade_end(int(match["end"]), match["end_s"])
        elif match["short"]:
            last = first // 100 * 100 + int(match["short"])
            last += 100 if last < first else 0
        else:
            last = (today or datetime.now(UTC).date()).year
        # Both ends of "1990s to 2010s" are decades: the span runs from the first year to the last.
        spans.append((min(first, last), max(_decade_end(first, match["start_s"]), last)))
    spans += [(int(decade) * 10, int(decade) * 10 + 9) for decade in _WHEN_DECADE.findall(text)]
    return spans


def etsy_when_is_unclear(text: str, today: date | None = None) -> bool:
    """Whether a when-made answer spans Etsy's vintage line, so it cannot say vintage or recent.

    eBay's "2000-2009", "the 2000s" or "1995 to 2010" may be either side. Such
    an answer dates nothing: guessing vintage lists a modern piece that Etsy
    removes, and guessing recent hides a vintage one.
    """
    cutoff = _first_recent_year(today)
    return any(min(span) < cutoff <= max(span) for span in _when_spans(str(text or ""), today))


def etsy_when_unclear_note(text: str, today: date | None = None) -> str:
    """The Etsy tab's reason for an empty When was it made?, or "" when the answer is clear."""
    raw = str(text or "").strip()
    if not raw or not etsy_when_is_unclear(raw, today) or _is_etsy_when_label(raw):
        return ""
    cutoff = _first_recent_year(today)
    return (f'When was it made? is blank: "{raw}" could be before or after {cutoff}, and Etsy calls only '
            f"items made before {cutoff} vintage. Choose the date range that fits.")


def _is_etsy_when_label(text: str, options: list[str] | None = None) -> bool:
    """Whether the whole answer is one of Etsy's When made labels (spacing and dashes aside).

    The complete label, suffix included: "2000 - 2006 (possibly 2000-2009)" is free text.
    """
    answer = collapse_option(text)
    return any(answer == collapse_option(option) for option in (options if options else etsy_when_options()))


def etsy_when_is_unclear_answer(text: str, options: list[str] | None = None) -> bool:
    """An unclear range that is not one of Etsy's own When made labels.

    Etsy's labels are its answers, not guesses: a saved "2007 - 2009 (Recently)"
    keeps meaning that range after the cutoff moves past 2007 in January.
    """
    return etsy_when_is_unclear(text) and not _is_etsy_when_label(text, options)


def _canonical_etsy_when(value: str) -> str:
    raw = str(value or "").strip()
    if not raw or etsy_when_is_unclear_answer(raw):
        return ""
    normalized = _normalize_when_text(raw)
    if normalized in UNKNOWN_ETSY_WHEN or _is_non_vintage_phrase(raw):
        return DEFAULT_ETSY_WHEN
    for needle, mapped in ETSY_WHEN_ALIASES:
        if _normalize_when_text(needle) in normalized:
            return mapped
    year_match = re.search(r"\b(17\d{2}|18\d{2}|19\d{2}|20\d{2})\b", normalized)
    if not year_match:
        return raw
    year = int(year_match.group(1))
    if year >= 2020:
        return "2020 - 2026 (Recently)"
    if year >= 2010:
        return "2010 - 2019 (Recently)"
    if year >= 2007:
        return "2007 - 2009 (Recently)"
    if year >= 2000:
        return "2000 - 2006 (Vintage)"
    if year >= 1990:
        return "1990s (Vintage)"
    if year >= 1980:
        return "1980s (Vintage)"
    if year >= 1970:
        return "1970s (Vintage)"
    if year >= 1960:
        return "1960s (Vintage)"
    if year >= 1950:
        return "1950s (Vintage)"
    if year >= 1940:
        return "1940s (Vintage)"
    if year >= 1930:
        return "1930s (Vintage)"
    if year >= 1920:
        return "1920s (Vintage)"
    if year >= 1910:
        return "1910s (Vintage)"
    if year >= 1900:
        return "1900 - 1909 (Vintage)"
    if year >= 1800:
        return "1800s (Vintage)"
    if year >= 1700:
        return "1700s (Vintage)"
    return "Before 1700 (Vintage)"


def etsy_when_raw(etsy: dict[str, Any], listing: dict[str, Any] | None = None) -> str:
    for key in (
        "when_made", "whenMade", "when made", "whenWasItMade", "whenWasItMade?",
        "When Was It Made?", "When Made",
    ):
        text = _scalar_text(etsy.get(key)) if key in etsy else None
        if text:
            return text
    return ebay_year_manufactured(listing)


def ebay_year_manufactured(listing: dict[str, Any] | None) -> str:
    """eBay's Year Manufactured under any spelling, flat or in category_specifics, skipping blanks.

    eBay's native form saves it as "Year Manufactured"; the listing JSON as yearManufactured.
    """
    ebay = (listing or {}).get("ebay_specifics")
    if not isinstance(ebay, dict):
        return ""
    for block in (ebay, ebay.get("category_specifics")):
        if not isinstance(block, dict):
            continue
        # Honor the standard aliases before considering other spellings.
        aliases = (name for name in ebay_optional_keys(block, EBAY_YEAR_KEYS[0]) if name not in EBAY_YEAR_KEYS)
        for name in (*EBAY_YEAR_KEYS, *aliases):
            text = _scalar_text(block.get(name))
            if text:
                return text
    return ""


def _etsy_choice_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# Vendoo stores who/what as codes (someone_else, "0"), which come back on
# import; the model also paraphrases the labels. Both map to the dropdown label.
ETSY_WHO_ALIASES = {
    **{_etsy_choice_key(label): label for label in VALID_ETSY_WHO},
    "someone else": "Another company or person",
    "another company": "Another company or person",
    "collective": "A member of my shop",
    "i did": "I did",
}
ETSY_WHAT_ALIASES = {
    **{_etsy_choice_key(label): label for label in VALID_ETSY_WHAT},
    "0": "A finished product",
    "false": "A finished product",
    "finished product": "A finished product",
    "1": "A supply or tool to make things",
    "true": "A supply or tool to make things",
    "supply or tool to make things": "A supply or tool to make things",
    "a supply or tool": "A supply or tool to make things",
    "supply": "A supply or tool to make things",
}
ETSY_RENEWAL_ALIASES = {
    **{_etsy_choice_key(label): label for label in VALID_ETSY_RENEWAL},
    "auto": "Automatic",
    "true": "Automatic",
    "1": "Automatic",
    "false": "Manual",
    "0": "Manual",
}


def _etsy_choice(etsy: dict[str, Any], keys: tuple[str, ...], aliases: dict[str, str]) -> str:
    for key in keys:
        text = _scalar_text(etsy.get(key)) if key in etsy else None
        if text:
            return aliases.get(_etsy_choice_key(text), text)
    return ""


def etsy_who_raw(etsy: dict[str, Any]) -> str:
    return _etsy_choice(
        etsy, ("who_made", "whoMade", "whoMadeIt", "whoMadeIt?", "Who Made It?"), ETSY_WHO_ALIASES
    )


def etsy_what_raw(etsy: dict[str, Any]) -> str:
    return _etsy_choice(
        etsy, ("what_is", "whatIs", "whatIsIt", "whatIsIt?", "What Is It?"), ETSY_WHAT_ALIASES
    )


def etsy_renewal_raw(etsy: dict[str, Any]) -> str:
    for key in ("renewalOption", "renewal_option", "should_auto_renew", "shouldAutoRenew"):
        if key not in etsy:
            continue
        value = etsy.get(key)
        if isinstance(value, bool):
            return "Automatic" if value else "Manual"
        text = _scalar_text(value)
        if text:
            mapped = ETSY_RENEWAL_ALIASES.get(_etsy_choice_key(text), "")
            if mapped:
                return mapped
    return ""


def resolve_etsy_when(raw: str, options: list[str]) -> str:
    text = str(raw or "").strip()
    if not text or etsy_when_is_unclear_answer(text, options):
        return ""
    mapped = _canonical_etsy_when(text)
    allowed = options or [mapped, DEFAULT_ETSY_WHEN]
    for candidate in (mapped, text):
        hit = canonical_option(candidate, allowed)
        if hit:
            return hit
    if options:
        mapped_key = normalized_option_key(mapped or text)
        for option in sorted(options, key=lambda item: len(normalized_option_key(item)), reverse=True):
            option_key = normalized_option_key(option)
            if option_key and len(option_key) >= 4 and (
                option_key in mapped_key or mapped_key in option_key
            ):
                return option
        for option in options:
            if any(token in option for token in ("2010", "2020", "2007")) and not _is_made_to_order_when(option):
                return option
        for option in options:
            if not _is_made_to_order_when(option):
                return option
        return modern_etsy_year_range(options)
    return mapped or DEFAULT_ETSY_WHEN


def _ebay_year_when(listing: dict[str, Any] | None, options: list[str]) -> str:
    year = ebay_year_manufactured(listing)
    if not year:
        return ""
    resolved = resolve_etsy_when(year, options)
    return "" if _is_made_to_order_when(resolved) else resolved


def etsy_when_to_store(raw: str, listing: dict[str, Any] | None = None, options: list[str] | None = None) -> str:
    """Dropdown label to save and select. Already-made items use a year range.

    Made To Order means the piece does not exist yet. Resale inventory does,
    so a non-vintage item takes a recent range instead of that option.
    """
    choices = list(options) if options is not None else etsy_when_options()
    text = str(raw or "").strip()
    if _is_non_vintage_phrase(text):
        dated = _ebay_year_when(listing, choices)
        if dated and "vintage" not in dated.casefold():
            return dated
        return modern_etsy_year_range(choices)
    resolved = resolve_etsy_when(text, choices) if text else ""
    if _is_made_to_order_when(text) or _is_made_to_order_when(resolved):
        return _ebay_year_when(listing, choices) or modern_etsy_year_range(choices)
    return resolved


def etsy_when_is_vintage_or_handmade(when_made: str, who_made: str, what_is: str) -> bool:
    when = when_made.lower()
    who = who_made.lower()
    what = what_is.lower()
    if "vintage" in when or re.search(r"before[ _](?:1[7-9]\d\d|20\d\d)", when) or "1990" in when or "1980" in when:
        return True
    if "i did" in who or "member of my shop" in who:
        return True
    if "supply or tool" in what:
        return True
    if "digital" in what:
        return True
    return False


def etsy_listing_type(etsy: dict[str, Any] | None) -> str:
    specs = etsy or {}
    return text_value(specs.get("listing_type") or specs.get("listingType"))


def is_etsy_digital_listing(payload: dict[str, Any]) -> bool:
    etsy = as_mapping(payload.get("etsy_specifics")) or {}
    listing_type = etsy_listing_type(etsy).lower()
    if "digital" in listing_type:
        return True
    what = text_value(etsy.get("what_is") or etsy.get("whatIsIt")).lower()
    return "digital" in what


def etsy_when_is_modern(when_made: str) -> bool:
    when = when_made.lower()
    if not when:
        return True
    return any(token in when for token in MODERN_ETSY_WHEN)


ETSY_INELIGIBLE_NOTICE = "Not sent to Etsy: modern resale items aren't allowed there"
_ETSY_HANDMADE_WHO = frozenset({"I did", "A member of my shop"})
_ETSY_COMMERCIAL_WHO = frozenset({"", "Another company or person"})


def etsy_eligible(listing: dict[str, Any] | None) -> bool:
    """Whether Etsy allows this item at all: handmade, vintage, a supply, or digital.

    Etsy's Creativity Standards remove "unmodified commercially available
    items": a modern piece made by another company, resold. That is read from
    the listing's own who/what/when answers — a when-made that is missing or
    recent, with no maker of the seller's own, is modern resale. Send, relist
    reminders and the live-on-Etsy report all ask this one question.
    """
    payload = listing if isinstance(listing, dict) else {}
    etsy = as_mapping(payload.get("etsy_specifics")) or {}
    who = etsy_who_raw(etsy)
    what = etsy_what_raw(etsy)
    return _etsy_eligible(
        who, what, etsy_when_raw(etsy, payload), etsy_listing_type(etsy), _first_recent_year(),
    )


@lru_cache(maxsize=4096)
def _etsy_eligible(who: str, what: str, when: str, listing_type: str, cutoff: int) -> bool:
    # Cached: the sidebar asks for every listing on each poll. The answer depends
    # on these four strings and on the vintage cutoff, which moves each January
    # (``cutoff`` is only part of the key; ``resolve_etsy_when`` reads the clock).
    dropdown_when = resolve_etsy_when(when, etsy_when_options()) if when else ""
    if who in _ETSY_HANDMADE_WHO:
        return True
    if "digital" in listing_type.lower() or "digital" in what.lower():
        return True
    if etsy_when_is_vintage_or_handmade(dropdown_when, who, what):
        return True
    modern = not when or etsy_when_is_modern(dropdown_when)
    return not (who in _ETSY_COMMERCIAL_WHO and modern)


def _infer_etsy_sleeve_length(listing: dict | None, etsy: dict | None, ebay: dict | None = None) -> str:
    hay = ebay_season_haystack(listing, ebay if isinstance(ebay, dict) else None)
    if isinstance(etsy, dict):
        hay = f"{hay} {text_value(etsy.get('type'))} {text_value(etsy.get('sleeveLength'))}".casefold()
    if re.search(r"\b(?:sleeveless|tank|cami|halter|strapless)\b", hay):
        return "Sleeveless"
    if re.search(r"\b(?:3[\s/]*4|three[\s-]*quarter)\s*sleeve\b", hay):
        return "3/4 sleeve"
    if re.search(r"\b(?:long[\s-]*sleeve|ls)\b", hay) or re.search(
        r"\b(?:sweater|hoodie|coat|parka|cardigan|fleece)\b", hay
    ):
        return "Long sleeve"
    if re.search(r"\bhalf[\s-]*sleeve\b", hay):
        return "Half sleeve"
    return "Short sleeve"


def _etsy_neckline_from_ebay(value: str) -> str:
    folded = value.casefold()
    if "v" in folded and "neck" in folded:
        return "V-neck"
    if "henley" in folded:
        return "Henley"
    return "Crew"


def ensure_etsy_category_optionals(listing: dict) -> bool:
    """Fill Etsy Show-Optional-Fields rows: defaults, inferred sleeve/pattern; the rest stay empty."""
    if not isinstance(listing, dict):
        return False
    raw = listing.get("etsy_specifics")
    if not isinstance(raw, dict):
        return False
    etsy = dict(raw)
    ebay = listing.get("ebay_specifics")
    if not isinstance(ebay, dict):
        ebay = {}
    changed = False

    def set_key(key: str, value: Any) -> None:
        nonlocal etsy, changed
        if ebay_optional_blank(ebay_optional_raw(etsy, key)):
            etsy[key] = value
            nested = etsy.get("category_specifics")
            if isinstance(nested, dict) and key in nested and ebay_optional_blank(nested.get(key)):
                nested = dict(nested)
                nested[key] = value
                etsy["category_specifics"] = nested
            changed = True

    # Prefer eBay apparel specifics when Etsy rows are still empty.
    ebay_map = {
        "closure": text_value(ebay_optional_raw(ebay, "closure")),
        "collarStyle": text_value(ebay_optional_raw(ebay, "collarStyle")),
        "sleeveLength": text_value(ebay_optional_raw(ebay, "sleeveLength")),
        "neckline": text_value(ebay_optional_raw(ebay, "neckline")),
        "pattern": text_value(ebay_optional_raw(ebay, "pattern")),
    }
    if ebay_map["sleeveLength"]:
        folded = ebay_map["sleeveLength"].casefold()
        if "sleeveless" in folded:
            ebay_map["sleeveLength"] = "Sleeveless"
        elif "3/4" in folded or "three" in folded:
            ebay_map["sleeveLength"] = "3/4 sleeve"
        elif "long" in folded:
            ebay_map["sleeveLength"] = "Long sleeve"
        elif "half" in folded:
            ebay_map["sleeveLength"] = "Half sleeve"
        else:
            ebay_map["sleeveLength"] = "Short sleeve"
    if ebay_map["neckline"]:
        ebay_map["neckline"] = _etsy_neckline_from_ebay(ebay_map["neckline"])
    if ebay_map["pattern"]:
        # Etsy fabric pattern chips use sentence case matching dropdown JSON.
        pattern = ebay_map["pattern"]
        for option in (
            "Camouflage", "Check", "Floral", "Geometric", "Plaid", "Polka dot",
            "Solid", "Striped", "Tie dye", "Ombré",
        ):
            if pattern.casefold() == option.casefold():
                ebay_map["pattern"] = option
                break

    for key, default in ETSY_OPTIONAL_ALWAYS_DEFAULTS.items():
        if key == "fabricPattern":
            continue
        source = ebay_map.get(key) if key in {"closure", "neckline", "pattern"} else ""
        if source and key == "pattern":
            options = dropdown_field_options("etsy", "fabricPattern", "pattern")
            hit = canonical_option(source, options) if options else source
            set_key(key, hit or source)
            continue
        if source and key in {"closure", "neckline"}:
            options = dropdown_field_options("etsy", key)
            hit = canonical_option(source, options) if options else source
            set_key(key, hit or source)
            continue
        if ebay_optional_blank(ebay_optional_raw(etsy, key)):
            options = dropdown_field_options(
                "etsy",
                "fabricPattern" if key == "pattern" else key,
                key,
            )
            cues = ETSY_APPAREL_CUES.get("pattern" if key == "pattern" else key)
            hay_early = ebay_season_haystack(listing, ebay)
            value = infer_known_option(hay_early, options or [default], cues=cues, fallback=default) or default
            set_key(key, value)

    if ebay_optional_blank(ebay_optional_raw(etsy, "fabricPattern")):
        pattern = text_value(ebay_optional_raw(etsy, "pattern") or ebay_map.get("pattern") or "")
        if not pattern:
            options = dropdown_field_options("etsy", "fabricPattern", "pattern")
            pattern = infer_known_option(
                ebay_season_haystack(listing, ebay),
                options or ["Solid"],
                cues=ETSY_APPAREL_CUES.get("pattern"),
                fallback="Solid",
            ) or "Solid"
        set_key("fabricPattern", pattern)
    if ebay_optional_blank(ebay_optional_raw(etsy, "pattern")):
        set_key("pattern", text_value(ebay_optional_raw(etsy, "fabricPattern") or "Solid"))

    if ebay_optional_blank(ebay_optional_raw(etsy, "sleeveLength")):
        set_key(
            "sleeveLength",
            ebay_map.get("sleeveLength") or _infer_etsy_sleeve_length(listing, etsy, ebay),
        )

    hay = ebay_season_haystack(listing, ebay)
    if re.search(r"\b(?:streetwear|graphic\s*tee|skate|hip[\s-]*hop)\b", hay):
        if text_value(ebay_optional_raw(etsy, "clothingStyle")).casefold() == "minimalist":
            etsy["clothingStyle"] = "Streetwear"
            changed = True

    # Graphic, Sustainability, Holiday and Occasion get a value only when the
    # item shows one. Otherwise they stay empty: they do not apply.
    if re.search(r"\b(?:graphic|logo|print|slogan|saying|brand\s*logo)\b", hay):
        if ebay_optional_blank(ebay_optional_raw(etsy, "graphic")):
            set_key("graphic", "Brand & logo")
    if ebay_optional_blank(ebay_optional_raw(etsy, "sustainability")):
        for pattern, value in (
            (r"\borganic\b", "Organic cotton"), (r"\bhemp\b", "Hemp"),
            (r"\blinen\b", "Linen"), (r"\brecycled\b", "Recycled polyester"),
        ):
            if re.search(pattern, hay):
                set_key("sustainability", value)
                break
    for key in ("holiday", "occasion"):
        if ebay_optional_blank(ebay_optional_raw(etsy, key)):
            hit = infer_known_option(hay, dropdown_field_options("etsy", key), cues=ETSY_APPAREL_CUES.get(key))
            if hit:
                set_key(key, hit)

    if changed:
        listing["etsy_specifics"] = etsy
    return changed
