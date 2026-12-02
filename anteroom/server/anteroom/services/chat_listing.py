"""Save listing changes that come back from the chat assistant."""

from __future__ import annotations

import copy

from sqlalchemy.orm import Session

from anteroom.services import listing_persistence
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services.listing_generate import (
    extract_listing_json,
    listing_save_summary,
    looks_like_listing_attempt,
    repair_listing_json,
)
from anteroom.services.listing_patch import apply_json_patch, extract_json_patch
from anteroom.services.registry import align_listing_gender
from anteroom.services.sku_guard import keep_trusted_skus, seller_typed_sku


def _sync_category_override(db: Session, conv_id: str, listing: dict) -> None:
    from anteroom.services.vendoo_import import merge_notes, parse_notes

    category = str((listing or {}).get("category_path") or "").strip()
    if not category:
        return
    conv = ConversationRepo(db).get(conv_id)
    if not conv:
        return
    current = str(parse_notes(conv.notes).get("categoryOverride") or "").strip()
    if not current or current == category:
        return
    conv.notes = merge_notes(conv.notes, {"categoryOverride": category})
    db.commit()


def _is_sku_command(command: dict) -> bool:
    from anteroom.services.sku_guard import is_sku_key

    return is_sku_key(str(command.get("path") or "").strip(".").split(".")[-1])


def _sku_market(name: object) -> str:
    market = str(name or "").casefold()
    return market if market in {"ebay", "etsy", "poshmark", "mercari", "depop"} else ""


def save_listing_revision(
    db: Session, conv_id: str, listing: dict, *, operations: list[dict] | None = None,
    user_message: str = "",
    expected_revision_id: str | None = None, depop_notes: dict | None = None,
) -> dict:
    """Save chat output. Every SKU stays as saved unless ``user_message``, the
    seller's own words, holds the exact value the model wrote into it."""
    from anteroom.services.validation import normalize_listing_dropdowns
    from anteroom.services.listing_generate import align_size_fields, clear_not_applicable_values

    updated = align_listing_gender(listing, operations)
    stamped = _stamp_learned_fields(db, updated)
    revisions = ListingRepo(db).get_revisions(conv_id)
    previous = revisions[0].listing_json if revisions else {}
    # Chat may rewrite copy, but SKUs belong to the seller.
    kept: list[str] = []
    stamped = keep_trusted_skus(stamped, previous, allowed=seller_typed_sku(user_message), kept=kept)
    previous_size = None
    if revisions and isinstance(revisions[0].listing_json, dict):
        previous_size = revisions[0].listing_json.get("size")
    from anteroom.services.seller_overrides import preserving_locks

    def _normalize(candidate: dict) -> None:
        clear_not_applicable_values(candidate)
        align_size_fields(candidate, previous_size=None if previous_size is None else str(previous_size))
        normalize_listing_dropdowns(candidate)

    preserving_locks(stamped, _normalize)
    if expected_revision_id is None:
        expected_revision_id = revisions[0].id if revisions else ""
    revision = listing_persistence.save_revision(db,
        conv_id,
        stamped,
        source="model_refinement",
        parent_revision_id=expected_revision_id or None,
        expected_revision_id=expected_revision_id,
        depop_notes=depop_notes,
    )
    _sync_category_override(db, conv_id, revision.listing_json)
    _note_kept_rows(db, conv_id, kept)
    if revision.listing_json.get("sku") != previous.get("sku"):
        # Regenerate takes the SKU from Item Details, so one the seller gave goes there too.
        from anteroom.services.vendoo_import import merge_note_changes

        repo = ConversationRepo(db)
        conv = repo.get(conv_id)
        if conv:
            db.refresh(conv, with_for_update=True)
            if repo.current_revision_id(conv_id) != revision.id:
                return revision.listing_json  # a newer save owns Item Details now
            repo.write_notes(conv_id, merge_note_changes(conv.notes, {"sku": str(revision.listing_json.get("sku") or "")}))
    return revision.listing_json


def _stamp_learned_fields(db: Session, listing: dict) -> dict:
    from anteroom.services.registry import RegistryService

    if isinstance(listing, dict):
        RegistryService(db).merge_learned_fields(listing)
    return listing


def _save_chat_candidate(db: Session, conv_id: str, listing: dict, **kwargs) -> dict | None:
    from anteroom.repositories.queries import RevisionConflict

    try:
        return save_listing_revision(db, conv_id, listing, **kwargs)
    except RevisionConflict as exc:
        db.rollback()
        _system_note(db, conv_id, str(exc))
        return None


