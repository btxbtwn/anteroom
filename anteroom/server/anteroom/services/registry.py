from __future__ import annotations

import re

from sqlalchemy.orm import Session

from anteroom.models.mercari_shipping import DEFAULT_SHIPPING_LABEL
from anteroom.models.registry import FieldRegistry
from anteroom.repositories.queries import RegistryRepo, _normalize_label
from anteroom.services.garment_categories import (
    FAMILY_OF_GARMENT,
    family_kind,
    garment_leaf,
)


CANONICAL_DEFAULTS: dict[str, dict[str, str]] = {
    "mercari": {
        "shipping label": DEFAULT_SHIPPING_LABEL,
        # Mercari has no "Other" brand — an unlisted brand is the No Brand checkbox.
        "brand": "No Brand/Not sure",
    },
    "poshmark": {
        "original price": "0",
    },
    "depop": {
        "brand": "Other",
    },
}

LEARNED_MARKETPLACES = ("ebay", "etsy", "poshmark", "mercari", "depop")

# Caps how many live dropdown options are spelled out per field in the prompt.
MAX_PROMPT_OPTIONS = 80

# Form labels that are seller/account UI, not item attributes.
SELLER_SETTING_LABELS = frozenset({
    "allow best offer",
    "auto-accept",
    "auto accept",
    "minimum offer",
    "minimum price",
    "primary store category",
    "secondary store category",
    "personalization instructions",
    "exclude sku from listing",
    "no brand/not sure",
    "worldwide shipping",
    "custom property",
    "other info",
    "size grouping",
    "accept returns",
    "return within",
    "return refund method",
    "return paid by",
    "return payed by",
    "returns",
    "starting price",
    "payment method",
    "smart pricing",
    "smart offers",
    "floor price",
    "set a floor price",
    "inventory location",
    "item location",
    "shipping location",
})

# Only Depop (parcel size) and Mercari (shipping label) price shipping per item.
# Every other form reads shipping from the seller's saved marketplace settings.
ITEM_SHIPPING_MARKETPLACES = frozenset({"depop", "mercari"})

# Return/payment/handling terms are fixed in marketplace settings on every form.
_POLICY_LABEL_RE = re.compile(
    r"\b(polic(?:y|ies)|returns?|refunds?|handling time|processing (?:time|profile)|"
    r"payment method|ready to ship)\b"
)
# Package weight and dimensions are item data wherever they appear — never matched here.
_SHIPPING_LABEL_RE = re.compile(
    r"\b(shipping|shipment|ship to|shipped|delivery|parcel|postage|carrier|"
    r"package (?:type|size)|who pays)\b"
)

# Already stored on the listing root (or a general field). Do not copy into *_specifics.
ROOT_FIELD_LABELS = frozenset({
    "title",
    "description",
    "price",
    "listing price",
    "quantity",
    "sku",
    "brand",
    "condition",
    "size",
    "size type",
    "primary color",
    "secondary color",
    "color",
    "tags",
    "notes",
    "category",
    "cost of goods",
    "weight (lbs)",
    "weight (oz)",
    "length",
    "width",
    "height",
    "labels",
    "zip code",
    "zipcode",
})

LABEL_TO_JSON_KEY = {
    "size type": "sizeType",
    "sleeve length": "sleeveLength",
    "sleeve type": "sleeveType",
    "country of origin": "countryOfOrigin",
    "fabric type": "fabricType",
    "fabric weight": "fabricWeight",
    "garment care": "garmentCare",
    "unit quantity": "unitQuantity",
    "unit type": "unitType",
    "character family": "characterFamily",
    "performance activity": "performanceActivity",
    "year manufactured": "yearManufactured",
    "collar style": "collarStyle",
    "strap type": "strapType",
    "clothing style": "clothingStyle",
    "fabric pattern": "fabricPattern",
    "who made": "who_made",
    "what is it": "what_is",
    "when made": "when_made",
    "original price": "originalPrice",
    "shipping label": "shippingLabel",
    "style tags": "styleTags",
}


WOMEN_TOPS_PATH = "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops"
MEN_TSHIRT_PATH = "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts"
MEN_SHIRTS_PATH = "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts"
POSHMARK_MEN_SHORT_TEE = "Men > Shirts > Tees - Short Sleeve"
POSHMARK_MEN_LONG_TEE = "Men > Shirts > Tees - Long Sleeve"
POSHMARK_WOMEN_SHORT_TEE = "Women > Tops > Tees - Short Sleeve"
POSHMARK_WOMEN_LONG_TEE = "Women > Tops > Tees - Long Sleeve"
POSHMARK_WOMEN_BLOUSE = "Women > Tops > Blouses"
MERCARI_WOMEN_BLOUSE = "Women > Tops & blouses > Blouse"
MERCARI_WOMEN_TEE = "Women > Tops & blouses > T-shirts"
DEPOP_WOMEN_TEE = "Women > Tops > T-shirts"
DEPOP_WOMEN_BLOUSE = "Women > Tops > Blouses"
DEPOP_WOMEN_SHIRT = "Women > Tops > Shirts"
ETSY_WOMEN_TEE = "Clothing > Women's Clothing > Tops & Tees > T-shirts"
ETSY_WOMEN_BLOUSE = "Clothing > Women's Clothing > Tops & Tees > Blouses"

