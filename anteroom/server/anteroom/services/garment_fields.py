"""Category guards for marketplace fields that only make sense on some garments.

Native-form containment can drop fields a category's form does not offer, but
drafts without a captured form (hosted/copied drafts) still pass through the
deterministic normalizers. This guard keeps top-only fields off bottoms and
answers eBay's required Type from the garment the listing already names.
"""
from __future__ import annotations

import re
from typing import Any

# Garment words that name a bottom. "Shorts" stays plural so "short sleeve"
# never reads as a bottom, matching the category mappers.
_BOTTOMS_RE = re.compile(
    r"\b(?:pants?|trousers?|jeans?|shorts|joggers?|sweat\s*pants?|track\s*pants?|"
    r"chinos?|slacks?|cargos?|corduroys?|leggings?|skirts?|culottes?|capris?|"
    r"skorts?|khakis?|dungarees?|overalls?|bottoms)\b",
    re.I,
)
# Garment words that are not bottoms. "Clothing, Shoes & Accessories" is
# deliberately ignored (no shoes/bags here) so the shared root never decides.
_NON_BOTTOMS_RE = re.compile(
    r"\b(?:t-?shirts?|tees?|tops?|blouses?|shirts?|tunics?|tank\s*tops?|tanks?|"
    r"camis(?:oles?)?|dress(?:es)?|jumpsuits?|rompers?|bodysuits?|sweatshirts?|"
    r"sweaters?|hoodies?|cardigans?|jackets?|coats?|vests?|blazers?|polos?|"
    r"corsets?|bras?|bikinis?|swimsuits?)\b",
    re.I,
)

_TOP_ONLY_KEYS = frozenset({
    "collarstyle",
    "neckline",
    "sleeve",
    "sleevelength",
    "sleevetype",
})

_EBAY_TYPES = {
    "jean": "Jeans",
    "jeans": "Jeans",
    "jegging": "Jeans",
    "jeggings": "Jeans",
    "short": "Shorts",
    "shorts": "Shorts",
    "skirt": "Skirt",
    "skirts": "Skirt",
    "skort": "Skirt",
    "skorts": "Skirt",
    "culotte": "Skirt",
    "culottes": "Skirt",
    "legging": "Leggings",
    "leggings": "Leggings",
}


def _fold(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").casefold())


def is_top_only_field_key(key: Any) -> bool:
    """Neckline, sleeve and collar are top-only fields, under any spelling."""
    folded = _fold(key)
    return folded in _TOP_ONLY_KEYS or folded.startswith("sleevelength")


def _garment_texts(listing: dict) -> list[str]:
    """Category, title and type text in authority order, never the description."""
    texts: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str):
            if value.strip():
                texts.append(value)
        elif isinstance(value, (list, tuple)):
            joined = " > ".join(str(part).strip() for part in value if str(part or "").strip())
            if joined:
                texts.append(joined)

    add(listing.get("category_path"))
    categories = listing.get("marketplace_categories")
    if isinstance(categories, dict):
        for market in ("ebay", "etsy", "poshmark", "mercari", "depop"):
            if market in categories:
                add(categories.get(market))
        for market, value in categories.items():
            if market not in {"ebay", "etsy", "poshmark", "mercari", "depop"}:
                add(value)
    direct = listing.get("direct_category_ids")
    if isinstance(direct, dict):
        for market in ("ebay", "etsy", "poshmark", "mercari", "depop"):
            add(direct.get(f"{market}_path"))
        for key, value in direct.items():
            if key.endswith("_path"):
                add(value)
    objects = listing.get("marketplace_category_objects")
    if isinstance(objects, dict):
        for value in objects.values():
            if isinstance(value, dict):
                add(value.get("path"))
    add(listing.get("title"))
    ebay = listing.get("ebay_specifics")
    if isinstance(ebay, dict):
        add(ebay.get("type"))
        add(ebay.get("Type"))
    add(listing.get("type"))
    return texts


def _garment_verdict(text: str) -> bool | None:
    """True for bottoms, False for another garment, None when no garment word."""
    matches: list[tuple[int, int, bool]] = [
        (match.start(), match.end(), True) for match in _BOTTOMS_RE.finditer(text)
    ]
    matches.extend((match.start(), match.end(), False) for match in _NON_BOTTOMS_RE.finditer(text))
    if not matches:
        return None
    # English puts the garment head noun last: "dress pants" is pants,
    # "t-shirt dress" is a dress.
    return max(matches)[2]


def _last_bottoms_word(text: str) -> str:
    found = [match.group(0).casefold() for match in _BOTTOMS_RE.finditer(text)]
    return re.sub(r"\s+", " ", found[-1]).strip() if found else ""


def is_bottoms_listing(listing: Any) -> bool:
    if not isinstance(listing, dict):
        return False
    for text in _garment_texts(listing):
        verdict = _garment_verdict(text)
        if verdict is not None:
            return verdict
    return False


def bottoms_ebay_type(listing: Any) -> str:
    """The eBay Type for a bottoms listing the pipeline already mapped."""
    if not isinstance(listing, dict):
        return ""
    word = ""
    for text in _garment_texts(listing):
        found = _last_bottoms_word(text)
        if found:
            word = found
    if not word:
        return "Pants"
    return _EBAY_TYPES.get(word, "Pants")


def _blank(value: Any) -> bool:
    if value is None or value is False:
        return True
    if isinstance(value, str):
        return not value.strip() or value.strip().casefold() in {
            "----", "select", "n/a", "na", "none", "does not apply",
        }
    if isinstance(value, (list, tuple)):
        return not value
    return False


def _ebay_form_allows_type(listing: dict) -> bool:
    """When an eBay form is saved, only answer Type if that form has the row."""
    contracts = listing.get("_native_forms")
    if not isinstance(contracts, dict) or "ebay" not in contracts:
        return True
    contract = contracts.get("ebay")
    if not isinstance(contract, dict) or contract.get("unavailable"):
        return False
    fields = contract.get("fields") or []
    if not fields:
        return False
    for row in fields:
        if not isinstance(row, dict):
            continue
        path = str(row.get("path") or row.get("key") or "")
        if _fold(path.rsplit(".", 1)[-1]) == "type" or _fold(row.get("label")) == "type":
            return True
    return False


def drop_top_only_fields(listing: dict) -> bool:
    """Remove neckline/sleeve/collar values from a bottoms listing's marketplace blocks."""
    changed = False
    for key in ("ebay_specifics", "etsy_specifics"):
        block = listing.get(key)
        if not isinstance(block, dict):
            continue
        for field in list(block):
            if is_top_only_field_key(field):
                block.pop(field, None)
                changed = True
        nested = block.get("category_specifics")
        if isinstance(nested, dict):
            for field in list(nested):
                if is_top_only_field_key(field):
                    nested.pop(field, None)
                    changed = True
            if not nested:
                block.pop("category_specifics", None)
                changed = True
    return changed


def apply_category_field_guard(listing: Any) -> bool:
    """Keep top-only fields off bottoms and fill eBay's required Type."""
    if not isinstance(listing, dict) or not is_bottoms_listing(listing):
        return False
    changed = drop_top_only_fields(listing)
    ebay = listing.get("ebay_specifics")
    if isinstance(ebay, dict) and _ebay_form_allows_type(listing):
        type_key = next((key for key in ebay if _fold(key) == "type"), None)
        current = ebay.get(type_key) if type_key else None
        if _blank(current):
            garment_type = bottoms_ebay_type(listing)
            if garment_type:
                if type_key is None:
                    ebay["type"] = garment_type
                else:
                    ebay[type_key] = garment_type
                changed = True
    return changed