def _save_missing_fields(db: Session, conv_id: str, missing_fields: list[dict], *, user_message: str = "") -> bool:
    from anteroom.services.fill_log import (
        FillLogService,
        field_lookup_key,
        listing_value_for_field,
        summarize_missing_fields,
        remember_chat_clears,
        write_values_into_listing,
    )
    from anteroom.services.sku_guard import is_sku_key

    # A SKU is the seller's: Ask chat cannot fill or clear one with a value the
    # seller did not type.
    typed = seller_typed_sku(user_message)
    missing_fields = [field for field in missing_fields if not is_sku_key(
        field_lookup_key(field.get("field") or "").replace(" ", "")) or typed(
            field.get("value"), _sku_market(field.get("marketplace")))]

    revisions = ListingRepo(db).get_revisions(conv_id)
    if not revisions:
        ConversationRepo(db).add_message(
            conv_id,
            "system",
            "Could not save field values — generate a listing first, then Ask chat again.",
            provider="system",
            model="",
        )
        return False
    from anteroom.services.general_measurements import missing_field_measurement_path
    from anteroom.services.validation import normalize_listing_dropdowns, validate_listing
    from anteroom.services.listing_generate import align_size_fields

    conv = ConversationRepo(db).get(conv_id)
    current_notes = conv.notes if conv else None
    updated = copy.deepcopy(revisions[0].listing_json)
    measurement_updates: list[tuple[str, object, bool]] = []
    measurement_fields: dict[str, dict] = {}
    listing_missing_fields: list[dict] = []
    accepted = []
    rejected = []
    for field in missing_fields:
        mpath = missing_field_measurement_path(
            field.get("marketplace", "general"),
            field.get("field", ""),
            updated,
            current_notes,
        )
        if mpath:
            raw_value = field.get("value")
            measurement_updates.append((mpath, raw_value, raw_value in ("", None, [])))
            measurement_fields[mpath] = field
        else:
            listing_missing_fields.append(field)
    for field in listing_missing_fields:
        before = validate_listing(copy.deepcopy(updated), require_photos=False)
        candidate = write_values_into_listing(copy.deepcopy(updated), [field])
        after = validate_listing(candidate, require_photos=False)
        previous_errors = {(error["field"], error["message"]) for error in before.errors}
        new_errors = [error for error in after.errors if (error["field"], error["message"]) not in previous_errors]
        if field.get("value") in ("", []) and new_errors:
            rejected.extend(error["message"] for error in new_errors)
            continue
        updated = candidate
        accepted.append(field)
    applied, depop_notes = _apply_measurement_notes(
        db, conv_id, measurement_updates, updated, commit=not listing_missing_fields,
    )
    accepted = [{**measurement_fields[path], "value": value} for path, value in applied.items()] + accepted
    if listing_missing_fields:
        from anteroom.services.seller_overrides import preserving_locks

        def _normalize(candidate: dict) -> None:
            align_size_fields(candidate)
            normalize_listing_dropdowns(candidate)

        preserving_locks(updated, _normalize)
        # Report the saved value when normalization restored a cleared required
        # field or completed a size-first title.
        for index, field in enumerate(accepted):
            if field in listing_missing_fields and (field.get("value") in ("", []) or field.get("field", "").casefold() == "title"):
                value = listing_value_for_field(updated, field.get("marketplace", "general"), field["field"])
                if value:
                    accepted[index] = {**field, "value": value}
        updated = remember_chat_clears(updated, [f for f in accepted if f in listing_missing_fields])
        if _save_chat_candidate(
            db, conv_id, updated, user_message=user_message,
            expected_revision_id=revisions[0].id, depop_notes=depop_notes,
        ) is None:
            return False
    if accepted:
        FillLogService(db).record_generated_values(conv_id, accepted)

    ConversationRepo(db).add_message(
        conv_id,
        "system",
        (summarize_missing_fields(accepted) if accepted else "No proposed field changes were accepted.")
        + ("\nKept existing values because the proposed changes would introduce validation errors:\n"
           + "\n".join(f"- {message}" for message in dict.fromkeys(rejected)) if rejected else ""),
        provider="system",
        model="",
    )
    return True


