"""Listing and photo writes with validation and marketplace side effects.

Repositories retain row insertion, scalar projections and atomic revision
selection; this service owns the behavior surrounding those operations.
"""
from __future__ import annotations

import copy
import sys
from sqlalchemy import event
from sqlalchemy.orm import Session
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.listing import Listing, ListingRevision
from anteroom.repositories.queries import ConversationRepo, ListingRepo

@event.listens_for(Session, "after_commit")
def _publish_category_fills(db):
    if db.in_nested_transaction():
        return
    fills = db.info.pop("category_fills", [])
    if fills:
        from anteroom.services.native_field_fill import category_saved
        for _transaction, args in fills:
            category_saved(*args)
    saved = db.info.pop("saved_listings", ())
    if saved and "anteroom.services.native_marketplaces" in sys.modules:
        from anteroom.services.native_marketplaces import forget_unpinned_preflight

        # A preflight that names no revision must not join a build that read the one before.
        for conv_id in saved:
            forget_unpinned_preflight(conv_id)


@event.listens_for(Session, "before_flush")
def _note_saved_listings(db, _flush_context, _instances):
    # Every writer of a revision, not only ``save_revision``: the hosted editor's save,
    # imports and copies add rows directly, and a revert only moves the pointer.
    saved = {row.conversation_id for row in db.new if isinstance(row, ListingRevision)}
    saved |= {row.conversation_id for row in db.dirty if isinstance(row, Listing)}
    if saved:
        db.info.setdefault("saved_listings", set()).update(saved)
    for row in db.new:
        if isinstance(row, ListingRevision) and row.source not in {"user_form", "restore"}:
            _keep_seller_promotion(db, row)


def _keep_seller_promotion(db: Session, revision: ListingRevision) -> None:
    """An agent, template or copied item cannot opt into an eBay advertising fee."""
    if not isinstance(revision.listing_json, dict):
        return
    previous = (db.query(ListingRevision.listing_json)
                .join(Listing, Listing.current_revision_id == ListingRevision.id)
                .filter(Listing.conversation_id == revision.conversation_id,
                        ListingRevision.conversation_id == revision.conversation_id)
                .scalar()) or {}
    revision.listing_json = preserve_ebay_promotion(previous, revision.listing_json)


def preserve_ebay_promotion(previous: dict, submitted: dict) -> dict:
    old = previous.get("ebay_specifics") if isinstance(previous, dict) else None
    new = submitted.get("ebay_specifics")
    if not ((isinstance(old, dict) and "promotion" in old) or (isinstance(new, dict) and "promotion" in new)):
        return submitted
    updated = dict(new) if isinstance(new, dict) else {}
    if isinstance(old, dict) and "promotion" in old:
        updated["promotion"] = copy.deepcopy(old["promotion"])
    else:
        updated.pop("promotion", None)
    return {**submitted, "ebay_specifics": updated}


@event.listens_for(Session, "after_soft_rollback")
def _rollback_category_fills(db, previous_transaction):
    def rolled_back(transaction):
        while transaction is not None:
            if transaction is previous_transaction:
                return True
            transaction = transaction.parent
        return False
    db.info["category_fills"] = [(transaction, args) for transaction, args in db.info.get("category_fills", [])
                                 if not rolled_back(transaction)]


@event.listens_for(Session, "after_transaction_end")
def _discard_category_fills(db, transaction):
    if transaction.parent is None:
        db.info.pop("category_fills", None)


def _recheck_error_flag(db: Session, conv_id: str) -> None:
    """Re-check a listing a form save flagged, now that its inputs changed.

    Chat, repair, regeneration and Vendoo sync write revisions without
    touching the flag, and photos change its photo rule, so a listing fixed any
    other way would otherwise stay flagged forever.
    """
    from anteroom.services import native_contract
    from anteroom.services.photo_roles import roles_for_conversation
    from anteroom.services.validation import validate_listing

    listing = db.query(Listing).filter(Listing.conversation_id == conv_id).first()
    if not listing or listing.validation_status != "error":
        return
    revision = db.get(ListingRevision, listing.current_revision_id) if listing.current_revision_id else None
    data = native_contract.copy_listing(revision.listing_json) if revision and isinstance(revision.listing_json, dict) else {}
    photos = (db.query(Photo).filter(Photo.conversation_id == conv_id, Photo.marketplace.is_(None))
              .order_by(Photo.display_order).all())
    validation = validate_listing(data, len(photos), require_photos=True,
                                  photo_roles=roles_for_conversation(db, conv_id, photos))
    listing.validation_status = "valid" if validation.valid else "error"
    listing.validation_errors = validation.errors + validation.warnings


