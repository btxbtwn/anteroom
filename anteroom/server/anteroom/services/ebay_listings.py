"""Create a live eBay listing from the same fields Vendoo would write.

One seller-confirmed List uploads the photos, writes the inventory item and
offer, and publishes it. Nothing is retried automatically. The SKU is the
item's key on eBay: every List of the same item writes the same inventory item
(an idempotent PUT) and reuses its one offer, found by SKU when a reply was
lost, so a retry finishes the listing instead of making a second one. Check
only reads.
"""
from __future__ import annotations
from typing import Literal, overload

import asyncio
import base64
import hashlib
import html
import inspect
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from math import isfinite
import time
from typing import Any

from anteroom.services.photo_store import photo_store
from anteroom.services.ebay_fields import EBAY_CONDITION_DESCRIPTION, ebay_size_for_type, is_tagged_jeans_size
from anteroom.services.seller_region import seller_region
from anteroom.services.ebay_api import dollars, money_cents
import httpx

from anteroom.services.ebay_client import EBAY_DOWN, EbayClient, EbayFailure, segment
from anteroom.services.ebay_listing_promotion import PromotionMode
from anteroom.services.listing_result import ListingProblem, failure, missing
from anteroom.services.marketplace_accounts import SignInRequired
from anteroom.services.relay_client import RelayError
from anteroom.services.native_form import vendoo_form
from anteroom.services import marketplace_schemas
from anteroom.services.direct_preflight import Context, gap, requirement
from anteroom.services.stock_locations import stock_location
from anteroom.services.user_settings import get_ebay_listing_defaults, get_package_dimensions
from anteroom.services.vendoo_specifics import is_not_applicable

RecordFn = Callable[[dict], Awaitable[None] | None]
ActiveFn = Callable[[], Awaitable[bool] | bool]


async def _record(record: RecordFn, values: dict) -> None:
    result = record(values)
    if inspect.isawaitable(result):
        await result


async def _is_active(active: ActiveFn) -> bool:
    result = active()
    if inspect.isawaitable(result):
        return bool(await result)
    return bool(result)

_SKIP = {
    "categoryid", "categorypath", "category_specifics", "categoryspecifics",
    # A marketplace form's own title, description, quantity and colors. They are
    # not eBay aspects; Color still comes from the general color when this form
    # has not set its own.
    "title", "description", "quantity", "primarycolor", "secondarycolor",
    "pricingformat", "pricingformatdetails", "conditiondescription",
    "shippingpolicyid", "paymentpolicyid", "returnspolicyid", "returnpolicyid",
    "shippingservice", "paymentmethod", "paypalemail", "acceptreturns",
    "returnpayedby", "returnwithin", "returnrefundmethod", "statusitem", "shipping",
    # Not aspects: the condition has its own field, product identifiers go on the product.
    "condition", "upc", "ean", "isbn", "epid",
    # Offer and listing settings, sent (or not) on their own.
    "bestoffer", "primarystorecategory", "secondarystorecategory", "shippingpolicy",
    "delistingattemptmessages", "personalizationinstructions",
    "autoaccept", "autoacceptprice", "autodeclineprice", "minimumoffer", "minimumofferprice",
    "storecategoryname", "storecategory2name",
    "listingformat", "listingduration", "auctionstartprice", "auctionreserveprice", "auctionbuyitnow",
    "videoid",
    # The rest of eBay's listing form: title options, second category, scheduling, pricing options,
    # irregular package, and the listing's own policies and item location.
    "subtitle", "secondarycategoryid", "secondarycategorypath", "schedule", "lotsize", "privatelisting",
    "irregularpackage", "fulfillmentpolicyid", "merchantlocationkey",
    "boldtitle", "charityid", "donationpercent", "salestaxtable", "customaspectname", "customaspectvalue",
    # Rows of their own (``ebay_variations``), never an aspect.
    "variations",
}
# Identifiers eBay asks branded items to answer, Does Not Apply included.
_IDENTIFIER_ASPECTS = {"mpn"}
# Aspects that name the item itself: matched to eBay's spelling only when it is the same value.
_IDENTITY_ASPECTS = {"brand", "model", "mpn"}
# Studio's keys whose eBay aspect name the camelCase spelling does not give.
_ASPECT_NAMES = {
    "countryoforigin": "Country/Region of Manufacture", "countryofmanufacture": "Country/Region of Manufacture",
    "countryregionofmanufacture": "Country/Region of Manufacture", "performanceactivity": "Performance/Activity",
    "mpn": "MPN", "manufacturerpartnumber": "MPN",
}
_PRODUCT_IDS = {"upc": "upc", "ean": "ean", "isbn": "isbn"}
TITLE_MAX = 80
PRODUCT_DESCRIPTION_MAX = 4000
MAX_PHOTOS = 24
MAX_ASPECT_VALUES = 30
# Studio's conditions as eBay's apparel grades, which is where eBay keeps the
# Pre-owned Excellent/Good/Fair ladder (condition IDs 2990/3000/3010).
_CONDITION = (
    (r"defect|imperfection", "NEW_WITH_DEFECTS"),
    (r"new without|new other|nwot|without (tags|box)", "NEW_OTHER"),
    (r"new with tags|nwt|brand new|^new\b", "NEW"),
    (r"excellent|like new", "PRE_OWNED_EXCELLENT"),
    (r"fair|poor|major flaw|acceptable", "PRE_OWNED_FAIR"),
    (r"good|pre-owned|preowned|used", "USED_EXCELLENT"),
)
CONDITION_IDS = {
    "NEW": "1000", "NEW_OTHER": "1500", "NEW_WITH_DEFECTS": "1750", "LIKE_NEW": "2750",
    "PRE_OWNED_EXCELLENT": "2990", "USED_EXCELLENT": "3000", "PRE_OWNED_FAIR": "3010",
    "USED_VERY_GOOD": "4000", "USED_GOOD": "5000", "USED_ACCEPTABLE": "6000", "FOR_PARTS_OR_NOT_WORKING": "7000",
}


def ebay_condition(listing: dict) -> str:
    specifics = listing.get("ebay_specifics")
    if not isinstance(specifics, dict):
        specifics = {}
    text = str(specifics.get("condition") or listing.get("condition") or "").strip()
    native = next((code for code, condition_id in CONDITION_IDS.items() if condition_id == text), None)
    if native:
        return native
    if text.upper() in CONDITION_IDS:
        return text.upper()
    for pattern, code in _CONDITION:
        if re.search(pattern, text.lower()):
            return code
    return "USED_EXCELLENT"


def item_key(conversation_id: str) -> str:
    """Inventory item key for an item with no seller SKU. Stable across retries, and not the seller's SKU."""
    return "ar-" + re.sub(r"[^A-Za-z0-9]", "", conversation_id)[:40]


def generated_inventory_key(value: str) -> bool:
    """True for a key Anteroom minted. eBay's Inventory API requires one; it is not a seller SKU."""
    return bool(re.fullmatch(r"ar-[A-Za-z0-9]{1,40}", str(value or "")))


def seller_sku(listing: dict) -> str:
    """The SKU the seller typed. A generated inventory key stored on the listing is ignored."""
    raw = re.sub(r"[^A-Za-z0-9_-]", "", str((listing or {}).get("sku") or ""))[:40]
    return "" if generated_inventory_key(raw) else raw


def ebay_sku(listing: dict, binding: dict, conversation_id: str) -> str:
    """The inventory item key. The seller's SKU when they set one, otherwise the internal key.

    The Inventory API has no separate hidden key: this value is also the offer SKU, so eBay
    shows it as the custom label. Anteroom keeps it on the marketplace binding only.
    """
    saved = str(binding.get("ebay_sku") or "")
    if re.fullmatch(r"[A-Za-z0-9_-]{1,50}", saved):
        return saved
    return seller_sku(listing) or item_key(conversation_id)


def _aspect_name(key: str) -> str:
    if _aspect_key(key) in _ASPECT_NAMES:
        return _ASPECT_NAMES[_aspect_key(key)]
    if " " in key or (key[:1].isupper() and not re.search(r"[A-Z]", key[1:])):
        return key
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key)
    return spaced[:1].upper() + spaced[1:]


def _aspect_values(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(part).strip() for part in value if str(part or "").strip()]
    text = str(value or "").strip()
    return [text] if text else []


# eBay aspects the listing's general fields already answer, when its eBay
# specifics leave them empty (the JSON contract's top-level keys).
_GENERAL_ASPECTS = {
    "Brand": ("brand",), "Color": ("primaryColor", "color"), "Size": ("size", "size_us"), "Size Type": ("sizeType",),
    "Department": ("department", "gender"), "Material": ("material",), "Style": ("style",), "Pattern": ("pattern",),
    "Type": ("type",),
}


def _aspect_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _specifics(listing: dict) -> dict:
    """The listing's eBay specifics, one copy per aspect (``flatten_ebay_specifics``)."""
    from anteroom.services.ebay_fields import flatten_ebay_specifics

    specifics = listing.get("ebay_specifics")
    if not isinstance(specifics, dict):
        return {}
    view = {"ebay_specifics": specifics}
    flatten_ebay_specifics(view)
    return view["ebay_specifics"]


_CATEGORY_PREFIX_RE = re.compile(r"^(\d+)_(.+)$")


def _strip_category_prefix(key: str, category_id: str) -> tuple[str, int]:
    """Return ``(aspect_key, priority)`` stripping Vendoo's ``<categoryId>_`` prefix.

    Priority: 0 = unprefixed key (always wins), 1 = current category prefix,
    2 = another numeric category prefix.
    """
    match = _CATEGORY_PREFIX_RE.match(key)
    if not match:
        return key, 0
    prefix, stripped = match.group(1), match.group(2)
    return stripped, 1 if category_id and prefix == category_id else 2


def ebay_aspects(listing: dict, form: dict) -> dict[str, list[str]]:
    """Item specifics in eBay's aspect shape.

    Does Not Apply is dropped, except on MPN: an optional aspect with no answer
    is left off, and ``_match_aspects`` writes Does Not Apply only where eBay
    requires the aspect and offers that value.
    """
    specifics = _specifics(listing)
    direct = listing.get("direct_category_ids")
    category_id = str(
        (direct.get("ebay") if isinstance(direct, dict) else "")
        or (form.get("category_id") if isinstance(form, dict) else "")
        or ""
    ).strip()
    aspects: dict[str, list[str]] = {}

    def add(name: str, value: Any) -> None:
        if is_not_applicable(value) and _aspect_key(name) not in _IDENTIFIER_ASPECTS:
            return
        values = ["Does Not Apply"] if is_not_applicable(value) else _aspect_values(value)
        if name and values and _aspect_key(name) not in {_aspect_key(known) for known in aspects}:
            aspects[name] = values

    ordered: list[tuple[int, str, Any]] = []
    explicit: set[str] = set()
    for key, value in specifics.items():
        stripped, priority = _strip_category_prefix(str(key), category_id)
        if stripped.lower() in _SKIP or _aspect_key(stripped) in _SKIP or isinstance(value, dict):
            continue
        explicit.add(_aspect_key(_aspect_name(stripped)))
        ordered.append((priority, stripped, value))
    ordered.sort(key=lambda item: item[0])
    seen: set[str] = set()
    for _, stripped, value in ordered:
        name = _aspect_name(stripped)
        norm = _aspect_key(name)
        if norm in seen:
            continue
        seen.add(norm)
        add(name, value)
    # "Add custom item specific" on eBay's page: one extra name and value.
    custom_name = str(specifics.get("customAspectName") or "").strip()
    custom_value = specifics.get("customAspectValue")
    if custom_name and str(custom_value or "").strip():
        add(custom_name, custom_value)
    if "brand" not in explicit:
        add("Brand", (form.get("overrides") or {}).get("brand"))
    for name, keys in _GENERAL_ASPECTS.items():
        if _aspect_key(name) not in explicit:
            add(name, next((listing.get(key) for key in keys if str(listing.get(key) or "").strip()), None))
    return aspects


