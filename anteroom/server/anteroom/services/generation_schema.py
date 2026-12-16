"""The category step of generation: choose the shared category and each marketplace's leaf."""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy

from sqlalchemy.orm import Session

from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import listing_persistence
from anteroom.services.vendoo_import import parse_notes

DEFAULT_CONDITION = "Good"
# The title a draft starts with until generation writes one.
PLACEHOLDER_TITLE = "Draft listing"
# Folder/bin names an agent or seller may use to identify a draft before
# generation writes a real listing title (for example A4-3 or A10-20).
_BIN_TITLE_RE = re.compile(r"[A-Za-z]{1,3}\d{1,3}\s*-\s*\d+")
_PLACEHOLDER_TITLES = frozenset({
    PLACEHOLDER_TITLE.casefold(),
    "new listing",
    "untitled",
    "new folder with items",
})
# What the saved category was chosen from: a retry with the same photo reading
# and Item Details (so the same department and category override) keeps it.
CATEGORY_INPUTS_KEY = "_category_inputs"


def is_placeholder_title(title: object) -> bool:
    """A folder, bin or starter name, not a listing title generation should keep."""
    text = " ".join(str(title or "").split())
    if not text:
        return False
    return text.casefold() in _PLACEHOLDER_TITLES or bool(_BIN_TITLE_RE.fullmatch(text))


def clear_placeholder_titles(listing: dict) -> bool:
    """Drop folder/bin placeholder titles and their locks so generation writes real ones."""
    if not isinstance(listing, dict):
        return False
    removed: set[str] = set()
    if is_placeholder_title(listing.get("title")):
        listing.pop("title", None)
        removed.add("title")
    for market in ("ebay", "poshmark", "mercari", "depop", "etsy"):
        path = f"{market}_specifics.title"
        block = listing.get(f"{market}_specifics")
        if isinstance(block, dict) and is_placeholder_title(block.get("title")):
            block.pop("title", None)
            removed.add(path)
    locks = listing.get("seller_fields")
    if removed and isinstance(locks, list):
        kept = [path for path in locks if path not in removed]
        if kept:
            listing["seller_fields"] = kept
        else:
            listing.pop("seller_fields", None)
    return bool(removed)


def category_inputs(analysis: str, notes: str) -> str:
    return hashlib.sha256(json.dumps([analysis, notes]).encode()).hexdigest()


def seed_general_fields(snapshot: dict, notes: str | None = None) -> dict:
    """Give the first generated revision a condition, title, ZIP and quantity to start from."""
    if not isinstance(snapshot, dict):
        return {}
    out = snapshot
    parsed = parse_notes(notes)
    if not str(out.get("condition") or "").strip():
        condition = str(parsed.get("condition") or "").strip() or DEFAULT_CONDITION
        out["condition"] = condition
    if not str(out.get("title") or "").strip():
        out["title"] = PLACEHOLDER_TITLE
    if not str(out.get("zipCode") or out.get("zip_code") or "").strip():
        from anteroom.services.user_settings import get_ebay_inventory_location

        location = get_ebay_inventory_location()
        if location:
            out["zipCode"] = location
    if out.get("quantity") in (None, ""):
        out["quantity"] = 1
    return out


def _schema_inputs(db: Session, conv_id: str, notes: str) -> tuple[dict, str, str | None]:
    revisions = ListingRepo(db).get_revisions(conv_id)
    seed = deepcopy(revisions[0].listing_json) if revisions else {}
    clear_placeholder_titles(seed)
    revision_id = revisions[0].id if revisions else ""
    conv = ConversationRepo(db).get(conv_id)
    return seed, revision_id, conv.notes if conv else notes


async def prepare_generation_schema(
    conv_id: str,
    provider,
    analysis: str,
    notes: str,
    *,
    on_status=None,
) -> dict:
    """Choose the shared category; native form builders own marketplace fields."""
    from anteroom.database import in_worker_session
    from anteroom.services.category_selection import select_categories
    from anteroom.services.direct_categories import attach_direct_categories

    if on_status:
        on_status("Choosing a category…")
    override = str(parse_notes(notes).get("categoryOverride") or "").strip()
    seed, revision_id, saved_notes = await in_worker_session(_schema_inputs, conv_id, notes)
    inputs = category_inputs(analysis, notes)
    if not (seed.get(CATEGORY_INPUTS_KEY) == inputs and str(seed.get("category_path") or "").strip()):
        paths = await select_categories(provider, analysis, notes, [], override)
        seed["category_path"] = paths["general"]
        seed[CATEGORY_INPUTS_KEY] = inputs
    seed_general_fields(seed, saved_notes)
    if on_status:
        on_status("Loading marketplace categories and fields…")
    await attach_direct_categories(seed, f"{analysis}\n{notes}")
    await in_worker_session(lambda db: listing_persistence.save_revision(
        db, conv_id, seed, source="category_analysis",
        parent_revision_id=revision_id or None,
        expected_revision_id=revision_id,
    ))
    seed["_schema_source"] = "native"
    return seed
