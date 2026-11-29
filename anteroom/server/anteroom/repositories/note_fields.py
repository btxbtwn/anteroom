"""Read a few keys of each item's notes in SQL instead of shipping the whole text.

Item notes average over a kilobyte (measurements, the seller's own notes,
saved marketplace drafts), and whole-shop reads only look at a handful of
short keys. ``note_fields`` selects a JSON object holding just those keys, in
their stored order with their stored text, so ``parse_notes`` reads back what
it would have read from the full notes. Notes that are not a JSON object come
back unchanged and parse as they always did.
"""

from __future__ import annotations

from sqlalchemy import Text, case, cast, func, select
from sqlalchemy.dialects.postgresql import JSON
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

# Every key the sidebar, Suggestions, Analytics and the assistant's records read
# from notes: item_status.statuses, imported_listing.imported_fields,
# marketplace_delist.removed_marketplaces, inventory_analytics.rows_from_inputs,
# suggestions.read_suggestion_inputs, queries.reconcile_item_statuses and
# business_assistant._records. A reader of these inputs that needs another key
# adds it here.
SUMMARY_NOTE_KEYS = (
    "vendooStatus", "vendooDates", "vendooSale", "vendooMarketplaces", "vendooLabels",
    "vendooListingUrls", "vendooCoverUrl", "marketplaceMarks", "marketplaceDelists",
    "mergedInto", "condition",
)


def note_fields(notes: InstrumentedAttribute[str | None], bind,
                keys: tuple[str, ...] = SUMMARY_NOTE_KEYS) -> ColumnElement:
    """``notes`` reduced to ``keys``, as JSON text; notes that are not a JSON object as stored."""
    dialect = bind.dialect
    if dialect.name == "postgresql":
        major = int((dialect.server_version_info or (0,))[0])
        if major < 16:
            return notes.expression  # pg_input_is_valid arrived in Postgres 16.
        # json, not jsonb: it keeps key order, repeated keys and number text as stored.
        is_json = func.pg_input_is_valid(notes, "json")
        value = cast(notes, JSON)
        members = func.json_each(value).table_valued("key", "value")
        subset = select(func.coalesce(cast(func.json_object_agg(members.c.key, members.c.value), Text), "{}")) \
            .where(members.c.key.in_(keys)).scalar_subquery()
        is_object = func.json_typeof(value) == "object"
    else:
        is_json = func.json_valid(notes) == 1
        members = func.json_each(notes).table_valued("key", "value")
        subset = select(func.json_group_object(members.c.key, members.c.value)) \
            .where(members.c.key.in_(keys)).scalar_subquery()
        is_object = func.json_type(notes) == "object"
    # Nested so text is parsed only once it is known to parse: CASE evaluates in order.
    return case((is_json, case((is_object, subset), else_=notes)), else_=notes)