def product_ids(listing: dict) -> dict[str, list[str]]:
    """UPC, EAN and ISBN for eBay's product, where eBay reads them (not as aspects)."""
    out: dict[str, list[str]] = {}
    for source in (_specifics(listing), listing):
        for key, value in source.items():
            name = _PRODUCT_IDS.get(_aspect_key(str(key)))
            if name and name not in out and str(value or "").strip():
                # eBay's own words for an item with no identifier.
                out[name] = ["Does not apply"] if is_not_applicable(value) else _aspect_values(value)
    return out


def ebay_title(listing: dict) -> str:
    """eBay's 80 characters, cut at a whole word. The pre-flight says when it is cut."""
    from anteroom.services.seller_overrides import marketplace_text

    text = " ".join(marketplace_text(listing, "ebay", "title").split())
    if len(text) <= TITLE_MAX:
        return text
    cut = text[:TITLE_MAX + 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut else text[:TITLE_MAX]).rstrip(" -,|/")


def description_html(text: str) -> str:
    """The listing description as eBay renders it: HTML, so paragraphs and line breaks survive."""
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if part.strip()]
    return "".join("<p>" + "<br>".join(html.escape(line.strip()) for line in part.split("\n")) + "</p>"
                   for part in paragraphs)


def store_category_names(listing: dict) -> list[str]:
    """The seller's eBay store categories, as eBay's path ("/Jackets"). "Other" is eBay's default: none."""
    names = []
    for key in ("primaryStoreCategory", "secondaryStoreCategory"):
        name = str(_specifics(listing).get(key) or "").strip().strip("/")
        if name and name.casefold() != "other" and not is_not_applicable(name):
            names.append("/" + name)
    return list(dict.fromkeys(names))


FIXED_PRICE = "FIXED_PRICE"
AUCTION = "AUCTION"
# eBay's own names on its listing form.
FORMAT_LABELS = {FIXED_PRICE: "Buy It Now", AUCTION: "Auction"}
DEFAULT_AUCTION_DURATION = "DAYS_7"


def duration_label(value: str) -> str:
    if value == "GTC":
        return "Good 'Til Cancelled"
    days = int(value.removeprefix("DAYS_"))
    return f"{days} day" if days == 1 else f"{days} days"


@overload
def _format_amount(details: dict, key: str, *, required: Literal[True]) -> str: ...


@overload
def _format_amount(details: dict, key: str, *, required: Literal[False] = False) -> str | None: ...


def _format_amount(details: dict, key: str, *, required: bool = False) -> str | None:
    text = str(details.get(key) or "").replace("$", "").replace(",", "").strip()
    if not text:
        return "" if required else None
    try:
        return dollars(money_cents(text))
    except (ValueError, ArithmeticError):
        return text


def listing_format(snapshot: dict) -> dict:
    """The seller's eBay format, duration and auction prices, as eBay's Inventory API spells them.

    No choice is a fixed-price, Good 'Til Cancelled listing. eBay's own per-category
    rules are checked live at List (``_check_format``).
    """
    from anteroom.services.marketplace_schemas import _ebay_listing_type, ebay_duration

    details = snapshot.get("ebay_specifics")
    if not isinstance(details, dict):
        details = {}
    raw = str(details.get("listingFormat") or "").strip()
    kind = _ebay_listing_type(raw) if raw else FIXED_PRICE
    if kind is None:
        kind = raw
    chosen = str(details.get("listingDuration") or "").strip()
    duration = ebay_duration(chosen) if chosen else ("GTC" if kind == FIXED_PRICE else DEFAULT_AUCTION_DURATION)
    if duration is None:
        duration = chosen
    out: dict = {"format": kind, "duration": duration}
    if kind == AUCTION:
        start = _format_amount(details, "auctionStartPrice", required=True)
        reserve = _format_amount(details, "auctionReservePrice")
        buy_now = _format_amount(details, "auctionBuyItNow")
        out.update(start=start, reserve=reserve, buy_it_now=buy_now)
    return out


def _short_description(text: str) -> str:
    """The product's copy of the description (eBay keeps 4000 characters there; the listing keeps all of it)."""
    if len(text) <= PRODUCT_DESCRIPTION_MAX:
        return text
    cut = text[:PRODUCT_DESCRIPTION_MAX]
    return cut.rsplit(" ", 1)[0] if " " in cut else cut


# Trading-card leaves, where eBay grades a card with condition descriptors.
CARD_CATEGORIES = frozenset({"183050", "183454", "261328"})
_GRADERS = {"psa": "275010", "bccg": "275011", "bvg": "275012", "bgs": "275013", "csg": "275014", "cgc": "275015",
            "sgc": "275016", "ksa": "275017", "gma": "275018", "hga": "275019", "isa": "2750110", "pca": "2750111",
            "gsg": "2750112", "pgs": "2750113", "mnt": "2750114", "tag": "2750115", "rare": "2750116", "rcg": "2750117",
            "other": "2750123"}
# Grade 10 is 275020, 9.5 is 275021 … 1 is 2750218.
_GRADES = {format(10 - step / 2, "g"): f"27502{step}" for step in range(19)} | {"authentic": "2750219"}
_CARD_CONDITIONS = {"near mint or better": "400010", "near mint": "400010", "excellent": "400011", "very good": "400012",
                    "poor": "400013", "lightly played": "400015", "moderately played": "400016", "heavily played": "400017"}

# Supported leaves from eBay's Condition Descriptor IDs guide.
_COIN_CATEGORIES = frozenset("""
    257 524 528 532 533 534 535 536 537 538 539 542
    543 546 547 786 3364 3365 3369 3372 3375 3379 3382 3383
    3384 3385 3386 3387 3388 3389 3390 3391 3392 3396 3397 3398
    3399 3401 3402 3404 3405 3406 3408 4184 4186 4398 4734 4735
    4737 4738 4739 4740 4741 4941 7955 7968 11942 11946 11947 11948
    11949 11950 11952 11953 11957 11958 11959 11963 11964 11965 11966 11969
    11970 11971 11973 11976 11977 11978 11980 11981 11982 11983 18470 18473
    28680 31137 31373 32477 32478 39455 39458 39461 39464 39468 39469 39470
    39471 39472 39473 39479 39481 40715 40717 41084 41087 41090 41093 41099
    41102 45137 45143 45147 45149 45150 45151 45152 45153 45154 45155 45156
    45157 45158 45159 45161 45162 45163 45164 48024 48026 58529 68588 68590
    69510 77528 90641 90643 90644 96810 98765 108914 118376 118377 118378 118379
    122480 122491 122492 127145 139029 139806 139962 141146 149924 149926 149927 149929
    149930 149932 149937 149938 149939 149940 149950 149951 149952 156977 159713 162142
    162143 162145 162146 162147 162148 162149 162150 162152 162153 162155 162157 162159
    162160 162161 162162 162163 162165 162166 162168 162169 162170 162171 162172 162173
    162174 162175 162176 162177 162178 162179 162180 166676 167155 167156 167157 167158
    167160 167161 167162 167164 167958 167960 170040 170827 171524 171525 171526 173586
    173587 173588 173589 173591 173592 173593 173594 173597 173598 173599 173600 173601
    173603 173605 173607 173608 173609 173610 173612 173613 173614 173615 173616 173620
    173625 173626 173627 173628 173629 173630 173631 173643 173644 173645 173646 173647
    173648 173685 173693 176964 177492 179531 179532 179533 179534
""".split())
_COIN_GRADERS: dict[str, str] = dict(zip(
    "pcgs ngc cacg anacs icg iccs cccs lcgs cgsuk segs nnc ntc pci acg asa other".split(),
    "14 15 16 34 35 36 37 38 39 40 41 42 43 44 45 76".split(),
    strict=True,
))
_COIN_GRADES: dict[str, str] = dict(zip(
    "70 69 68 67 66 65 64 63 62 61 60 58 55 53 50 45 40 35 30 25 20 15 12 10 8 6 4 3 2 1".split(),
    "32 25 26 53 54 55 56 57 58 59 60 27 28 29 61 30 31 62 63 64 65 66 67 68 69 70 71 72 73 74".split(),
    strict=True,
))
_COIN_LETTER_GRADES = {
    "MS": ("18", range(60, 71)), "PR": ("18", range(60, 71)), "PF": ("18", range(60, 71)),
    "AU": ("19", (50, 53, 55, 58)), "EX": ("20", (40, 45)), "XF": ("20", (40, 45)),
    "VF": ("46", (20, 25, 30, 35)), "F": ("47", (12, 15)), "VG": ("48", (8, 10)),
    "G": ("49", (4, 6)), "AG": ("50", (3,)), "FR": ("51", (2,)), "P": ("52", (1,)),
}
_COIN_CONDITIONS = {"uncirculated": "7", "extremely fine to about uncirculated": "8",
                    "fine to very fine": "9", "below fine": "10"}


def coin_condition(listing: dict, category_id: str) -> tuple[str, list[dict]] | None:
    """Map eBay's coin-specific grader, grade and raw condition descriptors."""
    if category_id not in _COIN_CATEGORIES:
        return None
    said = {_aspect_key(str(key)): str(value or "").strip() for key, value in _specifics(listing).items()
            if not isinstance(value, (dict, list))}
    grader = _grader_key(said.get("professionalgrader") or said.get("certification", ""))
    grader_id = _COIN_GRADERS.get("cacg" if grader == "cac" else grader)
    grade = re.fullmatch(r"([A-Z]+)[ -]*(\d{1,2})", said.get("grade", "").upper())
    explicit = said.get("condition", "").upper()
    if grader_id and grade and explicit not in {"4000", "USED_VERY_GOOD"}:
        letters, number = grade.groups()
        letter = _COIN_LETTER_GRADES.get(letters)
        numeric_id = _COIN_GRADES.get(number)
        if letter and numeric_id and int(number) in letter[1]:
            descriptors = [
                {"name": "1", "values": [grader_id]},
                {"name": "3", "values": [letter[0]]},
                {"name": "4", "values": [numeric_id]},
            ]
            if said.get("certificationnumber"):
                descriptors.append({"name": "5", "additionalInfo": said["certificationnumber"][:30]})
            return "LIKE_NEW", descriptors
    raw = _COIN_CONDITIONS.get(said.get("coincondition", "").lower())
    if raw and explicit not in {"2750", "LIKE_NEW"}:
        return "USED_VERY_GOOD", [{"name": "2", "values": [raw]}]
    return ebay_condition(listing), []


