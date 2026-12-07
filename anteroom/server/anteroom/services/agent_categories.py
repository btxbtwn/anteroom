"""Fill each direct listing form's category from that form's own options.

The form reads one id per marketplace, and only one of its own options counts:
a Poshmark feature or None, a Depop product type, an eBay leaf, a Mercari
category with no children. The options come from the
same lists the forms show (see ``native_category_match``), never Vendoo's tree.
When the general category changes, a marketplace no option matches is cleared
and the seller is asked to pick, rather than keeping the old item's category.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import logging
import re
import threading
import weakref
from typing import Any

from sqlalchemy import and_, or_, select

from anteroom.services.category_tree_seed import bundled_trees
from anteroom.services.direct_categories import direct_category_id, pick_etsy_leaf
from anteroom.services.native_category_match import closest_row, evidence, match_row, native_rows
from anteroom.services.seller_overrides import is_locked

log = logging.getLogger("anteroom.agent_categories")

MARKETS = ("ebay", "poshmark", "mercari", "depop")
_DIRECT = ("ebay", "poshmark", "mercari", "depop")
# Etsy follows a general category change only; its list is read live.
_ALL = (*MARKETS, "etsy")
_LABELS = {
    "ebay": "eBay",
    "poshmark": "Poshmark",
    "mercari": "Mercari",
    "depop": "Depop",
    "etsy": "Etsy",
}
_SPLIT = re.compile(r"\s*(?:>|›)\s*")
_NUMERIC = re.compile(r"[1-9]\d{0,14}")
_CLEARS = {
    "poshmark": (
        "poshmark_specifics.subcategory",
        "poshmark_specifics.sizeSetId",
        "poshmark_specifics.nativeSizeId",
        "poshmark_specifics.inventoryRows",
    ),
    "depop": (
        "depop_specifics.nativeSizeId",
        "depop_specifics.type",
        "depop_specifics.attributes",
    ),
    "mercari": ("mercari_specifics.nativeSizeId",),
}
_FIELD = {
    "ebay": "direct_category_ids.ebay",
    "poshmark": "direct_category_ids.poshmark",
    "mercari": "direct_category_ids.mercari",
    "depop": "direct_category_ids.depop",
    "etsy": "direct_category_ids.etsy",
}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _segments(value: Any) -> list[str]:
    return [part.strip() for part in _SPLIT.split(_text(value)) if part.strip()]


def _path_key(value: Any) -> str:
    return " > ".join(part.casefold() for part in _segments(value))


def _unique(values: list[str]) -> list[str]:
    found: list[str] = []
    for value in values:
        text = _text(value)
        if text and text not in found:
            found.append(text)
    return found


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _direct(listing: dict) -> dict:
    return _mapping(listing.get("direct_category_ids"))


def _set_direct(listing: dict, key: str, value: Any) -> None:
    raw = listing.get("direct_category_ids")
    if not isinstance(raw, dict):
        raw = {}
        listing["direct_category_ids"] = raw
    if value:
        raw[key] = value
    else:
        raw.pop(key, None)
    if not raw:
        listing.pop("direct_category_ids", None)


def _clear_dependents(listing: dict, market: str) -> None:
    for path in _CLEARS.get(market, ()):
        if is_locked(listing, path):
            continue
        parent: Any = listing
        parts = path.split(".")
        for part in parts[:-1]:
            parent = parent.get(part) if isinstance(parent, dict) else None
            if not isinstance(parent, dict):
                parent = None
                break
        if not isinstance(parent, dict) or parts[-1] not in parent:
            continue
        if path.endswith(".inventoryRows"):
            parent[parts[-1]] = []
        elif path.endswith(".attributes"):
            parent[parts[-1]] = {}
        else:
            parent.pop(parts[-1], None)


def _search_paths(listing: dict, requested: dict, market: str) -> list[str]:
    """Paths to match, most specific first. A category named in this save wins over an older one."""
    paths = _mapping(requested.get("paths"))
    found = [_text(paths.get(market))]
    agent = _text(requested.get("category_path"))
    if agent:
        found.append(agent)
        return _unique(found)
    listed = _mapping(listing.get("marketplace_categories"))
    objects = _mapping(_mapping(listing.get("marketplace_category_objects")).get(market))
    display = objects.get("displayPath")
    found.append(_text(listed.get(market)))
    if isinstance(display, list) and display:
        found.append(" > ".join(str(part) for part in display))
    found.append(_text(listing.get("category_path")))
    if market == "ebay" and not _text(paths.get("ebay")):
        found.append(_text(_direct(listing).get("ebay_path")))
    return _unique(found)


def _rows(rows: Any) -> list[dict]:
    return [row for row in rows or [] if isinstance(row, dict) and _text(row.get("id"))]


def _choose(rows: list[dict], listing: dict, requested: dict, market: str, *, explicit: str) -> dict | None:
    """The form's own option for this market: a named id or path when the form lists it, else the best match.

    Poshmark, Mercari and Depop take the closest option when none matches
    exactly; that choice carries "suggested" so the seller checks it.
    """
    if explicit:
        by_id = next((row for row in rows if _text(row.get("id")) == explicit), None)
        by_path = next((row for row in rows if _path_key(row.get("path")) == _path_key(explicit)), None)
        if by_id or by_path:
            return by_id or by_path
        # eBay's synced tree can be missing; its numeric ids still stand.
        if market == "ebay" and not rows and _NUMERIC.fullmatch(explicit):
            return {"id": explicit, "path": _text(_mapping(requested.get("paths")).get("ebay"))}
        return None
    hint = evidence(listing)
    paths = [path for path in _search_paths(listing, requested, market) if not _NUMERIC.fullmatch(path)]
    for path in paths:
        hit = match_row(rows, path, hint)
        if hit:
            return hit
    if market == "ebay":
        return None
    for path in paths:
        found = closest_row(rows, path, hint)
        if found:
            return {**found[0], "suggested": True}
    return None


def _stored_category(listing: dict, market: str) -> str:
    return _text(_direct(listing).get(market))


def _store(listing: dict, market: str, choice: dict | None) -> bool:
    """Write this market's category, or clear it when there is none. True when it changed."""
    value = _text((choice or {}).get("id"))
    before = _stored_category(listing, market)
    changed = value != before
    _set_direct(listing, market, value)
    if market == "ebay":
        path = _text((choice or {}).get("path")) if value else ""
        before_path = _text(_direct(listing).get("ebay_path"))
        if path or not value:
            _set_direct(listing, "ebay_path", path)
        changed = changed or _text(_direct(listing).get("ebay_path")) != before_path
    suggested = bool(value) and bool((choice or {}).get("suggested"))
    if suggested != bool(_direct(listing).get(f"{market}_suggested")):
        changed = True
    _set_direct(listing, f"{market}_suggested", True if suggested else "")
    if value != before:
        _clear_dependents(listing, market)
    return changed


