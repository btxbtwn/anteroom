"""The listing editor's shared local preparation and revision save."""
from __future__ import annotations

import copy

from fastapi import HTTPException
from sqlalchemy.orm import Session

from anteroom.services import listing_persistence
from anteroom.services.etsy_fields import etsy_eligible
from anteroom.services.validation import normalize_listing_dropdowns, validate_listing
from anteroom.repositories.queries import ConversationRepo, ListingRepo, RevisionConflict

CORRUPT_SPECIFIC_KEYS = (
    "ebay_specifics",
    "depop_specifics",
    "etsy_specifics",
    "poshmark_specifics",
    "mercari_specifics",
)


def reject_corrupt_listing(listing: dict) -> None:
    if not isinstance(listing, dict):
        raise HTTPException(422, "Listing must be an object")
    for key in CORRUPT_SPECIFIC_KEYS:
        value = listing.get(key)
        if value is not None and not isinstance(value, dict):
            raise HTTPException(422, f"{key} must be an object")


def _without_locks(listing: dict, unlock: set[str]) -> dict:
    from anteroom.services.seller_overrides import SELLER_FIELDS, locked_paths

    if not unlock or not isinstance(listing, dict) or SELLER_FIELDS not in listing:
        return listing
    remaining = sorted(locked_paths(listing) - unlock)
    cleaned = dict(listing)
    if remaining:
        cleaned[SELLER_FIELDS] = remaining
    else:
        cleaned.pop(SELLER_FIELDS, None)
    return cleaned


def _drop_locks(listing: dict, unlock: set[str]) -> None:
    from anteroom.services.seller_overrides import SELLER_FIELDS, locked_paths

    if not unlock or not isinstance(listing, dict) or SELLER_FIELDS not in listing:
        return
    remaining = sorted(locked_paths(listing) - unlock)
    if remaining:
        listing[SELLER_FIELDS] = remaining
    else:
        listing.pop(SELLER_FIELDS, None)