def card_condition(listing: dict, category_id: str) -> tuple[str, list[dict]] | None:
    """eBay's condition and descriptors for a trading card, or None outside the card categories."""
    if category_id not in CARD_CATEGORIES:
        return None
    said = {_aspect_key(str(key)): str(value or "").strip() for key, value in _specifics(listing).items()
            if not isinstance(value, (dict, list))}
    grader = _GRADERS.get(_grader_key(said.get("professionalgrader", "")))
    grade = _GRADES.get(said.get("grade", "").lower().replace("gem mint", "").strip())
    explicit = said.get("condition", "").upper()
    if grader and grade and explicit not in {"4000", "USED_VERY_GOOD"}:
        descriptors = [{"name": "27501", "values": [grader]}, {"name": "27502", "values": [grade]}]
        if said.get("certificationnumber"):
            descriptors.append({"name": "27503", "additionalInfo": said["certificationnumber"][:30]})
        return "LIKE_NEW", descriptors
    ungraded = _CARD_CONDITIONS.get(said.get("cardcondition", "").lower())
    if ungraded and explicit not in {"2750", "LIKE_NEW"}:
        return "USED_VERY_GOOD", [{"name": "40001", "values": [ungraded]}]
    return ebay_condition(listing), []


def _grader_key(label: str) -> str:
    abbreviation = re.search(r"\(([A-Za-z-]+)\)\s*$", label)
    return _aspect_key(abbreviation.group(1) if abbreviation else label)


def collectible_condition_options(category_id: str, condition: str) -> dict[str, list[str]]:
    """The descriptor inputs for eBay's current card or coin condition."""
    coin = category_id in _COIN_CATEGORIES
    if not coin and category_id not in CARD_CATEGORIES:
        return {}
    if condition == "LIKE_NEW":
        grades = [f"{letters}-{number}" for letters, (_, numbers) in _COIN_LETTER_GRADES.items() for number in numbers] if coin else list(_GRADES)
        return {
            "Professional Grader": [name.upper() if name != "other" else "Other" for name in (_COIN_GRADERS if coin else _GRADERS)],
            "Grade": grades,
            "Certification Number": [],
        }
    if condition == "USED_VERY_GOOD":
        if coin:
            return {"Coin Condition": [name.title() for name in _COIN_CONDITIONS]}
        return {"Card Condition": [name.title() for name in _CARD_CONDITIONS]}
    return {}


def ebay_category_id(listing: dict) -> str:
    """The eBay tab's own category. Historical imported category ids are not eBay taxonomy ids."""
    from anteroom.services.direct_categories import direct_category_id

    category = direct_category_id(listing, "ebay")
    return category


def package_ounces(listing: dict, form: dict) -> str:
    def total(source: dict) -> float:
        try:
            return float(source.get("weight_lb") or source.get("pounds") or 0) * 16 + float(source.get("weight_oz") or source.get("ounces") or 0)
        except (TypeError, ValueError):
            return 0

    ounces = total(listing)
    if ounces <= 0:
        ounces = total((form.get("overrides") or {}).get("weight") or {})
    if not isfinite(ounces):
        return "0"
    return str(int(ounces)) if ounces == int(ounces) else f"{ounces:.2f}".rstrip("0").rstrip(".")


def _error_text(exc: Exception) -> str:
    if isinstance(exc, (EbayFailure, ValueError, SignInRequired, RelayError)):
        return str(exc)
    return "eBay did not confirm the listing. Check eBay before trying again."


# Writes that a lost reply leaves uncertain. Image uploads and the PUTs of the
# inventory item and offer are safe to repeat, so they are not listed.
_UNREPEATABLE = frozenset({"offer", "publish"})


def _failure(exc: Exception, pending: str | None) -> dict:
    """The contract result for an exception, given the write in flight when it happened."""
    said = getattr(exc, "marketplace_message", None)
    if isinstance(exc, ListingProblem):
        return failure(str(exc), exc.code, safe=True, fields=exc.fields, marketplace_message=said)
    if isinstance(exc, SignInRequired):
        return failure("Reconnect eBay in Settings → Connections, then List again.", "signed_out", safe=True)
    if isinstance(exc, RelayError):
        return failure(str(exc), "network", safe=True)
    if isinstance(exc, httpx.ConnectError):
        # The request never reached eBay.
        return failure("Anteroom could not reach eBay. Check the connection and List again.", "network", safe=True)
    if isinstance(exc, EbayFailure) and exc.code:
        # A definite refusal: eBay answered and did not run the call.
        return failure(str(exc), exc.code, safe=True, fields=exc.fields, retry_after_s=exc.retry_after_s, marketplace_message=said)
    if isinstance(exc, EbayFailure) and exc.status >= 500 and pending not in _UNREPEATABLE and str(exc) == EBAY_DOWN:
        # A gateway 503 (and its cousins) is eBay being down, not a refusal of this listing.
        # Hand-raised failures also default to status 502, and those keep their own words.
        return failure("eBay is temporarily unavailable. Try again.", "network", safe=True, marketplace_message=said)
    if isinstance(exc, ValueError) and pending is None:
        return failure(str(exc), "rejected", safe=True)
    if pending not in _UNREPEATABLE:
        # Nothing unrepeatable was in flight: a retry rewrites the same SKU and offer.
        code = "network" if isinstance(exc, httpx.TransportError) else "rejected"
        return failure(_error_text(exc), code, safe=True, marketplace_message=said)
    return failure(_error_text(exc), "uncertain", safe=False, marketplace_message=said)


async def _not_found(call) -> dict | None:
    try:
        return await call
    except EbayFailure as exc:
        # 25710/25713: eBay has no such inventory item or offer.
        if exc.status == 404 or re.search(r"\b2571[03]\b", str(exc)):
            return None
        raise


async def _offer_for(client: EbayClient, sku: str, binding: dict, kind: str = FIXED_PRICE) -> dict | None:
    """This item's offer on the seller's site, in the chosen format.

    eBay keeps one offer per SKU and format. A live offer always wins; an
    unpublished offer in the other format is left as it is.
    """
    marketplace = (await asyncio.to_thread(seller_region)).ebay_marketplace
    offer_id = str(binding.get("ebay_offer_id") or "")
    if offer_id:
        offer = await client.request("GET", f"/sell/inventory/v1/offer/{segment(offer_id)}")
        if offer.get("marketplaceId", "EBAY_US") != marketplace:
            raise ValueError("This offer belongs to another eBay marketplace. Select its seller region before continuing.")
        if offer.get("status") == "PUBLISHED" or offer.get("format", kind) == kind:
            return offer
    if not binding.get("ebay_inventory_written"):
        # An offer needs the inventory item, which this item has never written.
        return None
    found = await _not_found(client.request("GET", "/sell/inventory/v1/offer",
                                            params={"sku": sku, "marketplace_id": marketplace, "format": kind}))
    offers = [offer for offer in (found or {}).get("offers") or []
              if offer.get("marketplaceId", "EBAY_US") == marketplace and offer.get("offerId")]
    if len(offers) > 1:
        raise ValueError(f"eBay has {len(offers)} offers for SKU {sku}. Remove the extra ones in eBay, then List again.")
    return offers[0] if offers else None


def resumable(error: str, **extra) -> dict:
    """Nothing went wrong, but the listing is not live yet: the next List finishes it."""
    return {"ok": False, "safe_to_retry": True, "error": error, **extra}


async def _published(offer: dict, record: RecordFn) -> dict | None:
    listing_id = str((offer.get("listing") or {}).get("listingId") or "")
    if offer.get("status") == "PUBLISHED" and listing_id:
        await _record(record, {"ebay_listing_id": listing_id})
        return {"ok": True, "state": "published", "listing_url": _listing_url(listing_id)}
    return None


POLICY_LABELS = {"fulfillment": "shipping", "payment": "payment", "return": "return"}


async def _policies(client: EbayClient, kind: str) -> list[dict]:
    marketplace = (await asyncio.to_thread(seller_region)).ebay_marketplace
    body = await client.request("GET", f"/sell/account/v1/{kind}_policy", params={"marketplace_id": marketplace})
    return [{"id": str(policy[f"{kind}PolicyId"]), "title": str(policy.get("name") or "Untitled")[:200]}
            for policy in body.get(f"{kind}Policies", [])
            if policy.get("marketplaceId", marketplace) == marketplace and policy.get(f"{kind}PolicyId")]


def _location_enabled(item: dict) -> bool:
    """eBay enables a new location by default and may omit that status on the list."""
    if not item.get("merchantLocationKey"):
        return False
    status = str(item.get("merchantLocationStatus") or "ENABLED").strip().upper()
    return status == "ENABLED"


def _location_address(item: dict) -> dict:
    address = (item.get("location") or {}).get("address")
    return address if isinstance(address, dict) else {}


async def _account_locations(client: EbayClient) -> list[dict]:
    """The account's enabled locations in the seller's country, each with the ZIP eBay holds for it."""
    country = (await asyncio.to_thread(seller_region)).country
    body = await client.request("GET", "/sell/inventory/v1/location", params={"limit": "100"})
    return [{"id": str(item["merchantLocationKey"]), "title": str(item.get("name") or item["merchantLocationKey"])[:200],
             "postal_code": str(_location_address(item).get("postalCode") or "")[:5]}
            for item in body.get("locations", []) if isinstance(item, dict) and _location_enabled(item)
            and _location_address(item).get("country", "US") == country]


async def _locations(client: EbayClient) -> list[dict]:
    return [{"id": row["id"], "title": row["title"]} for row in await _account_locations(client)]


def _ship_from_postal_code() -> str | None:
    """The saved inventory location when it is a US ZIP eBay can store."""
    from anteroom.services.user_settings import get_ebay_inventory_location

    if seller_region().country != "US":
        return None
    match = re.fullmatch(r"(\d{5})(?:-\d{4})?", get_ebay_inventory_location())
    return match.group(1) if match else None


async def _create_ship_from_location(client: EbayClient, postal: str | None = None) -> dict:
    """Make the eBay inventory location for a ZIP: the item's, else the ships-from ZIP in Settings → Listings."""
    postal = postal or await asyncio.to_thread(_ship_from_postal_code)
    if not postal:
        raise missing(
            "eBay has no inventory location. Enter your ships-from ZIP under Settings → Listings.",
            "settings.ebay.merchant_location_key",
        )
    key = f"zip-{postal}"
    body = {
        "name": postal,
        "merchantLocationStatus": "ENABLED",
        "locationTypes": ["WAREHOUSE"],
        "location": {"address": {"postalCode": postal, "country": "US"}},
    }
    path = f"/sell/inventory/v1/location/{segment(key)}"
    for attempt in range(2):
        try:
            await client.request("POST", path, body=body)
            return {"id": key, "title": postal}
        except EbayFailure as exc:
            # 409: this ZIP is already a location. 5xx: eBay often stores the
            # location and then fails the reply, which is what a bare 503 was.
            if exc.status == 409:
                return {"id": key, "title": postal}
            if exc.status >= 500 and any(item["id"] == key for item in await _locations(client)):
                return {"id": key, "title": postal}
            if exc.status < 500 or attempt:
                raise
    raise EbayFailure("eBay is temporarily unavailable. Try again.", 503)


