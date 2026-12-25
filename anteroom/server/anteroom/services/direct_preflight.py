"""What a direct List needs before anything is written, per marketplace.

The snapshot a direct List sends is the one Vendoo Send prepares: Item Details
(SKU, package size, original price, category override, labels), condition and
gender normalisation and learned fields, with the marketplace section Vendoo
would save attached as ``form``. Each marketplace's requirements read that
snapshot and answer gaps, ``{"field", "message", "blocking"}``.

A blocking gap refuses List before a job or any write exists, with the result
contract's ``missing_fields``, so the seller (or chat) can fix the listing and
press List again. The rest are shown beside List and do not stop it.

Requirements are plain functions registered with ``requirement``. Each
marketplace module registers its own; ``RULE_MODULES`` names the modules that
hold them, so a marketplace's rules plug in by adding one name.
"""
from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from anteroom.services.listing_result import failure

NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}
RULE_MODULES = ("anteroom.services.ebay_listings", "anteroom.services.etsy_listings",
                "anteroom.services.chrome_listing")


@dataclass
class Context:
    """What a requirement may read besides the snapshot."""
    db: Session | None = None
    # Choices made beside List rather than in the listing.
    choices: dict[str, Any] = field(default_factory=dict)
    category_leaves: dict[tuple[str, str], bool] | None = None
    schemas: dict[tuple[str, str], list[dict] | None] | None = None

    def is_leaf(self, marketplace: str, category_id: str) -> bool | None:
        """None when the seeded category tree does not know the id."""
        if self.category_leaves is not None:
            return self.category_leaves.get((marketplace, category_id))
        if self.db is None or not category_id:
            return None
        from anteroom.models.catalog import CategoryTreeNode

        node = self.db.query(CategoryTreeNode).filter_by(marketplace=marketplace, category_id=str(category_id)).one_or_none()
        return None if node is None else bool(node.is_leaf)

    def schema_rows(self, marketplace: str, category_id: str) -> list[dict] | None:
        if self.schemas is not None:
            return self.schemas.get((marketplace, category_id))
        from anteroom.services.category_fields import load_rows

        return load_rows(marketplace, category_id, db=self.db)


Requirement = Callable[[dict, Context], list[dict]]
_REQUIREMENTS: dict[str, list[Requirement]] = {}


def requirement(*marketplaces: str) -> Callable[[Requirement], Requirement]:
    """Register a check that answers the gaps one or more marketplaces would refuse."""
    def register(check: Requirement) -> Requirement:
        for marketplace in marketplaces:
            rules = _REQUIREMENTS.setdefault(marketplace, [])
            if check not in rules:
                rules.append(check)
        return check

    return register


def gap(field_path: str, message: str, *, blocking: bool = True, required: bool = False,
        label: str | None = None) -> dict:
    """One answer a marketplace needs. ``required`` marks an empty required field
    that does not refuse List on its own but still counts toward readiness."""
    return {"field": field_path, "message": message, "blocking": blocking,
            **({"required": True} if required else {}), **({"label": label} if label else {})}


_GAP_FIXES = {
    "direct_category_ids.mercari": "anteroom conversations fields --conv-id CONV --path direct_category_ids.mercari --value CATEGORY_ID",
    "mercari_specifics.size": "anteroom conversations fields --conv-id CONV --path mercari_specifics.size --value M",
    "mercari_specifics.package.fitsShoebox": "anteroom conversations fields --conv-id CONV --path mercari_specifics.package.fitsShoebox --value yes",
    "mercari_specifics.package.pounds": "anteroom conversations fields --conv-id CONV --path mercari_specifics.package.pounds --value 1",
    "mercari_specifics.shippingClassId": "anteroom conversations fields --conv-id CONV --path mercari_specifics.shippingClassId --value LABEL_ID",
    "mercari_specifics.shipsFrom": "anteroom conversations fields --conv-id CONV --path mercari_specifics.shipsFrom --value ZIP_CODE",
    "size": "anteroom conversations fields --conv-id CONV --path size --value M",
    "mercari_specifics.brand": "anteroom conversations fields --conv-id CONV --path mercari_specifics.noBrand --value true",
    "mercari_specifics.noBrand": "anteroom conversations fields --conv-id CONV --path mercari_specifics.noBrand --value true",
    "depop_specifics.parcelSize": "anteroom conversations fields --conv-id CONV --path depop_specifics.parcelSize --value Medium",
    "depop_specifics.style": "anteroom conversations fields --conv-id CONV --path depop_specifics.style --clear",
    "package_dimensions_in": "anteroom conversations fields --conv-id CONV --path package_dimensions_in --value 13x10x3",
    "sku": "anteroom conversations fields --conv-id CONV --path sku --value NEW-SKU",
    "etsy_specifics.when_made": 'anteroom conversations fields --conv-id CONV --path etsy_specifics.when_made --value "Before 2007 (Vintage)"',
    **{f"marketplace_photos.{marketplace}": f'anteroom conversations fields --conv-id CONV --path marketplace_photos.{marketplace} --value ["PHOTO_ID"]'
       for marketplace in ("ebay", "etsy", "poshmark", "mercari", "depop")},
    "price": "anteroom set-price --conversation CONV --price 29.99 --all-marketplaces",
}


