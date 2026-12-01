"""Each direct marketplace's taxonomy leaf and category-specific fields."""
from __future__ import annotations

import asyncio
import copy
import logging
import re
from typing import Any

log = logging.getLogger("anteroom.direct_categories")

_ID = re.compile(r"[1-9]\d{0,14}")


def _category_title(listing: dict) -> str:
    title = " ".join(str(listing.get("title") or "").split())
    return "" if title.casefold() in {"draft listing", "new listing"} else title


def search_text(listing: dict, evidence: str = "") -> str:
    """The few words eBay and Etsy can match a category from."""
    paths = listing.get("marketplace_categories")
    if not isinstance(paths, dict):
        paths = {}
    path = ""
    for key in ("ebay", "etsy"):
        path = str(paths.get(key) or "")
        if path:
            break
    if not path:
        path = str(listing.get("category_path") or "")
    parts = [part.strip() for part in path.split(">") if part.strip()]
    context = " ".join(parts[1:] if len(parts) > 1 else parts)
    text = " ".join(part for part in (context, _category_title(listing)) if part)
    if not text:
        text = " ".join(str(evidence or "").split())
    return text[:80]


def direct_category_id(listing: dict, marketplace: str) -> str:
    raw = listing.get("direct_category_ids")
    if not isinstance(raw, dict):
        return ""
    text = str(raw.get(marketplace) or "").strip()
    return text if _ID.fullmatch(text) else ""


def pick_ebay_suggestion(body: dict) -> dict[str, str] | None:
    """eBay's first suggestion: id and the path from the root down to that leaf."""
    suggestions = body.get("categorySuggestions") if isinstance(body, dict) else None
    if not suggestions:
        return None
    first = suggestions[0] if isinstance(suggestions[0], dict) else {}
    category = first.get("category")
    if not isinstance(category, dict):
        category = {}
    if not category.get("categoryId"):
        return None
    ancestors = first.get("categoryTreeNodeAncestors") or []
    names = [str(item.get("categoryName") or "").strip() for item in reversed(ancestors) if isinstance(item, dict)]
    names.append(str(category.get("categoryName") or "").strip())
    names = [name for name in names if name]
    return {"id": str(category["categoryId"]), "path": " > ".join(names)}


def _tokens(text: str) -> list[str]:
    text = re.sub(r"\bt[\s-]?shirts?\b", "tshirt", text, flags=re.I)
    return [word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) > 2]


# Branches for a narrower kind of buyer. A leaf in one needs the category or title to say so.
_NICHE = {"pet", "dog", "cat", "wedding", "bridal", "bride"}
# Branches for a narrower kind of garment, and the words that ask for each. Without one,
# a pair of chinos is not sleep pants and a tee is not a swim top.
_NARROW = {
    "pajama": {"pajama", "sleep", "sleepwear", "nightgown", "robe"},
    "swimwear": {"swimwear", "swim", "swimsuit", "bikini"},
    "lingerie": {"lingerie", "intimate", "bra", "pantie", "panty", "garter"},
    "costume": {"costume"},
}
# General roots that hold clothing. A category from any other root never lands in
# Etsy's Clothing or Shoes because of a shared word: a boiler's "Expansion Tanks" are not tank tops.
_APPAREL_ROOTS = {"clothing, shoes & accessories", "baby", "clothing", "shoes"}
_ETSY_APPAREL = {"clothing", "shoes"}


def _department(text: str) -> str:
    """Men or women when the text names an adult department, else empty."""
    words = set(re.findall(r"[a-z]+", text.lower()))
    if words & {"kids", "kid", "boys", "boy", "girls", "girl", "baby", "toddler", "infants", "children"}:
        return ""
    return "women" if words & {"women", "womens"} else "men" if words & {"men", "mens"} else ""


def _etsy_department(path: str) -> str:
    """The Etsy department a leaf sits under: men, women, kids, adult (gender-neutral) or none."""
    for part in path.split(">"):
        name = part.strip().casefold()
        if name.startswith("women's"):
            return "women"
        if name.startswith("men's"):
            return "men"
        if re.search(r"\b(kids|boys|girls|baby)\b", name):
            return "kids"
        if name.startswith("gender-neutral adult"):
            return "adult"
    return ""