async def listing_profiles(client: EbayClient | None = None) -> dict[str, list[dict]]:
    """The account's business policies and enabled locations, names and IDs only."""
    client = client or await EbayClient.connect()
    try:
        fulfillment, payment, returns, locations = await asyncio.gather(
            _policies(client, "fulfillment"), _policies(client, "payment"), _policies(client, "return"), _locations(client))
        return {"fulfillment": fulfillment, "payment": payment, "return": returns, "locations": locations}
    except EbayFailure as exc:
        if exc.status != 403:
            raise
        raise EbayFailure("eBay has not given Anteroom access to your shipping, payment, and return policies. "
                          "Reconnect eBay to grant it.", 403, code="needs_permission",
                          marketplace_message=exc.marketplace_message) from exc


def _pick(options: list[dict], chosen: str | None) -> str:
    """The seller's choice or the only account choice; eBay checks missing or stale IDs."""
    ids = [option["id"] for option in options]
    if chosen:
        return chosen
    if len(ids) == 1:
        return ids[0]
    return ""


LISTING_CHOICE_KEYS = {"fulfillmentPolicyId": "fulfillment_policy_id", "paymentPolicyId": "payment_policy_id",
                       "returnPolicyId": "return_policy_id", "merchantLocationKey": "merchant_location_key"}


def own_listing_choices(snapshot: dict | None) -> dict[str, str]:
    """The policies and item location chosen on this listing's eBay form, over the Settings defaults."""
    details = (snapshot or {}).get("ebay_specifics")
    if not isinstance(details, dict):
        details = {}
    return {key: str(details[key]) for key in LISTING_CHOICE_KEYS if str(details.get(key) or "").strip()}


async def stock_location_key(client: EbayClient, snapshot: dict | None) -> str | None:
    """The eBay item location for an item with a stock location, or None when it has none.

    The location must be at the ZIP the item is stocked at. One chosen on the
    listing in another place is refused, and the account's default is never
    used in its place; a location is made at that ZIP when the account has none.
    """
    stocked = stock_location(snapshot)
    if stocked is None:
        return None
    postal, name = stocked["postal_code"], str(stocked.get("name") or stocked["postal_code"])
    rows = await _account_locations(client)
    own = own_listing_choices(snapshot).get("merchantLocationKey")
    if own:
        chosen = next((row for row in rows if row["id"] == own), None)
        if chosen is None or chosen["postal_code"] != postal:
            raise missing(
                f"This item is stocked in {name} ({postal}), but the item location chosen on its eBay form is "
                f"somewhere else. Choose a {name} location on the eBay form, or clear it.",
                "ebay_specifics.merchantLocationKey",
            )
        return own
    here = [row["id"] for row in rows if row["postal_code"] == postal]
    if f"zip-{postal}" in here:
        return f"zip-{postal}"
    if here:
        return here[0]
    return (await _create_ship_from_location(client, postal))["id"]


def assert_item_location(saved: dict, expected: str | None, snapshot: dict | None) -> None:
    """Stop when eBay holds another item location than the one the item's stock location needs."""
    if expected is None:
        return
    held = str((saved or {}).get("merchantLocationKey") or "")
    if held != expected:
        name = str((stock_location(snapshot) or {}).get("name") or "its stock location")
        raise ValueError(f"eBay saved a different item location than {name}. Nothing was published. "
                         "Check the item location on eBay, then List again.")


async def listing_choices(client: EbayClient, snapshot: dict | None = None) -> dict[str, str]:
    profiles = await listing_profiles(client)
    defaults = {**(await asyncio.to_thread(get_ebay_listing_defaults)),
                **{LISTING_CHOICE_KEYS[key]: value for key, value in own_listing_choices(snapshot).items()}}
    chosen = {
        "fulfillmentPolicyId": _pick(profiles["fulfillment"], defaults.get("fulfillment_policy_id")),
        "paymentPolicyId": _pick(profiles["payment"], defaults.get("payment_policy_id")),
        "returnPolicyId": _pick(profiles["return"], defaults.get("return_policy_id")),
    }
    stocked = await stock_location_key(client, snapshot)
    if stocked is not None:
        chosen["merchantLocationKey"] = stocked
        return chosen
    locations = profiles["locations"]
    if not locations and await asyncio.to_thread(_ship_from_postal_code):
        locations = [await _create_ship_from_location(client)]
    chosen["merchantLocationKey"] = _pick(locations, defaults.get("merchant_location_key"))
    return chosen


def best_offer_terms(form: dict, price: str, listing: dict | None = None) -> dict:
    """Best Offer for create and update. The seller's prices win; otherwise accept at list - $2 and decline under list - $4."""
    from anteroom.services.vendoo_marketplace_fields import best_offer_enabled, offer_floors

    ebay = (listing or {}).get("ebay_specifics")
    if not isinstance(ebay, dict):
        ebay = {}
    chosen = ebay.get("bestOffer")
    if not isinstance(chosen, dict):
        chosen = {}
    fixed = ((form.get("specifics") or {}).get("pricingFormatDetails") or {}).get("fixedPrice") or {}
    if not best_offer_enabled(chosen) or fixed.get("allowBestOffer") is False and not chosen:
        return {"bestOfferEnabled": False}
    if chosen and not best_offer_enabled(chosen):
        return {"bestOfferEnabled": False}
    floors = offer_floors(price) or ("", "")

    def _amount(raw) -> Decimal | None:
        try:
            amount = Decimal(str(raw or "").replace("$", "").replace(",", "").strip())
        except ArithmeticError:
            return None
        return amount if amount > 0 else None

    def _seller_amount(*keys: str) -> Decimal | None:
        for key in keys:
            if key not in chosen:
                continue
            if str(chosen.get(key) or "").strip() == "":
                return None
            return _amount(chosen.get(key))
        return None

    seller_accept = _seller_amount("autoAcceptPrice")
    seller_minimum = _seller_amount("minimumOfferPrice", "autoDeclinePrice")
    accept = seller_accept if "autoAcceptPrice" in chosen else _amount(fixed.get("acceptOffersOfAtLeast")) or _amount(floors[0])
    minimum = seller_minimum if any(key in chosen for key in ("minimumOfferPrice", "autoDeclinePrice")) \
        else _amount(fixed.get("declineOffersLowerThan")) or _amount(floors[1])
    # A formula floor on the wrong side of a price the seller set is left off.
    if seller_accept is not None and seller_minimum is None and minimum is not None and not minimum < seller_accept:
        minimum = None
    if seller_minimum is not None and seller_accept is None and accept is not None and not seller_minimum < accept:
        accept = None
    if accept is not None and minimum is not None and not minimum < accept:
        accept = minimum = None
    price_amount = _amount(price)
    parsed: dict[str, Decimal] = {}
    if accept is not None and price_amount is not None and accept < price_amount:
        parsed["autoAcceptPrice"] = accept
    if minimum is not None and price_amount is not None and minimum < price_amount:
        parsed["autoDeclinePrice"] = minimum
    terms: dict = {"bestOfferEnabled": True}
    for name, amount in parsed.items():
        terms[name] = {"value": format(amount.quantize(Decimal("0.01")), "f"), "currency": "USD"}
    return terms


def _best_offer_xml(item, terms: dict) -> None:
    """Trading API Best Offer on a listing that has no inventory offer."""
    from xml.etree import ElementTree as ET

    details = ET.SubElement(item, "BestOfferDetails")
    ET.SubElement(details, "BestOfferEnabled").text = "true" if terms.get("bestOfferEnabled") else "false"
    if not terms.get("bestOfferEnabled"):
        return
    listing = None
    for name, tag in (("autoAcceptPrice", "BestOfferAutoAcceptPrice"), ("autoDeclinePrice", "MinimumBestOfferPrice")):
        value = (terms.get(name) or {}).get("value")
        if not value:
            continue
        if listing is None:
            listing = ET.SubElement(item, "ListingDetails")
        node = ET.SubElement(listing, tag)
        node.set("currencyID", "USD")
        node.text = value


async def _complete_aspects(client: EbayClient, category_id: str, aspects: dict[str, list[str]]) -> dict[str, list[str]]:
    """The listing's aspects, matched against eBay's own for this leaf (``marketplace_schemas``).

    Only eBay's aspects are sent, under its exact names: a value is matched
    loosely to eBay's spelling, a multi-value aspect is split into its values,
    and a single-value one keeps its first. Every required aspect still missing
    or invalid is reported at once, under eBay's name, as fields the seller (or
    chat) can fill.
    """
    schema = await marketplace_schemas.ebay_aspects(client, category_id)
    return _match_aspects(schema, aspects, category_id=category_id)[0]


def apply_custom_aspect(aspects: dict, fields: dict) -> dict:
    """Keep the seller's custom item specific after matching, which only keeps eBay's own aspects."""
    custom = fields.get("custom_aspect")
    if isinstance(custom, dict) and str(custom.get("name") or "").strip() and str(custom.get("value") or "").strip():
        return {**aspects, str(custom["name"]).strip(): [str(custom["value"]).strip()]}
    return aspects


def tagged_jeans_size_issue(size: str) -> str:
    return (f"eBay doesn’t offer tagged size {size} for these category choices. "
            "Keep the tag size in General and check the eBay category and Size Type.")


def _match_aspects(
    schema: list[dict], aspects: dict[str, list[str]], *, category_id: str = "",
) -> tuple[dict[str, list[str]], list[dict]]:
    """Prepare aspect names and advisory issues; eBay decides whether to accept values."""
    given = {_aspect_key(name): values for name, values in aspects.items()}
    completed: dict[str, list[str]] = {}
    problems: list[tuple[str, str]] = []
    for field in schema:
        name = field["name"]
        parent_answers = {row["name"]: given.get(_aspect_key(row["name"]), []) for row in schema}
        allowed = [value["label"] for value in marketplace_schemas.aspect_options(field, parent_answers)]
        values = list(given.get(_aspect_key(name)) or [])
        values = _split_values(values, allowed)[:MAX_ASPECT_VALUES] if field["multi"] else values[:1]
        if name == "Size" and values and is_tagged_jeans_size(category_id, values[0]):
            size_type = (given.get("sizetype") or [""])[0]
            spelled = ebay_size_for_type(values[0], size_type)
            if spelled in allowed:
                completed[name] = [spelled]
            else:
                problems.append((name, tagged_jeans_size_issue(values[0])))
            continue
        constrained = {value["label"] for value in field["values"] if value.get("constraints")}
        if any(value in constrained and value not in allowed for value in values):
            problems.append((name, f"Choose {name} for the selected parent aspects."))
        if field["mode"] == "selection" and values:
            matched = [_choice(value, allowed) for value in values]
            if not all(matched) and field["required"]:
                problems.append((name, f"Choose one of eBay's values for {name}."))
            values = [matched_value or value for matched_value, value in zip(matched, values, strict=True)]
        elif allowed and values:
            # Free text still reads best in eBay's own spelling, when one is the same value.
            near = _aspect_key(name) not in _IDENTITY_ASPECTS
            values = list(dict.fromkeys(_choice(value, allowed, near=near) or value for value in values))
        limit = field.get("max_length")
        if limit and any(len(value) > limit for value in values):
            if field["required"]:
                problems.append((name, f"eBay takes at most {limit} characters for {name}."))
        if field["required"] and not values:
            unknown = next((choice for choice in allowed if choice.casefold() == "does not apply"), None)
            if unknown:
                values = [unknown]
            else:
                problems.append((name, f"eBay needs {name}."))
                continue
        if values:
            completed[name] = values
    return completed, [{"field": f"ebay_specifics.{name}", "message": message} for name, message in problems]