def apply_agent_categories(
    listing: dict,
    catalogs: dict | None = None,
    *,
    requested: dict | None = None,
    markets: set[str] | None = None,
    explicit: set[str] | None = None,
) -> list[str]:
    """Write each market's category from that form's own options. Returns the fields that changed.

    `catalogs` holds each market's options as {"id", "path"} rows. A market this
    save names that no option matches is cleared, so a category chosen for the
    old item is never kept for the new one. A category the seller locked stays.
    """
    if not isinstance(listing, dict):
        return []
    catalogs = catalogs or {}
    requested = requested or {}
    named = set(explicit or [])
    ids = _mapping(requested.get("ids"))
    written: list[str] = []
    for market in MARKETS:
        if market not in (markets or ()) or is_locked(listing, _FIELD[market]):
            continue
        choice = _choose(
            _rows(catalogs.get(market)), listing, requested, market,
            explicit=_text(ids.get(market)) if market in named else "",
        )
        if _store(listing, market, choice):
            written.append(_FIELD[market])
    return written


def _norm_path(path: str) -> str:
    return _text(path).replace("~1", "/").replace("~0", "~").strip("/").replace("/", ".").lower()


def _take_choice(requested: dict, path: str, value: Any) -> None:
    text = _text(value)
    if not text:
        return
    key = _norm_path(path)
    if key in {"category_path", "categorypath"}:
        requested["category_path"] = text
        return
    for market in MARKETS:
        if key in {f"marketplace_categories.{market}", f"direct_category_ids.{market}_path"}:
            requested["paths"][market] = text
            return
    if key == "direct_category_ids.ebay_path":
        requested["paths"]["ebay"] = text
        return
    for market in _DIRECT:
        if key == f"direct_category_ids.{market}":
            requested["ids"][market] = text
            return
    if key == "depop_specifics.categoryid":
        requested["ids"]["depop"] = text
    elif key == "ebay_specifics.categoryid" and _NUMERIC.fullmatch(text):
        requested["ids"]["ebay"] = text


