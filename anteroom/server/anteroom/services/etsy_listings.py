"""Official Etsy API listing operations, through the existing secret-holding relay.

No browser session, background publishing, or automatic write retries. Persist
each accepted ID before the next write; checks only read the shop. A check
finds a draft whose create reply was lost by its title among the shop's drafts.
"""
from __future__ import annotations

import asyncio
import html
import inspect
import re
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import Literal
from weakref import WeakKeyDictionary

import httpx

from anteroom.services.photo_store import photo_store
from anteroom.services.etsy_fields import (
    DEFAULT_ETSY_RENEWAL, sanitize_etsy_tags, etsy_eligible, etsy_renewal_raw, etsy_when_made_code, etsy_when_options,
    etsy_when_raw, etsy_when_to_store, etsy_what_raw, etsy_who_raw, is_etsy_digital_listing,
)
from anteroom.services import marketplace_accounts, marketplace_schemas, service_context
from anteroom.models.marketplace_connection import MarketplaceConnection
from anteroom.services.listing_result import ListingProblem, failure, missing, retry_after_seconds, scrub
from anteroom.services.direct_preflight import Context, gap, requirement
from anteroom.services.native_form import vendoo_form
from anteroom.services.relay_client import RelayError
from anteroom.services.vendoo_marketplace_fields import ETSY_WHAT_CODES, ETSY_WHO_CODES
from anteroom.services.vendoo_specifics import is_not_applicable

RecordFn = Callable[[dict], Awaitable[None] | None]
ActiveFn = Callable[[], Awaitable[bool] | bool]
_Profiles = dict[str, list[dict]]
_ProfileKey = tuple[str | None, str, float]
_PROFILE_TTL_SECONDS = 60
_PROFILE_CACHE_SIZE = 256


@dataclass
class _ProfileReads:
    cached: OrderedDict[_ProfileKey, tuple[float, _Profiles]] = field(default_factory=OrderedDict)
    pending: dict[_ProfileKey, asyncio.Task[_Profiles]] = field(default_factory=dict)


_profile_reads: WeakKeyDictionary[asyncio.AbstractEventLoop, _ProfileReads] = WeakKeyDictionary()
_profile_reads_lock = Lock()


async def _record(record: RecordFn, values: dict) -> None:
    result = record(values)
    if inspect.isawaitable(result):
        await result


async def _is_active(active: ActiveFn) -> bool:
    result = active()
    if inspect.isawaitable(result):
        return bool(await result)
    return bool(result)


def _resolve_etsy_connection(
    *,
    connection: MarketplaceConnection | None = None,
    connection_id: str | None = None,
) -> tuple[MarketplaceConnection, dict]:
    from anteroom.database import SessionLocal
    from anteroom.services import marketplace_connections

    with SessionLocal() as db:
        conn = marketplace_connections.resolve_connection(
            db, "etsy", connection=connection, connection_id=connection_id,
        )
    if conn is None or not re.fullmatch(r"[1-9]\d*", str(conn.account_id or "")):
        raise ValueError("Connect Etsy in Settings → Connections first.")
    account = marketplace_connections.load_connection_tokens(conn)
    if not account.get("accessToken"):
        raise ValueError("Connect Etsy in Settings → Connections first.")
    return conn, account


def _connected_shop(
    *,
    connection: MarketplaceConnection | None = None,
    connection_id: str | None = None,
) -> tuple[str, float | None]:
    conn, account = _resolve_etsy_connection(connection=connection, connection_id=connection_id)
    connected_at = account.get("connectedAt")
    return str(conn.account_id), connected_at if isinstance(connected_at, (int, float)) else None


def connected_shop_id(
    *,
    connection: MarketplaceConnection | None = None,
    connection_id: str | None = None,
) -> str:
    return _connected_shop(connection=connection, connection_id=connection_id)[0]


def listing_id(url: str | None) -> str:
    match = re.fullmatch(r"https://www\.etsy\.com/your/shops/me/listing-editor/edit/([1-9]\d*)/?", url or "")
    if not match:
        raise ValueError("Open or paste the saved Etsy draft link before checking its result.")
    return match[1]


def edit_url(item_id: str) -> str:
    if not re.fullmatch(r"[1-9]\d*", str(item_id)):
        raise ValueError("Etsy did not return a valid draft ID.")
    return f"https://www.etsy.com/your/shops/me/listing-editor/edit/{item_id}"


async def listing_profiles(*, fresh: bool = False) -> _Profiles:
    """Reuse a live read or a recent result from this seller's current connection."""
    shop_id, connected_at = connection = await asyncio.to_thread(_connected_shop)
    if connected_at is None:
        profiles = await _fetch_listing_profiles(shop_id)
    else:
        context = service_context.current()
        key = (context.seller_id if context else None, shop_id, connected_at)
        loop = asyncio.get_running_loop()
        with _profile_reads_lock:
            reads = _profile_reads.get(loop)
            if reads is None:
                reads = _profile_reads[loop] = _ProfileReads()
        cached = reads.cached.get(key)
        if not fresh and cached and time.monotonic() - cached[0] < _PROFILE_TTL_SECONDS:
            reads.cached.move_to_end(key)
            return cached[1]
        task = reads.pending.get(key)
        if task is None:
            task = asyncio.create_task(_fetch_listing_profiles(shop_id))
            reads.pending[key] = task

            def finish(done: asyncio.Task[_Profiles]) -> None:
                if reads.pending.get(key) is done:
                    reads.pending.pop(key)
                if not done.cancelled() and done.exception() is None:
                    reads.cached[key] = (time.monotonic(), done.result())
                    reads.cached.move_to_end(key)
                    if len(reads.cached) > _PROFILE_CACHE_SIZE:
                        reads.cached.popitem(last=False)

            task.add_done_callback(finish)
        profiles = await asyncio.shield(task)
    if await asyncio.to_thread(_connected_shop) != connection:
        raise ValueError("The connected Etsy shop changed. Load its shipping profiles again.")
    return profiles


async def _fetch_listing_profiles(shop_id: str) -> _Profiles:
    shipping, processing, returns = await asyncio.gather(
        marketplace_accounts.etsy_api("GET", f"shops/{shop_id}/shipping-profiles"),
        marketplace_accounts.etsy_api("GET", f"shops/{shop_id}/readiness-state-definitions", params={"limit": 100}),
        marketplace_accounts.etsy_api("GET", f"shops/{shop_id}/policies/return"),
    )
    return {
        "shipping": [{"id": str(p["shipping_profile_id"]), "title": str(p.get("title") or "Shipping profile")[:200],
                      "is_calculated": p.get("profile_type") == "calculated"}
                     for p in shipping.get("results", []) if re.fullmatch(r"[1-9]\d*", str(p.get("shipping_profile_id") or ""))],
        "processing": [{"id": str(p["readiness_state_id"]), "title": " · ".join(filter(None, [
            {"ready_to_ship": "Ready to ship", "made_to_order": "Made to order"}.get(p.get("readiness_state"), "Processing profile"),
            str(p.get("processing_days_display_label") or "")[:100]]))}
            for p in processing.get("results", []) if re.fullmatch(r"[1-9]\d*", str(p.get("readiness_state_id") or ""))],
        "returns": [{"id": str(p["return_policy_id"]), "title": _return_title(p)}
                    for p in returns.get("results", []) if re.fullmatch(r"[1-9]\d*", str(p.get("return_policy_id") or ""))],
    }


