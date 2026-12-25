"""Import active Poshmark, Mercari and Depop listings through Chrome.

The extension reads the seller's own listings with the seller's signed-in
sessions and checks each one belongs to that account. On the web the seller's
signed-in Anteroom tab relays the same two reads to their Chrome. Nothing here writes to a
marketplace: it previews a page of listings, names the local item that already
owns each one, suggests a likely match for the seller to review, and saves new
local items through the same path as the eBay and Etsy imports.
"""
from __future__ import annotations

from difflib import SequenceMatcher
import math
import re
from types import SimpleNamespace

from rapidfuzz import fuzz as _rapidfuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.database import in_worker_session
from anteroom.models.conversation import Conversation
from anteroom.models.schema import VALID_CONDITIONS, ListingSchema
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import browser_bridge, inventory_import
from anteroom.services.chrome_sales import _LISTING_ID
from anteroom.services.marketplace_identity import listing_reference, public_listing_url

MARKETPLACES = ("poshmark", "mercari", "depop")
MATCH_THRESHOLD = 0.72
MAX_ROWS = 100
_NAMES = {"poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}

# Each marketplace's own condition, in Anteroom's words.
_CONDITIONS = {
    "poshmark": {"nwt": "New With Tags/Box", "ret": "New With Tags/Box", "uln": "Pre-Owned - Excellent",
                 "ug": "Pre-Owned - Good", "uf": "Pre-Owned - Fair", "not_nwt": "Pre-Owned - Good"},
    "mercari": {"new": "New With Tags/Box", "like new": "Pre-Owned - Excellent", "good": "Pre-Owned - Good",
                "fair": "Pre-Owned - Fair", "poor": "Poor (Major flaws)"},
    "depop": {"brand_new": "New With Tags/Box", "used_like_new": "Pre-Owned - Excellent", "used_excellent": "Pre-Owned - Excellent",
              "used_good": "Pre-Owned - Good", "used_fair": "Pre-Owned - Fair"},
}


class ChromeImportError(RuntimeError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code


def _name(marketplace: str) -> str:
    return _NAMES[marketplace]


def _check(marketplace: str) -> None:
    if marketplace not in MARKETPLACES:
        raise ChromeImportError(404, "Import through Chrome supports Poshmark, Mercari and Depop.")


def listing_id_from(marketplace: str, value: str) -> str:
    """The listing ID from a pasted link or a bare ID."""
    _check(marketplace)
    text = str(value or "").strip()
    reference = listing_reference(marketplace, text)
    candidate = reference[0] if reference else (text.lower() if marketplace == "poshmark" else text)
    if not _LISTING_ID[marketplace].fullmatch(candidate):
        raise ChromeImportError(422, f"Paste a {_name(marketplace)} listing link or ID.")
    return candidate


async def _ask(marketplace: str, message_type: str, payload: dict) -> dict:
    """One read through Cloud (when connected) or the seller's Chrome."""
    import asyncio
    from anteroom.services import cloud_marketplace, cloud_sessions
    from anteroom.services.hosted_browser_relay import ChromeReadError, relay_for
    from anteroom.services.service_context import current

    payload = {"marketplace": marketplace, **{key: value for key, value in payload.items() if value is not None}}
    context = current()
    use_cloud = context is not None and await asyncio.to_thread(cloud_sessions.has_active_session, marketplace)
    try:
        if use_cloud:
            reply = await cloud_marketplace.execute(
                marketplace,
                {"type": message_type, "payload": payload},
                timeout=120,
            )
        elif context is not None:
            reply = await relay_for(context.acting_user_id).read(message_type, payload, timeout=120)
        else:
            reply = await browser_bridge.request(SimpleNamespace(id=None), message_type, payload, timeout=120)
    except (cloud_marketplace.CloudExecutionUnavailable, cloud_sessions.CloudSessionError) as exc:
        raise ChromeImportError(503, str(exc)) from exc
    except (browser_bridge.BrowserBridgeError, ChromeReadError) as exc:
        raise ChromeImportError(503, f"{exc} Then sign in to {_name(marketplace)} in Chrome.") from exc
    if not isinstance(reply, dict):
        source = "Cloud" if use_cloud else "Chrome"
        raise ChromeImportError(502, f"{source} did not return {_name(marketplace)}'s listings.")
    if reply.get("ok") is not True:
        code = reply.get("error_code")
        status = 409 if code in {"busy", "rejected"} else 403 if code == "signed_out" else 429 if code == "rate_limited" else 502
        source = "Cloud" if use_cloud else "Chrome"
        raise ChromeImportError(status, str(reply.get("error") or f"{source} could not read {_name(marketplace)}."))
    return reply


def _price(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = round(float(value), 2)
    return number if math.isfinite(number) and 0 < number < 1_000_000 else None


def _shipping_price(value) -> float | None:
    """A shipping price, where 0 is free shipping and a missing one is not offered."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = round(float(value), 2)
    return number if math.isfinite(number) and 0 <= number < 1_000_000 else None


def _quantity(value) -> int | None:
    return value if type(value) is int and 0 <= value <= 100_000 else None


def _text(value, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


_TITLE_TOKEN_RE = re.compile(r"[a-z0-9]+")
_THRESHOLD_PCT = MATCH_THRESHOLD * 100.0


def title_tokens(text: str) -> set[str]:
    return set(_TITLE_TOKEN_RE.findall(text.lower()))


def title_similarity(a: str, b: str) -> float:
    """0 to 1: how alike two listing titles read, whatever the word order."""
    left, right = title_tokens(a), title_tokens(b)
    if not left or not right:
        return 0.0
    overlap = 2 * len(left & right) / (len(left) + len(right))
    return max(SequenceMatcher(None, " ".join(sorted(left)), " ".join(sorted(right))).ratio(), overlap)


class _MatchCandidates(list[tuple[str, str, set[str]]]):
    """Drop-in ``list`` of ``(conv_id, title, tokens)`` with precomputed search index."""

    def __init__(self, rows: list[tuple[str, str, set[str]]]) -> None:
        super().__init__(rows)
        self.sorted_texts: list[str] = []
        self.sorted_lens: list[int] = []
        self.token_lens: list[int] = []
        self.token_index: dict[str, list[int]] = {}
        for idx, (_conv_id, _title, tokens) in enumerate(rows):
            text = " ".join(sorted(tokens))
            self.sorted_texts.append(text)
            self.sorted_lens.append(len(text))
            self.token_lens.append(len(tokens))
            for tok in tokens:
                self.token_index.setdefault(tok, []).append(idx)


def match_candidates(db: Session) -> list[tuple[str, str, set[str]]]:
    rows = db.query(Conversation.id, Conversation.title).filter(Conversation.title.isnot(None)).all()
    items = [(conv_id, title, title_tokens(title)) for conv_id, title in rows if title and title.strip()]
    return _MatchCandidates(items)


def local_price(db: Session, conv_id: str) -> float | None:
    from anteroom.models.listing import Listing, ListingRevision

    row = db.execute(
        select(ListingRevision.inventory_fields, ListingRevision.listing_json)
        .join(Listing, Listing.current_revision_id == ListingRevision.id)
        .where(Listing.conversation_id == conv_id)
    ).first()
    if row is None:
        return None
    fields, raw_json = row
    if isinstance(fields, dict) and "price" in fields:
        return _price(fields.get("price"))
    return _price((raw_json or {}).get("price")) if isinstance(raw_json, dict) else None


def close_titles(title: str, items: list[tuple[str, str, set[str]]]) -> list[tuple[float, str, str]]:
    """The items whose titles read like this one, closest first, whether or not they can be suggested."""
    words = title_tokens(title)
    if not words or not items:
        return []
    query_sorted = " ".join(sorted(words))
    q_len = len(query_sorted)
    w_len = len(words)

    if isinstance(items, _MatchCandidates):
        seen: set[int] = set()
        token_index = items.token_index
        for tok in words:
            bucket = token_index.get(tok)
            if bucket:
                seen.update(bucket)
        if not seen:
            return []
        sorted_texts = items.sorted_texts
        sorted_lens = items.sorted_lens
        token_lens = items.token_lens
        scored: list[tuple[float, str, str]] = []
        for idx in seen:
            conv_id, local, tokens = items[idx]
            t_len = token_lens[idx]
            if not t_len:
                continue
            overlap = 2.0 * len(words & tokens) / (w_len + t_len)
            cand_sorted = sorted_texts[idx]
            if overlap < MATCH_THRESHOLD:
                c_len = sorted_lens[idx]
                if 2.0 * min(q_len, c_len) / (q_len + c_len) < MATCH_THRESHOLD:
                    continue
                if _rapidfuzz.ratio(query_sorted, cand_sorted) < _THRESHOLD_PCT:
                    continue
            score = max(SequenceMatcher(None, query_sorted, cand_sorted).ratio(), overlap)
            if score >= MATCH_THRESHOLD:
                scored.append((score, conv_id, local))
        scored.sort(reverse=True)
        return scored

    # Plain list passed by callers/tests: still use exact length + rapidfuzz upper bounds.
    scored_plain: list[tuple[float, str, str]] = []
    for conv_id, local, tokens in items:
        if not tokens or not (tokens & words):
            continue
        overlap = 2.0 * len(words & tokens) / (w_len + len(tokens))
        cand_sorted = " ".join(sorted(tokens))
        if overlap < MATCH_THRESHOLD:
            c_len = len(cand_sorted)
            if 2.0 * min(q_len, c_len) / (q_len + c_len) < MATCH_THRESHOLD:
                continue
            if _rapidfuzz.ratio(query_sorted, cand_sorted) < _THRESHOLD_PCT:
                continue
        score = max(SequenceMatcher(None, query_sorted, cand_sorted).ratio(), overlap)
        if score >= MATCH_THRESHOLD:
            scored_plain.append((score, conv_id, local))
    scored_plain.sort(reverse=True)
    return scored_plain


def suggested_match(
    db: Session,
    marketplace: str,
    listing_id: str,
    title: str,
    price: float | None,
    items: list[tuple[str, str, set[str]]],
    *,
    rejected: set[str] | None = None,
    precomputed_close: list[tuple[float, str, str]] | None = None,
) -> dict | None:
    """The local item that looks most like this listing and has no listing on that marketplace yet.

    Only a suggestion: the seller decides whether to link it or import a new item.
    An item the seller said is a different product than this listing is never suggested for it.
    """
    from anteroom.services import import_reviews
    from anteroom.services.marketplace_delist import listings

    hits = close_titles(title, items) if precomputed_close is None else precomputed_close
    if not hits:
        return None
    rejected_set = import_reviews.rejected_items(db, marketplace, listing_id) if rejected is None else rejected
    # Items already on this marketplace are passed over, so they never hide one that is not.
    for score, conv_id, local in hits:
        if conv_id in rejected_set or marketplace in listings(db, conv_id):
            continue
        item_price = local_price(db, conv_id)
        return {"conversation_id": conv_id, "title": local, "score": round(score, 2), "price": item_price,
                "price_differs": bool(price and item_price and abs(item_price - price) > max(1.0, price * 0.1))}
    return None


async def active_listings(marketplace: str, cursor: str | None) -> dict:
    _check(marketplace)
    reply = await _ask(marketplace, "marketplace.import.page", {"cursor": cursor})
    raw = reply.get("rows")
    if not isinstance(raw, list):
        raise ChromeImportError(502, f"Chrome did not return {_name(marketplace)}'s listings.")
    return await in_worker_session(_page, marketplace, reply, raw)


def _page(db: Session, marketplace: str, reply: dict, raw: list) -> dict:
    from anteroom.services import import_reviews

    items = match_candidates(db)
    valid_entries: list[dict] = [
        entry for entry in raw[:MAX_ROWS]
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and _LISTING_ID[marketplace].fullmatch(entry["id"])
    ]
    listing_ids = [entry["id"] for entry in valid_entries]
    owners_by_id = inventory_import.owners_for_listings(db, marketplace, listing_ids)
    rejected_by_id = import_reviews.rejected_items_for_listings(db, marketplace, listing_ids)
    rows = []
    for entry in valid_entries:
        listing_id = entry["id"]
        title = _text(entry.get("title"), 255) or listing_id
        price = _price(entry.get("price"))
        reason, existing_id, match = None, None, None
        owner_ids = owners_by_id.get(listing_id) or []
        if len(owner_ids) > 1:
            reason = "This listing matches more than one Anteroom item. Resolve the duplicate inventory first."
        elif len(owner_ids) == 1:
            existing_id = owner_ids[0]
        if price is None and not reason:
            reason = "This import supports listings priced in USD."
        if not existing_id and not reason:
            match = suggested_match(
                db, marketplace, listing_id, title, price, items,
                rejected=rejected_by_id.get(listing_id, set()),
            )
        rows.append({"id": listing_id, "title": title, "url": public_listing_url(marketplace, listing_id),
                     "price": f"{price:.2f}" if price is not None else None, "quantity": _quantity(entry.get("quantity")),
                     "reason": reason, "conversation_id": existing_id, "match": match})
    next_cursor = reply.get("next_cursor")
    next_cursor = next_cursor if isinstance(next_cursor, str) and 0 < len(next_cursor) <= 300 else None
    return {"rows": rows, "total": None, "has_more": next_cursor is not None, "next_cursor": next_cursor,
            "account": _account(reply.get("account"))}


def _account(value) -> str | None:
    """The marketplace account Chrome was signed in to for a read. Extensions before 2026-11-20 do not send it."""
    return value if isinstance(value, str) and 0 < len(value) <= 64 else None


def _condition(marketplace: str, value) -> str | None:
    text = _text(value, 60)
    if not text:
        return None
    mapped = _CONDITIONS[marketplace].get(text.lower())
    if mapped:
        return mapped
    try:
        guessed = ListingSchema.validate_condition(text)
    except ValueError:
        return None
    return guessed if guessed in VALID_CONDITIONS else None


def snapshot(marketplace: str, listing: dict) -> tuple[dict, list[str]]:
    """The local listing for a marketplace listing Chrome has already checked belongs to the seller."""
    title = _text(listing.get("title"), 255)
    price = _price(listing.get("price"))
    if len(title) > 80:
        # Anteroom's titles are at most 80 characters; the full title stays in the description.
        title = title[:80].rsplit(" ", 1)[0].rstrip(" ,-") or title[:80]
    if not title:
        raise ChromeImportError(409, f"{_name(marketplace)} did not return a title for this listing.")
    if price is None or listing.get("currency") != "USD":
        raise ChromeImportError(409, "This import supports listings priced in USD.")
    quantity = _quantity(listing.get("quantity"))
    category = _text(listing.get("category_path"), 300)
    category_id = _text(listing.get("category_id"), 120)
    condition = _condition(marketplace, listing.get("condition"))
    out: dict = {"title": title, "description": _text(listing.get("description"), 20000), "price": price,
                 "quantity": quantity if quantity and quantity > 0 else 1}
    for key, limit in (("brand", 120), ("size", 80), ("sku", 80)):
        value = _text(listing.get(key), limit)
        if value:
            out[key] = value
    if condition:
        out["condition"] = condition
    colors = [_text(color, 40) for color in listing.get("colors") or [] if _text(color, 40)]
    for key, color in zip(("primaryColor", "secondaryColor"), colors, strict=False):
        out[key] = color
    department = _text(listing.get("department"), 40)
    if department:
        out["department"] = department
    if category:
        out["category_path"] = category
        out["marketplace_categories"] = {marketplace: category}
    if category_id:
        out["marketplace_category_ids"] = {marketplace: category_id}
        # The marketplace's own category is the one its tab shows.
        if marketplace in {"poshmark", "depop", "mercari"}:
            out["direct_category_ids"] = {marketplace: category_id}
    if marketplace == "mercari":
        specifics = _mercari_specifics(listing.get("mercari_specifics"))
        if specifics:
            out["mercari_specifics"] = specifics
            # Each one is the seller's own Mercari answer, kept as a seller field.
            out["seller_fields"] = sorted(f"mercari_specifics.{key}" for key in specifics)
        package = specifics.get("package") or {}
        if "pounds" in package:
            out["weight_lb"], out["weight_oz"] = package["pounds"], math.ceil(package["ounces"])
        if all(key in package for key in ("length", "width", "height")):
            out["package_dimensions_in"] = "x".join(f"{package[key]:g}" for key in ("length", "width", "height"))
    if marketplace == "poshmark" and isinstance(listing.get("poshmark"), dict):
        _poshmark_fields(out, listing["poshmark"], category_id)
    if marketplace == "depop":
        _depop_fields(listing, out)
    photos = [url for url in listing.get("photos") or [] if isinstance(url, str) and url.startswith("https://")]
    return out, photos


def _size(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return value if math.isfinite(number) and 0 <= number <= 10_000 else None


def _mercari_specifics(raw) -> dict:
    """The Mercari tab's answers Chrome read from the item, each checked against what Mercari's form accepts."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    if raw.get("condition") in {"1", "2", "3", "4", "5"}:
        out["condition"] = raw["condition"]
    for key in ("nativeSizeId", "shippingClassId"):
        if isinstance(raw.get(key), str) and re.fullmatch(r"[1-9]\d{0,9}", raw[key]):
            out[key] = raw[key]
    if raw.get("noBrand") is True:
        out["noBrand"] = True
    if raw.get("shippingMethod") in {"MERCARI", "SOYO"}:
        out["shippingMethod"] = raw["shippingMethod"]
    if raw.get("shippingPayerId") in (1, 2):
        out["shippingPayerId"] = raw["shippingPayerId"]
    if isinstance(raw.get("shipsFrom"), str) and re.fullmatch(r"\d{5}", raw["shipsFrom"]):
        out["shipsFrom"] = raw["shipsFrom"]
    package: dict = raw["package"] if isinstance(raw.get("package"), dict) else {}
    pack: dict = {}
    pounds, ounces = _size(package.get("pounds")), _size(package.get("ounces"))
    if pounds is not None and ounces is not None and ounces < 16:
        pack.update(pounds=int(pounds), ounces=ounces)
    if package.get("fitsShoebox") in {"yes", "no"}:
        pack["fitsShoebox"] = package["fitsShoebox"]
    sides = {key: _size(package.get(key)) for key in ("length", "width", "height")}
    if pack.get("fitsShoebox") == "no" and all(sides.values()):
        pack.update(sides)
    elif pack.get("fitsShoebox") == "no" and package.get("skipDimensions") is True:
        pack["skipDimensions"] = True
    if pack:
        out["package"] = pack
    smart = raw.get("smartPricing")
    if isinstance(smart, dict) and isinstance(smart.get("enabled"), bool):
        out["smartPricing"] = {"enabled": smart["enabled"]}
        minimum = _price(smart.get("minimumPrice"))
        if smart["enabled"] and minimum is not None:
            out["smartPricing"]["minimumPrice"] = minimum
    return out


def _poshmark_fields(out: dict, post: dict, category_id: str) -> None:
    """The rest of Poshmark's form, under the keys its tab and List read, so an update sends the same values back.

    Each one is the seller's own Poshmark answer, kept as a seller field.
    """
    from anteroom.services.poshmark_form import CONDITIONS, imported_inventory

    specifics: dict = {}
    if post.get("availability") in {"available", "not_for_sale", "coming_soon"}:
        specifics["availability"] = post["availability"]
    if post.get("condition") in CONDITIONS:
        specifics["condition"] = post["condition"]
    colors = [_text(color, 40) for color in post.get("colors") or [] if _text(color, 40)]
    specifics["colors"] = colors[:2]
    specifics["styleTags"] = [_text(tag, 25) for tag in post.get("style_tags") or [] if _text(tag, 25)][:3]
    original = _price(post.get("original_price"))
    specifics["originalPrice"] = original or 0
    discount = post.get("shipping_discount_id")
    specifics["shippingDiscountId"] = discount if isinstance(discount, str) and re.fullmatch(r"[a-f0-9]{24}", discount) else ""
    specifics["poshmarkSku"] = _text(post.get("sku"), 80)
    specifics["sellerNotes"] = _text(post.get("other_info"), 2000)
    smart = post.get("smart_sell")
    if not isinstance(smart, dict):
        smart = {}
    minimum = _price(smart.get("minimum_price"))
    specifics["smartSell"] = {"enabled": smart.get("enabled") is True and minimum is not None,
                              **({"minimumPrice": minimum} if minimum is not None else {})}
    sizes = [size for size in post.get("sizes") or [] if isinstance(size, dict)]
    rows = imported_inventory(category_id, [
        {"size_id": _text(size.get("size_id"), 80), "size_set_tags": [_text(tag, 40) for tag in size.get("size_set_tags") or []],
         "size_system": _text(size.get("size_system"), 10) or "us", "quantity": _quantity(size.get("quantity")) or 0,
         "sku": _text(size.get("sku"), 80)} for size in sizes])
    if len(rows) == 1 and rows[0]["sizeSetId"] not in {"", "custom"} and not rows[0]["sku"]:
        # One size keeps only the size, so its quantity follows General's (a sale elsewhere lowers it).
        specifics["sizeSetId"], specifics["nativeSizeId"] = rows[0]["sizeSetId"], rows[0]["sizeId"]
    elif rows:
        specifics["inventoryRows"] = rows
    if rows:
        systems = {_text(size.get("size_system"), 10).lower() for size in sizes} - {""}
        if len(systems) == 1 and systems != {"us"}:
            specifics["sizeSystem"] = systems.pop()
    multi = post.get("multi_item")
    if isinstance(multi, bool):
        specifics["multiItem"] = "true" if multi else "false"
    cost = _price(post.get("cost"))
    if cost is not None:
        out["cost"] = cost
    out["poshmark_specifics"] = specifics
    out["seller_fields"] = sorted(f"poshmark_specifics.{key}" for key in specifics)


def _texts(value, limit: int, most: int) -> list[str]:
    rows = [_text(item, limit) for item in value] if isinstance(value, list) else []
    return list(dict.fromkeys(item for item in rows if item))[:most]


def _depop_fields(listing: dict, out: dict) -> None:
    """Every Depop form field the listing has, under the keys its tab and List read.

    Depop sends its own ids for style, age and source; the tab shows the sell
    page's names for them. An id the captured catalog does not name is kept,
    since List matches Depop's ids as well as its names.
    """
    from anteroom.services import depop_form

    names = {key: {value: label for label, value in options.items()}
             for key, options in depop_form.catalog()["fixed_option_values"].items()}
    specifics: dict = {}
    condition = _text(listing.get("condition"), 40)
    if condition in names["condition"]:
        specifics["condition"] = condition
    colours = [colour for colour in _texts(listing.get("colors"), 40, 2) if colour in names["colour"]]
    if colours:
        specifics["colour"] = colours
    for key, most in (("style", 3), ("age", 1), ("source", 2)):
        values = [names[key].get(value, value) for value in _texts(listing.get(key), 60, most)]
        if values:
            specifics[key] = values
    raw = listing.get("attributes")
    attributes = {key: values for key, value in raw.items()
                  if isinstance(key, str) and re.fullmatch(r"[a-z0-9-]{1,60}", key) and (values := _texts(value, 60, 10))
                  } if isinstance(raw, dict) else {}
    if attributes:
        specifics["attributes"] = attributes
    parcel = _text(listing.get("parcel_size"), 60)
    domestic = _shipping_price(listing.get("domestic_shipping"))
    if parcel:
        specifics["parcelSize"] = parcel
    elif domestic is not None:
        specifics["domesticShippingPrice"] = domestic
    worldwide = _shipping_price(listing.get("worldwide_shipping"))
    specifics["worldwideShipping"] = {"enabled": True, "price": worldwide} if worldwide is not None else {"enabled": False}
    if isinstance(listing.get("boost"), bool):
        specifics["boost"] = listing["boost"]
    out["depop_specifics"] = specifics
    # Depop's own values are the seller's choices: later passes keep them as they are.
    out["seller_fields"] = sorted(f"depop_specifics.{key}" for key in specifics)
    tags = [re.sub(r"[^a-z0-9_]", "", tag.lower()) for tag in _texts(listing.get("hashtags"), 40, 5)]
    if tags := list(dict.fromkeys(tag for tag in tags if tag)):
        out["tags"] = tags


async def _read(marketplace: str, listing_id: str) -> dict:
    reply = await _ask(marketplace, "marketplace.import.listing", {"listing_id": listing_id})
    listing = reply.get("listing")
    if not isinstance(listing, dict) or listing.get("id") != listing_id:
        raise ChromeImportError(409, f"{_name(marketplace)} returned a different listing. Nothing was imported.")
    return listing


def _already_imported(db: Session, marketplace: str, listing_id: str) -> dict | None:
    try:
        existing = inventory_import.owner(db, marketplace, listing_id)
    except inventory_import.ImportConflict as exc:
        raise ChromeImportError(409, str(exc)) from exc
    if not existing:
        return None
    return {"conversation_id": existing.id, "listing_id": listing_id, "reused": True, "linked": False,
            "photo_count": len(ConversationRepo(db).get_photos(existing.id)),
            "warnings": ["Already in Anteroom. Existing edits and photos were kept."]}


async def import_listing(marketplace: str, listing: str, *, unless_matched: bool = False, account: str | None = None) -> dict:
    """Create a local item for one listing, or reopen the item that already has it.

    ``account`` (import all) is the marketplace account the run began with: a listing read while Chrome is
    signed in to another one is not imported.
    """
    listing_id = listing_id_from(marketplace, listing)
    if existing := await in_worker_session(_already_imported, marketplace, listing_id):
        return existing
    read = await _read(marketplace, listing_id)
    if account is not None:
        signed_in = _account(read.get("account"))
        if signed_in is None:
            raise ChromeImportError(409, f"Update Anteroom Bridge in Chrome to 0.2.79 or later to import all your {_name(marketplace)} listings at once.")
        if signed_in != account:
            raise ChromeImportError(409, f"Chrome is signed in to a different {_name(marketplace)} account now. Nothing was imported.")
    data, photos = snapshot(marketplace, read)
    try:
        result = await inventory_import.save_owned_listing(marketplace, listing_id, data, photos, lambda: None,
                                                           unless_matched=unless_matched)
    except inventory_import.ImportConflict as exc:
        raise ChromeImportError(409, str(exc)) from exc
    return {**result, "linked": False}


async def link_listing(marketplace: str, listing: str, conversation_id: str, *,
                       deadline: float | None = None) -> dict:
    """Link a listing to an item the seller chose. The item's own edits and photos stay as they are."""
    listing_id = listing_id_from(marketplace, listing)

    async def verify() -> None:
        # The listing must still be the seller's and still for sale before it is linked.
        await _read(marketplace, listing_id)

    try:
        return await inventory_import.link_owned_listing(marketplace, listing_id, conversation_id, verify, deadline=deadline)
    except inventory_import.LinkError as exc:
        raise ChromeImportError(exc.status_code, str(exc)) from exc