# Canonical leaves to seed when the seller/photo intent is a broad women's top.
WOMEN_TOPS_SEEDS: dict[str, list[str]] = {
    "general": [WOMEN_TOPS_PATH],
    "ebay": [WOMEN_TOPS_PATH],
    "poshmark": [POSHMARK_WOMEN_SHORT_TEE, POSHMARK_WOMEN_BLOUSE, POSHMARK_WOMEN_LONG_TEE],
    "mercari": [MERCARI_WOMEN_TEE, MERCARI_WOMEN_BLOUSE],
    "depop": [DEPOP_WOMEN_TEE, DEPOP_WOMEN_BLOUSE, DEPOP_WOMEN_SHIRT],
    "etsy": [ETSY_WOMEN_TEE, ETSY_WOMEN_BLOUSE],
}

CATEGORY_NORMALIZATIONS: dict[str, dict[str, str]] = {
    "general": {
        "women's shirts & blouses": WOMEN_TOPS_PATH,
        "women's t-shirts": WOMEN_TOPS_PATH,
        "women's tops": WOMEN_TOPS_PATH,
        "women > clothing > tops": WOMEN_TOPS_PATH,
        "women > clothing > tops > t-shirts": WOMEN_TOPS_PATH,
        "women > women's clothing > tops": WOMEN_TOPS_PATH,
        "clothing > women's clothing > tops": WOMEN_TOPS_PATH,
        "clothing > women's clothing > t-shirts": WOMEN_TOPS_PATH,
        "clothing > women's clothing > shirts & blouses": WOMEN_TOPS_PATH,
        "men's t-shirts": MEN_TSHIRT_PATH,
        "men's shirts": MEN_SHIRTS_PATH,
        "men > clothing > tops > t-shirts": MEN_TSHIRT_PATH,
        "clothing > men's clothing > shirts > t-shirts": MEN_TSHIRT_PATH,
    },
}

_TOP_ITEM_RE = re.compile(r"\bt-?shirts?\b|\btees?\b|\btops?\b|\bshirts?\b|\bblouses?\b", re.I)
_TEE_ITEM_RE = re.compile(r"\bt-?shirts?\b|\btees?\b", re.I)
_NON_TOP_RE = re.compile(
    # "dresses?" would read as "dresse" plus an optional s and miss the singular.
    r"\bdress(?:es)?\b|\bpants?\b|\bjeans?\b|\bskirts?\b|\bshorts?\b|\bjackets?\b|"
    r"\bcoats?\b|\bsweatshirts?\b|\bsweaters?\b|\bhoodies?\b|\bshoes?\b|\bbags?\b",
    re.I,
)
_WOMEN_RE = re.compile(r"\bwomen(?:['’]s)?\b", re.I)
_MEN_RE = re.compile(r"\bmen(?:['’]s)?\b", re.I)
_UNISEX_RE = re.compile(r"\bunisex\b", re.I)
_GENDER_PATH_RE = re.compile(r"(?:department|category_path|categorypath)$", re.I)


def _category_key(category: str) -> str:
    return " > ".join(part.strip().lower() for part in category.split(">") if part.strip())


def _path_leaf(category: str) -> str:
    parts = [part.strip() for part in category.split(">") if part.strip()]
    return parts[-1] if parts else ""


def _listing_text(listing: dict | None) -> str:
    listing = listing or {}
    specifics = listing.get("ebay_specifics") if isinstance(listing.get("ebay_specifics"), dict) else {}
    return " ".join(
        str(part)
        for part in (
            listing.get("department"),
            specifics.get("department") if isinstance(specifics, dict) else "",
            specifics.get("type") if isinstance(specifics, dict) else "",
            listing.get("type"),
            listing.get("title"),
        )
        if part
    )


def _gender_from_text(text: str) -> str | None:
    has_women = bool(_WOMEN_RE.search(text or ""))
    has_men = bool(_MEN_RE.search(text or ""))
    if has_men and not has_women:
        return "men"
    if has_women and not has_men:
        return "women"
    return None


def _listing_gender(listing: dict | None, extra: str = "") -> str | None:
    """Prefer explicit department over leftover Women/Men words in an old category path."""
    listing = listing or {}
    specifics = listing.get("ebay_specifics") if isinstance(listing.get("ebay_specifics"), dict) else {}
    for value in (
        listing.get("department"),
        specifics.get("department") if isinstance(specifics, dict) else None,
    ):
        gender = _gender_from_text(str(value or ""))
        if gender:
            return gender
    return _gender_from_text(f"{extra} {listing.get('title') or ''}")