def prepared_listing(
    previous: dict,
    listing: dict,
    *,
    notes: dict | None = None,
    unlock_fields: set[str] | None = None,
) -> dict:
    from anteroom.services.chrome_catalog import keep_direct_categories
    from anteroom.services.depop_category import align_depop_category
    from anteroom.services.depop_form import normalize_listing_condition
    from anteroom.services.bottoms_sizes import apply_bottoms_sizes, has_structured_bottoms_size
    from anteroom.services.listing_generate import align_size_fields, sanitize_listing_sizes
    from anteroom.services.mercari_form import preserve_smart_pricing_toggle
    from anteroom.services.seller_overrides import (
        description_follows_general,
        field_locked,
        fold_key,
        is_price_path,
        lock_native_edits,
        prepare_user_listing,
        preserving_locks,
    )

    unlock = {str(path).strip() for path in (unlock_fields or ()) if str(path).strip()}
    previous_for_prepare = _without_locks(previous, unlock)
    # _native_forms is read-only inside prepared_listing; avoid deep-copying 16-200 KB form blobs per edit.
    updated = {
        key: (value if key == "_native_forms" else copy.deepcopy(value))
        for key, value in listing.items()
    }
    _drop_locks(updated, unlock)
    reject_corrupt_listing(updated)
    keep_direct_categories(previous, updated)
    align_depop_category(updated, previous)
    normalize_listing_condition(updated)
    preserve_smart_pricing_toggle(previous, updated)
    native_blocks = {market: copy.deepcopy(updated.get(f"{market}_specifics") or {})
                     for market in updated.get("_native_forms") or {}}
    submitted_native = {f"{market}_specifics": copy.deepcopy(block) for market, block in native_blocks.items()}
    prepare_user_listing(previous_for_prepare, updated, notes=notes)
    _drop_locks(updated, unlock)
    general_changes = {fold_key(key) for key, value in listing.items()
                       if not isinstance(value, (dict, list)) and value != previous.get(key)}
    bottoms_size_changed = bool({"size", "sizetype"} & general_changes) and has_structured_bottoms_size(updated)
    for market, original in native_blocks.items():
        key = f"{market}_specifics"
        prior = previous.get(key) or {}
        reconciled = copy.deepcopy(updated.get(key) or {})
        # Preserve the seller's actual native edits, not stale generated copies
        # that reconciliation removed because General changed.
        for field, value in original.items():
            name = fold_key(field)
            if (
                name == "description"
                and description_follows_general(listing, value)
                and (field not in prior or value != prior[field])
            ):
                # Copy General (or typing the same text) is not an independent
                # marketplace edit; leave the form following General instead of
                # restoring and locking the copy that preparation dropped.
                reconciled.pop(field, None)
                (updated.get(key) or {}).pop(field, None)
                continue
            independent_inventory = name == "inventoryrows" and isinstance(value, list) and (
                len(value) > 1 or any(isinstance(row, dict) and (
                    row.get("sku") or row.get("quantity") not in (None, previous.get("quantity", 1))
                ) for row in value)
            )
            if (bottoms_size_changed and not independent_inventory and name in {
                "size", "sizetype", "sizegrouping", "nativesizeid", "inventoryrows", "inseam", "waistsize",
            } and field in prior and value == prior[field] and not field_locked(previous_for_prepare, market, field)):
                reconciled.pop(field, None)
                (updated.get(key) or {}).pop(field, None)
                continue
            inherited_changed = ("price" in general_changes if is_price_path(f"{key}.{field}")
                                 else name in general_changes)
            if field not in prior or value != prior[field] or not inherited_changed:
                reconciled[field] = value
        native_blocks[market] = reconciled
    sanitize_listing_sizes(updated)
    previous_size = None if previous.get("size") is None else str(previous.get("size"))
    # The title is the seller's as written: only a size change, in a save that
    # leaves the title alone, may put the new size in it (#1966, #1990).
    keep_title = listing.get("title") != previous.get("title") or listing.get("size") == previous.get("size")

    def _normalize(current: dict) -> None:
        title = current.get("title")
        align_size_fields(current, previous_size=previous_size)
        if keep_title and isinstance(title, str):
            current["title"] = title
        normalize_listing_dropdowns(current)

    preserving_locks(updated, _normalize)
    for market, block in native_blocks.items():
        updated[f"{market}_specifics"] = block
    from anteroom.services.mercari_shipping_label import reconcile_shipping_label

    reconcile_shipping_label(updated)
    # Native restore can put Other back after size propagation. Other never
    # hides a known tag when Depop offers the matching size (kids ages included).
    from anteroom.services.depop_fields import replace_depop_other_size

    replace_depop_other_size(updated)
    lock_native_edits(previous_for_prepare, updated, native_blocks, edited=submitted_native)
    if native_blocks and bottoms_size_changed:
        # Refill inherited answers after restoring and locking explicit form edits.
        apply_bottoms_sizes(updated, previous_size=previous_size)
    _drop_locks(updated, unlock)
    return updated


