"""The listing snapshot a direct marketplace action sends."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.mercari_shipping import DEFAULT_SHIPPING_LABEL
from anteroom.models.sourcing import SourceBox

if TYPE_CHECKING:
    from anteroom.services.depop_category import DepopLeaves
    from anteroom.services.registry import RegistryService


def prepare_listing_snapshot(
    db: Session,
    conv,
    listing_json: dict,
    *,
    prefer_listing_category: bool = False,
    label_cost: Callable[[str], float | None] | None = None,
) -> dict:
    """Prepare one listing. Pass ``label_cost`` when preparing many listings so
    the label expense pools are read once instead of once per listing."""
    from anteroom.services import label_costs, stock_locations
    from anteroom.services.boxes import cost_share, get_box
    from anteroom.services.marketplaces import selected_fillable_platforms
    from anteroom.services.registry import RegistryService
    from anteroom.services.vendoo_import import parse_notes

    if label_cost is None:
        label_cost = label_costs.item_label_costs(
            db, [(conv.id, parse_notes(getattr(conv, "notes", None)))],
        ).get
    snapshot, notes = _prepare_fields(
        conv,
        listing_json,
        lambda box_id: cost_share(get_box(db, box_id)),
        label_cost=label_cost,
        prefer_listing_category=prefer_listing_category,
    )
    registry = RegistryService(db)
    category_path = snapshot.get("category_path")
    registry.preload({category_path} if category_path else set())
    _apply_registry(snapshot, listing_json, notes, registry, selected_fillable_platforms())
    return stock_locations.apply(db, conv, snapshot)


def prepare_listing_snapshots(db: Session, items: list[tuple[Conversation, dict]]) -> dict[str, dict]:
    """Prepare saved listings together with one seller's learned fields and defaults."""
    if not items:
        return {}
    from anteroom.services import depop_category, label_costs, stock_locations
    from anteroom.services.boxes import cost_share
    from anteroom.services.marketplaces import selected_fillable_platforms
    from anteroom.services.registry import RegistryService
    from anteroom.services.vendoo_import import parse_notes

    box_ids = {conv.box_id for conv, _ in items if conv.box_id}
    box_costs = {box.id: cost_share(box) for box in db.scalars(
        select(SourceBox).where(SourceBox.id.in_(box_ids))
    )} if box_ids else {}
    derived_label_costs = label_costs.item_label_costs(
        db, [(conv.id, parse_notes(getattr(conv, "notes", None))) for conv, _ in items],
    )
    locations = {location.id: location for location in stock_locations.list_locations(db)}
    depop_leaves = depop_category.preload_leaves(db, [listing for _, listing in items])
    prepared = [
        _prepare_fields(conv, listing, box_costs.get, label_cost=derived_label_costs.get, depop_leaves=depop_leaves)
        for conv, listing in items
    ]
    registry = RegistryService(db)
    registry.preload({snapshot["category_path"] for snapshot, _ in prepared if snapshot.get("category_path")})
    marketplaces = selected_fillable_platforms()
    snapshots = {}
    for (conv, listing), (snapshot, notes) in zip(items, prepared, strict=True):
        _apply_registry(snapshot, listing, notes, registry, marketplaces)
        snapshots[conv.id] = stock_locations.apply_location(
            snapshot, locations.get(conv.stock_location_id or ""), required=len(locations) >= 2,
        )
    return snapshots