def _gender_from_patch(operations: list[dict] | None) -> str | None:
    if not operations:
        return None
    found = None
    for op in operations:
        if not isinstance(op, dict) or op.get("op") not in {"replace", "add"}:
            continue
        path = str(op.get("path") or "").rstrip("/")
        if not _GENDER_PATH_RE.search(path):
            continue
        gender = _gender_from_text(str(op.get("value") or ""))
        if gender:
            found = gender
    return found


def _apply_department(listing: dict, gender: str) -> None:
    label = "Men" if gender == "men" else "Women"
    listing["department"] = label
    ebay = listing.get("ebay_specifics")
    if isinstance(ebay, dict) and str(ebay.get("department") or "").strip():
        from anteroom.services.seller_overrides import field_locked

        if not field_locked(listing, "ebay", "department"):
            ebay["department"] = label


def align_listing_gender(listing: dict, operations: list[dict] | None = None) -> dict:
    """Keep department and Vendoo category on the same gender after a chat revision."""
    if not isinstance(listing, dict):
        return listing
    gender = _gender_from_patch(operations) or _listing_gender(
        listing, str(listing.get("category_path") or ""),
    )
    if gender in {"men", "women"}:
        _apply_department(listing, gender)
    mapped = map_vendoo_category_path(str(listing.get("category_path") or ""), listing)
    if mapped:
        listing["category_path"] = mapped
    return listing


def map_vendoo_category_path(category: str, listing: dict | None = None) -> str:
    """Map marketplace or abbreviated paths onto a selectable Vendoo General leaf."""
    raw = (category or "").strip()
    if not raw and isinstance(listing, dict):
        raw = str(listing.get("category_path") or "").strip()
    if not raw:
        return raw

    # A path with no ">" is not a leaf yet. "Shoes" in the root
    # "Clothing, Shoes & AccessoriesMen's ClothingShirtsT-Shirts" must not
    # count as a shoes item, or a men's tee never gets its " > " separators.
    if ">" in raw and _NON_TOP_RE.search(_path_leaf(raw)):
        return raw

    norms = CATEGORY_NORMALIZATIONS.get("general", {})
    alias = norms.get(raw.lower()) or norms.get(_category_key(raw))
    haystack = f"{raw} {_listing_text(listing)}"
    gender = _listing_gender(listing, raw)
    if gender is None and _UNISEX_RE.search(haystack):
        # Vendoo's General tree has no adult unisex clothing — only Unisex
        # Kids — so "Unisex Adult Clothing > Tops > T-Shirts" is not a leaf
        # anything can resolve, and the whole listing stalls on it. Unisex
        # takes the men's branch here for the same reason it does on the
        # marketplaces: it has to take one.
        gender = "men"
    is_top = bool(_TOP_ITEM_RE.search(haystack))
    if gender == "women" and is_top:
        return WOMEN_TOPS_PATH
    if gender == "men" and _TEE_ITEM_RE.search(haystack):
        return MEN_TSHIRT_PATH
    if alias:
        return alias
    return raw