def with_fix(item: dict) -> dict:
    """Attach the anteroom command that fills this gap, when one is known."""
    if not isinstance(item, dict) or item.get("fix"):
        return item
    command = _GAP_FIXES.get(str(item.get("field") or ""))
    if not command:
        return item
    return {**item, "fix": {"field": item.get("field"), "command": command}}


def prepare_base(db: Session, conv, listing_json: dict) -> dict:
    """The marketplace-independent snapshot a direct List starts from (one DB read)."""
    from anteroom.services.job_snapshot import prepare_listing_snapshot

    return prepare_listing_snapshot(db, conv, listing_json)


def _apply_marketplace(
    db: Session,
    snapshot: dict,
    marketplace: str,
    *,
    leaves: dict | None = None,
    schemas: dict | None = None,
) -> dict:
    from anteroom.services.native_form import attach_form
    from anteroom.services.seller_overrides import apply_marketplace_overrides

    apply_marketplace_overrides(snapshot, marketplace)
    if marketplace == "poshmark":
        from anteroom.services.poshmark_form import use_availability_id

        use_availability_id(snapshot)
    return attach_form(snapshot, marketplace, db=db, leaves=leaves, schemas=schemas)


def preload_catalog(db: Session, listings: list[dict], marketplaces: list[str]) -> tuple[dict, Context]:
    """Batch-load seeded category leaves, leaf flags, and cached schemas for pre-flight checks."""
    from sqlalchemy import select, tuple_
    from sqlalchemy.exc import SQLAlchemyError

    from anteroom.models.catalog import CategoryTreeNode
    from anteroom.services import category_fields, marketplace_schemas, native_form
    from anteroom.services.direct_categories import direct_category_id
    from anteroom.services.leaf_schemas import tree_leaves
    from anteroom.services.seller_region import seller_region

    paths = {(market, path) for listing in listings for market in marketplaces
             if (path := native_form.category_path(listing, market))}
    leaves: dict = {}
    if paths:
        try:
            with db.begin_nested():
                leaves = tree_leaves(db, paths)
        except SQLAlchemyError:
            pass  # Missing cached leaves are handled by the ordinary form builder.
    direct_markets = [market for market in marketplaces if market in ("ebay", "etsy")]
    direct_ids = {(market, category) for listing in listings for market in direct_markets
                  if (category := direct_category_id(listing, market))}
    statuses: dict[tuple[str, str], bool] = {}
    if direct_ids:
        node = CategoryTreeNode
        statuses = {(market, category): bool(is_leaf) for market, category, is_leaf in db.execute(
            select(node.marketplace, node.category_id, node.is_leaf)
            .where(tuple_(node.marketplace, node.category_id).in_(direct_ids))
        )}

    keys = {native_form.vendoo_schema_key(listing, market, leaves)
            for listing in listings for market in marketplaces if market != "mercari"}
    if direct_ids:
        ebay_key = (
            marketplace_schemas.ebay_schema_cache_key(
                marketplace_schemas.EBAY_ASPECTS, seller_region(db=db).ebay_marketplace,
            )
            if "ebay" in direct_markets
            else None
        )
        for market, category in direct_ids:
            if market == "ebay":
                if ebay_key is not None:
                    keys.add((ebay_key, category))
            else:
                keys.add((marketplace_schemas.ETSY_PROPERTIES, category))
    keys = {(market, category) for market, category in keys if category}
    schemas: dict[tuple[str, str], list[dict] | None] = {}
    if keys:
        try:
            with db.begin_nested():
                schemas = category_fields.load_rows_many(keys, db=db)
        except SQLAlchemyError:
            pass  # The marketplace checks can run without cached schemas.
    return leaves, Context(db=db, category_leaves=statuses, schemas=schemas)