def _prepare_fields(
    conv,
    listing_json: dict,
    box_cost: Callable[[str], float | None],
    *,
    label_cost: Callable[[str], float | None] | None = None,
    prefer_listing_category: bool = False,
    depop_leaves: DepopLeaves | None = None,
) -> tuple[dict, dict]:
    from anteroom.services.registry import align_listing_gender
    from anteroom.services.vendoo_import import parse_notes, split_vendoo_labels

    from anteroom.services.native_contract import copy_listing

    listing_snapshot = copy_listing(listing_json or {})
    conv_notes = parse_notes(getattr(conv, "notes", None))
    labels = split_vendoo_labels(conv_notes.get("vendooLabels"))
    if labels:
        listing_snapshot["labels"] = labels
    from anteroom.services.seller_overrides import is_locked, materialize_prices

    seller_sku = str(conv_notes.get("sku") or "").strip()
    if seller_sku and not is_locked(listing_snapshot, "sku"):
        listing_snapshot["sku"] = seller_sku
    package = str(conv_notes.get("packageDimensions") or "").strip()
    if package and not is_locked(listing_snapshot, "package_dimensions_in"):
        listing_snapshot["package_dimensions_in"] = package
    # Item Details COG and Notes are the listing's cost of goods and internal notes.
    cog_raw = str(conv_notes.get("cog") or "").strip()
    try:
        cog = float(cog_raw) if cog_raw else None
    except ValueError:
        cog = None
    # Precedence: manual item COG (notes, then the listing's own cost) ->
    # label expense pool -> SourceBox. The label pool already treats a listing
    # cost as an override, so it must not replace that cost here.
    if cog is None and label_cost is not None and getattr(conv, "id", None) and not _has_cost(
        listing_snapshot.get("cost")
    ):
        cog = label_cost(conv.id)
    if cog is None and getattr(conv, "box_id", None):
        cog = box_cost(conv.box_id)
    if cog is not None:
        listing_snapshot["cost"] = cog
    seller_notes = str(conv_notes.get("sellerNotes") or "").strip()
    if seller_notes:
        listing_snapshot["internal_notes"] = seller_notes
    listing_category = str(listing_snapshot.get("category_path") or "").strip()
    category_override = str(conv_notes.get("categoryOverride") or "").strip()
    if category_override and not is_locked(listing_snapshot, "category_path") and (
        not prefer_listing_category or not listing_category
    ):
        listing_snapshot["category_path"] = category_override
    poshmark = listing_snapshot.get("poshmark_specifics") or {}
    if not isinstance(poshmark, dict):
        poshmark = {}
    if not is_locked(listing_snapshot, "poshmark_specifics.originalPrice"):
        poshmark["originalPrice"] = 0
    listing_snapshot["poshmark_specifics"] = poshmark
    align_listing_gender(listing_snapshot)
    from anteroom.services.depop_category import align_depop_category

    # A revision saved before the Depop keys moved together can still name the
    # old leaf in direct_category_ids. The category the seller set wins.
    align_depop_category(listing_snapshot, leaves=depop_leaves)
    ensure_listing_defaults(listing_snapshot)
    materialize_prices(listing_snapshot)
    return listing_snapshot, conv_notes


def _has_cost(value: object) -> bool:
    if value is None or value == "" or isinstance(value, bool):
        return False
    try:
        return float(str(value).strip()) >= 0
    except ValueError:
        return False


def _apply_registry(
    listing_snapshot: dict, listing_json: dict, conv_notes: dict,
    registry: RegistryService, marketplaces: list[str],
) -> None:
    registry.merge_learned_fields(listing_snapshot)
    for marketplace in marketplaces:
        registry.validate_dropdown_fields(
            listing_snapshot, marketplace, listing_snapshot.get("category_path"),
        )
    # A native generation contract uses the marketplace's own field paths.
    # Vendoo defaults/learned aliases must not rewrite those answers.
    for marketplace in (listing_json or {}).get("_native_forms") or {}:
        listing_snapshot[f"{marketplace}_specifics"] = copy.deepcopy(
            (listing_json or {}).get(f"{marketplace}_specifics") or {})
    # General measurements come from the current notes. Restoring the saved
    # native block first prevents it from bringing back cleared measurements.
    from anteroom.services.depop_measurements import sync_depop_measurements

    sync_depop_measurements(listing_snapshot, conv_notes, clear_empty="measurements" in conv_notes)


def ensure_listing_defaults(listing_snapshot: dict) -> None:
    if not isinstance(listing_snapshot, dict):
        return

    from anteroom.models.listing_values import canonical_option
    from anteroom.models.schema import ListingSchema
    from anteroom.services.depop_fields import VALID_DEPOP_PARCEL

    condition = listing_snapshot.get("condition")
    if condition:
        listing_snapshot["condition"] = ListingSchema.validate_condition(condition)

    from anteroom.services.registry import map_vendoo_category_path

    mapped_category = map_vendoo_category_path(
        str(listing_snapshot.get("category_path") or ""),
        listing_snapshot,
    )
    if mapped_category:
        listing_snapshot["category_path"] = mapped_category

    mercari = listing_snapshot.get("mercari_specifics") or {}
    if not isinstance(mercari, dict):
        mercari = {}
    label = str(mercari.get("shippingLabel") or "").strip()
    mercari["shippingLabel"] = label or DEFAULT_SHIPPING_LABEL
    listing_snapshot["mercari_specifics"] = mercari

    from anteroom.services.validation import normalize_listing_dropdowns
    from anteroom.services.listing_generate import align_size_fields

    from anteroom.services.seller_overrides import preserving_locks

    # Sending an approved revision must use the package its Depop form shows.
    # Weight-based inference is for filling missing data, not replacing a saved
    # marketplace choice (including a blank that still needs the seller).
    depop = listing_snapshot.get("depop_specifics") or {}
    parcel_key = next((key for key in ("parcelSize", "parcel_size") if key in depop), None)
    parcel = copy.deepcopy(depop[parcel_key]) if parcel_key else None
    if isinstance(parcel, str):
        parcel = canonical_option(parcel, VALID_DEPOP_PARCEL) or parcel

    def _normalize(listing: dict) -> None:
        align_size_fields(listing)
        normalize_listing_dropdowns(listing)

    preserving_locks(listing_snapshot, _normalize)
    if parcel_key:
        listing_snapshot["depop_specifics"]["parcelSize"] = parcel
        listing_snapshot["depop_specifics"].pop("parcel_size", None)