_TEE_RE = re.compile(r"\bt-?shirts?\b|\btees?\b|graphic tee", re.I)
_LONG_SLEEVE_RE = re.compile(r"long\s*sleeve", re.I)
_SHORT_SLEEVE_RE = re.compile(r"short\s*sleeve", re.I)
_BLOUSE_RE = re.compile(r"\bblouses?\b", re.I)
_BUTTON_UP_RE = re.compile(r"button[\s-]*(up|front|down)", re.I)
_POSHMARK_ROOT_RE = re.compile(r"^(men|women|kids|pets|home|electronics)\s*>", re.I)
_TUNIC_STYLE_RE = re.compile(r"\btunic\b", re.I)
_ETSY_ROOT_RE = re.compile(r"^clothing\s*>", re.I)
_MERCARI_ROOT_RE = re.compile(r"^(women|men|kids|unisex)\s*>", re.I)
_DEPOP_ROOT_RE = re.compile(r"^(women|men|kids)\s*>", re.I)
# Every garment word these mappers can read, top or not. The last one a title
# names is the garment itself. Shorts stays plural: "Short Sleeve" is a sleeve.
_GARMENT_HEAD_RE = re.compile(
    r"\b(?:t-?shirts?|tees?|tops?|blouses?|shirts?|tunics?|tanks?|dress(?:es)?|"
    r"pants?|jeans?|skirts?|shorts|leggings?|jumpsuits?|rompers?|"
    r"jackets?|coats?|vests?|blazers?|"
    r"sweatshirts?|sweaters?|hoodies?|shoes?|bags?)\b",
    re.I,
)
# The kind of top a listing names, most specific cue first. "Blouse" beats a
# button-up cue: a listing that says blouse is one, whatever its placket.
_TOP_KIND_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bodysuit", re.compile(r"\bbodysuits?\b", re.I)),
    ("corset", re.compile(r"\bcorsets?\b|\bbustiers?\b", re.I)),
    ("hoodie", re.compile(r"\bhoodies?\b|\bhooded\b", re.I)),
    ("sweatshirt", re.compile(r"\bsweat\s*shirts?\b|\bcrewneck\s+sweatshirts?\b", re.I)),
    ("cardigan", re.compile(r"\bcardigans?\b", re.I)),
    ("sweater_turtleneck", re.compile(r"\bturtleneck\s+sweaters?\b|\bcowl\s*neck\b", re.I)),
    ("sweater_v_neck", re.compile(r"\bv[\s-]*neck\s+sweaters?\b", re.I)),
    ("sweater_crewneck", re.compile(r"\bcrew(?:\s*neck)?\s+sweaters?\b|\bscoop\s*neck\s+sweaters?\b", re.I)),
    ("sweater", re.compile(r"\bsweaters?\b|\bpullovers?\b|\bjumpers?\b", re.I)),
    ("tunic", _TUNIC_STYLE_RE),
    ("halter", re.compile(r"\bhalters?\b", re.I)),
    ("tube", re.compile(r"\btube\s*tops?\b", re.I)),
    # "Cropped" alone is a hem length (cropped jacket/jeans), not a crop top.
    ("crop", re.compile(r"\bcrop(?:ped)?\s*tops?\b|\bcrops?\b", re.I)),
    ("cami", re.compile(r"\bcamis(?:oles?)?\b", re.I)),
    ("tank", re.compile(r"\btanks?\b|\bsleeveless\b", re.I)),
    ("muscle", re.compile(r"\bmuscle\s*(?:tees?|shirts?|tanks?)\b", re.I)),
    ("polo", re.compile(r"\bpolos?\b", re.I)),
    ("turtleneck", re.compile(r"\bturtlenecks?\b|\bmock\s*necks?\b", re.I)),
    # Matched by ``_names_jersey_garment``, not this pattern: "jersey" is also
    # the knit a t-shirt is made of.
    ("jersey", re.compile(r"\bjerseys?\b", re.I)),
    ("blouse", _BLOUSE_RE),
    ("button_up", _BUTTON_UP_RE),
    ("tee", _TEE_RE),
)
# Sleeves rule these out: "Short Sleeve Tank" is the mapper reading a leaf it
# was handed, not the seller describing a tank.
_SLEEVED_KINDS = frozenset({"tank", "cami", "halter", "tube"})
# "Jersey" is a knit before it is a sports shirt. These are the fabric mentions;
# a football/basketball jersey still names the garment.
_JERSEY_FABRIC_RE = re.compile(
    r"\bnew\s+jersey\b"
    r"|"
    r"\b(?:material|fabric(?:\s*type)?)\s*:?\s*(?:[a-z]+\s+){0,3}jerseys?\b"
    r"|"
    r"\b(?:cotton|silk|rayon|polyester|poly|stretch|ribbed|rib|knit|knitted|wool|"
    r"modal|viscose|bamboo|tissue|ponte|interlock|slub|lightweight|heavyweight|"
    r"fine|double|single|french|lycra|spandex|soft|combed)\s+jerseys?\b"
    r"|"
    r"\bjerseys?\s+(?:knit|knits|fabric|material|cotton|blend|tee|tees|t-?shirts?|"
    r"tops?|dresses?|tanks?|skirts?)\b",
    re.I,
)
_SPORTS_JERSEY_RE = re.compile(
    r"\b(?:footballs?|basketballs?|soccers?|hockey|baseballs?|softballs?|sports?|"
    r"teams?|athletics?|replicas?|nba|nfl|mlb|nhl|ncaa|varsity|cheer)\s+jerseys?\b",
    re.I,
)
# A more specific garment in the same text means the leftover "jersey" is cloth.
_JERSEY_OTHER_GARMENT_RE = re.compile(
    r"\b(?:t-?shirts?|tees?|blouses?|tanks?|camisoles?|camis?|hoodies?|"
    r"sweatshirts?|sweaters?|dresses?|skirts?|jeans?|pants?)\b",
    re.I,
)


def _names_jersey_garment(haystack: str) -> bool:
    """True when the listing is a sports jersey, not a jersey-knit tee."""
    text = haystack or ""
    if not re.search(r"\bjerseys?\b", text, re.I):
        return False
    if _SPORTS_JERSEY_RE.search(text):
        return True
    stripped = _JERSEY_FABRIC_RE.sub(" ", text)
    if not re.search(r"\bjerseys?\b", stripped, re.I):
        return False
    if _JERSEY_OTHER_GARMENT_RE.search(stripped):
        return False
    return True


def _top_kind(haystack: str) -> str | None:
    """Which kind of top the listing names, if it names one at all."""
    sleeved = bool(_SHORT_SLEEVE_RE.search(haystack) or _LONG_SLEEVE_RE.search(haystack))
    for kind, pattern in _TOP_KIND_RULES:
        if kind == "jersey":
            if not _names_jersey_garment(haystack):
                continue
        elif not pattern.search(haystack):
            continue
        if kind in _SLEEVED_KINDS and sleeved:
            continue
        return kind
    return None


def _garment_family(listing: dict) -> str:
    """Which family of garment the listing names — the head noun decides.

    "T-shirt dress" is a dress, "dress shirt" is a shirt: English puts the head
    noun last, so the last garment word a title names is the garment.
    """
    named = _GARMENT_HEAD_RE.findall(_listing_text(listing))
    if not named:
        return ""
    head = named[-1].casefold().replace("-", "").replace(" ", "")
    return FAMILY_OF_GARMENT.get(head, "top")