def pick_etsy_leaf(leaves: list[dict], query: str, *, hint: str = "") -> dict[str, str] | None:
    """Use the category path to constrain matches and the item type to refine broad apparel categories."""
    # General's apparel root names every kind of item, so its words choose nothing.
    parts = [part.strip() for part in query.split(">")]
    outside_apparel = len(parts) > 1 and parts[0].casefold() not in _APPAREL_ROOTS
    if len(parts) > 2 and parts[0].casefold() == "clothing, shoes & accessories":
        query = " > ".join(parts[1:])
    tokens = {word.rstrip("s") for word in _tokens(query)}
    if not tokens:
        return None
    product_tokens = {word.rstrip("s") for word in _tokens(query.split(">")[-1])}
    # An adult Men's or Women's item stays in that department on Etsy, never Kids' or Baby.
    department = _department(query)
    hint_words = {word.rstrip("s") for word in _tokens(hint)}
    if "tee" in hint_words:
        hint_words.add("tshirt")
    # Etsy groups women's button-down shirts with Blouses.
    if department == "women" and "shirt" in hint_words:
        hint_words.add("blouse")
    ranked: list[tuple[tuple[int, ...], int, dict]] = []
    for leaf in leaves:
        path = str(leaf.get("path") or "")
        words = {word.rstrip("s") for word in _tokens(path)}
        # Pet clothing is for a pet, and a wedding hat for a wedding, only when the query says so.
        if (words & _NICHE) - tokens:
            continue
        if outside_apparel and path.split(">")[0].strip().casefold() in _ETSY_APPAREL:
            continue
        if any(word in words and not tokens & asks for word, asks in _NARROW.items()):
            continue
        target_department = _etsy_department(path) if department else ""
        if department and target_department not in ("", department):
            continue
        product_score = len(product_tokens & words)
        if not product_score:
            continue
        leaf_words = {word.rstrip("s") for word in _tokens(path.split(">")[-1])}
        # The hint distinguishes leaves inside the chosen apparel department.
        # The category path still decides which garment family and niche are eligible.
        in_clothing_department = bool(target_department and path.startswith("Clothing >"))
        item_words = hint_words if in_clothing_department else set()
        score = (
            int(in_clothing_department and leaf_words == product_tokens),
            len((leaf_words - product_tokens) & item_words),
            len(product_tokens & leaf_words),
            product_score,
            len(tokens & words),
            -len(leaf_words - tokens - item_words),
        )
        ranked.append((score, len(path), leaf))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[:2], reverse=True)
    score, _, leaf = ranked[0]
    _, _, leaf_overlap, _, _, extra_words_score = score
    # A word shared by several equally plausible adult subtypes ("Tops") cannot distinguish them.
    if (
        department and str(leaf.get("path") or "").startswith("Clothing >")
        and leaf_overlap and extra_words_score < 0 and len(ranked) > 1 and score == ranked[1][0]
    ):
        return None
    return {"id": str(leaf["id"]), "path": str(leaf.get("path") or leaf["id"])}