def save_listing_edit(
    conv_id: str,
    listing_data: dict,
    db: Session,
    *,
    source: str = "user_form",
    expected_revision_id: str | None = None,
    commit: bool = True,
    depop_notes: dict | None = None,
    verbatim: bool = False,
    seller_form: bool = False,
    unlock_fields: set[str] | None = None,
):
    """Save the seller's edit as the listing's new current revision.

    ``verbatim`` stores ``listing_data`` exactly as given, for an earlier
    revision coming back: it was prepared when first saved, and preparing it
    again would make it differ from the version a marketplace was sent.
    """

    conv_repo = ConversationRepo(db)
    conv = conv_repo.get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")

    listing_repo = ListingRepo(db)
    current = listing_repo.get_current(conv_id)
    if current:
        db.refresh(current)
    current_id = (current.current_revision_id or "") if current else ""
    if expected_revision_id is not None and expected_revision_id != current_id:
        raise RevisionConflict("This listing changed since you reviewed it")
    expected_revision_id = current_id

    photos = conv_repo.get_photos(conv_id)
    photo_count = len(photos)
    from anteroom.services.photo_roles import roles_for_conversation

    photo_roles = roles_for_conversation(db, conv_id, photos)
    reject_corrupt_listing(listing_data)
    from anteroom.services.listing_evidence import clear_corrections, explicit_changes, prune_changes, record_correction

    previous = listing_repo.get_revision(current.current_revision_id) if current and current.current_revision_id else None
    previous_json = previous.listing_json if previous and isinstance(previous.listing_json, dict) else {}
    if seller_form:
        from anteroom.services.ebay_listing_promotion import selection
        from anteroom.services.listing_result import ListingProblem

        try:
            selection(listing_data)
        except ListingProblem as exc:
            raise HTTPException(422, str(exc)) from exc
    if not seller_form and source != "restore":
        from anteroom.services.listing_persistence import preserve_ebay_promotion

        listing_data = preserve_ebay_promotion(previous_json, listing_data)
    unlock = {str(path).strip() for path in (unlock_fields or ()) if str(path).strip()}
    changes = explicit_changes(previous_json, listing_data)
    if unlock:
        changes, _ = prune_changes(changes, unlock)
    from anteroom.services import activity

    if activity.edit_fields.get() is None:
        locked = [target for target in activity.locked_fields(conv_id)
                  if activity.field_value(previous_json, target) != activity.field_value(listing_data, target)]
        if locked:
            raise HTTPException(409, "The agent is editing: " + ", ".join(sorted(set(locked))))
    from anteroom.services.vendoo_import import parse_notes

    # Chat applies accepted changes to inherited measurements after native edits are locked.
    notes = parse_notes(conv.notes) if depop_notes is None else None
    if verbatim:
        listing_data = copy.deepcopy(listing_data)
        validation = validate_listing(copy.deepcopy(listing_data), photo_count, require_photos=True,
                                      photo_roles=photo_roles)
    else:
        listing_data = prepared_listing(previous_json, listing_data, notes=notes, unlock_fields=unlock)
        from anteroom.services.agent_categories import map_general_category

        map_general_category(db, previous_json, listing_data)
        from anteroom.services.seller_overrides import capture_locked, restore_locked

        # Validation rewrites dropdown keys. A value the seller owns is put back.
        locked = capture_locked(listing_data)
        validation = validate_listing(listing_data, photo_count, require_photos=True,
                                      photo_roles=photo_roles)
        restore_locked(listing_data, locked)
    from anteroom.services.vendoo_marketplace_fields import best_offer_error

    offer_problem = best_offer_error(listing_data)
    if offer_problem:
        raise HTTPException(400, offer_problem)

    # Generation pins the SKU in Item Details over the model's, so a SKU the
    # seller edits here goes there too, or Regenerate would bring the old one back.
    revisions = listing_repo.get_revisions(conv_id)
    previous_sku = str((revisions[0].listing_json if revisions else {}).get("sku") or "").strip()
    sku = str(listing_data.get("sku") or "").strip()

    revision = listing_persistence.save_revision(listing_repo.db,
        conv_id=conv_id,
        listing_json=listing_data,
        source=source,
        parent_revision_id=current.current_revision_id if current else None,
        expected_revision_id=expected_revision_id,
        commit=commit,
        depop_notes=depop_notes,
        verbatim=verbatim,
    )

    from anteroom.services.seller_overrides import notes_for_listing_edits

    note_updates = notes_for_listing_edits(previous_json, listing_data)
    if sku != previous_sku:
        note_updates["sku"] = sku
    # Item Details feeds snapshots and regeneration. Keep explicitly changed
    # costs and labels level with the same fields saved by the editor.
    if listing_data.get("cost") != previous_json.get("cost"):
        note_updates["cog"] = "" if listing_data.get("cost") is None else str(listing_data["cost"])
    if listing_data.get("labels") != previous_json.get("labels"):
        note_updates["vendooLabels"] = ", ".join(str(label) for label in listing_data.get("labels") or [])
    if unlock:
        unlock_note_keys = {
            "price": "askingPrice",
            "category_path": "categoryOverride",
            "sku": "sku",
            "size": "size",
            "package_dimensions_in": "packageDimensions",
            "cost": "cog",
            "labels": "vendooLabels",
        }
        existing_notes = parse_notes(conv.notes)
        for field, note_key in unlock_note_keys.items():
            if field in unlock and (note_key in note_updates or str(existing_notes.get(note_key) or "").strip()):
                note_updates[note_key] = ""
    if note_updates:
        from anteroom.services.vendoo_import import merge_notes

        conv_repo.write_notes(conv_id, merge_notes(conv.notes, note_updates), commit=commit)

    if unlock:
        clear_corrections(db, conv_id, unlock)
    record_correction(db, conv_id, revision.id, listing_data, changes, source="template" if source == "template" else "user_form")

    if current:
        current.validation_status = "valid" if validation.valid else "error"
        current.validation_errors = validation.errors + validation.warnings

    if commit:
        db.commit()
    else:
        db.flush()

    return {
        "ok": True,
        "revision_id": revision.id,
        "listing": revision.listing_json,
        "etsy_eligible": etsy_eligible(revision.listing_json),
        "validation": {**validation.model_dump(), "can_send": validation.can_send},
    }