def recover_chat_clears(db: Session, conv_id: str, listing: dict, parent_revision_id: str | None) -> dict:
    """Recover explicit clears from the chat reply before saving its revision."""
    from anteroom.models.conversation import Message, utcnow
    from anteroom.services.fill_log import (
        _is_clear,
        extract_missing_fields,
        listing_value_for_field,
        remember_chat_clears,
    )

    if "reviewed_empty_fields" in listing:
        return listing
    listing = dict(listing)
    query = db.query(Message).filter(
        Message.conversation_id == conv_id,
        Message.role == "assistant",
        Message.created_at <= utcnow(),
    )
    parent = ListingRepo(db).get_revision(parent_revision_id) if parent_revision_id else None
    if parent:
        query = query.filter(Message.created_at > parent.created_at)
    message = query.order_by(Message.created_at.desc()).first()
    patches = extract_missing_fields(message.text) if message else None
    clears = [patch for patch in patches or [] if _is_clear(patch.get("value")) and not
              listing_value_for_field(listing, patch["marketplace"], patch["field"])]
    return remember_chat_clears(listing, clears)


def _field_commands(text: str) -> list[dict] | None:
    import json
    import re

    if not text:
        return None
    candidates = []
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fenced:
        candidates.append(fenced.group(1).strip())
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        rows = parsed.get("fields") if isinstance(parsed, dict) else None
        if not isinstance(rows, list):
            continue
        cleaned = [row for row in rows if isinstance(row, dict) and str(row.get("path") or "").strip()]
        if cleaned:
            return cleaned
    return None


def _apply_measurement_notes(
    db: Session,
    conv_id: str,
    updates: list[tuple[str, object, bool]],
    listing: dict | None,
    *,
    commit: bool,
) -> tuple[dict[str, str], dict | None]:
    from anteroom.services import activity
    from anteroom.services.general_measurements import (
        canonical_measurement_path,
        note_changes_for_measurement_updates,
    )
    from anteroom.services.depop_measurements import depop_measurements_from_notes
    from anteroom.services.vendoo_import import merge_note_changes, parse_notes

    scope = activity.edit_fields.get()
    if scope is not None:
        allowed = {canonical_measurement_path(path) or path for path in scope}
        updates = [item for item in updates if item[0] in allowed]
    if not updates:
        return {}, None
    repo = ConversationRepo(db)
    conv = repo.get(conv_id)
    if not conv:
        return {}, None
    db.refresh(conv, with_for_update=True)
    changes, applied = note_changes_for_measurement_updates(updates, conv.notes, listing)
    if not changes:
        return {}, None
    merged = merge_note_changes(conv.notes, changes)
    notes = parse_notes(merged)
    before = depop_measurements_from_notes(parse_notes(conv.notes), listing)
    after = depop_measurements_from_notes(notes, listing)
    repo.write_notes(conv_id, merged, commit=commit)
    return applied, notes if before != after else None


def _reject_best_offer(db: Session, conv_id: str, listing: dict) -> bool:
    from anteroom.services.vendoo_marketplace_fields import best_offer_error

    problem = best_offer_error(listing)
    if not problem:
        return False
    ConversationRepo(db).add_message(conv_id, "system", problem, provider="system", model="")
    return True


