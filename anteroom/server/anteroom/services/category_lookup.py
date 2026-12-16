from __future__ import annotations

import re

# Shorts stays plural: "Short-sleeve" is a sleeve, and reading it as shorts
# sent a short-sleeve tee's search to Pants & Shorts.
_GARMENT_RE = re.compile(
    r"\b(sweatshirts?|hoodies?|sweaters?|t-?shirts?|tees?|polos?|dresses?|"
    r"jeans?|pants?|shorts|skirts?|jackets?|coats?|blouses?|tanks?)\b",
    re.I,
)
_SWEAT_RE = re.compile(r"\bsweatshirts?\b|\bhoodies?\b|\bsweaters?\b", re.I)
# Depop roots its tree at Menswear / Womenswear.
_WOMEN_RE = re.compile(r"\bwomen(?:['’]?s|swear)?\b", re.I)
_MEN_RE = re.compile(r"\bmen(?:['’]?s|swear)?\b", re.I)
# Girls'/boys' items were read as having no gender at all, which threw away
# half the query on every kids' listing.
_GIRLS_RE = re.compile(r"\bgirls?(?:['’]s)?\b", re.I)
_BOYS_RE = re.compile(r"\bboys?(?:['’]s)?\b", re.I)
# The vision pass states what the item is. Nothing else in the analysis comes
# close as a category signal, and it was being dropped.
_ANALYSIS_CATEGORY_RE = re.compile(r"^\s*[-*]?\s*category\s*:\s*(.+)$", re.I | re.M)
# The vision pass states who the item is cut for. Nothing else in the analysis
# carries it reliably: a women's tee often names no department anywhere, and
# the category trees split on department before anything else.
_ANALYSIS_DEPARTMENT_RE = re.compile(r"^\s*[-*]?\s*department\s*:\s*(.+)$", re.I | re.M)
_DEPARTMENT_WORDS = {
    "women": "women", "womens": "women", "woman": "women", "ladies": "women",
    "men": "men", "mens": "men", "man": "men",
    "girls": "girls", "girl": "girls",
    "boys": "boys", "boy": "boys",
    "baby": "baby", "infant": "baby", "toddler": "baby",
}
_KIDS_WORDS = frozenset({"kid", "kids", "child", "children", "youth", "toddler", "baby", "infant"})
# Roots / leaves that "tee" keyword ranking kept confusing with clothing.
_NON_APPAREL_PATH_RE = re.compile(
    r"(^|\s)(business\s*&\s*industrial|toys?\s*&\s*collectibles|electronics|motors|"
    r"home\s*&\s*garden|pet\s*supplies|everything\s*else)\b|"
    r"\b(fastener\s*nuts?|tee\s*nuts?|play\s*teepees?|bottle\s*caps?)\b",
    re.I,
)
_APPAREL_GENERAL_RE = re.compile(
    r"\b(clothing|shoes|accessories|women|men|kids|girls|boys|baby)\b",
    re.I,
)
_STYLE_RE = re.compile(
    r"\b(straight[\s-]?leg|skinny|boot\s?cut|flare|wide[\s-]?leg|boyfriend|relaxed|slim)\b",
    re.I,
)
_TOPS_RE = re.compile(r"\btops?\b", re.I)
_SEARCH_STOPWORDS = frozenset({
    "photo", "photos", "photograph", "photographed", "photography", "analysis", "detailed",
    "images", "image", "background", "visible", "appears", "appear", "seller", "details",
    "json", "condition", "notes", "please", "classify", "product", "type", "across",
    "marketplaces", "additional", "observations", "lighting", "wrinkles", "removed",
    "pair", "flat", "white", "show", "shows", "shown", "item", "based", "about",
})


def _path_leaf(category: str) -> str:
    parts = [part.strip() for part in str(category or "").split(">") if part.strip()]
    return parts[-1] if parts else ""


def is_apparel_general(path: str) -> bool:
    """True when the general breadcrumb is clothing/fashion rather than hardware."""
    text = str(path or "").strip()
    if not text or _NON_APPAREL_PATH_RE.search(text):
        return False
    return bool(_APPAREL_GENERAL_RE.search(text))


def is_non_apparel_path(path: str) -> bool:
    """True for hardware/toys paths that keyword search used to score for \"tee\"."""
    return bool(_NON_APPAREL_PATH_RE.search(str(path or "")))