def _fold(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def merge_live_fields(vendoo_fields: list[dict], live_fields: list[dict], listing: dict, marketplace: str) -> list[dict]:
    """Live names, required flags, and choices, laid over Vendoo's fields.

    A field Vendoo already has keeps Vendoo's key, so Send still finds the value.
    A field only the live schema has is added under the live name, which is what
    direct List sends. eBay's condition list is not copied onto Vendoo's condition.
    """
    from anteroom.services.fill_log import listing_value_for_field
    from anteroom.services.form_schema import field_applies, live_belongs_on_form

    by_fold: dict[str, dict] = {}
    for row in vendoo_fields:
        by_fold.setdefault(_fold(str(row.get("label") or "")), row)
        by_fold.setdefault(_fold(str(row.get("key") or "")), row)
    for live in live_fields:
        if str(live.get("id") or "") == "condition" or not live.get("name"):
            continue
        options = [str(value.get("label") or "") for value in live.get("values") or [] if value.get("label")]
        rules = {
            "required": bool(live.get("required")), "multi": bool(live.get("multi")),
            "selection_only": live.get("mode") == "selection", "options": options,
            "max_values": live.get("max_values"), "max_length": live.get("max_length"),
            "options_source": "marketplace",
            "on_form": live_belongs_on_form(live) and field_applies(str(live["name"]), listing),
        }
        hit = by_fold.get(_fold(str(live["name"])))
        if hit:
            hit.update(rules)
            continue
        row = {
            "key": str(live["name"]),
            "label": str(live["name"]),
            "value": listing_value_for_field(listing, marketplace, str(live["name"])) or "",
            **rules,
        }
        vendoo_fields.append(row)
        by_fold[_fold(row["label"])] = row
    return vendoo_fields


async def overlay_live_fields(listing: dict, marketplace: str, fields: list[dict]) -> list[dict]:
    """The editor's rows for one marketplace, with the live schema merged when it is cached or readable."""
    if marketplace not in ("ebay", "etsy"):
        return fields
    category_id = direct_category_id(listing, marketplace)
    if not category_id:
        return fields
    from anteroom.services import marketplace_schemas

    try:
        live = await marketplace_schemas.fields(marketplace, category_id)
    except Exception as exc:  # noqa: BLE001 - the Vendoo form still renders
        log.info("No live %s fields for %s: %s", marketplace, category_id, exc)
        return fields
    return merge_live_fields(fields, live, listing, marketplace)


def live_fields_prompt(listing: dict) -> str:
    """Exact eBay and Etsy field names for generation. Empty when the live schema is not cached yet."""
    from anteroom.services.category_fields import load_rows
    from anteroom.services.marketplace_schemas import EBAY_ASPECTS, ETSY_PROPERTIES, ebay_schema_cache_key

    ids = listing.get("direct_category_ids")
    if not isinstance(ids, dict):
        ids = {}
    blocks = []
    for marketplace, cache_key, bucket in (
        ("ebay", ebay_schema_cache_key(EBAY_ASPECTS), "ebay_specifics"),
        ("etsy", ETSY_PROPERTIES, "etsy_specifics.category_specifics"),
    ):
        category_id = direct_category_id(listing, marketplace)
        rows = load_rows(cache_key, category_id) if category_id else None
        if not rows:
            continue
        lines = []
        for field in rows:
            name = str(field.get("name") or "").strip()
            if not name:
                continue
            line = f"- {name}" + (" (required)" if field.get("required") else "")
            labels = [str(value.get("label") or "") for value in (field.get("values") or []) if value.get("label")]
            if labels:
                shown = ", ".join(labels[:8])
                line += f" — {shown}" + ("…" if len(labels) > 8 else "")
            lines.append(line)
            if len(lines) == 40:
                break
        path = str(ids.get(f"{marketplace}_path") or category_id)
        blocks.append(
            f"{marketplace.title()} category {path} (id {category_id}). "
            f"Fill these under {bucket} using these exact names:\n" + "\n".join(lines)
        )
    if not blocks:
        return ""
    return (
        "\n\n--- eBay and Etsy category fields ---\n"
        "These are the fields eBay and Etsy list for this category. Fill them under the names above. "
        "Use each marketplace's exact field names and dropdown choices.\n\n"
        + "\n\n".join(blocks)
    )


async def _ebay_leaf(query: str) -> dict[str, str] | None:
    from anteroom.services import marketplace_schemas
    from anteroom.services.ebay_client import EbayClient

    from anteroom.services.seller_region import seller_region

    client = await EbayClient.connect()
    site = (await asyncio.to_thread(seller_region)).ebay_marketplace
    body = await marketplace_schemas.ebay_category_suggestions(client, site, query)
    hit = pick_ebay_suggestion(body if isinstance(body, dict) else {})
    if not hit:
        return None
    try:
        await marketplace_schemas.ebay_aspects(client, hit["id"], marketplace=site)
    except Exception as exc:  # noqa: BLE001 - the category still stands; the editor can read the schema later
        log.info("No eBay aspects for %s: %s", hit["id"], exc)
    return hit


async def _etsy_leaf(query: str, *, hint: str = "") -> dict[str, str] | None:
    from anteroom.services import marketplace_schemas

    hit = pick_etsy_leaf(list(await marketplace_schemas.etsy_taxonomy()), query, hint=hint)
    if not hit:
        return None
    try:
        await marketplace_schemas.etsy_properties(hit["id"])
    except Exception as exc:  # noqa: BLE001 - same as eBay: the leaf is still the one direct List uses
        log.info("No Etsy properties for %s: %s", hit["id"], exc)
    return hit


async def attach_direct_categories(listing: dict, evidence: str = "") -> dict[str, Any]:
    """Choose the live leaves and remember them on the listing. Vendoo's category ids stay as they are."""
    from anteroom.services.category_lookup import analysis_category
    from anteroom.services.seller_overrides import locked_paths

    current = listing.get("direct_category_ids")
    current = dict(current) if isinstance(current, dict) else {}
    query = search_text(listing, evidence)
    if not query:
        return current
    paths = listing.get("marketplace_categories")
    if not isinstance(paths, dict):
        paths = {}
    etsy_query = str(listing.get("category_path") or paths.get("ebay") or paths.get("etsy") or query)
    etsy_hint = _category_title(listing) or analysis_category(evidence)
    locks = locked_paths(listing)
    from anteroom.services.seller_region import seller_region

    site = (await asyncio.to_thread(seller_region)).ebay_marketplace
    cache_query = "\n".join((query, etsy_query, etsy_hint))
    if site != "EBAY_US":
        cache_query += "\n" + site
    chosen = dict(current)
    if chosen.get("query") != cache_query:
        for key in ("ebay", "ebay_path", "etsy", "etsy_path", "poshmark", "depop", "mercari"):
            if f"direct_category_ids.{key.removesuffix('_path')}" not in locks:
                chosen.pop(key, None)
    markets = {market for market in ("ebay", "poshmark", "depop", "mercari")
               if not direct_category_id({"direct_category_ids": chosen}, market)}
    if site != "EBAY_US":
        # The locally synchronized eBay tree belongs to the US marketplace.
        markets.discard("ebay")
    if markets:
        from anteroom.database import in_worker_session
        from anteroom.services.agent_categories import apply_agent_categories, tree_leaves
        from anteroom.services.native_category_match import native_rows

        # Each form's own options, matched the same way as a category change in
        # the editor. A known eBay leaf needs no network search.
        # A copy, so filling a category here does not clear the sizes generation wrote.
        ebay = await in_worker_session(tree_leaves, "ebay") if "ebay" in markets else []
        apply_agent_categories({**copy.deepcopy(listing), "direct_category_ids": chosen},
                               {**native_rows(), "ebay": ebay}, markets=markets)
    if "direct_category_ids.ebay" not in locks and not direct_category_id({"direct_category_ids": chosen}, "ebay"):
        try:
            hit = await _ebay_leaf(query)
        except Exception as exc:  # noqa: BLE001 - generation continues on Vendoo's category
            log.info("No live eBay category: %s", exc)
            hit = None
        if hit:
            chosen["ebay"] = hit["id"]
            chosen["ebay_path"] = hit["path"]
    if "direct_category_ids.etsy" not in locks and not direct_category_id({"direct_category_ids": chosen}, "etsy"):
        try:
            hit = await _etsy_leaf(etsy_query, hint=etsy_hint)
        except Exception as exc:  # noqa: BLE001 - generation continues on Vendoo's category
            log.info("No live Etsy category: %s", exc)
            hit = None
        if hit:
            chosen["etsy"] = hit["id"]
            chosen["etsy_path"] = hit["path"]
    if any(chosen.get(market) for market in ("ebay", "etsy", "poshmark", "depop", "mercari")):
        chosen["query"] = cache_query
    else:
        chosen.pop("query", None)
    if chosen:
        listing["direct_category_ids"] = chosen
    else:
        listing.pop("direct_category_ids", None)
    return chosen
