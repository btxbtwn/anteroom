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
# never reads as a bottom, matching the category mappers. Color/material/cut
# words (cargo, khaki, corduroy, capri) are not garment nouns on their own.
_BOTTOMS_RE = re.compile(
    r"\b(?:pants?|trousers?|jeans?|jeggings?|shorts|joggers?|sweat\s*pants?|track\s*pants?|"
    r"chinos?|slacks?|leggings?|skirts?|culottes?|skorts?|dungarees?|overalls|"
    r"bottoms)\b",
    re.I,
)
# Garment words that are not bottoms. "Clothing, Shoes & Accessories" is
# deliberately ignored (no shoes/bags here) so the shared root never decides.
_NON_BOTTOMS_RE = re.compile(
    r"\b(?:t-?shirts?|tees?|tops?|blouses?|shirts?|tunics?|tank\s*tops?|tanks?|"
    r"camis(?:oles?)?|dress(?:es)?|jumpsuits?|rompers?|bodysuits?|sweatshirts?|"
    r"sweaters?|hoodies?|cardigans?|jackets?|coats?|vests?|blazers?|polos?|"
    r"corsets?|bras?|bikinis?|swimsuits?|suits?|robes?)\b",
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


def _category_texts(listing: dict) -> list[str]:
    """Category paths in authority order, never the description."""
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
    return texts


def _fallback_texts(listing: dict) -> list[str]:
    """Title and type text when the category names no garment, never the description."""
    texts: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value.strip():
            texts.append(value)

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


def _category_text_verdict(text: str) -> bool | None:
    """Read a category path from its leaf upward, refusing compound leaf names."""
    segments = list(reversed([part.strip() for part in str(text or "").split(">") if part.strip()]))
    for index, segment in enumerate(segments):
        bottoms = list(_BOTTOMS_RE.finditer(segment))
        other = list(_NON_BOTTOMS_RE.finditer(segment))
        if bottoms and other:
            # "Tops & Bottoms", "Pants Suits" and "Pants & Jumpsuits" name two
            # garment families; not enough to treat the listing as bottoms.
            if index == 0:
                return False
            continue
        if bottoms:
            return True
        if other:
            return False
    return None


def _category_bottom_tokens(text: str) -> list[str]:
    """The decisive category segment's bottom words, in order, or empty."""
    segments = list(reversed([part.strip() for part in str(text or "").split(">") if part.strip()]))
    for index, segment in enumerate(segments):
        bottoms = [match.group(0).casefold() for match in _BOTTOMS_RE.finditer(segment)]
        other = list(_NON_BOTTOMS_RE.finditer(segment))
        if bottoms and other:
            if index == 0:
                return []
            continue
        if bottoms:
            return bottoms
        if other:
            return []
    return []


def _last_bottoms_word(text: str) -> str:
    found = [match.group(0).casefold() for match in _BOTTOMS_RE.finditer(text)]
    return re.sub(r"\s+", " ", found[-1]).strip() if found else ""


def is_bottoms_listing(listing: Any) -> bool:
    if not isinstance(listing, dict):
        return False
    for text in _category_texts(listing):
        verdict = _category_text_verdict(text)
        if verdict is not None:
            return verdict
    for text in _fallback_texts(listing):
        verdict = _garment_verdict(text)
        if verdict is not None:
            return verdict
    return False


def _type_for_word(word: str) -> str:
    return _EBAY_TYPES.get(word, "Pants")


def bottoms_ebay_type(listing: Any) -> str:
    """The eBay Type for a bottoms listing the pipeline already mapped."""
    if not isinstance(listing, dict):
        return ""
    for text in _category_texts(listing):
        tokens = _category_bottom_tokens(text)
        if tokens:
            return _type_for_word(tokens[-1])
    word = ""
    for text in _fallback_texts(listing):
        if _garment_verdict(text) is not True:
            continue
        found = _last_bottoms_word(text)
        if found:
            word = found
    if not word:
        return "Pants"
    return _type_for_word(word)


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


_UNSET = object()


def _ebay_type_row(listing: dict) -> Any:
    """The saved eBay Type row, None when a form forbids it, _UNSET with no form."""
    contracts = listing.get("_native_forms")
    if not isinstance(contracts, dict) or "ebay" not in contracts:
        return _UNSET
    contract = contracts.get("ebay")
    if not isinstance(contract, dict) or contract.get("unavailable"):
        return None
    fields = contract.get("fields") or []
    if not fields:
        return None
    for row in fields:
        if not isinstance(row, dict):
            continue
        path = str(row.get("path") or row.get("key") or "")
        if _fold(path.rsplit(".", 1)[-1]) == "type" or _fold(row.get("label")) == "type":
            return row
    return None


def _allowed_ebay_type(row: dict, value: str) -> str | None:
    """The form's spelling of an allowed Type value, or None when it is not offered."""
    options = [str(item) for item in row.get("options") or [] if str(item or "").strip()]
    raw_option_values = row.get("option_values")
    option_values: dict[str, object] = raw_option_values if isinstance(raw_option_values, dict) else {}
    values = [str(item) for item in option_values.values() if str(item or "").strip()]
    labels = list(dict.fromkeys([*options, *[str(key) for key in option_values]]))
    if not labels and not values:
        return value
    wanted = value.casefold()
    for label in labels:
        if label.casefold() == wanted or str(option_values.get(label, "")).casefold() == wanted:
            return label
    for label, stored in option_values.items():
        if str(stored).casefold() == wanted:
            return str(label)
    return None


def _ebay_has_type_value(ebay: dict) -> bool:
    nested = ebay.get("category_specifics")
    for block in (ebay, nested if isinstance(nested, dict) else {}):
        for key, value in block.items():
            if _fold(key) == "type" and not _blank(value):
                return True
    return False


def _listing_locks(listing: dict) -> set[str]:
    raw = listing.get("seller_fields") if isinstance(listing, dict) else None
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {str(path).strip() for path in raw if str(path or "").strip()}


def _locked(locked: Any, listing: dict) -> set[str]:
    given = {str(path).strip() for path in (locked or ()) if str(path or "").strip()}
    return given | _listing_locks(listing)


def _field_is_locked(locked: set[str], block_key: str, field: str) -> bool:
    target = _fold(field)
    for path in locked:
        if not path.startswith(f"{block_key}."):
            continue
        if _fold(path.rsplit(".", 1)[-1]) == target:
            return True
    return False


def drop_top_only_fields(listing: dict, *, locked: Any = None) -> bool:
    """Remove neckline/sleeve/collar values from a bottoms listing's marketplace blocks."""
    locks = _locked(locked, listing)
    changed = False
    for key in ("ebay_specifics", "etsy_specifics"):
        block = listing.get(key)
        if not isinstance(block, dict):
            continue
        for field in list(block):
            if is_top_only_field_key(field) and not _field_is_locked(locks, key, field):
                block.pop(field, None)
                changed = True
        nested = block.get("category_specifics")
        if isinstance(nested, dict):
            for field in list(nested):
                if is_top_only_field_key(field) and not _field_is_locked(locks, key, field):
                    nested.pop(field, None)
                    changed = True
            if not nested:
                block.pop("category_specifics", None)
                changed = True
    return changed


def apply_category_field_guard(listing: Any, *, locked: Any = None) -> bool:
    """Keep top-only fields off bottoms and fill eBay's required Type."""
    if not isinstance(listing, dict) or not is_bottoms_listing(listing):
        return False
    locks = _locked(locked, listing)
    changed = drop_top_only_fields(listing, locked=locks)
    ebay = listing.get("ebay_specifics")
    if isinstance(ebay, dict) and not _ebay_has_type_value(ebay) and not _field_is_locked(
        locks, "ebay_specifics", "type",
    ):
        row = _ebay_type_row(listing)
        if row is not _UNSET:
            if not isinstance(row, dict):
                return changed
            garment_type = _allowed_ebay_type(row, bottoms_ebay_type(listing))
        else:
            garment_type = bottoms_ebay_type(listing)
        if garment_type:
            target = next((key for key in ebay if _fold(key) == "type"), None)
            if target is None and isinstance(row, dict):
                path = str(row.get("path") or row.get("key") or "")
                if path.startswith("ebay_specifics."):
                    leaf = path.removeprefix("ebay_specifics.")
                    if leaf and "." not in leaf:
                        target = leaf
            ebay[target or "type"] = garment_type
            changed = True
    return changed