def _department(listing: dict, raw: str, garment: str) -> str:
    """Which branch of a marketplace tree this listing belongs in.

    Empty when nothing says — then Vendoo's own mapping stands.
    """
    gender = _listing_gender(listing, raw)
    if gender in {"women", "men"}:
        return gender
    context = f"{raw} {garment}"
    if _WOMEN_RE.search(context):
        return "women"
    if _MEN_RE.search(context):
        return "men"
    # eBay and Vendoo's General tree have a Unisex branch; no marketplace does
    # — Poshmark, Mercari, Depop and Etsy are Women/Men/Kids only. A unisex
    # item has to pick a side, and the seller's rule is Men.
    return "men" if _UNISEX_RE.search(f"{context} {_listing_text(listing)}") else ""


def _garment_leaf_and_cue(marketplace: str, listing: dict, raw: str) -> tuple[str, bool]:
    """``(leaf, the listing named that kind itself)`` for this marketplace.

    The leaf is empty when the listing names nothing, or when the marketplace
    has no leaf for what it names — then Vendoo's own mapping stands. The flag
    is False for a family leaf reached without a cue ("Dresses" for a dress
    whose cut nobody named), which is worth mapping from a General breadcrumb
    but never worth overruling Vendoo's own answer with.
    """
    garment = f"{_listing_garment_haystack(listing)} {_listing_style(listing)}"
    department = _department(listing, raw, garment)
    if not department:
        return "", False
    family = _garment_family(listing)
    if family and family != "top":
        kind = family_kind(family, garment)
        return garment_leaf(marketplace, department, kind or family), bool(kind)
    kind = _top_kind(garment)
    if not kind:
        return "", False
    if kind == "tee" and _LONG_SLEEVE_RE.search(garment):
        long_tee = garment_leaf(marketplace, department, "long_tee")
        if long_tee:
            return long_tee, True
    return garment_leaf(marketplace, department, kind), True


def _garment_leaf_for(marketplace: str, listing: dict, raw: str) -> str:
    return _garment_leaf_and_cue(marketplace, listing, raw)[0]


# Words in a leaf label that say nothing about the garment.
_LEAF_NOISE = frozenset({"and", "the", "other", "shirts", "shirt", "tops", "top"})


def _leaf_named_by_listing(leaf: str, listing: dict) -> bool:
    """True when the listing says everything this leaf label claims."""
    garment = f"{_listing_garment_haystack(listing)} {_listing_style(listing)}"
    # "Jerseys" is named by a sports jersey. Cotton jersey, the knit, is not.
    if re.fullmatch(r"jerseys?", leaf.casefold().strip()):
        return _names_jersey_garment(garment)
    words = {
        word for word in re.findall(r"[a-z]+", leaf.casefold())
        if len(word) > 2 and word not in _LEAF_NOISE
    }
    if not words:
        return False
    from anteroom.services.garment_categories import without_parent_vest_phrase

    if words <= {"vest", "vests", "gilet", "gilets"}:
        garment = without_parent_vest_phrase(garment)
    return all(re.search(rf"\b{re.escape(word.rstrip('s'))}s?\b", garment, re.I) for word in words)


def _generic_women_top(listing: dict, raw: str, haystack: str) -> bool:
    """A women's top with no kind named at all — a tee is the safe default.

    Only for tops: a dress with no cut named must keep Vendoo's leaf, not be
    filed under tees.
    """
    if _garment_family(listing) not in {"", "top"}:
        return False
    garment = f"{_listing_garment_haystack(listing)} {_listing_style(listing)}"
    return _department(listing, raw, garment) == "women" and bool(_TOP_ITEM_RE.search(haystack))


def _stale_leaf(marketplace: str, path: str, listing: dict) -> bool:
    """True when a better leaf exists and this one names something unsaid.

    Vendoo maps one General leaf to one leaf per marketplace, so a leaf that
    claims a cut or a kind the listing never mentions ("Tunics", "Other",
    "Above knee, mini") is its default for the whole family rather than a
    choice. One the listing does name — Tank Tops for a tank, Midi for a midi —
    stays put.
    """
    leaf = _path_leaf(path)
    if not leaf:
        return False
    wanted, named_by_listing = _garment_leaf_and_cue(marketplace, listing, path)
    # Without a cue of its own, ours is a family default and Vendoo's guess at
    # the cut is as good as none at all.
    if not wanted or not named_by_listing:
        return False
    if _leaf_key(_path_leaf(wanted)) == _leaf_key(leaf):
        return False
    return not _leaf_named_by_listing(leaf, listing)


def _leaf_key(leaf: str) -> str:
    return "".join(char for char in str(leaf).casefold() if char.isalnum())