def _field_value(listing: dict, marketplace: str, field: str):
    """What a marketplace reads for ``field``: a dotted path, or its own copy of a top-level field."""
    if "." not in field:
        block = listing.get(f"{marketplace}_specifics")
        return block[field] if isinstance(block, dict) and field in block else listing.get(field)
    value = listing
    for part in field.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


_DEPOP_FIELD_ALIASES = {
    "national_shipping": "depop_specifics.parcelSize",
    "national_shipping_cost": "depop_specifics.parcelSize",
    "shipping": "depop_specifics.parcelSize",
    "shipping_methods": "depop_specifics.parcelSize",
    "parcel_size": "depop_specifics.parcelSize",
    "depop_specifics.parcel_size": "depop_specifics.parcelSize",
    "size": "depop_specifics.size",
    "variants": "depop_specifics.size",
}


def _canonical_field(marketplace: str, field: str) -> str:
    return _DEPOP_FIELD_ALIASES.get(field, field) if marketplace == "depop" else field


def _field_values(listing: dict, marketplace: str, field: str) -> tuple:
    """Every copy a marketplace reads for one field, including legacy Depop aliases."""
    canonical = _canonical_field(marketplace, field)
    values = [_field_value(listing, marketplace, canonical)]
    specialized = (listing.get("depop_specifics") if marketplace == "depop"
                   and isinstance(listing.get("depop_specifics"), dict) else None)
    if canonical == "depop_specifics.size":
        values.append(listing.get("size"))
        if specialized is not None:
            values.append(specialized.get("nativeSizeId"))
    elif canonical == "depop_specifics.parcelSize" and specialized is not None:
        values.extend(specialized.get(key) for key in ("parcel_size", "national_shipping", "shipping_methods"))
    return tuple(values)


def _field_unchanged(item, marketplace: str, before: dict, after: dict) -> bool:
    field = str(item.get("field") or "") if isinstance(item, dict) else ""
    # Settings live outside the listing; only a new List can tell they are fixed.
    if not field or field.startswith("settings."):
        return True
    return _field_values(before, marketplace, field) == _field_values(after, marketplace, field)


def _depop_size_still_invalid(field: str, listing: dict) -> bool:
    """Whether a Depop package or garment size is still unusable after a save."""
    depop = listing.get("depop_specifics")
    depop = depop if isinstance(depop, dict) else {}
    if field == "depop_specifics.parcelSize":
        from anteroom.services.depop_form import parcel_choices

        value = str(depop.get("parcelSize") or depop.get("parcel_size") or "").strip()
        if not value:
            return True
        choices = parcel_choices(listing)
        allowed = {choice["label"] for choice in choices} | {choice["value"] for choice in choices}
        return value not in allowed
    if field == "depop_specifics.size":
        native_forms = listing.get("_native_forms")
        fields = ((native_forms or {}).get("depop") or {}).get("fields") if isinstance(native_forms, dict) else None
        row = next(
            (item for item in fields if isinstance(item, dict)
             and item.get("path") in {"depop_specifics.size", "depop_specifics.nativeSizeId"}),
            None,
        ) if isinstance(fields, list) else None
        if isinstance(row, dict):
            if row.get("path") == "depop_specifics.nativeSizeId":
                raw = depop.get("nativeSizeId")
            else:
                raw = depop.get("size") if "size" in depop else listing.get("size")
            value = str(raw or "").strip()
            if not value:
                return bool(row.get("required"))
            allowed = {str(item) for item in row.get("options") or []}
            allowed.update(str(item) for item in (row.get("option_values") or {}).values())
            return bool(allowed) and value not in allowed
        from anteroom.services.depop_fields import invalid_depop_size

        issue = invalid_depop_size(listing)
        return bool(issue and issue.get("field") == "depop_specifics.size")
    return False


