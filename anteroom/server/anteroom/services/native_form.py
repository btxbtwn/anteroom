"""The marketplace section Vendoo would save, built for a direct listing.

Direct List used to send the raw listing JSON. Vendoo Send runs the same
section builder first, which is where defaults, brands, shipping, and
condition text are written. Direct List now sends that section too, built
against the marketplace leaf the listing's breadcrumb names today — resolved
from the seeded category tree, so no Vendoo lookup has to have run first.
"""
from __future__ import annotations

import logging
from typing import Any

from anteroom.services.vendoo_categories import category_from_hit, path_parts
from anteroom.services.leaf_schemas import load_schema
from anteroom.services.vendoo_item_build import _general_details, _listing_section

log = logging.getLogger("anteroom.native_form")


def _category_parts(listing: dict, marketplace: str) -> list[str]:
    paths = listing.get("marketplace_categories")
    return path_parts(paths.get(marketplace)) if isinstance(paths, dict) else []


def category_path(listing: dict, marketplace: str) -> str:
    """The normalized breadcrumb used to look up a seeded leaf."""
    return " > ".join(path_parts(" > ".join(_category_parts(listing, marketplace))))


def _category_resolution(objects: dict, marketplace: str, parts: list[str], *,
                         db=None, leaves=None) -> tuple[dict | None, bool]:
    stored = objects.get(marketplace)
    if isinstance(stored, dict) and stored.get("id") and stored.get("path") \
            and path_parts(stored.get("displayPath")) == parts:
        return stored, True
    from anteroom.services.leaf_schemas import tree_leaf

    path = " > ".join(parts)
    hit = (tree_leaf(marketplace, path, db=db) if leaves is None
           else leaves.get((marketplace, " > ".join(path_parts(path)))))
    return category_from_hit(hit, path), False


def vendoo_schema_key(listing: dict, marketplace: str, leaves: dict) -> tuple[str, str]:
    """The Vendoo schema this form will read after resolving its saved breadcrumb."""
    ids = listing.get("marketplace_category_ids", {})
    objects = listing.get("marketplace_category_objects", {})
    parts = _category_parts(listing, marketplace)
    if parts and isinstance(ids, dict) and isinstance(objects, dict):
        leaf, _ = _category_resolution(objects, marketplace, parts, leaves=leaves)
        return marketplace, str((leaf or {}).get("id") or "")
    return marketplace, str(ids.get(marketplace) or "") if isinstance(ids, dict) else ""


def resolve_category(listing: dict[str, Any], marketplace: str, *, db=None, leaves=None) -> None:
    """Point the listing's ids for ``marketplace`` at the leaf its breadcrumb names now.

    A stored category object is kept only while it still names the same path:
    a live Vendoo hit carries extras the tree does not. Otherwise the leaf and
    its ancestor id chain come from the seeded tree, and a path the tree does
    not know clears the old ids rather than reusing them for a new category.
    """
    parts = _category_parts(listing, marketplace)
    if not parts:
        return
    ids = listing.setdefault("marketplace_category_ids", {})
    objects = listing.setdefault("marketplace_category_objects", {})
    if not isinstance(ids, dict) or not isinstance(objects, dict):
        return
    leaf, stored = _category_resolution(objects, marketplace, parts, db=db, leaves=leaves)
    if stored and leaf is not None:
        ids[marketplace] = str(leaf["id"])
        return

    specifics = listing.get(f"{marketplace}_specifics")
    if isinstance(specifics, dict):
        specifics.pop("categoryId", None)
    if leaf and leaf.get("id"):
        ids[marketplace] = str(leaf["id"])
        objects[marketplace] = leaf
    else:
        ids.pop(marketplace, None)
        objects.pop(marketplace, None)


def _leaf_specs(marketplace: str, leaf_id: str, *, db=None, schemas=None):
    """Vendoo's cached field schema for the leaf, when one has been read."""
    from anteroom.services.category_fields import load_fields
    from anteroom.services.vendoo_specifics import specs_from_rows

    if not leaf_id:
        return None
    try:
        if schemas is not None:
            rows = schemas.get((marketplace, leaf_id))
            return specs_from_rows(rows) if rows is not None else None
        if db is not None:
            with db.begin_nested():
                return load_fields(marketplace, leaf_id, db=db)
        return load_fields(marketplace, leaf_id)
    except Exception:  # noqa: BLE001 - a missing cache only means fewer coded fields
        log.info("No cached %s schema for %s", marketplace, leaf_id)
        return None


def vendoo_form(listing: dict[str, Any], marketplace: str, *, db=None, schemas=None) -> dict[str, Any]:
    """Overrides, marketplace specifics, and category aspects for one marketplace.

    Built even when Vendoo would leave the form empty (modern resale on Etsy).
    Direct listing warns and still sends the fields.
    """
    schema = load_schema()
    unresolved: list[dict[str, str]] = []
    general = _general_details(listing, schema, [], unresolved)
    ids = listing.get("marketplace_category_ids")
    leaf_id = str(ids.get(marketplace) or "") if isinstance(ids, dict) else ""
    specs = _leaf_specs(marketplace, leaf_id, db=db, schemas=schemas)
    section = _listing_section(marketplace, listing, general, schema, unresolved, specs)
    return {
        "overrides": section.get("overrides") or {},
        "specifics": section.get("marketplaceSpecifics") or {},
        "aspects": section.get("categorySpecifics") or {},
        # Values the section could not encode; the direct pre-flight shows them.
        "unresolved": unresolved,
    }


def attach_form(snapshot: dict[str, Any], marketplace: str, *, db=None, leaves=None, schemas=None) -> dict[str, Any]:
    from anteroom.services.user_settings import (
        apply_mercari_shoebox_default,
        get_mercari_shipping_label,
        get_ships_from_zip,
    )

    resolve_category(snapshot, marketplace, db=db, leaves=leaves)
    form = ({"overrides": {"categoryV2": (snapshot.get("marketplace_category_objects") or {}).get("mercari") or {}},
             "specifics": {}, "aspects": {}, "unresolved": []} if marketplace == "mercari"
            else vendoo_form(snapshot, marketplace, db=db, schemas=schemas))
    from anteroom.services.stock_locations import stock_location

    stocked = stock_location(snapshot)
    # The item's own location decides the ship-from; the saved ZIP is for items without one.
    zip_code = stocked["postal_code"] if stocked else get_ships_from_zip()
    if zip_code:
        form["ships_from_zip"] = zip_code
        if marketplace == "mercari":
            specifics = snapshot.get("mercari_specifics")
            specifics = specifics if isinstance(specifics, dict) else {}
            if not str(specifics.get("shipsFrom") or "").strip():
                specifics["shipsFrom"] = zip_code
                snapshot["mercari_specifics"] = specifics
    shipping_label = get_mercari_shipping_label()
    if marketplace == "mercari" and shipping_label:
        # The class id belongs to one weight tier, so the label is the preference;
        # the extension matches it against the labels this package can use.
        form["mercari_shipping_label"] = shipping_label
    if marketplace == "mercari":
        apply_mercari_shoebox_default(snapshot)
    snapshot["form"] = form
    return snapshot