def requested_choices(operations: list[dict] | None, source_text: str = "") -> dict:
    """The category words and ids the assistant wrote, before a saved path is normalized."""
    requested: dict[str, Any] = {"category_path": "", "paths": {}, "ids": {}}
    for op in operations or []:
        if not isinstance(op, dict):
            continue
        if op.get("op") not in {None, "replace", "add"}:
            continue
        if op.get("clear") is True or op.get("value") in ("", None, []):
            continue
        _take_choice(requested, str(op.get("path") or ""), op.get("value"))
    if requested["category_path"] or requested["paths"] or requested["ids"]:
        return requested
    if not source_text:
        return requested
    from anteroom.services.listing_generate import extract_listing_json

    parsed = extract_listing_json(source_text)
    if not isinstance(parsed, dict):
        return requested
    _take_choice(requested, "category_path", parsed.get("category_path"))
    for market, path in _mapping(parsed.get("marketplace_categories")).items():
        _take_choice(requested, f"marketplace_categories.{market}", path)
    for market in _DIRECT:
        _take_choice(requested, f"direct_category_ids.{market}", _mapping(parsed.get("direct_category_ids")).get(market))
    _take_choice(requested, "direct_category_ids.ebay_path", _mapping(parsed.get("direct_category_ids")).get("ebay_path"))
    _take_choice(requested, "depop_specifics.categoryId", _mapping(parsed.get("depop_specifics")).get("categoryId"))
    return requested


def _market_path(listing: dict, market: str) -> str:
    paths = _mapping(listing.get("marketplace_categories"))
    if _text(paths.get(market)):
        return _text(paths.get(market))
    objects = _mapping(_mapping(listing.get("marketplace_category_objects")).get(market))
    display = objects.get("displayPath")
    if isinstance(display, list) and display:
        return " > ".join(str(part) for part in display if _text(part))
    return ""


def markets_for_choice(previous: dict | None, current: dict | None, requested: dict | None) -> tuple[set[str], set[str]]:
    """Markets this save should resolve, and the ones given their own id."""
    previous = previous or {}
    current = current or {}
    requested = requested or {}
    markets: set[str] = set()
    explicit: set[str] = set()
    ids = _mapping(requested.get("ids"))
    for market, value in ids.items():
        if _text(value):
            explicit.add(market)
            markets.add(market)
    agent_path = _text(requested.get("category_path"))
    if agent_path and agent_path != _text(previous.get("category_path")):
        markets.update(MARKETS)
    for market, path in _mapping(requested.get("paths")).items():
        if _text(path) and _text(path) != _market_path(previous, market):
            markets.add(market)
    for market in MARKETS:
        current_path = _market_path(current, market)
        if current_path and current_path != _market_path(previous, market):
            markets.add(market)
            requested.setdefault("paths", {})
            if isinstance(requested["paths"], dict):
                requested["paths"].setdefault(market, current_path)
    previous_direct = _direct(previous)
    current_direct = _direct(current)
    for market in _DIRECT:
        current_id = _text(current_direct.get(market))
        if current_id and current_id != _text(previous_direct.get(market)):
            markets.add(market)
            explicit.add(market)
            ids = requested.setdefault("ids", {})
            if isinstance(ids, dict):
                ids.setdefault(market, current_id)
    return markets, explicit