def _poshmark_haystack(listing: dict, raw: str) -> str:
    ebay = listing.get("ebay_specifics") if isinstance(listing.get("ebay_specifics"), dict) else {}
    sleeve = str(ebay.get("sleeveLength") or "") if isinstance(ebay, dict) else ""
    return f"{raw} {_listing_text(listing)} {sleeve} {listing.get('sleeveLength') or ''} {listing.get('description') or ''}"


def _listing_garment_haystack(listing: dict) -> str:
    """Garment signals from the listing only — never the category path being remapped."""
    ebay = listing.get("ebay_specifics") if isinstance(listing.get("ebay_specifics"), dict) else {}
    sleeve = str(ebay.get("sleeveLength") or "") if isinstance(ebay, dict) else ""
    return (
        f"{_listing_text(listing)} {sleeve} {listing.get('sleeveLength') or ''} "
        f"{listing.get('description') or ''}"
    )


def _listing_style(listing: dict) -> str:
    ebay = listing.get("ebay_specifics") if isinstance(listing.get("ebay_specifics"), dict) else {}
    return str((ebay or {}).get("style") or listing.get("style") or "")


def map_poshmark_category_path(category: str, listing: dict | None = None) -> str:
    """Map a Vendoo/listing category onto a selectable Poshmark path."""
    listing = listing if isinstance(listing, dict) else {}
    raw = (category or "").strip() or str(listing.get("category_path") or "").strip()
    haystack = _poshmark_haystack(listing, raw)
    specifics = listing.get("poshmark_specifics")
    if isinstance(specifics, dict):
        explicit = specifics.get("category_path") or specifics.get("categoryPath")
        explicit_path = ""
        if isinstance(explicit, list):
            explicit_path = " > ".join(str(part).strip() for part in explicit if str(part).strip())
        elif isinstance(explicit, str):
            explicit_path = explicit.strip()
        if explicit_path:
            gender = _listing_gender(listing, raw)
            listing_is_men = gender == "men"
            listing_is_women = gender == "women"
            stale_women = listing_is_men and bool(_WOMEN_RE.search(explicit_path))
            stale_men = listing_is_women and bool(_MEN_RE.search(explicit_path)) and not _WOMEN_RE.search(explicit_path)
            if not stale_women and not stale_men and not _stale_leaf("poshmark", explicit_path, listing):
                return explicit_path

    if _POSHMARK_ROOT_RE.search(raw) and not _stale_leaf("poshmark", raw, listing):
        return raw
    # Kinds come from the listing alone: the path being remapped says "Tunics"
    # or "Tank Tops" for every top Vendoo mapped, and would answer for it.
    leaf = _garment_leaf_for("poshmark", listing, raw)
    if leaf:
        return leaf
    if _NON_TOP_RE.search(_path_leaf(raw)):
        return raw
    if _generic_women_top(listing, raw, haystack):
        return POSHMARK_WOMEN_SHORT_TEE
    return raw


def map_mercari_category_path(category: str, listing: dict | None = None) -> str:
    """Map a Vendoo/listing category onto a selectable Mercari path."""
    listing = listing if isinstance(listing, dict) else {}
    raw = (category or "").strip() or str(listing.get("category_path") or "").strip()
    specifics = listing.get("mercari_specifics")
    if isinstance(specifics, dict):
        explicit = specifics.get("category_path") or specifics.get("categoryPath")
        explicit_path = ""
        if isinstance(explicit, list):
            explicit_path = " > ".join(str(part).strip() for part in explicit if str(part).strip())
        elif isinstance(explicit, str):
            explicit_path = explicit.strip()
        if explicit_path and not _stale_leaf("mercari", explicit_path, listing):
            return explicit_path

    if _MERCARI_ROOT_RE.search(raw) and not _stale_leaf("mercari", raw, listing):
        return raw
    # Garment cues only — "Tops & blouses > T-shirts" contains both words and
    # would otherwise answer the question being asked of the listing.
    haystack = f"{_listing_garment_haystack(listing)} {_listing_style(listing)}"
    leaf = _garment_leaf_for("mercari", listing, raw)
    if leaf:
        return leaf
    if _NON_TOP_RE.search(_path_leaf(raw)):
        return raw
    if _generic_women_top(listing, raw, haystack):
        return MERCARI_WOMEN_TEE
    return raw


def map_etsy_category_path(category: str, listing: dict | None = None) -> str:
    """Map a Vendoo/listing category onto a selectable Etsy path."""
    listing = listing if isinstance(listing, dict) else {}
    raw = (category or "").strip() or str(listing.get("category_path") or "").strip()
    specifics = listing.get("etsy_specifics")
    if isinstance(specifics, dict):
        explicit = specifics.get("category_path") or specifics.get("categoryPath")
        explicit_path = ""
        if isinstance(explicit, list):
            explicit_path = " > ".join(str(part).strip() for part in explicit if str(part).strip())
        elif isinstance(explicit, str):
            explicit_path = explicit.strip()
        if explicit_path and not _stale_leaf("etsy", explicit_path, listing):
            return explicit_path

    if _ETSY_ROOT_RE.search(raw) and not _stale_leaf("etsy", raw, listing):
        return raw
    # Score garment cues only — never the marketplace path. "Tops & Tees > Tunics"
    # contains "Tees" and would otherwise block blouse / button-up detection.
    haystack = (
        f"{_listing_text(listing)} {listing.get('description') or ''} "
        f"{_listing_style(listing)}"
    )
    leaf = _garment_leaf_for("etsy", listing, raw)
    if leaf:
        return leaf
    if _NON_TOP_RE.search(_path_leaf(raw)):
        return raw
    if _generic_women_top(listing, raw, haystack):
        return ETSY_WOMEN_TEE
    return raw


