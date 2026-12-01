"""The fields a saved listing still needs on each marketplace.

One count for every place that shows readiness: the listing editor's
marketplace tabs, List everywhere, and the inventory, on the web and the
iPhone. A field is missing when the marketplace's form requires it and the
listing leaves it empty or unusable (the pre-flight's blocking and required
gaps), or when the marketplace rejected it on the last List and the seller has
not edited it since. A field named both ways counts once.
"""
from __future__ import annotations

import re

from sqlalchemy import select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from anteroom.models.catalog import CategoryTreeNode
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services.direct_preflight import Context, same_answer

# How the seller knows a field whose report carries no form label.
_NAMES = {"direct_category_ids": "Category", "marketplace_category_ids": "Category",
          "package_dimensions_in": "Package size", "weight_oz": "Weight", "sku": "SKU",
          "marketplace_photos": "Photos", "when_made": "When made", "parcelSize": "Parcel size",
          "shippingClassId": "Shipping", "shipsFrom": "Ships from", "nativeSizeId": "Size"}
# Most listings a single readiness request reads; the inventory asks for the rows on screen.
MAX_LISTINGS = 50


def label(field: str) -> str:
    """A readable name for a field path: its own name, not its place in the listing."""
    parts = [part for part in str(field).split(".") if part]
    if not parts:
        return "Field"
    for part in (parts[-1], parts[0]):
        if part in _NAMES:
            return _NAMES[part]
    leaf = parts[-1]
    if leaf.endswith("_specifics"):
        return "Details"
    if " " in leaf:
        return leaf  # Already the marketplace's own label, such as an eBay aspect.
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", leaf).replace("_", " ").strip().lower()
    return words[:1].upper() + words[1:]


def missing(gaps: list[dict], rejected: list[dict] | None = None) -> list[dict]:
    """Each field the marketplace still needs, once: ``{"field", "label", "message"}``.

    Pre-flight gaps that refuse List or name an empty required row count;
    advice that does not (an account default, a photo left off) does not.
    """
    out: list[dict] = []
    seen: set[str] = set()
    candidates = [item for item in gaps if item.get("blocking") or item.get("required")]
    candidates += [item for item in rejected or [] if isinstance(item, dict) and item.get("field")]
    for item in candidates:
        field = str(item["field"])
        # A form's own label can end in a colon ("Ships from:"); the name does not.
        name = str(item.get("label") or "").strip().rstrip(":").strip() or label(field)
        keys = {same_answer(field), f"label:{name.casefold()}"}
        if keys & seen:
            continue
        seen |= keys
        out.append({"field": field, "label": name, "message": str(item.get("message") or "")})
    return out


def rejected_fields(record: dict) -> list[dict]:
    """The fields the last List was refused for, while that refusal still stands."""
    fields = record.get("error_fields")
    return fields if record.get("error") and isinstance(fields, list) else []


def for_listings(db: Session, conv_ids: list[str]) -> dict[str, dict]:
    """Each listing's readiness per marketplace, as the editor's pre-flight reports it.

    Listings this seller cannot read are left out. Synchronous: routes call it
    from the threadpool.
    """
    from anteroom.services import native_form, native_marketplaces
    from anteroom.services.job_snapshot import prepare_listing_snapshots
    from anteroom.services.native_contract import copy_listing

    ids = list(dict.fromkeys(conv_ids))[:MAX_LISTINGS]
    if not ids:
        return {}
    rows = ListingRepo(db).current_revisions_for(ids)
    items = [(conv, revision.listing_json) for conv, revision in rows.values()
             if revision is not None and isinstance(revision.listing_json, dict)]
    out: dict[str, dict] = {key: {"revision_id": None, "marketplaces": {}} for key in ids if key in rows}
    if not items:
        return out

    item_ids = [conv.id for conv, _ in items]
    photos = ConversationRepo(db).all_photos_for(item_ids)
    records = MarketplaceListingRepo(db).for_conversations(item_ids)
    prepared = prepare_listing_snapshots(db, items)
    marketplaces = list(native_marketplaces.NAMES)
    leaves, context = _preload_catalog(db, list(prepared.values()), marketplaces)

    for conv_id in out:
        revision = rows[conv_id][1]
        if conv_id not in prepared or revision is None:
            continue
        listing = prepared[conv_id]
        results = {}
        for marketplace in marketplaces:
            attached = native_form.attach_form(
                copy_listing(listing), marketplace, leaves=leaves, schemas=context.schemas,
            )
            result = native_marketplaces.preflight_for_marketplace(
                db, conv_id, listing, photos.get(conv_id, []), records.get(conv_id, {}), marketplace,
                attached=attached, context=context,
            )
            results[marketplace] = {"missing": result["missing"]}
        out[conv_id] = {
            "revision_id": revision.id,
            "marketplaces": results,
        }
    return out


def _preload_catalog(db: Session, listings: list[dict], marketplaces: list[str]) -> tuple[dict, Context]:
    from anteroom.services import category_fields, marketplace_schemas, native_form
    from anteroom.services.direct_categories import direct_category_id
    from anteroom.services.leaf_schemas import tree_leaves
    from anteroom.services.seller_region import seller_region

    paths = {(market, path) for listing in listings for market in marketplaces
             if (path := native_form.category_path(listing, market))}
    leaves = {}
    if paths:
        try:
            with db.begin_nested():
                leaves = tree_leaves(db, paths)
        except SQLAlchemyError:
            pass  # Missing cached leaves are handled by the ordinary form builder.
    direct_ids = {(market, category) for listing in listings for market in ("ebay", "etsy")
                  if (category := direct_category_id(listing, market))}
    statuses = {}
    if direct_ids:
        node = CategoryTreeNode
        statuses = {(market, category): is_leaf for market, category, is_leaf in db.execute(
            select(node.marketplace, node.category_id, node.is_leaf)
            .where(tuple_(node.marketplace, node.category_id).in_(direct_ids))
        )}

    keys = {native_form.vendoo_schema_key(listing, market, leaves)
            for listing in listings for market in marketplaces if market != "mercari"}
    if direct_ids:
        ebay_key = marketplace_schemas.ebay_schema_cache_key(
            marketplace_schemas.EBAY_ASPECTS, seller_region(db=db).ebay_marketplace,
        )
        keys.update((ebay_key if market == "ebay" else marketplace_schemas.ETSY_PROPERTIES, category)
                    for market, category in direct_ids)
    keys = {(market, category) for market, category in keys if category}
    schemas = {}
    if keys:
        try:
            with db.begin_nested():
                schemas = category_fields.load_rows_many(keys, db=db)
        except SQLAlchemyError:
            pass  # The marketplace checks can run without cached schemas.
    return leaves, Context(category_leaves=statuses, schemas=schemas)