def _listed(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def _saved_message(saved: list[str], missing: list[str]) -> str:
    parts = []
    names = [_LABELS[market] for market in _ALL if market in saved]
    if names:
        parts.append(f"Saved the category for {_listed(names)}.")
    names = [_LABELS[market] for market in _ALL if market in missing]
    if names:
        parts.append(f"Pick the category on {_listed(names)}: none of its own categories matches this one.")
    return " ".join(parts)


# Each marketplace's leaves as last read from a database, with the tree version
# they belong to. The trees are public and the same for every seller, and a seed
# import stamps a new ``content_hash`` when one changes
# (services/category_tree_seed.py). Kept per engine so two databases in one
# process, as in tests, never share rows.
_leaves: weakref.WeakKeyDictionary[Any, dict[str, tuple[str, tuple[dict, ...]]]] = weakref.WeakKeyDictionary()
_leaves_lock = threading.Lock()


def tree_leaves(db, marketplace: str) -> list[dict]:
    """A marketplace's leaves already synced into Studio. Empty when that tree has not been stored.

    The rows are shared between calls: read them, never change them.
    """
    from anteroom.models.catalog import CategoryTree, CategoryTreeNode

    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    # eBay's tree is 18,000 leaves. Reading it for every generation and every
    # category save keeps a transaction open while the rows become Python
    # objects; in a sandbox with the worker held to 6% of a core that
    # transaction sat idle for 14 s (#2431). So ask only for the version first. A column read, not ``db.get``: a tree this session loaded
    # earlier would answer with the version it had then.
    version = db.scalar(select(CategoryTree.content_hash).where(CategoryTree.marketplace == marketplace)) or ""
    if version:
        with _leaves_lock:
            kept = _leaves.get(engine, {}).get(marketplace)
        if kept is not None and kept[0] == version:
            return list(kept[1])
    seeded = bundled_trees(db, marketplace) if version else None
    if seeded is not None:
        # The database holds the tree that shipped with this build.
        version = seeded.trees[marketplace].content_hash
        leaves = tuple(
            {"id": node.category_id, "path": node.path}
            for node in seeded.nodes if node.is_leaf or not node.has_children
        )
    else:
        # Concurrent drafts need only these values. Hydrating every node before
        # filtering held the worker's pooled connections for seconds and starved
        # progress writes and lease checks. One statement reads the version with
        # the leaves, so a seed imported between two reads cannot leave one tree's
        # leaves kept under another's version (as routes/catalog.py does).
        rows = db.execute(
            select(CategoryTree.content_hash, CategoryTreeNode.category_id, CategoryTreeNode.path)
            .select_from(CategoryTree)
            .outerjoin(CategoryTreeNode, and_(
                CategoryTreeNode.marketplace == CategoryTree.marketplace,
                or_(CategoryTreeNode.is_leaf.is_(True), CategoryTreeNode.has_children.is_(False)),
            ))
            .where(CategoryTree.marketplace == marketplace)
        ).all()
        # No row: no tree. One row with no category: a tree with no leaves.
        leaves = tuple({"id": row.category_id, "path": row.path} for row in rows if row.category_id is not None)
        # A tree with no hash was not written by a seed import, so nothing says when it changes.
        version = (rows[0].content_hash or "") if rows else ""
    if version:
        with _leaves_lock:
            _leaves.setdefault(engine, {})[marketplace] = (version, leaves)
    return list(leaves)


def _changed_market(field: str) -> str:
    return field.rsplit(".", 1)[-1]


async def _fill_ebay_suggestion(listing: dict, requested: dict, *, markets: set[str], explicit: set[str]) -> bool:
    """Ask eBay for its leaf when the synced tree has none for this category."""
    if "ebay" not in markets or "ebay" in explicit or direct_category_id(listing, "ebay") or is_locked(listing, _FIELD["ebay"]):
        return False
    query = next(iter(_search_paths(listing, requested, "ebay")), "")
    if not query:
        return False
    try:
        from anteroom.services.direct_categories import _ebay_leaf

        hit = await _ebay_leaf(query[:80])
    except Exception as exc:  # noqa: BLE001 - the seller picks the eBay category instead
        log.info("No eBay category suggestion: %s", exc)
        return False
    if not isinstance(hit, dict) or not _text(hit.get("id")):
        return False
    return _store(listing, "ebay", hit)


async def _fill_etsy(listing: dict, path: str) -> bool:
    """Etsy's own leaf for a new general category, or none so the seller picks it."""
    if is_locked(listing, _FIELD["etsy"]):
        return False
    try:
        from anteroom.services.direct_categories import _etsy_leaf

        hit = await _etsy_leaf(path, hint=_text(listing.get("title")))
    except Exception as exc:  # noqa: BLE001 - the seller picks the Etsy category instead
        log.info("No Etsy category: %s", exc)
        hit = None
    before = (_text(_direct(listing).get("etsy")), _text(_direct(listing).get("etsy_path")))
    _set_direct(listing, "etsy", _text((hit or {}).get("id")))
    _set_direct(listing, "etsy_path", _text((hit or {}).get("path")) if hit else "")
    return (_text(_direct(listing).get("etsy")), _text(_direct(listing).get("etsy_path"))) != before



def _catalogs(db) -> dict[str, list[dict]]:
    from anteroom.services.seller_region import seller_region

    # The synced tree is US-only. Other sites use the live suggestion path
    # where available, or leave the category for the seller to choose.
    ebay = tree_leaves(db, "ebay") if seller_region(db=db).ebay_marketplace == "EBAY_US" else []
    return {**native_rows(), "ebay": ebay}


async def apply_native_categories(
    listing: dict, previous: dict | None, requested: dict | None, *, catalogs: dict | None = None,
) -> list[str]:
    """Write each marketplace form's category onto `listing`. Nothing is saved here."""
    previous = previous or {}
    requested = requested or {}
    markets, explicit = markets_for_choice(previous, listing, requested)
    general = _text(requested.get("category_path"))
    if general == _text(previous.get("category_path")):
        general = ""
    if not markets and not general:
        return []
    if catalogs is None:
        from anteroom.database import in_worker_session

        catalogs = await in_worker_session(_catalogs)
    written = apply_agent_categories(listing, catalogs, requested=requested, markets=markets, explicit=explicit)
    if await _fill_ebay_suggestion(listing, requested, markets=markets, explicit=explicit):
        if _FIELD["ebay"] not in written:
            written.append(_FIELD["ebay"])
    if general:
        if await _fill_etsy(listing, general):
            written.append(_FIELD["etsy"])
    return written


def _run(coroutine):
    """Run a coroutine to the end from sync code, including code called inside a running loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def _new_general_path(previous: dict | None, listing: dict) -> str:
    if not isinstance(listing, dict):
        return ""
    path = _text(listing.get("category_path"))
    before = _text(previous.get("category_path")) if isinstance(previous, dict) else ""
    return path if path != before else ""


def map_general_category(db, previous: dict | None, listing: dict) -> None:
    """A new general category fills each marketplace form's own category."""
    path = _new_general_path(previous, listing)
    if not path:
        return
    requested = {"category_path": path, "paths": {}, "ids": {}}
    try:
        # Read the database here: the coroutine may run on another thread.
        _run(apply_native_categories(listing, previous, requested, catalogs=_catalogs(db)))
    except Exception:
        log.exception("Could not map the general category onto the marketplace forms")


def match_general_category(db, previous: dict | None, listing: dict) -> None:
    """A new general category fills each marketplace form's own category from the lists Studio holds.

    No marketplace is called, so the save never waits on one and its database
    work stays short. A marketplace none of whose categories matches is cleared
    for the seller to pick, and a category the seller picked on a form stays.
    """
    path = _new_general_path(previous, listing)
    if not path:
        return
    requested = {"category_path": path, "paths": {}, "ids": {}}
    try:
        markets, explicit = markets_for_choice(previous, listing, requested)
        apply_agent_categories(listing, _catalogs(db), requested=requested, markets=markets, explicit=explicit)
        if not is_locked(listing, _FIELD["etsy"]):
            hit = pick_etsy_leaf(tree_leaves(db, "etsy"), path, hint=_text(listing.get("title")))
            _set_direct(listing, "etsy", _text((hit or {}).get("id")))
            _set_direct(listing, "etsy_path", _text((hit or {}).get("path")))
    except Exception:
        log.exception("Could not match the general category onto the marketplace forms")


async def apply_saved_agent_category(
    conv_id: str,
    *,
    operations: list[dict] | None = None,
    source_text: str = "",
) -> None:
    """After a chat save that chooses a category, store each marketplace's own category."""
    try:
        await _apply_saved_agent_category(conv_id, operations=operations, source_text=source_text)
    except Exception:
        log.exception("Could not save the assistant's category")


def _saved_category_inputs(db, conv_id: str) -> tuple[dict, dict] | None:
    from anteroom.repositories.queries import ListingRepo

    revisions = ListingRepo(db).get_revisions(conv_id)
    if not revisions or not isinstance(revisions[0].listing_json, dict):
        return None
    parent = {}
    if revisions[0].parent_revision_id:
        previous = ListingRepo(db).get_revision(revisions[0].parent_revision_id)
        if previous is not None and isinstance(previous.listing_json, dict):
            parent = previous.listing_json
    return revisions[0].listing_json, parent


def _category_note(db, conv_id: str, message: str) -> None:
    from anteroom.repositories.queries import ConversationRepo

    ConversationRepo(db).add_message(conv_id, "system", message, provider="system", model="")


def _save_category_choice(db, conv_id: str, listing: dict, written: list[str]) -> None:
    from anteroom.services.chat_listing import save_listing_revision

    save_listing_revision(db, conv_id, listing)
    changed = {_changed_market(field) for field in written}
    saved = [market for market in changed if _stored_category(listing, market)]
    missing = [market for market in changed if not _stored_category(listing, market)]
    message = _saved_message(saved, missing) or "Choose the last category in that branch so the form can show its fields."
    _category_note(db, conv_id, message)


async def _apply_saved_agent_category(conv_id: str, *, operations, source_text: str) -> None:
    from anteroom.database import in_worker_session

    inputs = await in_worker_session(_saved_category_inputs, conv_id)
    if inputs is None:
        return
    current, parent = inputs
    requested = requested_choices(operations, source_text)
    listing = copy.deepcopy(current)
    written = await apply_native_categories(listing, parent, requested)
    if not written:
        if _rejected_explicit(listing, requested):
            await in_worker_session(
                _category_note, conv_id, "Choose the last category in that branch so the form can show its fields.")
        return
    await in_worker_session(_save_category_choice, conv_id, listing, written)


def _rejected_explicit(listing: dict, requested: dict) -> bool:
    named = _mapping(requested.get("ids"))
    return any(_text(value) and _stored_category(listing, market) != _text(value) for market, value in named.items())