def map_depop_category_path(category: str, listing: dict | None = None) -> str:
    """Map a Vendoo/listing category onto a selectable Depop path."""
    listing = listing if isinstance(listing, dict) else {}
    raw = (category or "").strip() or str(listing.get("category_path") or "").strip()
    specifics = listing.get("depop_specifics")
    if isinstance(specifics, dict):
        explicit = specifics.get("category_path") or specifics.get("categoryPath")
        explicit_path = ""
        if isinstance(explicit, list):
            explicit_path = " > ".join(str(part).strip() for part in explicit if str(part).strip())
        elif isinstance(explicit, str):
            explicit_path = explicit.strip()
        if explicit_path and not _stale_leaf("depop", explicit_path, listing):
            return explicit_path

    if _DEPOP_ROOT_RE.search(raw) and not _stale_leaf("depop", raw, listing):
        return raw
    # Depop splits the two: a button-up is a Shirt there, a blouse a Blouse.
    haystack = f"{_listing_garment_haystack(listing)} {_listing_style(listing)}"
    leaf = _garment_leaf_for("depop", listing, raw)
    if leaf:
        return leaf
    if _NON_TOP_RE.search(_path_leaf(raw)):
        return raw
    if _generic_women_top(listing, raw, haystack):
        return DEPOP_WOMEN_TEE
    return raw


CATEGORY_PATH_MAPPERS = {
    "poshmark": map_poshmark_category_path,
    "mercari": map_mercari_category_path,
    "etsy": map_etsy_category_path,
    "depop": map_depop_category_path,
}


def map_marketplace_category_path(marketplace: str, category: str, listing: dict | None = None) -> str:
    """Remap one marketplace's category leaf; unmapped marketplaces pass through."""
    mapper = CATEGORY_PATH_MAPPERS.get(str(marketplace or "").strip().lower())
    return mapper(category, listing) if mapper else category


