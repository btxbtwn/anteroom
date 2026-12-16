"""Name a garment's brand from the FTC RN# on its care tag when no brand label is present.

US apparel tags carry the maker's FTC Registered Identification Number
("RN# 98516"). When the neck label is gone, that number is often the only
evidence of the brand. The lookup reads a bundled table
(``skills/list-this/references/ftc-rn-brands.json``): it never reaches the
network, so it behaves the same in the sandbox, in tests and on the Mac.

It names a brand only when the RN maps to exactly one consumer brand. An RN
shared by several brands, one held by an importer or private-label maker, or
one the table does not know leaves the brand as the photo reading had it.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

from anteroom.config import skills_dir

# "RN# 98516", "RN 98516", "R.N. 98516", "RN No. 98516", "RN:98516". RNs are
# at most six digits; a word boundary keeps "BRN 123" or "CARN" out.
_RN_RE = re.compile(r"(?<![A-Za-z0-9])R\.?\s?N\.?\s*(?:#|No\.?|:)?\s*(\d{4,6})(?!\d)", re.I)
_BARE_RN_RE = re.compile(r"^\s*(\d{4,6})\s*$")
# What a photo reading writes when it found no brand.
_NO_BRAND = {"", "unbranded", "no brand", "none", "unknown", "unreadable", "not visible", "n/a", "na"}


@lru_cache(maxsize=1)
def rn_table() -> dict[str, dict[str, Any]]:
    path = skills_dir() / "list-this" / "references" / "ftc-rn-brands.json"
    table = json.loads(path.read_text(encoding="utf-8")).get("rn") or {}
    return {str(int(rn)): entry for rn, entry in table.items() if isinstance(entry, dict)}


def extract_rn_numbers(text: str) -> list[str]:
    """Every RN# in tag text, without leading zeros, in order and once each.

    A value that is only a number is an RN too: the reading's ``rn_number``
    field may hold the digits alone.
    """
    text = str(text or "")
    bare = _BARE_RN_RE.match(text)
    found = [bare.group(1)] if bare else _RN_RE.findall(text)
    numbers: list[str] = []
    for raw in found:
        number = str(int(raw))
        if number not in numbers:
            numbers.append(number)
    return numbers


def lookup_rn(rn: str) -> str | None:
    """The one consumer brand an RN names, or None when unknown or shared."""
    numbers = extract_rn_numbers(rn)
    if len(numbers) != 1:
        return None
    entry = rn_table().get(numbers[0])
    brands = [str(brand).strip() for brand in (entry or {}).get("brands") or [] if str(brand).strip()]
    return brands[0] if len(brands) == 1 else None


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def apply_rn_brand(evidence: dict) -> bool:
    """Fill a missing brand from the care tag's RN#; True when it did.

    A brand label or a brand the reading already named always wins. Every RN
    on the tags must name the same single brand.
    """
    brand = evidence.get("brand")
    current = _text(brand.get("value") if isinstance(brand, dict) else brand)
    raw_tags = evidence.get("tag_text")
    tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
    if current.casefold() not in _NO_BRAND or _text(tags.get("brand_label")):
        return False
    numbers: list[str] = []
    for key in ("rn_number", "care_tag"):
        for number in extract_rn_numbers(_text(tags.get(key))):
            if number not in numbers:
                numbers.append(number)
    if not numbers:
        return False
    brands = {lookup_rn(number) for number in numbers}
    if len(brands) != 1 or None in brands:
        return False
    name = brands.pop()
    assert name is not None
    rn = numbers[0]
    registrant = _text(rn_table()[rn].get("registrant")) or name
    evidence["brand"] = {
        "value": name,
        "source": "RN lookup",
        "evidence": (f"no brand label visible; the care tag shows RN# {rn}, "
                     f"which the FTC registers to {registrant}"),
    }
    # The brand is no longer uncertain: the listing writer must not read the
    # old "no brand label" note as a reason to leave it Unbranded.
    evidence["uncertainties"] = [
        item for item in evidence.get("uncertainties") or []
        if not (isinstance(item, dict) and _text(item.get("field")).casefold() == "brand")
    ]
    return True