def _still_invalid_after_save(marketplace: str, item, after: dict) -> bool:
    field = str(item.get("field") or "") if isinstance(item, dict) else ""
    if marketplace != "depop" or not field:
        return False
    return _depop_size_still_invalid(_canonical_field(marketplace, field), after)


def _drop_fixed_marketplace_errors(db: Session, conv_id: str, before: dict, after: dict) -> None:
    """Clear a marketplace's field-specific error once a save changes those fields.

    A List that stopped for missing fields keeps its error until the next List,
    so a category fixed in the editor or by chat would still show as missing.
    Each field this save changed leaves the error; the next List checks it again.
    """
    from anteroom.models.marketplace_listing import (
        UNSETTLED_STATES,
        MarketplaceListing,
    )

    rows = db.query(MarketplaceListing).filter(
        MarketplaceListing.conversation_id == conv_id,
        MarketplaceListing.error.isnot(None),
        MarketplaceListing.error_fields.isnot(None),
    ).all()
    for row in rows:
        if row.state in UNSETTLED_STATES or not isinstance(row.error_fields, list) or not row.error_fields:
            continue
        left = [
            item for item in row.error_fields
            if _field_unchanged(item, row.marketplace, before, after)
            or _still_invalid_after_save(row.marketplace, item, after)
        ]
        if len(left) == len(row.error_fields):
            continue
        if left:
            row.error_fields = left
            row.error = (
                " ".join(f"{str(item.get('message') or '').rstrip('.')}."
                         for item in left if isinstance(item, dict) and str(item.get("message") or "").strip())
                or "The marketplace still needs changes to these fields."
            )
            # The old marketplace wording may describe the fixed field too.
            row.marketplace_message = None
        else:
            row.error = row.error_code = row.error_fields = row.marketplace_message = row.retry_after = None


def revision_matches(
    revision: ListingRevision, listing_json: dict, normalized_hash: str | None, *, verbatim: bool = False,
) -> bool:
    from anteroom.services.native_contract import MARKETS
    from anteroom.services.seller_overrides import PRICE_FOLLOWERS, capture_locked
    from anteroom.services.unsent_edits import normalized_listing_hash

    before = revision.listing_json
    if not isinstance(before, dict):
        return False
    if (revision.normalized_hash or normalized_listing_hash(before)) != normalized_hash:
        return False
    if verbatim:
        return before == listing_json
    # The unsent-edits hash ignores price follower metadata and can normalize
    # titles, locked values and literal marketplace choices such as Depop parcel sizes.
    return (
        before.get("title") == listing_json.get("title")
        and before.get(PRICE_FOLLOWERS) == listing_json.get(PRICE_FOLLOWERS)
        and all(before.get(f"{market}_specifics") == listing_json.get(f"{market}_specifics") for market in MARKETS)
        and capture_locked(before) == capture_locked(listing_json)
    )


def touch_revision(db: Session, conv_id: str, revision_id: str) -> bool:
    # The seller session fences a worker's save with its commit-time lease
    # check; locking the task here would invert the conversation -> task lock
    # order that a concurrent cancel now takes.
    if not ListingRepo(db).touch_current_revision(conv_id, revision_id):
        return False
    db.info.setdefault("saved_listings", set()).add(conv_id)
    return True