def prepare_many(
    db: Session,
    items: list[tuple[Any, dict]],
    marketplace: str,
) -> tuple[dict[str, dict], Context]:
    """Batch-prepare direct List snapshots and a shared pre-flight Context for one marketplace."""
    if not items:
        return {}, Context(db=db, category_leaves={}, schemas={})
    from anteroom.services.job_snapshot import prepare_listing_snapshots
    from anteroom.services.native_form import attach_form
    from anteroom.services.seller_overrides import apply_marketplace_overrides

    snapshots = prepare_listing_snapshots(db, items)
    poshmark_availability = None
    if marketplace == "poshmark":
        from anteroom.services.poshmark_form import use_availability_id

        poshmark_availability = use_availability_id
    for snapshot in snapshots.values():
        apply_marketplace_overrides(snapshot, marketplace)
        if poshmark_availability is not None:
            poshmark_availability(snapshot)
    leaves, context = preload_catalog(db, list(snapshots.values()), [marketplace])
    for conv_id, snapshot in snapshots.items():
        snapshots[conv_id] = attach_form(
            snapshot, marketplace, db=db, leaves=leaves, schemas=context.schemas,
        )
    return snapshots, context


def prepare_from_base(db: Session, base: dict, marketplace: str) -> dict:
    """Copy a prepared base snapshot (sharing saved forms), apply overrides and attach its form."""
    from anteroom.services.native_contract import copy_listing

    return _apply_marketplace(db, copy_listing(base), marketplace)


def prepare(db: Session, conv, listing_json: dict, marketplace: str) -> dict:
    """The snapshot a direct List sends: Send's preparation plus this marketplace's form."""
    from anteroom.services.job_snapshot import prepare_listing_snapshot

    snapshot = prepare_listing_snapshot(db, conv, listing_json)
    return _apply_marketplace(db, snapshot, marketplace)


def _unresolved(snapshot: dict, marketplace: str) -> list[dict]:
    """Values the marketplace section could not encode. Sent empty, so shown, never hidden."""
    form = snapshot.get("form")
    if not isinstance(form, dict):
        form = {}
    name = NAMES.get(marketplace, marketplace)
    found = []
    for item in form.get("unresolved") or []:
        label = str(item.get("field") or "")
        prefix, _, aspect = label.partition(":")
        if prefix != marketplace or not aspect:
            continue
        field = f"{marketplace}_specifics.category_specifics.{aspect}"
        value = str(item.get("value") or "").strip()
        if not value:
            # A required field left empty. Refused values are reported first, and their note already says why.
            if not any(existing["field"] == field for existing in found):
                found.append(gap(field, f"{name} needs {aspect}, and it is empty.", blocking=False,
                                 required=True, label=aspect))
            continue
        if aspect == "condition":
            # The row shows the grade it would send; say that, not that the row is unfilled.
            found.append(gap(field, f"“{value}” could not be matched to one of {name}'s conditions, so this listing "
                                   "would send none. Pick the condition above.", blocking=False))
            continue
        found.append(gap(field, f"{aspect} “{value}” is not one of {name}'s choices, so it is left empty.", blocking=False))
    return found


# The sell forms Anteroom builds locally, without a network read, before the
# marketplace's own form has been captured for this listing.
_LOCAL_FORMS = {"poshmark": "anteroom.services.poshmark_form",
                "depop": "anteroom.services.depop_form",
                "mercari": "anteroom.services.mercari_form"}
_NOT_ANSWERS = {"note", "badge", "photos", "variations"}


def _empty(row: dict) -> bool:
    value = row.get("value")
    if row.get("input_type") == "inventory":
        # Poshmark's Size: required only where the category has sizes, answered by any picked size.
        return bool(row.get("inventory_groups")) and not any(
            isinstance(item, dict) and item.get("sizeId") for item in value or [])
    return value in (None, "", [], {})


def _empty_form_rows(snapshot: dict, marketplace: str) -> list[dict]:
    """Required rows of the marketplace's own form the listing leaves empty.

    A captured form contract is checked by ``native_contract.gaps``; before one
    exists the locally built form names the same required rows. They are said
    beside List and counted as missing; the marketplace refuses them on List.
    """
    from anteroom.services import mercari_shipping_label, native_contract

    if (snapshot.get(native_contract.KEY) or {}).get(marketplace) or marketplace not in _LOCAL_FORMS:
        return []
    form = importlib.import_module(_LOCAL_FORMS[marketplace]).form(snapshot)
    found = []
    for row in form.get("fields") or []:
        path = str(row.get("path") or row.get("key") or "")
        if (not path or not row.get("required") or row.get("locked") or row.get("input_type") in _NOT_ANSWERS
                or native_contract.account_resolved(row)):
            continue
        if marketplace == "mercari" and path == mercari_shipping_label.PATH and _empty(row):
            # This form is built without Mercari's labels for the package, so a
            # saved carrier cannot be matched to one here. List tries it, and
            # the module check refuses a listing with no label at all.
            if mercari_shipping_label.label_answer(snapshot).source != "none":
                continue
        if _empty(row) and not _general_answer(snapshot, path):
            label = str(row.get("label") or "").strip() or None
            found.append(gap(path, f"{label or path}: Required field is empty.", blocking=False,
                             required=True, label=label))
    return found