def _loose(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).casefold())


def _choice(value: str, allowed: list[str], *, near: bool = True) -> str | None:
    """eBay's own spelling of the value: same letters, then singular, then the one choice that contains it."""
    wanted = _loose(value)
    if not wanted:
        return None
    for same in (lambda choice: _loose(choice) == wanted, lambda choice: _loose(choice).rstrip("s") == wanted.rstrip("s")):
        hit = next((choice for choice in allowed if same(choice)), None)
        if hit:
            return hit
    if not near:
        return None
    hits = [choice for choice in allowed if wanted in _loose(choice) or (len(_loose(choice)) > 3 and _loose(choice) in wanted)]
    return hits[0] if len(hits) == 1 else None


def _split_values(values: list[str], allowed: list[str]) -> list[str]:
    """One value per item for a multi-value aspect: "Floral, Spring" is two themes unless eBay offers it whole."""
    out: list[str] = []
    for value in values:
        parts = [value] if (allowed and _choice(value, allowed)) else re.split(r"\s*(?:[,;/|]|\s&\s|\sand\s)\s*", value)
        for part in parts:
            if part.strip() and part.strip().casefold() not in {item.casefold() for item in out}:
                out.append(part.strip())
    return out


def _photo_bytes(photo) -> bytes:
    try:
        return photo_store().read(photo.stored_filename)
    except (FileNotFoundError, ValueError):
        raise missing("An eBay photo is missing from Anteroom. Restore it before listing.", "photos") from None


def _photo_upload(photo) -> dict:
    data = _photo_bytes(photo)
    if photo.mime_type not in {"image/jpeg", "image/png"}:
        raise missing("eBay photos need to be JPEG or PNG.", "photos")
    return {"field": "image", "data": base64.b64encode(data).decode("ascii"), "mime": photo.mime_type}


def ebay_picture_url(url: str) -> str:
    """The picture address inventory will accept.

    The media API appends ``?set_id=...``. Sending that query on the inventory
    item makes eBay answer 25001, a core inventory error, and save nothing.
    """
    text = str(url or "").strip().split("?", 1)[0]
    if text.startswith("https://") and " " not in text and len(text) <= 2000:
        return text
    return ""


async def _image_url(client: EbayClient, photo) -> str:
    upload = await asyncio.to_thread(_photo_upload, photo)
    uploaded = await client.request("POST", "/commerce/media/v1_beta/image/create_image_from_file", upload=upload)
    url = str(uploaded.get("imageUrl") or "")
    image_id = str(uploaded.get("imageId") or uploaded.get("fileId") or "")
    if not url and image_id:
        url = str((await client.request("GET", f"/commerce/media/v1_beta/image/{segment(image_id)}")).get("imageUrl") or "")
    picture = ebay_picture_url(url)
    if not picture:
        raise ValueError("eBay did not confirm a photo address. Check the listing before trying again.")
    return picture


def _photo_checksum(photo) -> str:
    return hashlib.sha256(_photo_bytes(photo)).hexdigest()


async def _image_urls(client: EbayClient, photos: list, binding: dict, record: RecordFn,
                      active: ActiveFn) -> list[str]:
    """eBay picture URLs in listing order. A photo already on eBay is reused only when it is the same file."""
    uploaded = {(entry.get("photo_id"), entry.get("checksum")): entry.get("url")
                for entry in binding.get("ebay_images") or [] if isinstance(entry, dict) and entry.get("url")}
    images: list[dict] = []
    for photo in photos:
        checksum = await asyncio.to_thread(_photo_checksum, photo)
        url = ebay_picture_url(uploaded.get((photo.id, checksum)) or "")
        if not url:
            if not await _is_active(active):
                raise ValueError("The eBay listing stopped before it finished. List again to continue.")
            url = await _image_url(client, photo)
        images.append({"photo_id": photo.id, "checksum": checksum, "url": url})
        # Keep earlier uploads too, so a retry after a failure does not upload them again.
        known = [entry for entry in binding.get("ebay_images") or [] if entry.get("photo_id") not in {i["photo_id"] for i in images}]
        await _record(record, {"ebay_images": images + known})
    await _record(record, {"ebay_images": images})
    return [image["url"] for image in images]


# eBay's Media API processes an uploaded video before a listing can show it.
VIDEO_WAIT_S = 240
VIDEO_POLL_S = 3
VIDEO_FIELD = "ebay_specifics.videoId"


def _video_choice(snapshot: dict) -> dict | None | Literal[False]:
    """The video this revision selects: a video, None to clear it, False when the form never touched it."""
    details = snapshot.get("ebay_specifics")
    if not isinstance(details, dict):
        details = {}
    if "videoId" not in details:
        return False
    wanted = str(details.get("videoId") or "")
    if not wanted:
        return None
    video = snapshot.get("_native_video")
    if not isinstance(video, dict) or video.get("id") != wanted or not video.get("checksum"):
        raise missing("Choose the eBay video again before listing.", VIDEO_FIELD)
    return video


async def _video_status(client: EbayClient, video_id: str) -> dict | None:
    return await _not_found(client.request("GET", f"/commerce/media/v1_beta/video/{segment(video_id)}"))


async def _video_ids(client: EbayClient, snapshot: dict, binding: dict, record: RecordFn,
                     active: ActiveFn) -> list[str]:
    """The eBay video ID for this revision. Each file is created once and uploaded only while eBay waits for it.

    A video whose create reply was lost is never attached to anything, and eBay
    removes unused videos after 30 days, so creating it again cannot change a listing.
    """
    from contextlib import ExitStack

    from anteroom.services.listing_videos import open_verified_video

    video = _video_choice(snapshot)
    if not video:
        return []
    saved = binding.get("ebay_video")
    if not isinstance(saved, dict):
        saved = {}
    video_id = str(saved.get("video_id") or "") if saved.get("checksum") == video["checksum"] else ""
    status = await _video_status(client, video_id) if video_id else None
    needs_upload = status is None or status.get("status") == "PENDING_UPLOAD"
    with ExitStack() as stack:
        video_file = await asyncio.to_thread(stack.enter_context, open_verified_video(video)) if needs_upload else None
        if not await _is_active(active):
            raise ValueError("The eBay listing stopped before it finished. List again to continue.")
        if status is None:
            # Never created for this file, or eBay removed it after 30 unused days.
            created = await client.request("POST", "/commerce/media/v1_beta/video", body={
                "title": ebay_title(snapshot) or "Listing video", "size": int(video["size_bytes"]), "classification": ["ITEM"]})
            video_id = str(created.get("videoId") or created.get("receiptId") or "")
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", video_id):
                raise EbayFailure("eBay did not confirm the video. Check the item before trying again.")
            await _record(record, {"ebay_video": {"checksum": video["checksum"], "video_id": video_id}})
            status = {"status": "PENDING_UPLOAD"}
        if status.get("status") == "PENDING_UPLOAD":
            # Upload only while eBay still waits for the file; once it has it, the status moves on.
            assert video_file is not None
            await client.request("POST", f"/commerce/media/v1_beta/video/{segment(video_id)}/upload", binary=video_file)
    return [video_id]


async def _wait_for_video(client: EbayClient, video_ids: list[str], active: ActiveFn) -> None:
    """Wait until eBay has processed the video. A blocked or failed video is never attached."""
    if not video_ids:
        return
    deadline = time.monotonic() + VIDEO_WAIT_S
    while True:
        status = await _video_status(client, video_ids[0])
        state = str((status or {}).get("status") or "")
        if status is None:
            raise ValueError("eBay no longer has this video. Try again to upload it.")
        if state == "LIVE":
            return
        if state in {"BLOCKED", "PROCESSING_FAILED"}:
            reason = "blocked it" if state == "BLOCKED" else "could not process it"
            raise missing(f"eBay {reason}. Choose another video or clear it.", VIDEO_FIELD)
        if time.monotonic() >= deadline or not await _is_active(active):
            raise ValueError("eBay is still processing the video. Try again in a few minutes; it will not be uploaded again.")
        await asyncio.sleep(VIDEO_POLL_S)


async def _confirm_video(client: EbayClient, sku: str, snapshot: dict, video_ids: list[str]) -> None:
    """Read the inventory item back: it holds exactly the selected video, or none once cleared."""
    if _video_choice(snapshot) is False:
        return
    item = await client.request("GET", f"/sell/inventory/v1/inventory_item/{segment(sku)}")
    saved = (item.get("product") or {}).get("videoIds") if isinstance(item.get("product"), dict) else None
    if sorted(str(value) for value in saved or []) != sorted(video_ids):
        raise ValueError("eBay did not keep the listing video. Check the item before trying again.")


def _listing_url(listing_id: str) -> str:
    if not re.fullmatch(r"\d{6,20}", listing_id):
        raise ValueError("eBay did not confirm the listing ID. Check eBay before listing again.")
    from anteroom.services import ebay_hosts

    return ebay_hosts.item_url(listing_id)


def condition_description(snapshot: dict, form: dict) -> str:
    details = snapshot.get("ebay_specifics") or {}
    if "conditionDescription" in details:
        return str(details["conditionDescription"] or "")
    return str((form.get("specifics") or {}).get("conditionDescription") or EBAY_CONDITION_DESCRIPTION)


def _listing_fields(snapshot: dict, form: dict) -> dict:
    from anteroom.services.seller_overrides import marketplace_text

    title = ebay_title(snapshot)
    description = marketplace_text(snapshot, "ebay", "description").strip()
    from anteroom.services import ebay_variations
    from anteroom.services.seller_overrides import price_for

    varied = ebay_variations.has_variations(snapshot)
    try:
        quantity = int(str(snapshot.get("quantity", 1)).strip())
    except ValueError:
        quantity = 0
    if varied:
        # Each variation has its own stock; the listing's quantity is their sum.
        quantity = ebay_variations.total_quantity(snapshot) or 0
    chosen = listing_format(snapshot)
    if chosen["format"] == AUCTION:
        # The price on an auction is its optional Buy It Now.
        price = chosen["buy_it_now"] or ""
    else:
        try:
            price = dollars(money_cents(str(price_for(snapshot, "ebay"))))
        except (ValueError, ArithmeticError):
            value = price_for(snapshot, "ebay")
            price = str(value) if value is not None else ""
    category_id = ebay_category_id(snapshot)
    condition, descriptors = (
        card_condition(snapshot, category_id)
        or coin_condition(snapshot, category_id)
        or (ebay_condition(snapshot), [])
    )
    condition_note = condition_description(snapshot, form)
    fields = {"title": title, "description": description, "quantity": quantity, "price": price, "category_id": category_id,
              "condition": condition, "condition_descriptors": descriptors, "store_categories": store_category_names(snapshot),
              "condition_description": condition_note, "format": chosen, **listing_options(snapshot)}
    if varied:
        fields["variations"] = ebay_variations.plan(snapshot, price)
    return fields