def _first_garment(*texts: str) -> str:
    found: list[str] = []
    for text in texts:
        for match in _GARMENT_RE.finditer(text or ""):
            found.append(match.group(1))
    if not found:
        return ""
    for item in found:
        if _SWEAT_RE.search(item):
            return item
    return found[0]


def condense_category_search_query(*texts: str, override: str = "") -> str:
    """Short catalog query from free-form analysis — drops photo-analysis noise words."""
    override = str(override or "").strip()
    joined = "\n".join(str(text or "").strip() for text in (*texts, override) if str(text or "").strip())
    leaf = _path_leaf(override)
    stated = analysis_category(joined) if not override else ""
    # What the analysis called the item outranks a garment word in its style
    # notes or measurements.
    garment = _first_garment(override, stated, joined)
    gender = category_department(joined)
    # Sellers often say "women's top" — treat that as tops intent when no sharper garment matched.
    if not garment and gender == "women" and _TOPS_RE.search(joined):
        garment = "tops"
    parts: list[str] = []
    if gender:
        parts.append(gender)
    if garment:
        parts.append(garment)
    elif leaf:
        parts.append(leaf)
    # Poshmark files t-shirts as "Tees" and shares no other word with them.
    if garment and re.fullmatch(r"t-?shirts?", garment, re.I):
        parts.append("tee")
    if garment and re.search(r"jeans?", garment, re.I):
        style = _STYLE_RE.search(joined)
        if style:
            parts.append(re.sub(r"[\s-]+", " ", style.group(1)).strip())
    # The analysis already classified the item; a bare garment word like "Tee"
    # matches Fastener Nuts as readily as it matches a t-shirt.
    if stated:
        seen = {part.casefold() for part in parts}
        for word in re.findall(r"[A-Za-z0-9']+", stated):
            if len(word) > 2 and word.casefold() not in seen and word.casefold() not in _SEARCH_STOPWORDS:
                seen.add(word.casefold())
                parts.append(word)
    if parts:
        return " ".join(parts)
    if override:
        return override
    tokens = [
        token for token in re.findall(r"[a-z0-9']+", joined.casefold())
        if len(token) > 2 and token not in _SEARCH_STOPWORDS
    ]
    return " ".join(tokens[:8]).strip()


def _stated_department(text: str) -> str | None:
    """The department the analysis named outright, if it named one."""
    match = _ANALYSIS_DEPARTMENT_RE.search(text or "")
    if not match:
        return None
    words = re.findall(r"[a-z]+", match.group(1).casefold())
    for word in words:
        if word in _DEPARTMENT_WORDS:
            return _DEPARTMENT_WORDS[word]
    # Marketplaces have no adult unisex branch, and the seller's rule is that
    # unisex takes Men. Unisex kids' clothing is not menswear.
    if "unisex" in words and not _KIDS_WORDS.intersection(words):
        return "men"
    return None


def category_department(text: str) -> str | None:
    """Return an explicitly stated or otherwise unambiguous department."""
    text = text or ""
    # An explicit department beats inferring one from stray words: "men" shows
    # up inside plenty of listings that are not menswear.
    stated = _stated_department(text)
    if stated:
        return stated
    has_women = bool(_WOMEN_RE.search(text))
    has_men = bool(_MEN_RE.search(text))
    if has_men and not has_women:
        return "men"
    if has_women and not has_men:
        return "women"
    if has_women and has_men:
        return None
    # Only consider kids when neither adult department was named, so "women's"
    # beside a girls' size still reads as womenswear.
    has_girls = bool(_GIRLS_RE.search(text))
    has_boys = bool(_BOYS_RE.search(text))
    if has_girls and not has_boys:
        return "girls"
    if has_boys and not has_girls:
        return "boys"
    return None


def analysis_category(text: str) -> str:
    """What the photo analysis called the item, e.g. "Girls' Graphic T-Shirt"."""
    match = _ANALYSIS_CATEGORY_RE.search(text or "")
    if not match:
        return ""
    value = re.sub(r"\s+", " ", match.group(1)).strip()
    # Strip a trailing parenthetical source note the analysis sometimes adds.
    value = re.sub(r"\s*\((?:source|from)[^)]*\)\s*$", "", value, flags=re.I).strip()
    return value if len(value) <= 60 else ""