class RegistryService:
    def __init__(self, db: Session):
        self._repo = RegistryRepo(db)
        self._options: dict[str | None, dict[tuple[str, str], list[str]]] = {}
        self._preloaded: dict[str | None, list[FieldRegistry]] | None = None

    def preload(self, category_paths: set[str]) -> None:
        """Reuse learned fields and choice validation across listing snapshots."""
        self._preloaded = {}
        for entry in self._repo.fields_for_categories(category_paths):
            self._preloaded.setdefault(entry.category_path, []).append(entry)
        self._options.clear()

    def _fields(self, category_path: str | None) -> list[FieldRegistry]:
        if self._preloaded is None:
            return self._repo.list_fields(None, category_path)
        general = self._preloaded.get(None, [])
        return general + self._preloaded.get(category_path, []) if category_path else general

    def _valid(self, marketplace: str, field_label: str, category_path: str | None) -> list[str]:
        # One query per category for every marketplace and field, not one per field.
        category_path = category_path or None
        if category_path not in self._options:
            if self._preloaded is None:
                self._options[category_path] = self._repo.valid_options(category_path)
            else:
                self._options[category_path] = {
                    (entry.marketplace, entry.normalized_label): sorted(entry.known_options or [])
                    for entry in self._fields(category_path)
                }
        return self._options[category_path].get((marketplace, _normalize_label(field_label)), [])

    def normalize_value(
        self,
        marketplace: str,
        field_label: str,
        value: str,
        category_path: str | None = None,
    ) -> tuple[str, bool, str]:
        valid = self._valid(marketplace, field_label, category_path)
        if not valid:
            return (value, True, "")

        trimmed = value.strip()
        if trimmed == "":
            return (value, True, "")

        if trimmed in valid:
            return (trimmed, True, "")

        lower = trimmed.lower()
        for v in valid:
            if v.lower() == lower:
                return (v, True, "")

        norm = _tokenize(lower)
        for v in valid:
            if _tokenize(v.lower()) == norm:
                return (v, True, "")

        canonical = CANONICAL_DEFAULTS.get(marketplace, {}).get(field_label.lower(), "")
        if canonical:
            return (canonical, False, f"Replaced '{trimmed}' with canonical default '{canonical}'")

        return (value, False, f"'{trimmed}' not in known options: {valid[:5]}...")


    def validate_dropdown_fields(
        self,
        listing: dict,
        marketplace: str,
        category_path: str | None = None,
    ) -> list[dict]:
        warnings = []
        specifics = listing.get(f"{marketplace}_specifics", {}) or {}
        if not isinstance(specifics, dict):
            return warnings

        for field, value in specifics.items():
            if not isinstance(value, str) or not value:
                continue
            normalized, ok, msg = self.normalize_value(
                marketplace, field, value, category_path,
            )
            if not ok:
                specifics[field] = normalized
                warnings.append({
                    "marketplace": marketplace,
                    "field": field,
                    "original": value,
                    "corrected": normalized,
                    "message": msg,
                })

        if warnings:
            listing[f"{marketplace}_specifics"] = specifics
        return warnings


    def generation_context(self, category_path: str | None = None) -> str:
        lines = [
            "Learned marketplace fields from previous fills. Include a value for every "
            "field that applies to this item's category. Leave out a field that does not "
            "apply to this item; never write \"Does Not Apply\".",
            "When a field lists allowed values, copy one of them exactly — Vendoo rejects "
            "anything that is not on the list.",
            "",
        ]
        grouped: dict[tuple[str, str], list[str]] = {}
        for marketplace in LEARNED_MARKETPLACES:
            for entry in self._repo.list_fields(
                marketplace, category_path, all_categories=category_path is None
            ):
                label = entry.normalized_label
                if not is_learned_listing_field(marketplace, label):
                    continue
                json_key = label_to_json_key(label)
                if not json_key:
                    continue
                display = json_key if json_key == label else f"{json_key} ({label})"
                if entry.known_options:
                    options = sorted(entry.known_options)[:MAX_PROMPT_OPTIONS]
                    listed = "; ".join(options)
                    if len(entry.known_options) > MAX_PROMPT_OPTIONS:
                        listed += "; …"
                    display += f" — one of: {listed}"
                cat = entry.category_path or ""
                grouped.setdefault((marketplace, cat), []).append(display)

        if not grouped:
            return ""

        for (marketplace, cat), fields in grouped.items():
            heading = f"## {marketplace}"
            if cat:
                heading += f" — {cat}"
            lines.append(heading)
            seen = set()
            for field in fields:
                if field in seen:
                    continue
                seen.add(field)
                lines.append(f"- {field}")
            lines.append("")
        return "\n".join(lines).strip()

    def merge_learned_fields(self, listing: dict) -> list[str]:
        """Add empty keys for learned item fields missing from the listing. Returns JSON paths added."""
        if not isinstance(listing, dict):
            return []

        category_path = listing.get("category_path") or None
        added: list[str] = []
        learned: dict[str, list] = {}
        for entry in self._fields(category_path):
            learned.setdefault(entry.marketplace, []).append(entry)
        for marketplace in LEARNED_MARKETPLACES:
            entries = learned.get(marketplace)
            if not entries:
                continue
            specifics_key = f"{marketplace}_specifics"
            specifics = listing.get(specifics_key)
            if not isinstance(specifics, dict):
                specifics = {}
                listing[specifics_key] = specifics

            for entry in entries:
                label = entry.normalized_label
                if not is_learned_listing_field(marketplace, label):
                    continue
                json_key = label_to_json_key(label)
                if not json_key:
                    continue
                if json_key in specifics:
                    continue
                specifics[json_key] = ""
                added.append(f"{specifics_key}.{json_key}")
            listing[specifics_key] = specifics
        return added


def is_learned_listing_field(marketplace: str, field_label: str) -> bool:
    label = _normalize_label(field_label)
    if not label or marketplace not in LEARNED_MARKETPLACES:
        return False
    if label in SELLER_SETTING_LABELS or label in ROOT_FIELD_LABELS:
        return False
    if is_account_managed_field(marketplace, label):
        return False
    return True


def _label_words(field_label: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(field_label or ""))
    text = re.sub(r"[^a-zA-Z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def is_account_managed_field(marketplace: str, field_label: str) -> bool:
    """True for shipping/policy rows the seller already set in marketplace settings.

    Policies are fixed everywhere. Shipping is per item only on Depop (parcel size)
    and Mercari (shipping label), so the filler leaves shipping alone on every other
    form — including the general form's marketplace-agnostic shipping rows. General
    weight and package dimensions are not matched here: Depop's parcel tier is
    derived from them. Facebook's carrier stays out of
    the filler too; ``vendoo_marketplace_fields`` writes them from the seller's own past picks.
    """
    words = _label_words(field_label)
    if not words:
        return False
    if _POLICY_LABEL_RE.search(words):
        return True
    if str(marketplace or "").strip().lower() in ITEM_SHIPPING_MARKETPLACES:
        return False
    return bool(_SHIPPING_LABEL_RE.search(words))


def label_to_json_key(field_label: str) -> str:
    label = _normalize_label(field_label)
    if not label:
        return ""
    if label in LABEL_TO_JSON_KEY:
        return LABEL_TO_JSON_KEY[label]
    parts = label.replace("/", " ").replace("-", " ").split()
    if not parts:
        return ""
    return parts[0] + "".join(part.capitalize() for part in parts[1:])


def _tokenize(text: str) -> str:
    return " ".join(text.replace("-", " ").replace("&", " ").replace("/", " ").split())