async def _regional_listing_fields(snapshot: dict, form: dict) -> dict:
    region = await asyncio.to_thread(seller_region)
    return {**_listing_fields(snapshot, form), "marketplace_id": region.ebay_marketplace, "currency": region.currency}


def listing_options(snapshot: dict) -> dict:
    """The rest of eBay's listing form: subtitle, second category, start time, lot, private listing, irregular package."""
    details = snapshot.get("ebay_specifics")
    if not isinstance(details, dict):
        details = {}
    options: dict = {}
    subtitle = str(details.get("subtitle") or "").strip()
    if subtitle:
        options["subtitle"] = subtitle
    second = str(details.get("secondaryCategoryId") or "").strip()
    if second:
        options["secondary_category_id"] = second
    schedule = details.get("schedule")
    if not isinstance(schedule, dict):
        schedule = {}
    if schedule.get("enabled") in (True, "true"):
        try:
            start = datetime.fromisoformat(str(schedule.get("startAt") or "").strip())
        except ValueError:
            options["start_date"] = str(schedule.get("startAt") or "")
        else:
            start = (start if start.tzinfo else start.astimezone()).astimezone(UTC)
            options["start_date"] = start.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    lot = str(details.get("lotSize") or "").strip()
    if lot:
        options["lot_size"] = int(lot) if lot.isdigit() else lot
    if details.get("privateListing") in (True, "true"):
        options["private"] = True
    if details.get("irregularPackage") in (True, "true"):
        options["irregular"] = True
    charity = _charity(details)
    if charity:
        options["charity"] = charity
    custom_name = str(details.get("customAspectName") or "").strip()
    custom_value = str(details.get("customAspectValue") or "").strip()
    if custom_name or custom_value:
        options["custom_aspect"] = {"name": custom_name, "value": custom_value}
    return options


# eBay's charity percentage menu: 100% down to 10%, by fives.
CHARITY_PERCENTS = [str(percent) for percent in range(100, 9, -5)]


def _charity(details: dict) -> dict | None:
    """Charity and donation percentage, as eBay's offer spells them. Both, or neither."""
    charity_id = str(details.get("charityId") or "").strip()
    percent = str(details.get("donationPercent") or "").strip().rstrip("%")
    if not charity_id and not percent:
        return None
    return {"charityId": charity_id, "donationPercentage": f"{int(percent)}.0" if percent.isdigit() else percent}


@requirement("ebay")
def requirements(snapshot: dict, context: Context) -> list[dict]:
    """Advisory issues from the listing and cached schema; these never gate List."""
    form = snapshot.get("form")
    if not isinstance(form, dict):
        form = vendoo_form(snapshot, "ebay")
    found: list[dict] = []
    from anteroom.services.ebay_listing_promotion import selection

    for check in (lambda: _listing_fields(snapshot, form), lambda: package_ounces(snapshot, form),
                  lambda: selection(snapshot)):
        try:
            check()
        except ListingProblem as exc:
            found += [gap(item["field"], item["message"]) for item in exc.fields or []]
        except ValueError as exc:
            found.append(gap("listing", str(exc)))
    from anteroom.services.seller_overrides import marketplace_text

    title = " ".join(marketplace_text(snapshot, "ebay", "title").split())
    if len(title) > TITLE_MAX:
        found.append(gap("title", f"eBay titles are at most {TITLE_MAX} characters, so eBay gets: {ebay_title(snapshot)}", blocking=False))
    from anteroom.services.direct_categories import direct_category_id

    if not direct_category_id(snapshot, "ebay"):
        found.append(gap("direct_category_ids.ebay", "Choose an eBay category."))
    if context.is_leaf("ebay", direct_category_id(snapshot, "ebay")) is False:
        found.append(gap("direct_category_ids.ebay", "That eBay category has subcategories. Choose the most specific one."))
    found.extend(_cached_aspect_gaps(snapshot, form, context))
    return found


def _cached_aspect_gaps(snapshot: dict, form: dict, context: Context | None = None) -> list[dict]:
    """Advisory eBay aspect issues from the cached schema."""
    from anteroom.services.direct_categories import direct_category_id
    from anteroom.services.marketplace_schemas import EBAY_ASPECTS, ebay_schema_cache_key

    category = direct_category_id(snapshot, "ebay")
    if not re.fullmatch(r"[1-9]\d{0,14}", category):
        return []
    try:
        rows = (context or Context()).schema_rows(ebay_schema_cache_key(EBAY_ASPECTS), category)
    except Exception:  # noqa: BLE001 - a closed database only means the live check at List remains
        return []
    if not rows:
        return []
    from anteroom.services import ebay_variations

    aspects = ebay_aspects(snapshot, form)
    if ebay_variations.has_variations(snapshot):
        try:
            # An aspect the variations differ by is answered on each row, not under item specifics.
            aspects = ebay_variations.with_first_values(aspects, ebay_variations.plan(snapshot, "1.00"))
        except ListingProblem:
            pass
    _values, problems = _match_aspects(rows, aspects, category_id=category)
    return [gap(item["field"], item["message"]) for item in problems]


async def _revise_by_item_id(client: EbayClient, listing_id: str, fields: dict, terms: dict | None = None,
                             video_ids: list[str] | None = None) -> dict:
    """``video_ids`` None leaves the video alone; an empty list removes it."""
    """A pasted eBay link has an item ID and no inventory offer. Revise that listing in place."""
    from xml.etree import ElementTree as ET

    from anteroom.services.ebay_actions import owned_listing
    from anteroom.services.ebay_client import NS, trading_xml

    if fields["format"]["format"] != FIXED_PRICE:
        raise ValueError("eBay cannot change a live listing between fixed price and auction. End it on eBay and list it again.")
    before = await owned_listing(client, listing_id)
    if before["type"] != "FixedPriceItem":
        raise ValueError("Only a fixed-price eBay listing can be updated.")
    if fields["quantity"] < int(before.get("soldQuantity") or 0):
        raise ValueError("Quantity cannot be lower than the quantity already sold.")
    root = ET.Element("ReviseFixedPriceItemRequest", xmlns=NS["e"])
    if terms and terms.get("bestOfferEnabled"):
        for key, tag in (("autoAcceptPrice", "BestOfferAutoAcceptPrice"), ("autoDeclinePrice", "MinimumBestOfferPrice")):
            if not terms.get(key):
                ET.SubElement(root, "DeletedField").text = f"Item.ListingDetails.{tag}"
    condition_note_applies = fields["condition"] != "NEW" and not fields["condition_descriptors"]
    if condition_note_applies and not fields["condition_description"]:
        ET.SubElement(root, "DeletedField").text = "Item.ConditionDescription"
    if video_ids == []:
        ET.SubElement(root, "DeletedField").text = "Item.VideoDetails.VideoID"
    item = ET.SubElement(root, "Item")
    for name, value in {"ItemID": listing_id, "Title": fields["title"], "Description": description_html(fields["description"]),
                        "StartPrice": fields["price"], "Quantity": str(fields["quantity"])}.items():
        ET.SubElement(item, name).text = value
    if condition_note_applies and fields["condition_description"]:
        ET.SubElement(item, "ConditionDescription").text = fields["condition_description"]
    if terms:
        _best_offer_xml(item, terms)
    if video_ids:
        ET.SubElement(ET.SubElement(item, "VideoDetails"), "VideoID").text = video_ids[0]
    await client.request("POST", "/ws/api.dll", xml=trading_xml(root), call="ReviseFixedPriceItem")
    after = await owned_listing(client, listing_id)
    if (after["title"] != fields["title"] or str(after.get("price")) != fields["price"]
            or (video_ids is not None and sorted(after.get("videoIds") or []) != sorted(video_ids))
            or (condition_note_applies and after.get("conditionDescription", "") != fields["condition_description"])):
        raise ValueError("eBay has not confirmed the update. Check the live listing before trying again.")
    return {"ok": True, "state": "published", "listing_url": _listing_url(listing_id)}


def _dimensions(snapshot: dict) -> dict:
    """The listing's own package (Item Details), else the box in Settings."""
    sides = re.findall(r"\d+(?:\.\d+)?", str(snapshot.get("package_dimensions_in") or ""))
    if len(sides) == 3 and min(float(side) for side in sides) > 0:
        return {"length": float(sides[0]), "width": float(sides[1]), "height": float(sides[2]), "unit": "INCH"}
    return {**get_package_dimensions(), "unit": "INCH"}


def _inventory_body(fields: dict, aspects: dict, image_urls: list[str], snapshot: dict, form: dict,
                    video_ids: list[str] | None = None) -> dict:
    ounces = Decimal(package_ounces(snapshot, form))
    # A quoted weight is what made the inventory service answer 25001 instead of saving the item.
    weight = int(ounces) if ounces == int(ounces) else float(ounces)
    body = {
        "condition": fields["condition"],
        "conditionDescription": fields["condition_description"],
        "availability": {"shipToLocationAvailability": {"quantity": fields["quantity"]}},
        "product": {"title": fields["title"], "description": _short_description(fields["description"]),
                    "imageUrls": [picture for picture in (ebay_picture_url(url) for url in image_urls) if picture],
                    "aspects": aspects, **product_ids(snapshot)},
        "packageWeightAndSize": {
            "weight": {"value": weight, "unit": "OUNCE"},
            "dimensions": _dimensions(snapshot),
            **({"shippingIrregular": True} if fields.get("irregular") else {}),
        },
    }
    if fields.get("subtitle"):
        body["product"]["subtitle"] = fields["subtitle"]
    if fields.get("condition_descriptors"):
        body["conditionDescriptors"] = fields["condition_descriptors"]
        body.pop("conditionDescription", None)
    if video_ids:
        # eBay supports one video per listing. The item is replaced whole, so leaving it out clears it.
        body["product"]["videoIds"] = video_ids
    return body


def offer_terms(form: dict, fields: dict, snapshot: dict) -> dict | None:
    """Best Offer terms for a fixed-price offer. An auction or a listing with variations carries none."""
    if fields["format"]["format"] == AUCTION or fields.get("variations"):
        return None
    terms = best_offer_terms(form, fields["price"], snapshot)
    for field_name in ("autoAcceptPrice", "autoDeclinePrice"):
        if field_name in terms:
            terms[field_name]["currency"] = fields.get("currency", "USD")
    return terms