def apply_listing_payload(
    db: Session, conv_id: str, full_text: str, *, user_message: str = "",
) -> tuple[list[dict] | None, bool]:
    from fastapi import HTTPException

    from anteroom.services.fill_log import extract_missing_fields
    from anteroom.services.general_measurements import canonical_measurement_path
    from anteroom.services.seller_overrides import apply_field_updates

    commands = _field_commands(full_text)
    if commands:
        # SKUs belong to the seller: chat sets one only to the value the seller typed.
        typed = seller_typed_sku(user_message)
        commands = [command for command in commands if not _is_sku_command(command)
                    or (command.get("clear") is not True and typed(
                        command.get("value"), _sku_market(str(command["path"]).split(".")[0].removesuffix("_specifics"))))]
        if not commands:
            ConversationRepo(db).add_message(
                conv_id, "system", "No proposed field changes were accepted.", provider="system", model="",
            )
            return None, True
    if commands:
        measurement_updates: list[tuple[str, object, bool]] = []
        listing_commands: list[dict] = []
        for command in commands:
            mpath = canonical_measurement_path(command.get("path"))
            if mpath:
                clearing = command.get("clear") is True or command.get("value") in ("", None, [])
                measurement_updates.append((mpath, command.get("value"), clearing))
            else:
                listing_commands.append(command)
        revisions = ListingRepo(db).get_revisions(conv_id)
        latest_listing = revisions[0].listing_json if revisions and isinstance(revisions[0].listing_json, dict) else None
        if not listing_commands:
            applied, _ = _apply_measurement_notes(db, conv_id, measurement_updates, latest_listing, commit=True)
            if not applied:
                ConversationRepo(db).add_message(
                    conv_id, "system", "No proposed field changes were accepted.", provider="system", model="",
                )
                return None, True
            ConversationRepo(db).add_message(
                conv_id, "system", "Saved those field changes to the listing.", provider="system", model="",
            )
            return commands, True
        if not revisions or latest_listing is None:
            return None, False
        updated = copy.deepcopy(latest_listing)
        apply_field_updates(updated, listing_commands)
        kept: list[str] = []
        updated = keep_trusted_skus(updated, latest_listing, allowed=seller_typed_sku(user_message), kept=kept)
        from anteroom.services.listing_editor import save_listing_edit
        from anteroom.repositories.queries import RevisionConflict

        try:
            _, depop_notes = _apply_measurement_notes(db, conv_id, measurement_updates, updated, commit=False)
            save_listing_edit(conv_id, updated, db, expected_revision_id=revisions[0].id, depop_notes=depop_notes)
        except RevisionConflict as exc:
            db.rollback()
            ConversationRepo(db).add_message(conv_id, "system", str(exc), provider="system", model="")
            return commands, False
        except HTTPException as exc:
            db.rollback()
            ConversationRepo(db).add_message(conv_id, "system", str(exc.detail), provider="system", model="")
            return commands, False
        _note_kept_rows(db, conv_id, kept)
        ConversationRepo(db).add_message(
            conv_id, "system", "Saved those field changes to the listing.", provider="system", model="",
        )
        return commands, True

    missing_fields = extract_missing_fields(full_text)
    if missing_fields:
        return None, _save_missing_fields(db, conv_id, missing_fields, user_message=user_message)

    parsed_ops = extract_json_patch(full_text)
    if parsed_ops:
        measurement_ops: list[tuple[str, object, bool]] = []
        listing_ops: list[dict] = []
        for op in parsed_ops:
            mpath = canonical_measurement_path(op.get("path"))
            if mpath:
                op_type = op.get("op")
                if op_type == "remove":
                    measurement_ops.append((mpath, "", True))
                elif op_type in {"add", "replace"}:
                    raw_value = op.get("value")
                    measurement_ops.append((mpath, raw_value, raw_value in ("", None, [])))
            else:
                listing_ops.append(op)
        lr = ListingRepo(db)
        revisions = lr.get_revisions(conv_id)
        latest_listing = revisions[0].listing_json if revisions and isinstance(revisions[0].listing_json, dict) else None
        if not listing_ops:
            applied, _ = _apply_measurement_notes(db, conv_id, measurement_ops, latest_listing, commit=True)
            if not applied:
                return None, False
            ConversationRepo(db).add_message(
                conv_id,
                "system",
                "Saved those changes to the listing.",
                provider="system",
                model="",
            )
            return parsed_ops, True
        if not revisions or latest_listing is None:
            return None, False
        updated = apply_json_patch(dict(latest_listing), listing_ops)
        if _reject_best_offer(db, conv_id, updated):
            return parsed_ops, False
        _, depop_notes = _apply_measurement_notes(db, conv_id, measurement_ops, updated, commit=False)
        if _save_chat_candidate(
            db, conv_id, updated, operations=listing_ops, user_message=user_message,
            expected_revision_id=revisions[0].id, depop_notes=depop_notes,
        ) is None:
            return parsed_ops, False
        ConversationRepo(db).add_message(
            conv_id,
            "system",
            "Saved those changes to the listing.",
            provider="system",
            model="",
        )
        return parsed_ops, True

    parsed = extract_listing_json(full_text)
    if parsed:
        if _reject_best_offer(db, conv_id, parsed):
            return None, False
        saved = _save_chat_candidate(db, conv_id, parsed, user_message=user_message)
        if saved is None:
            return None, False
        ConversationRepo(db).add_message(
            conv_id,
            "system",
            listing_save_summary(db, conv_id, saved),
            provider="system",
            model="",
        )
        return None, True
    return None, False