def _return_title(policy: dict) -> str:
    if not policy.get("accepts_returns") and not policy.get("accepts_exchanges"):
        return "No returns or exchanges"
    kinds = " and ".join(word for word, on in (("Returns", policy.get("accepts_returns")), ("exchanges", policy.get("accepts_exchanges"))) if on)
    days = policy.get("return_deadline")
    return f"{kinds.capitalize()} within {days} days" if days else kinds.capitalize()


def _price(value) -> Decimal:
    try:
        price = Decimal(str(value))
        if price.is_finite() and price > 0:
            rounded = price.quantize(Decimal("0.01"))
            if rounded > 0:
                return rounded
    except (InvalidOperation, ValueError):
        pass
    raise missing("Set a positive Etsy price before listing.", "price")


def _remote_price(remote: dict) -> Decimal:
    money = remote.get("price") or {}
    products = (remote.get("_inventory") or {}).get("products") or []
    if len(products) == 1 and len(products[0].get("offerings") or []) == 1:
        money = products[0]["offerings"][0].get("price") or {}
    return Decimal(str(money["amount"])) / Decimal(str(money["divisor"]))


def etsy_price(snapshot: dict):
    """The price Etsy is sent: the Etsy tab's own price, else the item price."""
    from anteroom.services.seller_overrides import price_for

    return price_for(snapshot, "etsy")


def _matches(remote: dict, snapshot: dict) -> bool:
    try:
        from anteroom.services.seller_overrides import marketplace_text

        details = snapshot.get("etsy_specifics")
        wanted_renewal = etsy_renewal_raw(details) if isinstance(details, dict) else ""
        if wanted_renewal:
            remote_renewal = etsy_renewal_raw({"should_auto_renew": remote.get("should_auto_renew")})
            if remote_renewal != wanted_renewal:
                return False
        return (html.unescape(str(remote.get("title") or "")) == etsy_title(snapshot)
                and html.unescape(str(remote.get("description") or "")) == marketplace_text(snapshot, "etsy", "description")
                and _remote_price(remote) == _price(etsy_price(snapshot)))
    except (KeyError, InvalidOperation, ValueError, ZeroDivisionError):
        return False


_ETSY_TITLE_MAX = 140
_ETSY_TITLE_SYMBOLS = frozenset("™©®")
# Etsy takes each of these at most once in a title.
_ETSY_TITLE_ONCE = "%:&+"
_ETSY_LIST_LIMITS = {"materials": (13, 45), "styles": (2, 45)}


def _title_char(ch: str) -> str:
    if ch in _ETSY_TITLE_SYMBOLS:
        return ch
    category = unicodedata.category(ch)
    if category[0] in "LP" or category in {"Nd", "Sm", "Zs"}:
        return ch
    return " " if ch.isspace() else ""


def etsy_title(snapshot: dict) -> str:
    """The title as Etsy takes it: its characters only, %:&+ once each, a letter or digit first, 140 at most.

    A longer title is cut at the last whole word; the pre-flight says so.
    """
    from anteroom.services.seller_overrides import marketplace_text

    text = "".join(_title_char(ch) for ch in unicodedata.normalize("NFC", marketplace_text(snapshot, "etsy", "title")))
    for symbol in _ETSY_TITLE_ONCE:
        first = text.find(symbol)
        if first >= 0:
            text = text[:first + 1] + text[first + 1:].replace(symbol, " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^[\W_]+", "", text)
    if len(text) > _ETSY_TITLE_MAX:
        cut = text[:_ETSY_TITLE_MAX + 1]
        text = (cut.rsplit(" ", 1)[0] if " " in cut else text[:_ETSY_TITLE_MAX]).rstrip(" -,|/:&+")
    return text