def _offer_body(sku: str, fields: dict, location: str | None, policies: dict) -> dict:
    chosen = fields["format"]
    currency = fields.get("currency", "USD")
    pricing = {"price": {"value": fields["price"], "currency": currency}} if fields["price"] else {}
    if chosen["format"] == AUCTION:
        pricing["auctionStartPrice"] = {"value": chosen["start"], "currency": currency}
        if chosen.get("reserve"):
            pricing["auctionReservePrice"] = {"value": chosen["reserve"], "currency": currency}
    policies = {key: value for key, value in policies.items() if value is not None}
    body = {
        "sku": sku, "marketplaceId": fields.get("marketplace_id", "EBAY_US"), "format": chosen["format"], "listingDuration": chosen["duration"],
        "includeCatalogProductDetails": False, "categoryId": fields["category_id"],
        "pricingSummary": pricing,
        "listingDescription": description_html(fields["description"]),
        "merchantLocationKey": location,
        "listingPolicies": policies,
    }
    if chosen["format"] != AUCTION:
        # eBay: an auction offer does not carry availableQuantity.
        body["availableQuantity"] = fields["quantity"]
    if fields.get("store_categories"):
        body["storeCategoryNames"] = fields["store_categories"]
    for key, name in (("secondary_category_id", "secondaryCategoryId"), ("start_date", "listingStartDate"),
                      ("lot_size", "lotSize")):
        if fields.get(key):
            body[name] = fields[key]
    if fields.get("private"):
        body["hideBuyerDetails"] = True
    if fields.get("charity"):
        body["charity"] = fields["charity"]
    return body


async def _update_live(snapshot: dict, photos: list, binding: dict, record: RecordFn,
                       active: ActiveFn, conversation_id: str = "") -> dict:
    """Replace fields on the listing that is already live. Never publishes a second one.

    Every write here is a replace, so a lost reply is safe to send again.
    """
    try:
        if not await _is_active(active):
            raise ValueError("The eBay update stopped. Check its result before trying again.")
        client = await EbayClient.connect()
        form = snapshot.get("form")
        if not isinstance(form, dict):
            form = vendoo_form(snapshot, "ebay")
        fields = await _regional_listing_fields(snapshot, form)
        listing_id = str(binding.get("listing_id") or binding.get("ebay_listing_id") or "")
        offer_id = str(binding.get("ebay_offer_id") or "")
        if not re.fullmatch(r"\d{6,20}", listing_id):
            raise ValueError("eBay has not confirmed which live listing to update.")
        if fields.get("variations") or binding.get("ebay_group_key"):
            if fields["marketplace_id"] != "EBAY_US":
                raise ValueError("Update this regional variation listing on eBay.")
            from anteroom.services import ebay_variations

            if not fields.get("variations"):
                raise ValueError("This eBay listing has variations. Keep at least two, or end it on eBay and list it again.")
            base = str(binding.get("ebay_sku") or ebay_sku(snapshot, binding, conversation_id))
            chosen = ebay_variations.assign_skus(fields["variations"], base)
            chosen = await ebay_variations.check_category(client, fields["category_id"], chosen)
            fields = {**fields, "variations": chosen}
            aspects = apply_custom_aspect(await _complete_aspects(
                client, fields["category_id"], ebay_variations.with_first_values(ebay_aspects(snapshot, form), chosen)), fields)
            return await ebay_variations.update_live(client, snapshot, form, fields, photos, binding, record, active, aspects)
        if not offer_id:
            if fields["marketplace_id"] != "EBAY_US":
                raise ValueError("Update this regional listing on eBay.")
            video_ids = await _video_ids(client, snapshot, binding, record, active)
            await _wait_for_video(client, video_ids, active)
            return await _revise_by_item_id(client, listing_id, fields, best_offer_terms(form, fields["price"], snapshot),
                                            None if _video_choice(snapshot) is False else video_ids)
        offer = await client.request("GET", f"/sell/inventory/v1/offer/{segment(offer_id)}")
        if offer.get("marketplaceId", "EBAY_US") != fields["marketplace_id"]:
            raise ValueError("This offer belongs to another eBay marketplace. Select its seller region before updating.")
        current_id = str((offer.get("listing") or {}).get("listingId") or "")
        if offer.get("status") != "PUBLISHED" or current_id != listing_id:
            raise ValueError("This eBay offer is not the live listing. Check eBay before updating it.")
        if offer.get("format", FIXED_PRICE) != fields["format"]["format"]:
            raise ValueError("eBay cannot change a live listing between fixed price and auction. End it on eBay and list it again.")
        aspects = apply_custom_aspect(await _complete_aspects(client, fields["category_id"], ebay_aspects(snapshot, form)), fields)
        sku = str(offer.get("sku") or binding.get("ebay_sku") or "")
        if not sku:
            raise ValueError("eBay did not return this listing's SKU. Check eBay before updating it.")
        await _record(record, {"ebay_sku": sku, "ebay_offer_id": offer_id, "ebay_listing_id": listing_id})
        image_urls = await _image_urls(client, photos, binding, record, active)
        video_ids = await _video_ids(client, snapshot, binding, record, active)
        await _wait_for_video(client, video_ids, active)
        inventory_body = await asyncio.to_thread(_inventory_body, fields, aspects, image_urls, snapshot, form, video_ids)
        await client.request("PUT", f"/sell/inventory/v1/inventory_item/{segment(sku)}",
                             body=inventory_body)
        await _confirm_video(client, sku, snapshot, video_ids)
        policies = offer.get("listingPolicies")
        if not isinstance(policies, dict):
            policies = {}
        own = own_listing_choices(snapshot)
        policies = {**policies, **{key: value for key, value in own.items() if key != "merchantLocationKey"},
                    "bestOfferTerms": offer_terms(form, fields, snapshot)}
        stocked = await stock_location_key(client, snapshot)
        body = _offer_body(sku, fields, stocked or own.get("merchantLocationKey") or offer.get("merchantLocationKey"), policies)
        body.pop("includeCatalogProductDetails")
        await client.request("PUT", f"/sell/inventory/v1/offer/{segment(offer_id)}", body=body)
        confirmed = await client.request("GET", f"/sell/inventory/v1/offer/{segment(offer_id)}")
        assert_item_location(confirmed, stocked, snapshot)
        confirmed_id = str((confirmed.get("listing") or {}).get("listingId") or "")
        if confirmed.get("status") != "PUBLISHED" or confirmed_id != listing_id:
            raise ValueError("eBay has not confirmed the update on the same listing. Check eBay before trying again.")
        return {"ok": True, "state": "published", "listing_url": _listing_url(listing_id)}
    except Exception as exc:
        return _failure(exc, None)


async def execute(action: str, snapshot: dict, photos: list, binding: dict,
                  record: RecordFn, active: ActiveFn, *, confirm: bool = False,
                  conversation_id: str = "", promotion_mode: PromotionMode = "leave") -> dict:
    from anteroom.services import ebay_listing_promotion

    promotion = ebay_listing_promotion.choice(snapshot)
    previous = binding.get("ebay_promotion") or {}
    should_apply = confirm is True and promotion_mode == "confirm" and ebay_listing_promotion.has_change(action, promotion, previous)
    selected = None
    if should_apply:
        try:
            selected = ebay_listing_promotion.selection(snapshot)
        except (ListingProblem, ValueError) as exc:
            return _failure(exc, None)
    result = await _execute_listing(action, snapshot, photos, binding, record, active, confirm=confirm,
                                    conversation_id=conversation_id)
    if should_apply and result.get("state") == "published":
        return await _apply_promotion(result, selected, previous, record, active)
    if confirm and promotion_mode in {"leave", "recreate"} and action == "list" and result.get("state") == "published":
        applied = snapshot.get("_recreate_ebay_promotion")
        if (promotion_mode == "recreate" and promotion.get("enabled") is True and applied
                and str(result["listing_url"]).rsplit("/", 1)[-1] != applied["listing_id"]):
            selected = applied["campaign_id"], Decimal(applied["applied_rate"])
            return await _apply_promotion(result, selected, {}, record, active, account_id=applied["account_id"])
        if promotion.get("enabled") is True or previous:
            return {**result, "warning": ebay_listing_promotion.NO_APPLIED_PROMOTION}
    return result


async def _apply_promotion(result: dict, selected: tuple[str, Decimal] | None, previous: dict,
                           record: RecordFn, active: ActiveFn, *, account_id: str | None = None) -> dict:
    from anteroom.services import ebay_listing_promotion

    listing_id = str(result["listing_url"]).rsplit("/", 1)[-1]
    if not selected and previous.get("listing_id") != listing_id:
        return result
    try:
        async with asyncio.timeout(45):
            if not await _is_active(active):
                raise EbayFailure("The eBay promotion step was cancelled.")
            client = await EbayClient.connect()
            if account_id is not None and client.seller[0] != account_id:
                raise EbayFailure("This promotion belongs to a different eBay account.")
            await ebay_listing_promotion.reconcile(
                client, listing_id, selected, previous,
                lambda values: _record(record, values), lambda: _is_active(active))
    except (Exception, asyncio.CancelledError):  # noqa: BLE001 - publication already confirmed
        return {**result, "warning": ebay_listing_promotion.UNCONFIRMED}
    return result


