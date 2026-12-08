"""Vendoo's ``categoryV2`` objects, and picking one from its search answers.

Breadcrumbs, category search hits and Vendoo's category mapping all reduce to
the ``{id, displayPath, …}`` object the form stores when a tree leaf is chosen.
"""

from __future__ import annotations

import json
from typing import Any

from anteroom.services.vendoo_item_shape import _clean


def path_parts(path: Any) -> list[str]:
    """Split a Vendoo breadcrumb (string or list) into displayPath parts."""
    if isinstance(path, list):
        return [str(part).strip() for part in path if str(part or "").strip()]
    text = str(path or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.split(">") if part.strip()]


def category_v2(category_id: Any = None, path: Any = None) -> dict[str, Any] | None:
    """Build the ``categoryV2`` object Vendoo's form stores when a tree leaf is chosen."""
    parts = path_parts(path)
    cat_id = _clean(category_id)
    if not cat_id and not parts:
        return None
    out: dict[str, Any] = {}
    if cat_id:
        out["id"] = cat_id
    if parts:
        out["displayPath"] = parts
    return out or None


def hit_display_path(hit: dict[str, Any]) -> list[str]:
    """Breadcrumb parts from a search hit, whichever key carries them."""
    for key in ("all_category_label", "displayPath", "display_path", "searchable_text", "path", "text"):
        parts = path_parts(hit.get(key))
        if parts:
            return parts
    return []


def _hit_extras(hit: dict[str, Any]) -> dict[str, Any] | None:
    """``extras`` is indexed as a JSON string (``payload_text``)."""
    extras = hit.get("extras")
    if isinstance(extras, dict):
        return extras
    raw = hit.get("payload_text")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        if isinstance(parsed, dict):
            return parsed
    return None


def category_from_hit(hit: dict[str, Any] | None, fallback_path: str = "") -> dict[str, Any] | None:
    """Turn a ``/api/category/search`` hit into Vendoo's full ``categoryV2``.

    The picker stores more than ``{id, displayPath}``: the eBay form needs the
    ancestor id chain and ``extras.siteId`` to look the leaf's aspects up, and
    throws without them. Anything the hit does not carry is left off rather
    than invented, so a thin hit still yields the minimal object.
    """
    if not isinstance(hit, dict):
        return category_v2(path=fallback_path)
    cat_id = hit.get("id") or hit.get("category_id") or hit.get("value") or hit.get("key")
    out = category_v2(cat_id, hit_display_path(hit) or fallback_path)
    if not out:
        return None
    label = hit.get("last_subcategory_label") or hit.get("most_relevant_text") or hit.get("displayName")
    if isinstance(label, str) and label.strip():
        out["displayName"] = label.strip()
    for source, dest in (("is_leaf", "isLeaf"), ("isLeaf", "isLeaf"),
                         ("has_children", "hasChildren"), ("hasChildren", "hasChildren")):
        if dest not in out and hit.get(source) is not None:
            out[dest] = bool(hit[source])
    ancestors = hit.get("parent_category_id_path")
    if isinstance(ancestors, list) and cat_id:
        chain = [str(part) for part in ancestors if str(part or "").strip()]
        out["path"] = [*chain, str(cat_id)]
    extras = _hit_extras(hit)
    if extras is not None:
        out["extras"] = extras
    return out


def _resolved_category(listing: dict[str, Any], marketplace: str) -> dict[str, Any] | None:
    """The full ``categoryV2`` the resolver stashed for this marketplace."""
    objects = listing.get("marketplace_category_objects")
    hit = objects.get(marketplace) if isinstance(objects, dict) else None
    return dict(hit) if isinstance(hit, dict) and hit.get("id") else None


def _category(listing: dict[str, Any]) -> Any:
    """Prefer a resolved Vendoo category object; fall back to the display path."""
    resolved = _resolved_category(listing, "general")
    if resolved:
        return resolved
    resolved = category_v2(listing.get("category_id"), listing.get("category_path"))
    if resolved and resolved.get("id"):
        return resolved
    path = _clean(listing.get("category_path"))
    return path