def _general_answer(snapshot: dict, path: str) -> bool:
    """Whether List fills an empty marketplace row from General or the prepared form.

    A Poshmark or Depop condition, brand or color left empty on its own form is
    sent from the listing's General answer of the same name.
    """
    name = path.rsplit(".", 1)[-1]
    form = snapshot.get("form")
    form = form if isinstance(form, dict) else {}
    overrides = form.get("overrides")
    overrides = overrides if isinstance(overrides, dict) else {}
    return any(value not in (None, "", [], {}) for value in (snapshot.get(name), overrides.get(name)))


def gaps(snapshot: dict, marketplace: str, context: Context | None = None) -> list[dict]:
    """Every gap this marketplace would refuse or leave empty, most important first."""
    for module in RULE_MODULES:
        importlib.import_module(module)
    context = context or Context()
    found = [item for check in _REQUIREMENTS.get(marketplace, []) for item in check(snapshot, context)]
    if snapshot.get("stock_location_required"):
        found.append(gap("stock_location", "Choose where this item is stocked. You keep stock in more than one place, "
                         "so the ship-from is not assumed.", label="Stock location"))
    found.extend(_account_ship_from(snapshot, marketplace))
    from anteroom.services.etsy_fields import etsy_eligible
    from anteroom.services.native_contract import gaps as native_form_gaps

    if marketplace != "etsy" or etsy_eligible(snapshot):
        found.extend(_unresolved(snapshot, marketplace))
        found.extend(native_form_gaps(snapshot, marketplace))
    found.extend(_empty_form_rows(snapshot, marketplace))
    # One missing answer is said once. The module checks and the captured form
    # both name the same field, and the form's own row is the less informative
    # way to say it, so a field keeps its first message after the blocking ones
    # and the specific ones are preferred over "Required field is empty."
    # The form's own label names the field however it is said.
    seen: dict[str, dict] = {}
    for item in sorted(found, key=lambda item: (not item["blocking"], _generic(item["message"]))):
        kept = seen.setdefault(same_answer(item["field"]), item)
        if kept is not item and item.get("label") and not kept.get("label"):
            seen[same_answer(item["field"])] = {**kept, "label": item["label"]}
    return list(seen.values())


# These take the ship-from from the seller's marketplace account, not from the listing.
_ACCOUNT_SHIP_FROM = frozenset({"poshmark", "etsy"})


def _account_ship_from(snapshot: dict, marketplace: str) -> list[dict]:
    """Say so when the item is stocked away from the saved ZIP on a marketplace that
    ships from the account's own address: Anteroom cannot set or read it there."""
    from anteroom.services.stock_locations import stock_location
    from anteroom.services.user_settings import get_ships_from_zip

    stocked = stock_location(snapshot)
    if marketplace not in _ACCOUNT_SHIP_FROM or stocked is None or stocked["postal_code"] == get_ships_from_zip():
        return []
    return [gap("stock_location", f"This item is stocked in {stocked['name']} ({stocked['postal_code']}). "
                f"{NAMES[marketplace]} ships from the address on your {NAMES[marketplace]} account, which Anteroom "
                "cannot check. Make sure it can ship from there.", blocking=False, label="Stock location")]


# A marketplace form's copy of a shared field follows General until the seller
# edits it on that form, so both paths name one answer.
_FOLLOWED = frozenset({"title", "description", "brand", "department"})
_SAME_ALIASES = {
    "etsy_specifics.who_made": "etsy_specifics.whoMade",
    "etsy_specifics.what_is": "etsy_specifics.whatIsIt",
    "etsy_specifics.when_made": "etsy_specifics.whenMade",
    "etsy_specifics.renewal_option": "etsy_specifics.renewalOption",
}


def same_answer(field: str) -> str:
    """The key two reports of one missing answer share."""
    text = str(field)
    if text in _SAME_ALIASES:
        return _SAME_ALIASES[text]
    head, _, leaf = text.rpartition(".")
    if leaf in _FOLLOWED and head.endswith("_specifics"):
        return leaf
    return text


def _generic(message: str) -> bool:
    return "Required field is empty" in str(message)


def blocking(found: list[dict]) -> list[dict]:
    return [item for item in found if item["blocking"]]


def refusal(marketplace: str, found: list[dict]) -> dict:
    """The contract result for a List the pre-flight refused. Nothing was sent."""
    needed = blocking(found)
    name = NAMES.get(marketplace, marketplace)
    lead = needed[0]["message"] if len(needed) == 1 else f"{name} needs {len(needed)} more details before listing."
    return failure(lead, "missing_fields", safe=True,
                   fields=[{"field": item["field"], "message": item["message"]} for item in needed])