async def _execute_listing(action: str, snapshot: dict, photos: list, binding: dict,
                           record: RecordFn, active: ActiveFn, *, confirm: bool,
                           conversation_id: str) -> dict:
    if action == "update":
        if confirm is not True:
            return failure("Confirm updating the live eBay listing.", "rejected", safe=True)
        return await _update_live(snapshot, photos, binding, record, active, conversation_id)
    pending: str | None = None
    try:
        if action not in {"list", "save_draft"} or (action == "list" and confirm is not True):
            raise ValueError("Confirm listing on eBay.")
        if not await _is_active(active):
            raise ValueError("The eBay listing stopped before it started.")
        client = await EbayClient.connect()
        form = snapshot.get("form")
        if not isinstance(form, dict):
            form = vendoo_form(snapshot, "ebay")
        fields = await _regional_listing_fields(snapshot, form)
        if fields.get("variations"):
            if fields["marketplace_id"] != "EBAY_US":
                raise ValueError("Create this regional variation listing on eBay.")
            from anteroom.services import ebay_variations

            chosen = ebay_variations.assign_skus(fields["variations"], ebay_sku(snapshot, binding, conversation_id))
            chosen = await ebay_variations.check_category(client, fields["category_id"], chosen)
            fields = {**fields, "variations": chosen}
            aspects = apply_custom_aspect(await _complete_aspects(
                client, fields["category_id"], ebay_variations.with_first_values(ebay_aspects(snapshot, form), chosen)), fields)
            in_flight: dict = {"write": None}
            try:
                return await ebay_variations.execute(action, client, snapshot, form, fields, photos, binding, record, active,
                                                     conversation_id, in_flight, aspects)
            finally:
                pending = in_flight["write"]
        aspects = apply_custom_aspect(await _complete_aspects(client, fields["category_id"], ebay_aspects(snapshot, form)), fields)
        choices = await listing_choices(client, snapshot)
        sku = ebay_sku(snapshot, binding, conversation_id)
        if not binding.get("ebay_inventory_written") and sku != item_key(conversation_id):
            # The seller's own SKU may already name another item on eBay. Never overwrite it.
            if await _not_found(client.request("GET", f"/sell/inventory/v1/inventory_item/{segment(sku)}")) is not None:
                raise missing(f"eBay already has an item with SKU {sku}. Give this item its own SKU, then List again.", "sku")
        kind = fields["format"]["format"]
        offer = await _offer_for(client, sku, binding, kind)
        if offer:
            await _record(record, {"ebay_sku": sku, "ebay_offer_id": str(offer.get("offerId") or binding["ebay_offer_id"])})
            live = await _published(offer, record)
            if live:
                return live
        image_urls = await _image_urls(client, photos, binding, record, active)
        video_ids = await _video_ids(client, snapshot, binding, record, active)
        # Save Draft and List both wait: eBay attaches only a processed video.
        await _wait_for_video(client, video_ids, active)
        # From here eBay may hold an inventory item under this SKU, and it is this item's.
        await _record(record, {"ebay_sku": sku, "ebay_inventory_written": True})
        inventory_body = await asyncio.to_thread(_inventory_body, fields, aspects, image_urls, snapshot, form, video_ids)
        await client.request("PUT", f"/sell/inventory/v1/inventory_item/{segment(sku)}",
                             body=inventory_body)
        await _confirm_video(client, sku, snapshot, video_ids)
        body = _offer_body(sku, fields, choices["merchantLocationKey"], {
            "fulfillmentPolicyId": choices["fulfillmentPolicyId"], "paymentPolicyId": choices["paymentPolicyId"],
            "returnPolicyId": choices["returnPolicyId"], "bestOfferTerms": offer_terms(form, fields, snapshot),
        })
        offer_id = str((offer or {}).get("offerId") or "")
        if offer_id:
            # The offer from an earlier List: bring it up to date, then publish it.
            await client.request("PUT", f"/sell/inventory/v1/offer/{segment(offer_id)}", body=body)
        else:
            pending = "offer"
            created = await client.request("POST", "/sell/inventory/v1/offer", body=body)
            offer_id = str(created.get("offerId") or "")
            if not offer_id:
                raise EbayFailure("eBay did not confirm the offer. Check eBay before listing again.")
            await _record(record, {"ebay_offer_id": offer_id})
            pending = None
        if action == "save_draft":
            # Saved on eBay, not listed: an unpublished offer buyers cannot see. Read it back.
            saved = await client.request("GET", f"/sell/inventory/v1/offer/{segment(offer_id)}")
            differences = offer_differences(saved, sku, fields)
            if differences:
                raise ValueError(f"eBay saved different values for: {', '.join(differences)}. Check the item before listing.")
            return {"ok": True, "state": "draft"}
        if stock_location(snapshot) is not None:
            # Read the item location back before anything goes live.
            assert_item_location(await client.request("GET", f"/sell/inventory/v1/offer/{segment(offer_id)}"),
                                 choices["merchantLocationKey"], snapshot)
        if not await _is_active(active):
            raise ValueError("The eBay listing stopped before it was published. List again to publish it.")
        pending = "publish"
        published = await client.request("POST", f"/sell/inventory/v1/offer/{segment(offer_id)}/publish", body={})
        listing_id = str(published.get("listingId") or "")
        url = _listing_url(listing_id)
        await _record(record, {"ebay_listing_id": listing_id})
        return {"ok": True, "state": "published", "listing_url": url}
    except Exception as exc:
        return _failure(exc, pending)


async def check(binding: dict, snapshot: dict | None = None, record: RecordFn | None = None) -> dict:
    """Read what eBay has for this item. Never writes."""
    record = record or (lambda values: None)
    try:
        sku = str(binding.get("ebay_sku") or "")
        if not sku:
            # The SKU is saved before anything is written.
            return resumable("Nothing reached eBay. List again.")
        client = await EbayClient.connect()
        from anteroom.services import ebay_variations

        if binding.get("ebay_group_key") and (snapshot is None or ebay_variations.has_variations(snapshot)):
            return await ebay_variations.check(client, binding, snapshot, record)
        if binding.get("action") == "update" and snapshot:
            return await _check_update(client, binding, snapshot)
        # The format is the revision's: a lost reply may have left an offer only eBay knows about.
        try:
            kind = listing_format(snapshot)["format"] if snapshot else FIXED_PRICE
        except ListingProblem:
            kind = FIXED_PRICE
        offer = await _offer_for(client, sku, binding, kind)
        if offer:
            await _record(record, {"ebay_offer_id": str(offer.get("offerId") or binding.get("ebay_offer_id"))})
            live = await _published(offer, record)
            if live:
                return live
            if binding.get("action") == "save_draft" and snapshot:
                form = snapshot.get("form")
                if not isinstance(form, dict):
                    form = vendoo_form(snapshot, "ebay")
                differences = offer_differences(offer, sku, _listing_fields(snapshot, form))
                if differences:
                    raise ValueError(f"eBay saved different values for: {', '.join(differences)}. Save the draft again.")
                await _confirm_video(client, sku, snapshot, _checked_video_ids(snapshot, binding))
                return {"ok": True, "state": "draft"}
            return resumable("eBay has this listing saved but not live. List again to publish it.")
        return resumable("eBay has no listing for this item. List again.")
    except Exception as exc:
        result = _failure(exc, "check")
        return {**result, "safe_to_retry": False, "error_code": "uncertain" if result["error_code"] != "signed_out" else "signed_out"}


def _same_amount(saved: object, expected: str | None) -> bool:
    value = (saved or {}).get("value") if isinstance(saved, dict) else None
    if not expected:
        return value in (None, "")
    try:
        return Decimal(str(value)) == Decimal(expected)
    except ArithmeticError:
        return False


def offer_differences(offer: dict, sku: str, fields: dict) -> list[str]:
    """What eBay's saved offer holds differently from the revision sent. Empty when it matches."""
    chosen = fields["format"]
    pricing = offer.get("pricingSummary")
    if not isinstance(pricing, dict):
        pricing = {}
    checks = {
        "SKU": offer.get("sku") == sku,
        "format": offer.get("format") == chosen["format"],
        "duration": offer.get("listingDuration") == chosen["duration"],
        "category": str(offer.get("categoryId") or "") == fields["category_id"],
        "price" if chosen["format"] == FIXED_PRICE else "Buy It Now price": _same_amount(pricing.get("price"), fields["price"] or None),
    }
    if chosen["format"] == AUCTION:
        checks["starting bid"] = _same_amount(pricing.get("auctionStartPrice"), chosen["start"])
        checks["reserve price"] = _same_amount(pricing.get("auctionReservePrice"), chosen.get("reserve"))
    else:
        checks["quantity"] = str(offer.get("availableQuantity", "")) == str(fields["quantity"])
    return [name for name, same in checks.items() if not same]


def _checked_video_ids(snapshot: dict, binding: dict) -> list[str]:
    """The video ID a check expects, from the journal of this file. Checks never upload."""
    video = _video_choice(snapshot)
    if not video:
        return []
    saved = binding.get("ebay_video")
    if not isinstance(saved, dict):
        saved = {}
    if saved.get("checksum") != video["checksum"] or not saved.get("video_id"):
        raise ValueError("eBay has not confirmed the video for this revision. Check the item before trying again.")
    return [str(saved["video_id"])]


async def _check_update(client: EbayClient, binding: dict, snapshot: dict) -> dict:
    title = ebay_title(snapshot)
    expected = dollars(money_cents(str(snapshot.get("price")))) if listing_format(snapshot)["format"] == FIXED_PRICE else ""
    offer_id = str(binding.get("ebay_offer_id") or "")
    listing_id = str(binding.get("listing_id") or binding.get("ebay_listing_id") or "")
    if not offer_id:
        from anteroom.services.ebay_actions import owned_listing

        live = await owned_listing(client, listing_id)
        if (live["title"] != title or str(live.get("price")) != expected
                or (_video_choice(snapshot) is not False and sorted(live.get("videoIds") or []) != _checked_video_ids(snapshot, binding))):
            raise ValueError("eBay has not confirmed the update. Check the live listing before trying again.")
        return {"ok": True, "state": "published", "listing_url": _listing_url(listing_id)}
    offer = await client.request("GET", f"/sell/inventory/v1/offer/{segment(offer_id)}")
    sku = str(offer.get("sku") or binding.get("ebay_sku") or "")
    item = await client.request("GET", f"/sell/inventory/v1/inventory_item/{segment(sku)}") if sku else {}
    product = item.get("product")
    if not isinstance(product, dict):
        product = {}
    chosen = listing_format(snapshot)
    if chosen["format"] == AUCTION:
        same_price = _same_amount((offer.get("pricingSummary") or {}).get("auctionStartPrice"), chosen["start"])
    else:
        same_price = str((offer.get("pricingSummary") or {}).get("price", {}).get("value") or "") == expected
    if product.get("title") != title or not same_price:
        raise ValueError("eBay has not confirmed the update. Check the live listing before trying again.")
    if _video_choice(snapshot) is not False and sorted(map(str, product.get("videoIds") or [])) != _checked_video_ids(snapshot, binding):
        raise ValueError("eBay has not confirmed the listing video. Check the live listing before trying again.")
    listing_id = str((offer.get("listing") or {}).get("listingId") or listing_id)
    if offer.get("status") == "PUBLISHED" and listing_id:
        return {"ok": True, "state": "published", "listing_url": _listing_url(listing_id)}
    raise ValueError("eBay has not confirmed this listing is live. Check eBay before listing again.")


async def check_relist_readiness(snapshot: dict, binding: dict, conversation_id: str) -> None:
    """Verify required eBay item specifics and SKU availability before Auto-Relist ends the live listing."""
    client = await EbayClient.connect()
    form = snapshot.get("form")
    if not isinstance(form, dict):
        form = vendoo_form(snapshot, "ebay")
    fields = await _regional_listing_fields(snapshot, form)
    schema = await marketplace_schemas.ebay_aspects(client, fields["category_id"])
    if fields.get("variations"):
        if fields["marketplace_id"] != "EBAY_US":
            raise ValueError("Create this regional variation listing on eBay.")
        from anteroom.services import ebay_variations

        base = ebay_sku(snapshot, binding, conversation_id)
        chosen = ebay_variations.assign_skus(fields["variations"], base)
        chosen = await ebay_variations.check_category(client, fields["category_id"], chosen)
        effective = ebay_variations.with_first_values(ebay_aspects(snapshot, form), chosen)
        _, problems = _match_aspects(schema, effective, category_id=fields["category_id"])
        if problems:
            raise ListingProblem(problems[0]["message"], "missing_fields", fields=problems)
        if not binding.get("ebay_inventory_written"):
            group_key = str(binding.get("ebay_group_key") or base)
            await ebay_variations._not_ours(client, chosen, group_key, base == item_key(conversation_id))
        return
    effective = ebay_aspects(snapshot, form)
    _, problems = _match_aspects(schema, effective, category_id=fields["category_id"])
    if problems:
        raise ListingProblem(problems[0]["message"], "missing_fields", fields=problems)
    sku = ebay_sku(snapshot, binding, conversation_id)
    if not binding.get("ebay_inventory_written") and sku != item_key(conversation_id):
        if await _not_found(client.request("GET", f"/sell/inventory/v1/inventory_item/{segment(sku)}")) is not None:
            raise missing(f"eBay already has an item with SKU {sku}. Give this item its own SKU, then List again.", "sku")
