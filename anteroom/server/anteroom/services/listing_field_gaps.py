"""Find discovered marketplace fields still empty after generation."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from anteroom.models.catalog import CategorySchema
from anteroom.services.category_fields import listing_category_ids, load_fields
from anteroom.services.fill_log import (
    field_intentionally_empty,
    field_lookup_key,
    listing_value_for_field,
    normalize_field_label,
)
from anteroom.services.registry import (
    LEARNED_MARKETPLACES,
    ROOT_FIELD_LABELS,
    SELLER_SETTING_LABELS,
    RegistryService,
    is_account_managed_field,
    is_learned_listing_field,
)
from anteroom.services.vendoo_specifics import is_not_applicable


def collect_empty_discovered_fields(db: Session, listing: dict) -> list[dict[str, Any]]:
    """Discovered category/registry fields that are still empty in the listing JSON."""
    if not isinstance(listing, dict):
        return []

    category_path = str(listing.get("category_path") or "").strip()
    if not category_path:
        return []

    seen: set[tuple[str, str]] = set()
    gaps: list[dict[str, Any]] = []

    def consider(
        marketplace: str,
        field_label: str,
        *,
        options: list[str] | None = None,
        required: bool = False,
    ) -> None:
        marketplace = str(marketplace or "general").strip().lower()
        label = str(field_label or "").strip()
        if not label:
            return
        lookup = field_lookup_key(label)
        if lookup in SELLER_SETTING_LABELS:
            return
        if is_account_managed_field(marketplace, label):
            return
        if marketplace != "general":
            if lookup in ROOT_FIELD_LABELS:
                return
            if not is_learned_listing_field(marketplace, label):
                return
        elif lookup in {"photos", "images", "videos", "image"}:
            return

        key = (marketplace, normalize_field_label(label))
        if key in seen:
            return
        if not required and field_intentionally_empty(listing, marketplace, label):
            return
        if not required and is_not_applicable(listing_value_for_field(
            listing, marketplace, label, include_not_applicable=True,
        )):
            return
        if listing_value_for_field(listing, marketplace, label):
            return
        seen.add(key)
        row: dict[str, Any] = {"marketplace": marketplace, "field": label}
        if options:
            row["options"] = options
        if required:
            row["required"] = True
        gaps.append(row)

    rows = db.query(CategorySchema).filter_by(general_path=category_path).all()
    for row in rows:
        marketplace = str(row.marketplace or "general").strip().lower()
        for field in row.fields or []:
            if not isinstance(field, dict):
                continue
            label = str(field.get("label") or field.get("key") or "").strip()
            if not label:
                continue
            raw_options = field.get("options")
            options = None
            if isinstance(raw_options, list):
                options = [
                    str(option.get("label") if isinstance(option, dict) else option).strip()
                    for option in raw_options
                    if str(option.get("label") if isinstance(option, dict) else option).strip()
                ]
            consider(
                marketplace,
                label,
                options=options,
                required=bool(field.get("required")),
            )

    # Vendoo's own per-category schema, where we have it: it names every field
    # the category renders, which of them it requires, and each coded option.
    # Unlike the scraped rows above it needs no browser and covers any leaf.
    for marketplace, category_id in listing_category_ids(listing).items():
        for spec in (load_fields(marketplace, category_id) or {}).values():
            consider(
                marketplace,
                spec.display or spec.key,
                options=sorted(spec.options.values()) or None,
                required=spec.required,
            )

    registry = RegistryService(db)
    for marketplace in LEARNED_MARKETPLACES:
        for entry in registry._repo.list_fields(marketplace, category_path):
            if not is_learned_listing_field(marketplace, entry.normalized_label):
                continue
            options = sorted(entry.known_options) if entry.known_options else None
            consider(marketplace, entry.normalized_label, options=options)

    gaps.sort(key=lambda item: (item["marketplace"], item["field"]))
    return gaps


def remaining_discovered_gap_count(db: Session, listing: dict) -> int:
    from copy import deepcopy

    probe = deepcopy(listing) if isinstance(listing, dict) else {}
    RegistryService(db).merge_learned_fields(probe)
    return len(collect_empty_discovered_fields(db, probe))