def save_revision(db: Session, conv_id: str, listing_json: dict, source: str, parent_revision_id: str | None = None, *, expected_revision_id: str | None = None, commit: bool = True, use_saved_defaults: bool = False, depop_notes: dict | None = None, verbatim: bool = False) -> ListingRevision:
    """Save atomically; an empty expected id means no listing may exist yet.

    ``verbatim`` keeps ``listing_json`` as given (an earlier revision coming
    back), skipping the native-form and quantity rewrites against the current one.
    """
    repo = ListingRepo(db)
    from anteroom.services.native_field_fill import (
        FILL_ON_SOURCES,
        category_saved,
    )

    before: dict = {}
    current = repo.get_current(conv_id)
    previous = repo.get_revision(current.current_revision_id) if current and current.current_revision_id else None
    before = previous.listing_json if previous is not None and isinstance(previous.listing_json, dict) else {}
    from anteroom.services import activity

    scope = activity.edit_fields.get()
    if scope is not None and source in FILL_ON_SOURCES:
        listing_json = activity.scoped_listing(before, listing_json, scope)
        if "direct_category_ids.depop" in scope:
            from anteroom.services.depop_category import align_depop_category

            # Derive Depop's other category keys from the accepted picker edit.
            align_depop_category(listing_json, before)
    from anteroom.services import choice_lists, native_contract

    # Auto-relist saves the previous revision with one marketplace price changed
    # and locked. Normalizing it as generated content would restore the old
    # locks and drop that price, so it is kept as written, like a schema refresh.
    if not verbatim and source not in {"native_schema", "auto_relist"} and (native_contract.KEY in before or use_saved_defaults):
        listing_json = native_contract.copy_listing(listing_json)
        if source in FILL_ON_SOURCES and native_contract.KEY in before:
            listing_json[native_contract.KEY] = choice_lists.compact_contracts(before[native_contract.KEY])
            listing_json[native_contract.EVIDENCE_KEY] = copy.deepcopy(before.get(native_contract.EVIDENCE_KEY) or {})
            native_contract.invalidate_dependents(before, listing_json)
            if source != "user_form":
                native_contract.constrain_generated(listing_json, before, freeze_categories=False,
                                                    use_saved_defaults=use_saved_defaults)
        else:
            # An agent's edit over MCP sets categories on purpose, like the seller's own (#2076),
            # so the old category's answers are cleared as on the seller's own save.
            seed = before
            mcp_seller_fields: list[str] | None = None
            mcp_present_before: set[str] = set()
            if source == "mcp":
                from anteroom.services.seller_overrides import SELLER_FIELDS, get_path, locked_paths

                native_contract.invalidate_dependents(before, listing_json)
                raw_mcp_locks = listing_json.get(SELLER_FIELDS)
                mcp_seller_fields = copy.deepcopy(raw_mcp_locks) if isinstance(raw_mcp_locks, list) else []
                mcp_present_before = {
                    path for path in mcp_seller_fields if get_path(listing_json, path) is not None
                }
                # Drop any locks released or changed by the MCP edit from `seed` so constrain_generated
                # neither copies old locks back nor overwrites the new MCP value with `before`'s value.
                if before.get(SELLER_FIELDS):
                    kept_locks = sorted(
                        path for path in (locked_paths(before) & locked_paths(listing_json))
                        if get_path(before, path) == get_path(listing_json, path)
                    )
                    seed = dict(before)
                    if kept_locks:
                        seed[SELLER_FIELDS] = kept_locks
                    else:
                        seed.pop(SELLER_FIELDS, None)
            native_contract.constrain_generated(listing_json, seed, freeze_categories=source not in {
                "native_fields", "native_categories", "vendoo_prepare", "category_analysis", "category_schema_cache", "mcp"},
                keep_evidence=source == "native_fields", use_saved_defaults=use_saved_defaults)
            if source == "mcp":
                from anteroom.services.seller_overrides import SELLER_FIELDS, get_path

                if mcp_seller_fields:
                    kept_after = [
                        path for path in mcp_seller_fields
                        if path not in mcp_present_before or get_path(listing_json, path) is not None
                    ]
                    if kept_after:
                        listing_json[SELLER_FIELDS] = kept_after
                    else:
                        listing_json.pop(SELLER_FIELDS, None)
                else:
                    listing_json.pop(SELLER_FIELDS, None)
    elif native_contract.KEY in listing_json:
        compacted = choice_lists.compact_contracts(listing_json[native_contract.KEY])
        if compacted is not listing_json[native_contract.KEY]:
            listing_json = native_contract.copy_listing(listing_json)
            listing_json[native_contract.KEY] = compacted
    if not verbatim:
        from anteroom.services.seller_overrides import follow_general_descriptions

        # Every writer honors the same rule: a marketplace description the
        # seller never locked follows General. Generation syncs its copies after
        # capping the General description; other saves drop stale unlocked copy.
        follow_general_descriptions(
            before,
            listing_json,
            sync=use_saved_defaults or source in {"model", "generation_finalize"},
        )
    if depop_notes is not None:
        from anteroom.services.depop_measurements import sync_depop_measurements
        from anteroom.services.general_measurements import is_garment_measurement_path

        path = "depop_specifics.measurements"
        if scope is None or (
            any(is_garment_measurement_path(field) for field in scope)
            and not any(field == path or field.startswith(f"{path}.") for field in scope)
        ):
            # Reconcile accepted General changes after native answers have been restored.
            sync_depop_measurements(listing_json, depop_notes, clear_empty=True)
    from anteroom.services.poshmark_form import follow_general_quantity

    # After native normalization, which restores locked rows from `before`.
    if not verbatim:
        listing_json = follow_general_quantity(before, listing_json)
        if source not in {"native_schema", "auto_relist"}:
            from anteroom.services.ebay_fields import normalize_ebay_chest_size
            from anteroom.services.seller_overrides import preserving_locks

            changed = {"value": False}

            def normalize_chest(listing: dict) -> None:
                if normalize_ebay_chest_size(listing):
                    changed["value"] = True

            preserving_locks(listing_json, normalize_chest)
            if changed["value"]:
                listing_json = native_contract.copy_listing(listing_json)
    from anteroom.services.pricing_rules import SNAPSHOT_RULES
    from anteroom.services.unsent_edits import normalized_listing_hash

    if SNAPSHOT_RULES in listing_json:
        listing_json = {key: value for key, value in listing_json.items() if key != SNAPSHOT_RULES}
    if source == "model_refinement":
        from anteroom.services.chat_listing import recover_chat_clears

        db.flush()
        listing_json = recover_chat_clears(db, conv_id, listing_json, parent_revision_id)

    digest = normalized_listing_hash(listing_json)
    if (
        previous is not None
        and previous.conversation_id == conv_id
        and expected_revision_id in (None, previous.id)
        and revision_matches(previous, listing_json, digest, verbatim=verbatim or source in {"native_schema", "auto_relist"})
        and touch_revision(db, conv_id, previous.id)
    ):
        revision = previous
        listing_json = before
    else:
        from anteroom.services.etsy_fields import etsy_eligible

        revision = repo.insert_revision(
            conv_id, listing_json, source, parent_revision_id,
            normalized_hash=digest, etsy_eligible=etsy_eligible(listing_json),
        )
        repo.set_current_revision(conv_id, revision.id, expected_revision_id=expected_revision_id)
        from anteroom.services import item_events, listing_quality

        listing_quality.record_revision(db, previous, revision, restore=source == "restore")
        item_events.record_revision_event(
            db,
            conv_id,
            before=before,
            after=listing_json,
            previous_revision_id=previous.id if previous is not None else None,
            revision_id=revision.id,
            source=source,
        )
    if revision is not previous and source not in {"native_schema", "auto_relist", "scheduled_publish", "sale_quantity_sync"}:
        from anteroom.services.draft_scheduling import unschedule_on_edit

        unschedule_on_edit(db, conv_id)
    elif source == "native_schema" and previous is not None:
        listing_row = db.query(Listing).filter(Listing.conversation_id == conv_id).first()
        if (
            listing_row is not None
            and listing_row.scheduled_status == "scheduled"
            and listing_row.scheduled_revision_id == previous.id
        ):
            meta_keys = {native_contract.KEY, native_contract.EVIDENCE_KEY}
            before_public = {k: v for k, v in before.items() if k not in meta_keys}
            after_public = {k: v for k, v in listing_json.items() if k not in meta_keys}
            if normalized_listing_hash(before_public) == normalized_listing_hash(after_public):
                listing_row.scheduled_revision_id = revision.id
            else:
                from anteroom.services.draft_scheduling import unschedule_on_edit

                unschedule_on_edit(db, conv_id)
    _recheck_error_flag(db, conv_id)
    _drop_fixed_marketplace_errors(db, conv_id, before, listing_json)

    title = (listing_json.get("title") or "").strip()
    if title:
        from anteroom.services.generation_schema import is_placeholder_title
        from anteroom.services.vendoo_import import parse_notes

        if not is_placeholder_title(title):
            conv = db.query(Conversation).filter(Conversation.id == conv_id).first()
            if conv and not parse_notes(conv.notes).get("titlePinned"):
                conv.title = title

    if commit:
        db.commit()
    else:
        db.flush()
    if revision is not previous or (commit and db.expire_on_commit):
        db.refresh(revision)
    if source in FILL_ON_SOURCES:
        # A newly chosen marketplace category has new fields for the listing agent to fill.
        if commit:
            category_saved(conv_id, before, listing_json, source)
        else:
            db.info.setdefault("category_fills", []).append(
                (db.get_nested_transaction() or db.get_transaction(),
                 (conv_id, copy.deepcopy(before), copy.deepcopy(listing_json), source)))
    return revision