def _words(values, limit: int, max_length: int) -> list[str]:
    """Etsy materials and styles: letters, numbers and spaces only, unique, capped."""
    if isinstance(values, str):
        values = values.split(",")
    out: list[str] = []
    for value in values if isinstance(values, list) else []:
        text = re.sub(r"\s+", " ", "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in str(value or ""))).strip()
        if text and len(text) <= max_length and text.casefold() not in {item.casefold() for item in out}:
            out.append(text)
    return out[:limit]


def _form(snapshot: dict) -> dict:
    form = snapshot.get("form")
    return form if isinstance(form, dict) else vendoo_form(snapshot, "etsy")


def list_fields(snapshot: dict) -> dict[str, list[str]]:
    """Tags, materials and styles, cleaned the way Etsy takes them (the Vendoo path's tags)."""
    details = snapshot.get("etsy_specifics")
    if not isinstance(details, dict):
        details = {}
    specifics = _form(snapshot).get("specifics") or {}
    from anteroom.services.seller_overrides import is_locked

    # Tags the seller set on the Etsy tab are Etsy's; otherwise the Vendoo path's tags.
    own = details.get("tags") if is_locked(snapshot, "etsy_specifics.tags") else None
    tags = sanitize_etsy_tags(own if own is not None else (specifics.get("tags") or details.get("tags") or snapshot.get("tags")))
    materials = _words(details.get("materials") or snapshot.get("material"), *_ETSY_LIST_LIMITS["materials"])
    styles = _words(details.get("styles") or details.get("style") or snapshot.get("style"), *_ETSY_LIST_LIMITS["styles"])
    return {key: value for key, value in (("tags", tags), ("materials", materials), ("styles", styles)) if value}


def _code(raw, codes: dict[str, str]) -> str | None:
    """Etsy's code for a who-made or what-is answer, given as Etsy's code or Studio's label."""
    if isinstance(raw, bool):
        raw = "1" if raw else "0"
    text = str(raw or "").strip()
    if not text:
        return None
    if text in codes.values():
        return text
    return codes.get(re.sub(r"\s+", " ", text.lower()))


_WHO = dict(ETSY_WHO_CODES, **{"i_did": "i_did", "collective": "collective", "someone_else": "someone_else"})
# Studio's label, Vendoo's code ("0" finished, "1" supply) or Etsy's own is_supply.
_WHAT = dict(ETSY_WHAT_CODES, **{"false": "0", "true": "1", "finished product": "0", "supply": "1"})


def etsy_quantity(snapshot: dict) -> int:
    try:
        quantity = int(str(snapshot.get("quantity", 1)).strip())
    except ValueError:
        quantity = 0
    return quantity


def draft_fields(snapshot: dict, *, creating: bool, default_renewal: str | None = None) -> dict:
    from anteroom.services.seller_overrides import marketplace_text

    title, description = etsy_title(snapshot), marketplace_text(snapshot, "etsy", "description")
    raw_price = etsy_price(snapshot)
    try:
        price = str(_price(raw_price))
    except (ValueError, InvalidOperation):
        price = str(raw_price) if raw_price is not None else ""
    fields = {"title": title, "description": description, "price": price}
    # Etsy takes list fields as comma-separated values.
    fields.update({key: ",".join(values) for key, values in list_fields(snapshot).items()})
    details = snapshot.get("etsy_specifics")
    if not isinstance(details, dict):
        details = {}
    renewal = etsy_renewal_raw(details)
    if not creating:
        if renewal:
            fields["should_auto_renew"] = "true" if renewal == "Automatic" else "false"
        return fields
    if is_etsy_digital_listing(snapshot):
        raise ValueError("This listing flow supports physical Etsy items. Prepare digital files in Etsy Shop Manager.")
    who = _code(etsy_who_raw(details), _WHO)
    what = _code(etsy_what_raw(details), _WHAT)
    when = etsy_when_to_store(etsy_when_raw(details, snapshot), snapshot, etsy_when_options())
    when = etsy_when_made_code(when)
    from anteroom.services.direct_categories import direct_category_id

    category = direct_category_id(snapshot, "etsy")
    chosen_renewal = renewal or default_renewal or DEFAULT_ETSY_RENEWAL
    # Like the Vendoo path: is_supply is Etsy's "What is it?" answer, a supply or tool.
    fields.update(quantity=str(etsy_quantity(snapshot)), who_made=who or "", when_made=when, is_supply="true" if what == "1" else "false",
                  taxonomy_id=category, type="physical",
                  should_auto_renew="true" if chosen_renewal == "Automatic" else "false")
    # Only use explicit seller-selected IDs. Preparation renames these to
    # Vendoo's camelCase; the listing may still have the snake_case spelling.
    # Shipping and processing can also be completed in the native draft; never
    # choose a shop policy on the seller's behalf.
    for key, aliases in (
        ("shipping_profile_id", ("shipping_profile_id", "shippingProfileId")),
        ("return_policy_id", ("return_policy_id", "returnPolicyId")),
        ("readiness_state_id", ("readiness_state_id", "readinessStateId")),
    ):
        chosen = next((str(details.get(name) or "").strip() for name in aliases
                       if re.fullmatch(r"[1-9]\d*", str(details.get(name) or "").strip())), "")
        if chosen:
            fields[key] = chosen
    return fields


@requirement("etsy")
def requirements(snapshot: dict, context: Context) -> list[dict]:
    """What Etsy would refuse, read from the listing alone. Shop profiles are chosen in Settings."""
    if not etsy_eligible(snapshot):
        return [gap(
            "etsy_specifics.when_made",
            "Etsy generally requires vintage (20+ years), handmade or craft supplies. If it is vintage or handmade, "
            "set When made (Before 2007 counts as vintage) and Who made it. You can still try listing; "
            "Etsy decides whether to accept it.",
        )]
    found = []
    try:
        fields = draft_fields(snapshot, creating=True)
    except ListingProblem as exc:
        return [gap(item["field"], item["message"]) for item in exc.fields or []] or [gap("listing", str(exc))]
    except ValueError as exc:
        return [gap("listing", str(exc))]
    from anteroom.services.seller_overrides import marketplace_text

    source_title = marketplace_text(snapshot, "etsy", "title").strip()
    if fields["title"] != source_title:
        reason = (f"Etsy titles are at most {_ETSY_TITLE_MAX} characters" if len(source_title) > _ETSY_TITLE_MAX
                  else "Etsy allows %, :, & and + once each and no emoji or special symbols")
        found.append(gap("title", f"{reason}, so Etsy gets: {fields['title']}", blocking=False))
    if not fields["who_made"]:
        found.append(gap("etsy_specifics.who_made", _PLAIN["who_made"]))
    if not fields["when_made"]:
        found.append(gap("etsy_specifics.when_made", _PLAIN["when_made"]))
    if not fields["taxonomy_id"]:
        found.append(gap("direct_category_ids.etsy", "Choose an Etsy category."))
    if context.is_leaf("etsy", fields["taxonomy_id"]) is False:
        found.append(gap("direct_category_ids.etsy", "That Etsy category has subcategories. Choose the most specific one."))
    found.extend(_cached_property_gaps(snapshot, context))
    return found


def _cached_property_gaps(snapshot: dict, context: Context) -> list[dict]:
    """Advisory Etsy category property issues from the cached schema."""
    from anteroom.services.direct_categories import direct_category_id
    from anteroom.services.marketplace_schemas import ETSY_PROPERTIES

    category = direct_category_id(snapshot, "etsy")
    if not re.fullmatch(r"[1-9]\d*", category):
        return []
    try:
        rows = context.schema_rows(ETSY_PROPERTIES, category)
    except Exception:  # noqa: BLE001 - a closed database only means the live check at List remains
        return []
    if not rows:
        return []
    assigned = {row["property_id"] for row in property_values(snapshot, rows)}
    return [gap(f"etsy_specifics.category_specifics.{row['name']}", f"Etsy needs {row['name']} in this category.")
            for row in rows if row.get("required") and row["id"] not in assigned]


# --- category properties ----------------------------------------------------------

def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


# Listing keys that are never category properties.
_NOT_PROPERTIES = frozenset(_key(key) for key in (
    "who_made", "what_is", "when_made", "section", "materials", "tags", "styles", "style", "category_specifics",
    "shipping_profile_id", "return_policy_id", "readiness_state_id", "listing_type", "renewal_option",
    "should_auto_renew", "videoId"))


def _answers(snapshot: dict) -> dict[str, list[str]]:
    """What the listing says, keyed the way Etsy names properties ("Sleeve length" → sleevelength)."""
    details = snapshot.get("etsy_specifics")
    if not isinstance(details, dict):
        details = {}
    nested = details.get("category_specifics")
    if not isinstance(nested, dict):
        nested = {}
    answers: dict[str, list[str]] = {}

    def put(name: str, value) -> None:
        key = _key(name)
        values = value if isinstance(value, list) else str(value or "").split(",")
        values = [str(part).strip() for part in values if str(part or "").strip() and not is_not_applicable(part)]
        if key and values and key not in answers and key not in _NOT_PROPERTIES:
            answers[key] = values

    for name, value in nested.items():
        put(name, value)
    for name, value in details.items():
        if not isinstance(value, dict):
            put(name, value)
    put("Primary color", snapshot.get("primaryColor") or snapshot.get("color"))
    put("Secondary color", snapshot.get("secondaryColor"))
    return answers


def _match(value: str, choices: list[dict]) -> dict | None:
    """Etsy's value for the listing's word: exact, then singular, then the one choice that contains it."""
    wanted = _key(value)
    if not wanted:
        return None
    for compare in (lambda label: label == wanted, lambda label: label.rstrip("s") == wanted.rstrip("s")):
        hit = next((choice for choice in choices if compare(_key(choice["label"]))), None)
        if hit:
            return hit
    near = [choice for choice in choices if wanted in _key(choice["label"]) or _key(choice["label"]) in wanted]
    return near[0] if len(near) == 1 else None


def _property_answers(snapshot: dict, prop: dict, answers: dict[str, list[str]]) -> list[str]:
    name = _key(prop["name"])
    alias = _key(prop.get("alias") or "")
    values = answers.get(name) or answers.get(alias) or []
    size_field = next((field for field in (name, alias)
                       if field in {"size", "inseam", "waistsize", "waist"}), "")
    if size_field and (choices := prop.get("values")):
        from anteroom.services.bottoms_sizes import closest_bottoms_size
        from anteroom.services.seller_overrides import field_locked

        field = "waist" if size_field == "waistsize" else size_field
        if not field_locked(snapshot, "etsy", prop["name"]) and not field_locked(snapshot, "etsy", size_field):
            choice = closest_bottoms_size(snapshot, [row["label"] for row in choices], field=field)
            if choice:
                return [choice]
    return values


def property_values(snapshot: dict, properties: list[dict]) -> list[dict]:
    """The category properties to write, matched against Etsy's own (``marketplace_schemas``).

    Missing answers remain empty for Etsy to validate on the confirmed attempt.
    """
    answers = _answers(snapshot)
    assignments: list[dict] = []
    for prop in properties:
        name = prop["name"]
        values = _property_answers(snapshot, prop, answers)
        hits: list[dict] = []
        for value in values:
            hit = _match(value, prop["values"]) if prop["values"] else {"id": None, "label": value}
            if hit and hit not in hits:
                hits.append(hit)
        limit = int(prop.get("max_values") or (len(hits) if prop.get("multi") else 1) or 1)
        hits = hits[:limit]
        if not hits:
            continue
        row = {"property_id": prop["id"], "name": name, "value_ids": [hit["id"] for hit in hits if hit["id"] is not None],
               "values": [hit["label"].replace("(", "").replace(")", "") for hit in hits]}
        scale = next((hit.get("scale_id") for hit in hits if hit.get("scale_id")), None)
        if scale:
            row["scale_id"] = scale
        assignments.append(row)
    return assignments


async def _write_properties(write, shop_id: str, item_id: str, assignments: list[dict]) -> None:
    for row in assignments:
        data = {"value_ids": ",".join(str(value) for value in row["value_ids"]), "values": ",".join(row["values"])}
        if row.get("scale_id"):
            data["scale_id"] = str(row["scale_id"])
        await write("PUT", f"shops/{shop_id}/listings/{item_id}/properties/{row['property_id']}", "properties", data=data)


async def unkept_properties(
    shop_id: str,
    item_id: str,
    assignments: list[dict],
    *,
    connection_id: str | None = None,
) -> list[str]:
    """The written properties Etsy did not keep, read back from the listing."""
    if not assignments:
        return []
    body = await marketplace_accounts.etsy_api(
        "GET", f"shops/{shop_id}/listings/{item_id}/properties", connection_id=connection_id,
    )
    kept = {str(row.get("property_id")): ({str(value) for value in row.get("value_ids") or []},
                                          {str(value).casefold() for value in row.get("values") or []})
            for row in body.get("results") or []}
    lost = []
    for row in assignments:
        ids, names = kept.get(str(row["property_id"]), (set(), set()))
        wanted_ids = {str(value) for value in row["value_ids"]}
        if (wanted_ids and not wanted_ids <= ids) or (not wanted_ids and not {v.casefold() for v in row["values"]} <= names):
            lost.append(row["name"])
    return lost


async def _read(shop_id: str, item_id: str, *, connection_id: str | None = None) -> dict:
    remote = await marketplace_accounts.etsy_api(
        "GET", f"listings/{item_id}", params={"includes": "Images"}, connection_id=connection_id,
    )
    if str(remote.get("shop_id")) != shop_id or str(remote.get("listing_id")) != item_id:
        raise ValueError("Etsy returned a listing outside the connected shop. Check the draft link.")
    remote["_inventory"] = await marketplace_accounts.etsy_api(
        "GET", f"listings/{item_id}/inventory", connection_id=connection_id,
    )
    return remote


def _inventory_price(inventory: dict, price: Decimal) -> dict:
    products = inventory.get("products") or []
    if len(products) != 1 or len(products[0].get("offerings") or []) != 1:
        raise ValueError("This Etsy draft has multiple variations or offerings. Review its prices in Etsy Shop Manager first.")
    product = products[0]
    offering = product["offerings"][0]
    if "quantity" not in offering or "is_enabled" not in offering:
        raise ValueError("Etsy did not return complete inventory. Check the native draft.")
    return {"products": [{"sku": product.get("sku") or "", "property_values": [
        {key: value for key, value in prop.items() if key in {"property_id", "property_name", "scale_id", "value_ids", "values"}}
        for prop in product.get("property_values") or []],
        "offerings": [{"price": float(price), "quantity": offering["quantity"], "is_enabled": offering["is_enabled"],
                       "readiness_state_id": offering.get("readiness_state_id")}]}],
        **{key: inventory.get(key) or [] for key in ("price_on_property", "quantity_on_property", "sku_on_property", "readiness_state_on_property")}}


def _success(remote: dict) -> dict:
    item_id = str(remote["listing_id"])
    return {"ok": True, "state": "published" if remote["state"] == "active" else "draft", "draft_url": edit_url(item_id),
            **({"listing_url": f"https://www.etsy.com/listing/{item_id}"} if remote["state"] == "active" else {})}


# Etsy's request field names, and where each lives on the listing.
_FIELD_PATHS = {"shipping_profile_id": "etsy_specifics.shipping_profile_id", "readiness_state_id": "etsy_specifics.readiness_state_id",
                "return_policy_id": "etsy_specifics.return_policy_id", "taxonomy_id": "direct_category_ids.etsy",
                "who_made": "etsy_specifics.who_made", "when_made": "etsy_specifics.when_made", "is_supply": "etsy_specifics.what_is",
                "should_auto_renew": "etsy_specifics.renewalOption",
                "price": "price", "quantity": "quantity", "title": "title", "description": "description", "image": "photos"}


# Etsy's choices, for a refusal that lists them without naming the field.
_CHOICES = {"who_made": ("i_did", "someone_else", "collective"), "when_made": ("made_to_order",)}

# What each refused field means to the seller.
_PLAIN = {
    "who_made": "Etsy needs to know who made this item. Choose it under Who made it?",
    "when_made": "Etsy needs to know when this item was made. Choose it under When was it made?",
    "is_supply": "Etsy needs to know whether this is a finished item or a supply. Choose it under What is it?",
    "should_auto_renew": "Etsy did not accept the renewal option. Choose Automatic or Manual under Renewal options.",
    "shipping_profile_id": "Etsy needs a shipping profile. Choose one in Settings → Connections.",
    "readiness_state_id": "Etsy needs a processing time. Choose one in Settings → Connections.",
    "return_policy_id": "Etsy needs a return policy. Choose one in Settings → Connections.",
    "taxonomy_id": "Etsy did not accept the category. Choose a more specific Etsy category.",
    "price": "Etsy did not accept the price.",
    "quantity": "Etsy did not accept the quantity.",
    "title": "Etsy did not accept the title.",
    "description": "Etsy did not accept the description.",
    "image": "Etsy did not accept one of the photos.",
}


def _etsy_messages(exc: httpx.HTTPStatusError) -> str:
    try:
        body = exc.response.json()
    except (ValueError, AttributeError):
        return ""

    def messages_for(value):
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [message for item in value for message in messages_for(item)]
        if isinstance(value, dict):
            return [message for key in ("error", "message", "error_msg", "error_message", "error_description", "errors", "detail")
                    for message in messages_for(value.get(key))]
        return []

    return "; ".join(str(value) for value in messages_for(body))


def marketplace_message(exc: Exception) -> str | None:
    """What Etsy itself said, scrubbed. None when Etsy did not answer."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    said = _etsy_messages(exc)
    if not said:
        heading = re.search(r"<(?:title|h1)[^>]*>([^<]+)</(?:title|h1)>", exc.response.text or "", re.I)
        said = heading[1] if heading else f"HTTP {exc.response.status_code} {exc.response.reason_phrase or ''}"
    return scrub(said)


def _named_fields(message: str) -> list[str]:
    return [name for name in _FIELD_PATHS if re.search(rf"\b{re.escape(name)}\b", message)
            or any(re.search(rf"\b{choice}\b", message) for choice in _CHOICES.get(name, ()))]


def _error_text(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        # Our own words only: Etsy's text goes beside them as marketplace_message.
        status = exc.response.status_code
        if status == 429:
            return "Etsy is limiting requests right now. Wait a moment, then List again."
        if status >= 500:
            return "Etsy is having trouble right now. Try again in a few minutes."
        fields = _named_fields(_etsy_messages(exc))
        if fields:
            return " ".join(_PLAIN[name] for name in fields)
        if status == 400:
            return "Etsy did not accept some of this listing's details."
        if status == 404:
            return "Etsy could not find this listing. It may have been deleted in Etsy."
        return "Etsy did not accept the request. Check your Etsy connection in Settings → Connections."
    if isinstance(exc, httpx.HTTPError):
        return "Etsy's API did not confirm the request. Check the result before trying again."
    if isinstance(exc, (ValueError, marketplace_accounts.SignInRequired, RelayError)):
        return str(exc)
    return "Could not confirm the Etsy API action. Check its result before trying again."


def _failure(exc: Exception, *, safe: bool, **extra) -> dict:
    """The contract result for an exception. Not safe means a write may have landed."""
    said = marketplace_message(exc) or getattr(exc, "marketplace_message", None)
    text = _error_text(exc)
    if not safe:
        return failure(text, "uncertain", safe=False, marketplace_message=said, **extra)
    if isinstance(exc, ListingProblem):
        return failure(text, exc.code, safe=True, fields=exc.fields, marketplace_message=said, **extra)
    if isinstance(exc, marketplace_accounts.SignInRequired):
        return failure(text, "signed_out", safe=True, **extra)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 429:
            return failure(text, "rate_limited", safe=True, marketplace_message=said,
                           retry_after_s=retry_after_seconds(exc.response.headers.get("retry-after")), **extra)
        if status >= 500:
            return failure(text, "network", safe=True, marketplace_message=said, **extra)
        fields = _named_fields(_etsy_messages(exc))
        if status == 400 and fields:
            return failure(text, "missing_fields", safe=True, marketplace_message=said,
                           fields=[{"field": _FIELD_PATHS[name], "message": _PLAIN[name]} for name in fields], **extra)
        return failure(text, "rejected", safe=True, marketplace_message=said, **extra)
    if isinstance(exc, (RelayError, httpx.TransportError)):
        return failure(text, "network", safe=True, **extra)
    return failure(text, "rejected", safe=True, **extra)


async def find_draft(shop_id: str, snapshot: dict) -> str | None:
    """The edit link of the shop's one draft with this listing's title, when a create reply was lost."""
    found = await marketplace_accounts.etsy_api("GET", f"shops/{shop_id}/listings", params={
        "state": "draft", "limit": 100, "sort_on": "created", "sort_order": "desc"})
    title = etsy_title(snapshot)
    matches = [str(item.get("listing_id")) for item in found.get("results") or []
               if html.unescape(str(item.get("title") or "")) == title and str(item.get("shop_id")) == shop_id]
    if len(matches) > 1:
        raise ValueError(f"Etsy has {len(matches)} drafts titled like this listing. Delete the extras in Etsy, then use “I checked it myself”.")
    return edit_url(matches[0]) if matches else None


def _photo_file(photo) -> tuple[str, bytes]:
    try:
        path = photo_store().local_path(photo.stored_filename)
        return path.name, path.read_bytes()
    except (FileNotFoundError, ValueError):
        raise missing("An Etsy photo is missing from Anteroom. Restore it before continuing.", "photos") from None


async def _sync_photos(write, shop_id: str, item_id: str, remote: dict, photos: list, binding: dict,
                       record: RecordFn) -> None:
    """Make the Etsy listing's photos the item's photos: upload new ones, remove dropped ones.

    Every image ID is saved as Etsy confirms it, so a retry never uploads a photo twice.
    """
    wanted = [photo.id for photo in photos]
    if binding.get("etsy_photo_ids") is None and remote.get("images"):
        # Photos Anteroom did not upload (a pasted listing): leave them alone.
        return
    images = {str(key): str(value) for key, value in (binding.get("etsy_image_ids") or {}).items()}
    # Like eBay's pictures, an uploaded photo is reused only while it is the same file:
    # an edit keeps the photo's ID, so its checksum tells a changed photo apart.
    checksums = {str(key): value for key, value in (binding.get("etsy_image_checksums") or {}).items()}
    edited = {photo.id for photo in photos if photo.id in images and checksums.get(photo.id, photo.checksum) != photo.checksum}
    if binding.get("etsy_photos_complete") and binding.get("etsy_photo_ids") == wanted and not edited:
        return
    observed = {str(image.get("listing_image_id")) for image in remote.get("images") or []}
    if observed != set(images.values()):
        raise ValueError("Etsy has draft photos Anteroom has not confirmed. Check the listing in Etsy before another upload.")
    await _record(record, {"etsy_photo_ids": wanted, "etsy_photos_complete": False})
    for photo_id in [key for key in images if key not in wanted or key in edited]:
        await write("DELETE", f"shops/{shop_id}/listings/{item_id}/images/{images[photo_id]}", "photo")
        images.pop(photo_id)
        checksums.pop(photo_id, None)
        await _record(record, {"etsy_image_ids": dict(images), "etsy_image_checksums": dict(checksums), "etsy_pending_write": None})
    for rank, photo in enumerate(photos, start=1):
        if photo.id in images:
            continue
        name, data = await asyncio.to_thread(_photo_file, photo)
        uploaded = await write("POST", f"shops/{shop_id}/listings/{item_id}/images", "photo",
                               data={"rank": str(rank)}, files={"image": (name, data, photo.mime_type)}, timeout=60)
        image_id = str(uploaded.get("listing_image_id") or "")
        if not re.fullmatch(r"[1-9]\d*", image_id):
            raise ValueError("Etsy did not confirm a photo ID. Check the draft before another upload.")
        images[photo.id] = image_id
        checksums[photo.id] = photo.checksum
        await _record(record, {"etsy_image_ids": dict(images), "etsy_image_checksums": dict(checksums), "etsy_pending_write": None})
    await _record(record, {"etsy_photos_complete": True})


VIDEO_FIELD = "etsy_specifics.videoId"
_VIDEO_EXTENSIONS = {"video/mp4": "mp4", "video/quicktime": "mov", "video/x-flv": "flv", "video/x-msvideo": "avi",
                     "video/3gpp": "3gp", "video/mpeg": "mpeg"}


def _video_choice(snapshot: dict) -> dict | None | Literal[False]:
    """The video this revision selects: a video, None to clear it, False when the form never touched it."""
    details = snapshot.get("etsy_specifics")
    if not isinstance(details, dict):
        details = {}
    if "videoId" not in details:
        return False
    wanted = str(details.get("videoId") or "")
    if not wanted:
        return None
    video = snapshot.get("_native_video")
    if not isinstance(video, dict) or video.get("id") != wanted or not video.get("checksum"):
        raise missing("Choose the Etsy video again before listing.", VIDEO_FIELD)
    return video


async def _listing_videos(item_id: str, *, connection_id: str | None = None) -> list[dict]:
    found = await marketplace_accounts.etsy_api("GET", f"listings/{item_id}/videos", connection_id=connection_id)
    return [video for video in found.get("results") or [] if isinstance(video, dict)]


def _active_videos(videos: list[dict]) -> list[str]:
    # Older listings keep inactive videos; only active ones show.
    return [str(video.get("video_id")) for video in videos if video.get("video_state") == "active"]


async def _sync_video(write, shop_id: str, item_id: str, snapshot: dict, binding: dict,
                      record: RecordFn, *, connection_id: str | None = None) -> None:
    """Make the listing's one video the selected file, or none. Each file is uploaded once.

    A removed video stays on Etsy's servers, so it is attached again by ID
    instead of uploaded. An upload whose reply was lost is the one active video
    left after Anteroom removed the others, and is adopted rather than repeated.
    """
    from contextlib import ExitStack

    from anteroom.services.listing_videos import open_verified_video

    choice = _video_choice(snapshot)
    if choice is False:
        return
    videos = await _listing_videos(item_id, connection_id=connection_id)
    active = _active_videos(videos)
    saved = binding.get("etsy_video")
    if not isinstance(saved, dict):
        saved = {}
    same = choice is not None and saved.get("checksum") == choice["checksum"]
    known = str(saved.get("video_id") or "") if same else ""
    if same and saved.get("pending") and not known and active:
        assert choice is not None
        if len(active) > 1:
            raise ValueError("Etsy has more than one video on this listing and has not confirmed which Anteroom uploaded. "
                             "Check the listing in Etsy before trying again.")
        known = active[0]
        await _record(record, {"etsy_video": {"checksum": choice["checksum"], "video_id": known}})
    for video_id in [video_id for video_id in active if video_id != known]:
        await write("DELETE", f"shops/{shop_id}/listings/{item_id}/videos/{video_id}", "video")
        await _record(record, {"etsy_pending_write": None})
    if choice is None:
        await _record(record, {"etsy_video": None})
        return
    if any(str(video.get("video_id")) == known and video.get("video_state") == "flagged" for video in videos):
        raise missing("Etsy flagged this video. Choose another video or clear it.", VIDEO_FIELD)
    if known and known in active:
        return
    if known:
        uploaded = await write("POST", f"shops/{shop_id}/listings/{item_id}/videos", "video", data={"video_id": known})
    else:
        await _record(record, {"etsy_video": {"checksum": choice["checksum"], "pending": True}})
        name = f"{choice['id']}.{_VIDEO_EXTENSIONS.get(choice.get('mime_type') or '', 'mp4')}"
        with ExitStack() as stack:
            video_file = await asyncio.to_thread(stack.enter_context, open_verified_video(choice))
            with video_file.open("rb") as handle:
                uploaded = await write("POST", f"shops/{shop_id}/listings/{item_id}/videos", "video",
                                       data={"name": name}, files={"video": (name, handle, choice.get("mime_type"))}, timeout=300)
    video_id = str(uploaded.get("video_id") or "") if isinstance(uploaded, dict) else ""
    if not re.fullmatch(r"[1-9]\d*", video_id):
        raise ValueError("Etsy did not confirm the video. Check the listing before another upload.")
    await _record(record, {"etsy_video": {"checksum": choice["checksum"], "video_id": video_id}, "etsy_pending_write": None})


async def _video_kept(item_id: str, snapshot: dict, binding: dict, *, connection_id: str | None = None) -> bool:
    """Whether Etsy shows exactly the selected video, active, or none once cleared."""
    choice = _video_choice(snapshot)
    if choice is False:
        return True
    expected: list[str] = []
    if choice is not None:
        saved = binding.get("etsy_video")
        if not isinstance(saved, dict):
            saved = {}
        if saved.get("checksum") != choice["checksum"] or not saved.get("video_id"):
            return False
        expected = [str(saved["video_id"])]
    return _active_videos(await _listing_videos(item_id, connection_id=connection_id)) == expected


CLEARED_DRAFT = {
    "draft_url": None,
    "etsy_pending_write": None,
    "etsy_photo_ids": None,
    "etsy_image_ids": None,
    "etsy_image_checksums": None,
    "etsy_photos_complete": None,
    "etsy_shipping_profile_id": None,
    "etsy_readiness_state_id": None,
}


async def execute(action: str, snapshot: dict, photos: list, binding: dict,
                  record: RecordFn, active: ActiveFn, *, confirm: bool = False,
                  shipping_profile_id: str | None = None, readiness_state_id: str | None = None,
                  return_policy_id: str | None = None, package: dict | None = None,
                  default_renewal: str | None = None,
                  connection: MarketplaceConnection | None = None,
                  connection_id: str | None = None) -> dict:
    attempted = False
    rejected = False
    draft_replaced = False
    try:
        try:
            conn, account = await asyncio.to_thread(
                _resolve_etsy_connection, connection=connection, connection_id=connection_id,
            )
        except ValueError as exc:
            raise ValueError("The Etsy action stopped or the connected shop changed. Check its result.") from exc
        shop_id = str(conn.account_id)
        active_conn_id = conn.id
        active_connected_at = conn.connected_at
        expected_identity: tuple[str, str] | None = (
            (shop_id, str(account.get("connectedAt", "")))
            if account.get("accessToken")
            else None
        )
        if binding.get("etsy_shop_id") and binding["etsy_shop_id"] != shop_id:
            raise ValueError("This Etsy draft belongs to a different connected shop.")
        await _record(record, {"etsy_shop_id": shop_id})

        def _same_shop() -> bool:
            try:
                cur_conn, cur_account = _resolve_etsy_connection(connection_id=active_conn_id)
            except ValueError:
                return False
            if str(cur_conn.account_id) != shop_id:
                return False
            if expected_identity is not None:
                if (str(cur_conn.account_id), str(cur_account.get("connectedAt", ""))) != expected_identity:
                    return False
            from anteroom.database import SessionLocal
            from anteroom.services import marketplace_connections

            with SessionLocal() as db:
                return marketplace_connections.verify_connection(
                    db, active_conn_id, "etsy", shop_id, expected_connected_at=active_connected_at,
                )

        async def write(method: str, path: str, kind: str, **kwargs):
            nonlocal attempted, rejected
            if not await asyncio.to_thread(_same_shop) or not await _is_active(active):
                raise ValueError("The Etsy action stopped or the connected shop changed. Check its result.")
            await _record(record, {"etsy_pending_write": kind})
            try:
                if not await asyncio.to_thread(_same_shop) or not await _is_active(active):
                    raise ValueError("The Etsy action stopped or the connected shop changed. Check its result.")
            except (Exception, asyncio.CancelledError):
                # No request has been sent, so this journal entry is safe to clear.
                await _record(record, {"etsy_pending_write": None})
                raise
            attempted = True
            api_kwargs: dict[str, object] = {"connection_id": active_conn_id}
            if expected_identity is not None:
                api_kwargs["expected_identity"] = expected_identity
            try:
                response = await marketplace_accounts.etsy_api(method, path, **api_kwargs, **kwargs)
            except marketplace_accounts.SignInRequired:
                # Refresh failure or a definite 401 cannot have committed this write.
                rejected = True
                await _record(record, {"etsy_pending_write": None})
                raise
            except httpx.HTTPStatusError as exc:
                if 400 <= exc.response.status_code < 500 and exc.response.status_code not in {408, 409}:
                    rejected = True
                    await _record(record, {"etsy_pending_write": None})
                raise
            if not await asyncio.to_thread(_same_shop):
                raise ValueError("The Etsy connection changed after the write. Check its result in Etsy.")
            return response

        if action == "update":
            if confirm is not True:
                raise ValueError("Confirm updating the live Etsy listing.")
            item_id = str(binding.get("listing_id") or "")
            if not re.fullmatch(r"[1-9]\d*", item_id):
                item_id = listing_id(binding.get("draft_url"))
            remote = await _read(shop_id, item_id, connection_id=active_conn_id)
            if remote.get("state") != "active":
                raise ValueError("This Etsy listing is not live. Check it in Etsy before updating it.")
            fields = draft_fields(snapshot, creating=False)
            inventory = remote.get("_inventory") or {}
            if _remote_price(remote) != _price(etsy_price(snapshot)):
                await write("PUT", f"listings/{item_id}/inventory", "price", json_body=_inventory_price(inventory, _price(etsy_price(snapshot))))
                await _record(record, {"etsy_pending_write": None})
            await write("PATCH", f"shops/{shop_id}/listings/{item_id}", "update", data={key: value for key, value in fields.items() if key != "price"})
            await _record(record, {"etsy_pending_write": None})
            await _sync_photos(write, shop_id, item_id, remote, photos, binding, record)
            await _sync_video(write, shop_id, item_id, snapshot, binding, record, connection_id=active_conn_id)
            remote = await _read(shop_id, item_id, connection_id=active_conn_id)
            if remote.get("state") != "active" or not _matches(remote, snapshot):
                raise ValueError("Etsy has not confirmed the update on the live listing. Check it before trying again.")
            if not await _video_kept(item_id, snapshot, binding, connection_id=active_conn_id):
                raise ValueError("Etsy did not keep the listing video. Check the live listing before trying again.")
            return _success(remote)

        if action == "publish":
            if confirm is not True:
                raise ValueError("Confirm listing on Etsy.")
            item_id = listing_id(binding.get("draft_url"))
            try:
                remote = await _read(shop_id, item_id, connection_id=active_conn_id)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    return _failure(exc, safe=True, draft_gone=True)
                raise
            if remote.get("state") == "removed":
                return failure(
                    "Etsy could not find this listing. It may have been deleted in Etsy.",
                    "rejected",
                    safe=True,
                    draft_gone=True,
                )
            if remote.get("state") == "active" and _matches(remote, snapshot):
                # An earlier activation finished after its reply was lost.
                await _record(record, {"etsy_pending_write": None})
                return _success(remote)
            if remote.get("state") != "draft" or not _matches(remote, snapshot):
                raise ValueError("Etsy did not accept this listing's fields or photos.")
            if not await _video_kept(item_id, snapshot, binding, connection_id=active_conn_id):
                # A flagged, removed or missing video is never published. Save Draft uploads it again.
                raise ListingProblem("Etsy does not show the selected video on this draft. Save Draft again, or clear the video.",
                                     "missing_fields", fields=[{"field": VIDEO_FIELD, "message": "Etsy does not show this video."}])
            remote = await write("PATCH", f"shops/{shop_id}/listings/{item_id}", "publish", data={"state": "active"})
            # A successful response is a receipt; a later read failure must not
            # discard it and invite a second paid activation.
            if str(remote.get("listing_id")) == item_id and str(remote.get("shop_id")) == shop_id and remote.get("state") == "active":
                await _record(record, {"etsy_pending_write": None})
                return _success(remote)
            raise ValueError("Etsy has not confirmed activation. Check the result; publishing will not be retried.")

        if action != "save_draft":
            raise ValueError("Unsupported Etsy API action.")
        creating = not binding.get("draft_url")
        create_fields = draft_fields(snapshot, creating=True, default_renewal=default_renewal)
        taxonomy = create_fields["taxonomy_id"]
        properties = await marketplace_schemas.etsy_properties(taxonomy) if re.fullmatch(r"[1-9]\d*", taxonomy) else []
        assignments = property_values(snapshot, properties)
        item_id = ""
        existing_remote: dict | None = None
        if not creating:
            item_id = listing_id(binding["draft_url"])
            try:
                existing_remote = await _read(shop_id, item_id, connection_id=active_conn_id)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    creating = True
                    draft_replaced = True
                else:
                    raise
            else:
                if existing_remote.get("state") == "removed":
                    creating = True
                    draft_replaced = True
            if creating:
                binding.pop("etsy_video", None)
                await _record(record, CLEARED_DRAFT)
        if creating:
            fields = create_fields
            selected = shipping_profile_id or fields.get("shipping_profile_id")
            processing = readiness_state_id or fields.get("readiness_state_id")
            returns = return_policy_id or fields.get("return_policy_id")
            fields.update({key: value for key, value in {
                "shipping_profile_id": selected, "readiness_state_id": processing, "return_policy_id": returns,
            }.items() if value is not None})
            if package:
                fields.update({key: str(value) for key, value in package.items()})
            remote = await write("POST", f"shops/{shop_id}/listings", "create", data=fields)
            item_id = str(remote.get("listing_id") or "")
            if str(remote.get("shop_id")) != shop_id or remote.get("state") != "draft":
                raise ValueError("Etsy did not confirm a private draft. Check its result before trying again.")
            await _record(record, {"draft_url": edit_url(item_id), "etsy_pending_write": None,
                    "etsy_photo_ids": [p.id for p in photos], "etsy_image_ids": {}, "etsy_image_checksums": {}, "etsy_photos_complete": False,
                    "etsy_shipping_profile_id": selected, "etsy_readiness_state_id": processing})
        else:
            assert existing_remote is not None
            remote = existing_remote
            fields = draft_fields(snapshot, creating=False)
            if remote.get("state") != "draft":
                raise ValueError("This Etsy listing is no longer a private draft.")
            # updateListing has no price parameter. Price is an inventory write;
            # preserve quantity, SKU, properties and processing for this product.
            inventory = remote.get("_inventory") or {}
            price_changed = _remote_price(remote) != _price(etsy_price(snapshot))
            if price_changed:
                inventory_body = _inventory_price(inventory, _price(etsy_price(snapshot)))
                await write("PUT", f"listings/{item_id}/inventory", "price", json_body=inventory_body)
                await _record(record, {"etsy_pending_write": None})
            await write("PATCH", f"shops/{shop_id}/listings/{item_id}", "update", data={key: value for key, value in fields.items() if key != "price"})
            await _record(record, {"etsy_pending_write": None})
        # Each property write replaces that property, so writing it again is safe.
        await _write_properties(write, shop_id, item_id, assignments)
        await _record(record, {"etsy_pending_write": None})
        lost = await unkept_properties(shop_id, item_id, assignments, connection_id=active_conn_id)
        if lost:
            rejected = True
            raise ListingProblem(f"Etsy did not keep these category details: {', '.join(lost)}. Check them in the Etsy draft.",
                                 "rejected", fields=[{"field": f"etsy_specifics.category_specifics.{name}", "message": "Etsy did not keep it."}
                                                     for name in lost])
        await _sync_photos(write, shop_id, item_id, remote, photos, binding, record)
        await _sync_video(write, shop_id, item_id, snapshot, binding, record, connection_id=active_conn_id)
        remote = await _read(shop_id, item_id, connection_id=active_conn_id)
        if remote.get("state") != "draft" or not _matches(remote, snapshot):
            raise ValueError("Etsy did not retain the private draft fields and photos. Check its result.")
        if binding.get("etsy_photo_ids") and len(remote["images"]) != len(binding["etsy_photo_ids"]):
            raise ValueError("Etsy did not retain every draft photo. Check its result.")
        if not await _video_kept(item_id, snapshot, binding, connection_id=active_conn_id):
            raise ValueError("Etsy did not keep the listing video. Check its result.")
        result = _success(remote)
        if draft_replaced:
            result["draft_replaced"] = True
        return result
    except Exception as exc:
        extra = {"draft_url": binding["draft_url"]} if binding.get("draft_url") else {}
        if draft_replaced:
            extra["draft_replaced"] = True
        return _failure(exc, safe=not attempted or rejected, **extra)


async def check(snapshot: dict, binding: dict, candidate: str | None) -> dict:
    """Read the shop for this action's result. Never writes."""
    try:
        shop_id = await asyncio.to_thread(connected_shop_id)
        if binding.get("etsy_shop_id") and binding["etsy_shop_id"] != shop_id:
            raise ValueError("This Etsy draft belongs to a different connected shop.")
        found = not candidate
        if found:
            candidate = await find_draft(shop_id, snapshot)
            if not candidate:
                # The draft is created first; with no draft, nothing reached Etsy.
                return {"ok": False, "safe_to_retry": True, "error": "Etsy has no draft from this listing. List again."}
        try:
            remote = await _read(shop_id, listing_id(candidate))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404 and binding.get("action") in {"save_draft", "publish"}:
                return _failure(exc, safe=True, draft_gone=True)
            raise
        if remote.get("state") == "removed" and binding.get("action") in {"save_draft", "publish"}:
            return failure(
                "Etsy could not find this listing. It may have been deleted in Etsy.",
                "rejected",
                safe=True,
                draft_gone=True,
            )
        video_kept = await _video_kept(listing_id(candidate), snapshot, binding)
        if binding["action"] in {"publish", "update"}:
            if remote.get("state") == "active" and _matches(remote, snapshot) and video_kept:
                return _success(remote)
            if binding["action"] == "publish" and remote.get("state") == "draft":
                # Activation is one state change: still a draft means it did not happen.
                return {"ok": False, "safe_to_retry": True, "draft_url": candidate,
                        "error": "Etsy kept this listing as a draft. List again to publish it."}
            raise ValueError("Etsy has not confirmed the update. Check the live listing; do not repeat it.")
        if remote.get("state") != "draft":
            raise ValueError("The Etsy item is no longer a private draft. Check the native listing.")
        expected = binding.get("etsy_photo_ids")
        complete = bool(remote.get("images")) and (not expected or len(remote["images"]) == len(expected))
        if _matches(remote, snapshot) and complete and video_kept:
            return _success(remote)
        if not binding.get("etsy_pending_write") or found:
            # Found by title after a lost create: nothing after the create can have run.
            return {"ok": False, "safe_to_retry": True, "draft_url": candidate,
                    "error": "This Etsy listing is incomplete. List again to finish the same one."}
        raise ValueError("Etsy's draft write is unconfirmed. Review its fields and photos before another attempt.")
    except Exception as exc:
        return _failure(exc, safe=False, **({"draft_url": candidate} if candidate else {}))