def _system_note(db: Session, conv_id: str, text: str) -> None:
    ConversationRepo(db).add_message(conv_id, "system", text, provider="system", model="")


def _note_kept_rows(db: Session, conv_id: str, kept: list[str]) -> None:
    """Tell the seller which rows chat could not change because they hold SKUs."""
    if kept:
        _system_note(db, conv_id, f"Kept {', '.join(dict.fromkeys(kept))} as saved because rows with SKUs "
                                  "were removed or renamed. Change those rows in the editor.")


def _save_repaired_listing(db: Session, conv_id: str, repaired: dict) -> bool:
    if _save_chat_candidate(db, conv_id, repaired) is None:
        return False
    _system_note(db, conv_id, "Repaired malformed listing JSON and saved it for review.")
    return True


async def apply_listing_payload_with_repair(
    conv_id: str,
    full_text: str,
    provider,
    *,
    user_message: str = "",
) -> tuple[list[dict] | None, bool]:
    from anteroom.database import in_worker_session
    from anteroom.services.fill_log import (
        extract_missing_fields,
        is_missing_fields_request,
        looks_like_missing_fields_attempt,
        repair_missing_fields,
    )

    operations, saved = await in_worker_session(
        lambda db: apply_listing_payload(db, conv_id, full_text, user_message=user_message))
    if saved:
        return operations, True
    # A recognized payload that lost a revision race must not be rebuilt and
    # retried against a newer listing as if its JSON were malformed.
    if operations or extract_missing_fields(full_text):
        return operations, False

    ask_fields = is_missing_fields_request(user_message)
    if ask_fields or looks_like_missing_fields_attempt(full_text):
        repaired_fields = await repair_missing_fields(provider, full_text, user_message)
        if repaired_fields and await in_worker_session(
                lambda db: _save_missing_fields(db, conv_id, repaired_fields, user_message=user_message)):
            return None, True
        if ask_fields:
            await in_worker_session(_system_note, conv_id, "Could not save field values into the listing JSON. Retry Ask chat.")
        return None, False

    if extract_listing_json(full_text):
        return None, False
    if extract_json_patch(full_text):
        return None, False
    if not looks_like_listing_attempt(full_text):
        return None, False

    repaired = await repair_listing_json(provider, full_text)
    if not repaired:
        return None, False
    return None, await in_worker_session(_save_repaired_listing, conv_id, repaired)


def _settle_chat_status(db: Session, conv_id: str) -> None:
    from anteroom.repositories.queries import (
        LISTING_STATUSES,
        JobRepo,
    )
    from anteroom.services.vendoo_import import parse_notes

    stream_repo = ConversationRepo(db)
    active = any(job.conversation_id == conv_id for job in JobRepo(db).get_active())
    if active:
        stream_repo.update_status(conv_id, "listing")
    else:
        # Prefer the imported inventory label so an already-listed item does
        # not drop to draft after a chat fill.
        conv = stream_repo.get(conv_id)
        imported_status = str(parse_notes(conv.notes if conv else None).get("vendooStatus") or "")
        if imported_status not in LISTING_STATUSES:
            imported_status = "draft"
        stream_repo.update_status(conv_id, imported_status)


async def persist_chat_result(
    conv_id: str,
    full_text: str,
    provider,
    *,
    provider_name: str,
    provider_model: str,
    stream_error: str,
    user_message: str,
) -> tuple[list[dict] | None, bool]:
    from anteroom.database import in_worker_session

    usable = full_text.strip() and not full_text.lstrip().lower().startswith("error:")
    saved = False
    operations: list[dict] | None = None
    if usable and not stream_error:
        await in_worker_session(lambda db: ConversationRepo(db).add_message(
            conv_id, "assistant", full_text, provider=provider_name, model=provider_model))
        operations, saved = await apply_listing_payload_with_repair(
            conv_id, full_text, provider, user_message=user_message
        )
        from anteroom.services import activity

        scope = activity.edit_fields.get()
        if saved and (scope is None or any("categor" in path.casefold() for path in scope)):
            from anteroom.services.agent_categories import apply_saved_agent_category

            await apply_saved_agent_category(conv_id, operations=operations, source_text=full_text)
    elif stream_error or not full_text.strip():
        await in_worker_session(
            _system_note, conv_id, stream_error or "The listing assistant returned an empty response. Retry this prompt.")
    await in_worker_session(_settle_chat_status, conv_id)
    return operations, saved