def add_photo(
    db: Session,
    conv_id: str,
    original_filename: str,
    stored_filename: str,
    mime_type: str,
    size_bytes: int,
    checksum: str | None = None,
    width: int | None = None,
    height: int | None = None,
    marketplace: str | None = None,
    taken_at=None,
) -> Photo:
    from anteroom.services import item_events
    from anteroom.services.draft_scheduling import unschedule_on_edit

    _actor_uid, _actor_type, actor_label, surface = item_events.resolve_actor()
    photo = ConversationRepo(db).insert_photo(
        conv_id, original_filename, stored_filename, mime_type, size_bytes,
        checksum=checksum, width=width, height=height, marketplace=marketplace,
        uploaded_by=actor_label, upload_surface=surface, taken_at=taken_at,
    )
    db.flush()
    item_events.record_event(
        db,
        conv_id,
        "photo_added",
        marketplace=marketplace,
        payload={"photo_id": photo.id, "original_filename": original_filename, "taken_at": taken_at},
    )
    unschedule_on_edit(db, conv_id, reason="Photos changed after scheduling; review and reschedule before publishing.")
    _recheck_error_flag(db, conv_id)
    db.commit()
    db.refresh(photo)
    return photo


def add_photos(db: Session, conv_id: str, stored: list[dict]) -> list[Photo]:
    """Add several stored item photos, in order, in one commit (``process_bytes`` results)."""
    from anteroom.services import item_events
    from anteroom.services.draft_scheduling import unschedule_on_edit

    _actor_uid, _actor_type, actor_label, surface = item_events.resolve_actor()
    repo = ConversationRepo(db)
    photos = []
    for meta in stored:
        photo = repo.insert_photo(
            conv_id, meta["original_filename"], meta["stored_filename"], meta["mime_type"], meta["size_bytes"],
            checksum=meta["checksum"], width=meta["width"], height=meta["height"],
            uploaded_by=actor_label, upload_surface=surface, taken_at=meta.get("taken_at"),
        )
        photos.append(photo)
        # The next photo's position is one past this one's.
        db.flush()
        item_events.record_event(
            db,
            conv_id,
            "photo_added",
            payload={
                "photo_id": photo.id,
                "original_filename": meta["original_filename"],
                "taken_at": meta.get("taken_at"),
            },
        )
    unschedule_on_edit(db, conv_id, reason="Photos changed after scheduling; review and reschedule before publishing.")
    _recheck_error_flag(db, conv_id)
    db.commit()
    return photos


def delete_photo(db: Session, conv_id: str, photo_id: str) -> bool:
    from anteroom.services import item_events
    from anteroom.services.draft_scheduling import unschedule_on_edit

    if not ConversationRepo(db).remove_photo(conv_id, photo_id):
        return False
    item_events.record_event(db, conv_id, "photo_removed", payload={"photo_id": photo_id})
    unschedule_on_edit(db, conv_id, reason="Photos changed after scheduling; review and reschedule before publishing.")
    _recheck_error_flag(db, conv_id)
    db.commit()
    return True


def reorder_photos(db: Session, conv_id: str, ordered_ids: list[str]) -> None:
    from anteroom.services.draft_scheduling import unschedule_on_edit

    ConversationRepo(db).update_photo_order(conv_id, ordered_ids)
    unschedule_on_edit(db, conv_id, reason="Photos changed after scheduling; review and reschedule before publishing.")
    db.commit()
