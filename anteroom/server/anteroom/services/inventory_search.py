"""SQL-side filtering and pagination for the MCP inventory search.

The agent-facing ``search_inventory`` tool used to load every conversation and
its compact listing fields before applying status, marketplace and text
filters and slicing to ``limit``. On a stocked hosted shop that loaded the
whole inventory for every agent call, including every item's notes and
inventory projection.

This module builds the ordinary inventory filters into SQL so the database
returns only the requested page (and its count). Items whose effective status
or live/sold marketplace set depends on legacy/complex bookkeeping (seller
marks, delists, bundles, multi-unit stock history or duplicate sale rows) are
still evaluated with the exact existing Python helpers in
``item_status``/``removed_marketplaces``, but only those fallback rows are
loaded. The output builder for the returned page is unchanged, so the response
shape, ordering and field values stay exact.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import LargeBinary, Text, and_, case, cast, exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, aliased

from anteroom.database import json_value
from anteroom.domain.marketplaces import DIRECT_MARKETPLACES
from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation, Photo
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.services import inventory_labels, item_status
from anteroom.services.marketplace_delist import removed_marketplaces
from anteroom.services.pending_edits import pending_edit_ids
from anteroom.services.vendoo_import import parse_notes

_VENDOO_STATUSES = ("draft", "active", "sold")
_SCHEDULED_STATUSES = ("scheduled", "publishing")
_MARKETS = DIRECT_MARKETPLACES


def _live_listing_condition():
    """The repository's live-listing predicate, with its Depop product-link guard."""
    return and_(
        MarketplaceListing.state.in_(LIVE_STATES),
        or_(
            MarketplaceListing.marketplace != "depop",
            MarketplaceListing.state != "published",
            and_(
                MarketplaceListing.listing_url.isnot(None),
                MarketplaceListing.listing_url != "",
            ),
        ),
    )


class _JsonSql:
    """Small dialect-aware JSON extraction helpers for item notes (SQLite + Postgres 16)."""

    def __init__(self, db: Session):
        bind = db.get_bind()
        self.postgres = bind.dialect.name == "postgresql"
        if self.postgres:
            major = int((bind.dialect.server_version_info or (0,))[0])
            self.can_guard = major >= 16
        else:
            self.can_guard = True

    def _path(self, path: str | tuple[str, ...]) -> tuple[str, ...]:
        return tuple(path.split(".")) if isinstance(path, str) else path

    def _sqlite_path(self, path: str | tuple[str, ...]) -> str:
        return "$." + ".".join(self._path(path))

    def valid(self, column):
        if self.postgres:
            return func.pg_input_is_valid(column, "jsonb")
        return func.json_valid(column)

    def text(self, column, path: str | tuple[str, ...]):
        keys = self._path(path)
        if self.postgres:
            payload = cast(column, JSONB)
            return case((self.valid(column), payload[keys].as_string()), else_=None)
        return case((self.valid(column), func.json_extract(column, self._sqlite_path(keys))), else_=None)

    def has_key(self, column, key: str):
        if self.postgres:
            payload = cast(column, JSONB)
            return case((self.valid(column), payload.has_key(key)), else_=False)
        return case(
            (self.valid(column), func.json_type(column, self._sqlite_path(key)).isnot(None)),
            else_=False,
        )

    def array_contains_lower(self, column, key: str, needle: str):
        if self.postgres:
            payload = cast(column, JSONB)
            entries = func.jsonb_array_elements_text(payload[(key,)]).table_valued("value")
            found = select(literal(1)).select_from(entries).where(
                func.lower(entries.c.value) == needle,
            ).exists()
            return case(
                (self.valid(column) & (func.jsonb_typeof(payload[(key,)]) == "array"), found),
                else_=False,
            )
        safe = case((self.valid(column), column), else_=literal("{}"))
        entries = func.json_each(safe, self._sqlite_path(key)).table_valued("key", "value", "type")
        return select(literal(1)).select_from(entries).where(
            func.json_type(safe, self._sqlite_path(key)) == "array",
            func.lower(cast(entries.c.value, Text)) == needle,
        ).exists()


def _normalized_text(expr):
    value = func.coalesce(cast(expr, Text), literal(""))
    for char in (",", "\n", "\r", "\t"):
        value = func.replace(value, char, " ")
    for _ in range(4):
        value = func.replace(value, "  ", " ")
    return func.trim(value)


def _has_non_ascii(expr, *, postgres: bool):
    """True when ``expr`` contains any non-ASCII character (where only Python casefold is exact)."""
    if postgres:
        return func.octet_length(expr) != func.char_length(expr)
    return func.length(expr) != func.length(cast(expr, LargeBinary))


def _status_expressions(json_sql: _JsonSql):
    """Effective inventory status for rows without the complex fallback inputs."""
    raw_vendoo = json_sql.text(Conversation.notes, "vendooStatus")
    vendoo_valid = raw_vendoo.isnot(None) & raw_vendoo.in_(_VENDOO_STATUSES)
    vendoo_status = case((vendoo_valid, raw_vendoo), else_=literal("draft"))
    has_paid = exists(
        select(MarketplaceSale.id).where(
            MarketplaceSale.conversation_id == Conversation.id,
            MarketplaceSale.user_id == Conversation.user_id,
            MarketplaceSale.order_status.in_(PAID_STATUSES),
        )
    )
    has_live_direct = exists(
        select(MarketplaceListing.id).where(
            MarketplaceListing.conversation_id == Conversation.id,
            MarketplaceListing.user_id == Conversation.user_id,
            MarketplaceListing.state.in_(LIVE_STATES),
        )
    )
    own_sold = (vendoo_status == literal("sold")) | has_paid
    own_status = case(
        (own_sold, literal("sold")),
        ((has_live_direct | (vendoo_status == literal("active"))), literal("active")),
        else_=vendoo_status,
    )
    own_flag = case(
        (own_sold, vendoo_status != literal("sold")),
        else_=has_paid | has_live_direct,
    )
    status_is_vendoo = Conversation.status.in_(_VENDOO_STATUSES)
    status_outside_vendoo = Conversation.status.is_(None) | ~status_is_vendoo
    use_own = own_flag | vendoo_valid | status_outside_vendoo
    return case((use_own, own_status), else_=Conversation.status)


def _fallback_conditions(*, include_marketplace: bool):
    """Conditions marking rows whose status/live-marketplace semantics need exact Python."""
    def true_or_false(expression):
        return func.coalesce(expression, False)

    conditions = [
        true_or_false(Conversation.notes.contains("marketplaceMarks")),
        true_or_false(Conversation.notes.contains("marketplaceDelists")),
        true_or_false(Conversation.id.in_(
            select(BundleComponent.component_conversation_id)
        )),
        # Multi-unit stock only changes the simple path when there is a paid sale to
        # compare against its established quantity.
        true_or_false(Conversation.id.in_(
            select(MarketplaceSale.conversation_id).where(
                MarketplaceSale.order_status.in_(PAID_STATUSES),
                MarketplaceSale.conversation_id.isnot(None),
                MarketplaceSale.conversation_id.in_(
                    select(ListingRevision.conversation_id)
                    .where(ListingRevision.inventory_quantity > 1)
                ),
            )
        )),
        true_or_false(Conversation.id.in_(
            select(MarketplaceSale.conversation_id)
            .where(
                MarketplaceSale.order_status.in_(PAID_STATUSES),
                MarketplaceSale.conversation_id.isnot(None),
            )
            .group_by(MarketplaceSale.conversation_id)
            .having(
                func.sum(case((MarketplaceSale.source == "vendoo", 1), else_=0)) > 0,
                func.sum(case((MarketplaceSale.source == "marketplace", 1), else_=0)) > 0,
            )
        )),
        true_or_false(Conversation.id.in_(
            select(MarketplaceSale.conversation_id)
            .where(
                MarketplaceSale.order_status.in_(PAID_STATUSES),
                MarketplaceSale.source == "marketplace",
                MarketplaceSale.marketplace == "ebay",
                MarketplaceSale.conversation_id.isnot(None),
            )
            .group_by(MarketplaceSale.conversation_id, MarketplaceSale.order_id)
            .having(func.count(MarketplaceSale.id) > 1)
        )),
    ]
    if include_marketplace:
        conditions.extend((
            true_or_false(Conversation.notes.contains("soldByMarketplace")),
            true_or_false(Conversation.id.in_(
                select(MarketplaceSale.conversation_id)
                .where(
                    MarketplaceSale.order_status.in_(PAID_STATUSES),
                    MarketplaceSale.conversation_id.isnot(None),
                )
                .group_by(MarketplaceSale.conversation_id)
                .having(func.count(MarketplaceSale.id) > 1)
            )),
            true_or_false(Conversation.id.in_(
                select(MarketplaceSale.conversation_id).where(
                    MarketplaceSale.order_status.in_(PAID_STATUSES),
                    MarketplaceSale.order_id == MarketplaceSale.line_id,
                    MarketplaceSale.conversation_id.isnot(None),
                )
            )),
            true_or_false(Conversation.id.in_(
                select(MarketplaceListing.conversation_id).where(MarketplaceListing.state == "sold")
            )),
        ))
    return tuple(conditions)


def _fallback_ids(
    db: Session,
    *,
    favorites_only: bool,
    unscheduled_only: bool,
    unsent_ids: set[str] | None,
    include_marketplace: bool,
) -> set[str]:
    query = select(Conversation.id).select_from(Conversation).outerjoin(
        Listing,
        and_(Listing.conversation_id == Conversation.id, Listing.user_id == Conversation.user_id),
    ).where(or_(*_fallback_conditions(include_marketplace=include_marketplace)))
    if favorites_only:
        query = query.where(Conversation.favorite.is_(True))
    if unscheduled_only:
        query = query.where(or_(
            Listing.scheduled_status.is_(None),
            Listing.scheduled_status.not_in(_SCHEDULED_STATUSES),
        ))
    if unsent_ids is not None:
        query = query.where(Conversation.id.in_(unsent_ids))
    return set(db.scalars(query).all())


def _text_expressions(json_sql: _JsonSql, listing_joined: bool):
    if listing_joined:
        inv = ListingRevision.inventory_fields
        doc_title = inv["title"].as_string()
        doc_sku = inv["sku"].as_string()
        doc_brand = inv["brand"].as_string()
        revision_labels = ListingRevision.listing_json["labels"].as_string()
    else:
        doc_title = literal(None, type_=Text)
        doc_sku = literal(None, type_=Text)
        doc_brand = literal(None, type_=Text)
        revision_labels = literal(None, type_=Text)
    title = func.coalesce(
        func.nullif(doc_title, ""),
        func.nullif(Conversation.title, ""),
        literal("Untitled"),
    )
    sku = func.coalesce(
        func.nullif(doc_sku, ""),
        func.nullif(json_sql.text(Conversation.notes, "sku"), ""),
        literal(""),
    )
    brand = func.coalesce(func.nullif(doc_brand, ""), literal(""))
    notes_has_labels = json_sql.has_key(Conversation.notes, "vendooLabels")
    notes_labels = json_sql.text(Conversation.notes, "vendooLabels")
    labels = case(
        (
            notes_has_labels,
            _normalized_text(notes_labels),
        ),
        else_=literal(""),
    )
    if listing_joined:
        # Revision-only labels are delegated to the exact Python item_labels matcher;
        # this preserves punctuation like "A,B" and "[Odd]" instead of stripping JSON syntax.
        revision_label_fallback = func.coalesce(
            case(
                (func.coalesce(notes_has_labels, False), literal(False)),
                else_=and_(
                    revision_labels.isnot(None),
                    revision_labels.not_in(("", "[]", "null")),
                ),
            ),
            False,
        )
    else:
        revision_label_fallback = literal(False)
    seller_notes = func.coalesce(json_sql.text(Conversation.notes, "sellerNotes"), literal(""))
    haystack = cast(title, Text)
    for part in (sku, brand, labels, seller_notes):
        haystack = haystack + literal(" ") + cast(part, Text)
    return haystack, _has_non_ascii(haystack, postgres=json_sql.postgres), revision_label_fallback


def _text_fallback_ids(
    db: Session,
    json_sql: _JsonSql,
    *,
    favorites_only: bool,
    unscheduled_only: bool,
    unsent_ids: set[str] | None,
) -> set[str]:
    """Rows with non-ASCII text: SQL lower cannot reproduce Python casefold expansions."""
    _haystack, non_ascii, revision_label_fallback = _text_expressions(json_sql, True)
    query = (
        select(Conversation.id)
        .select_from(Conversation)
        .outerjoin(Listing, and_(
            Listing.conversation_id == Conversation.id,
            Listing.user_id == Conversation.user_id,
        ))
        .outerjoin(ListingRevision, and_(
            ListingRevision.id == Listing.current_revision_id,
            ListingRevision.user_id == Conversation.user_id,
        ))
        .where(or_(func.coalesce(non_ascii, False), revision_label_fallback))
    )
    if favorites_only:
        query = query.where(Conversation.favorite.is_(True))
    if unscheduled_only:
        query = query.where(or_(
            Listing.scheduled_status.is_(None),
            Listing.scheduled_status.not_in(_SCHEDULED_STATUSES),
        ))
    if unsent_ids is not None:
        query = query.where(Conversation.id.in_(unsent_ids))
    return set(db.scalars(query).all())


def _marketplace_live_expression(json_sql: _JsonSql, marketplace: str):
    direct_live = exists(
        select(MarketplaceListing.id).where(
            MarketplaceListing.conversation_id == Conversation.id,
            MarketplaceListing.user_id == Conversation.user_id,
            MarketplaceListing.marketplace == marketplace,
            _live_listing_condition(),
        )
    )
    imported = json_sql.array_contains_lower(Conversation.notes, "vendooMarketplaces", marketplace)
    sold_note = json_sql.text(Conversation.notes, f"vendooDates.soldByMarketplace.{marketplace}")
    sold_from_note = and_(
        sold_note.isnot(None),
        func.lower(func.coalesce(cast(sold_note, Text), literal(""))).not_in(("", "0", "false", "null")),
    )
    sold_from_lines = exists(
        select(MarketplaceSale.id).where(
            MarketplaceSale.conversation_id == Conversation.id,
            MarketplaceSale.user_id == Conversation.user_id,
            MarketplaceSale.order_status.in_(PAID_STATUSES),
            MarketplaceSale.marketplace == marketplace,
        )
    )
    return and_(
        or_(direct_live, imported),
        ~sold_from_note,
        ~sold_from_lines,
    )


def _live_revisions_map(db: Session, conv_ids: list[str]) -> dict[str, set[str]]:
    if not conv_ids:
        return {}
    rows = db.execute(
        select(MarketplaceListing.conversation_id, MarketplaceListing.revision_id).where(
            MarketplaceListing.conversation_id.in_(conv_ids),
            _live_listing_condition(),
        )
    ).all()
    grouped: dict[str, set[str]] = {}
    for conv_id, revision_id in rows:
        if revision_id:
            grouped.setdefault(conv_id, set()).add(revision_id)
    return grouped


def _unsent_ids_for_shop(
    db: Session,
    *,
    favorites_only: bool,
    unscheduled_only: bool,
) -> set[str]:
    live = aliased(MarketplaceListing)
    current_rev = aliased(ListingRevision)
    sent_rev = aliased(ListingRevision)
    query = (
        select(Conversation.id)
        .select_from(Conversation)
        .join(Listing, and_(
            Listing.conversation_id == Conversation.id,
            Listing.user_id == Conversation.user_id,
        ))
        .join(live, and_(
            live.conversation_id == Conversation.id,
            live.user_id == Conversation.user_id,
            _live_listing_condition_live(live),
        ))
        .outerjoin(current_rev, and_(
            current_rev.id == Listing.current_revision_id,
            current_rev.user_id == Conversation.user_id,
        ))
        .outerjoin(sent_rev, and_(
            sent_rev.id == live.revision_id,
            sent_rev.user_id == Conversation.user_id,
        ))
        .where(
            Listing.current_revision_id.isnot(None),
            live.revision_id.isnot(None),
            live.revision_id != Listing.current_revision_id,
            or_(
                current_rev.normalized_hash.is_(None),
                sent_rev.normalized_hash.is_(None),
                current_rev.normalized_hash != sent_rev.normalized_hash,
            ),
        )
        .distinct()
    )
    if favorites_only:
        query = query.where(Conversation.favorite.is_(True))
    if unscheduled_only:
        query = query.where(or_(
            Listing.scheduled_status.is_(None),
            Listing.scheduled_status.not_in(_SCHEDULED_STATUSES),
        ))
    candidates = [row[0] for row in db.execute(query).all()]
    if not candidates:
        return set()
    revisions = {
        conv_id: rev_id
        for conv_id, rev_id in db.execute(
            select(Listing.conversation_id, Listing.current_revision_id).where(
                Listing.conversation_id.in_(candidates),
            )
        ).all()
        if rev_id
    }
    live_map = _live_revisions_map(db, candidates)
    return pending_edit_ids(
        db,
        [SimpleNamespace(id=conv_id) for conv_id in candidates],
        revisions,
        commit_backfill=False,
        preloaded_live_revisions=live_map,
    )


def _live_listing_condition_live(listing_alias):
    return and_(
        listing_alias.state.in_(LIVE_STATES),
        or_(
            listing_alias.marketplace != "depop",
            listing_alias.state != "published",
            and_(
                listing_alias.listing_url.isnot(None),
                listing_alias.listing_url != "",
            ),
        ),
    )


def _load_page_context(db: Session, convs: list[Conversation]) -> dict[str, Any]:
    conv_ids = [conv.id for conv in convs]
    if not conv_ids:
        return {
            "revisions": {}, "fields": {}, "readiness": {}, "direct": {},
            "notes": {}, "statuses": {}, "unsent": set(), "photos": {}, "holds": {},
        }
    revisions_by_conv: dict[str, str] = {}
    fields_by_conv: dict[str, dict[str, Any]] = {}
    holds_by_conv: dict[str, str] = {}
    readiness_by_conv: dict[str, tuple[bool, str | None, Any, str | None, int | None]] = {}
    if conv_ids:
        listing_rows = db.execute(
            select(
                Listing.conversation_id,
                Listing.current_revision_id,
                Listing.ready_to_list,
                Listing.scheduled_status,
                Listing.scheduled_publish_at,
                Listing.validation_status,
                Listing.validation_errors,
                ListingRevision.inventory_fields,
                json_value(ListingRevision.listing_json, "condition"),
                json_value(ListingRevision.listing_json, "labels"),
                Listing.draft_hold_reason,
            )
            .select_from(Conversation)
            .outerjoin(Listing, and_(
                Listing.conversation_id == Conversation.id,
                Listing.user_id == Conversation.user_id,
            ))
            .outerjoin(ListingRevision, and_(
                ListingRevision.id == Listing.current_revision_id,
                ListingRevision.user_id == Conversation.user_id,
            ))
            .where(Conversation.id.in_(conv_ids))
        ).all()
    else:
        listing_rows = []
    for (
        conv_id,
        rev_id,
        ready_to_list,
        sched_status,
        sched_at,
        val_status,
        val_errors,
        inv_fields,
        condition,
        doc_labels,
        hold,
    ) in listing_rows:
        if rev_id:
            revisions_by_conv[conv_id] = rev_id
        if hold:
            holds_by_conv[conv_id] = hold
        if isinstance(val_errors, list):
            err_count: int | None = sum(
                1 for item in val_errors
                if not isinstance(item, dict) or item.get("severity") != "warning"
            )
        elif val_status == "valid":
            err_count = 0
        else:
            err_count = None
        readiness_by_conv[conv_id] = (bool(ready_to_list), sched_status, sched_at, val_status, err_count)
        if isinstance(inv_fields, dict):
            doc = dict(inv_fields)
            if condition is not None:
                doc["condition"] = condition
            if doc_labels is not None:
                doc["labels"] = doc_labels
            fields_by_conv[conv_id] = doc
    direct_summaries = MarketplaceListingRepo(db).summaries(conv_ids) if conv_ids else {}
    notes_by_conv = {conv.id: parse_notes(conv.notes) for conv in convs}
    own_statuses = item_status.statuses(db, list(notes_by_conv.items()), whole_shop=False)
    unsent_ids = pending_edit_ids(
        db,
        convs,
        revisions_by_conv,
        commit_backfill=False,
        preloaded_live_revisions=_live_revisions_map(db, conv_ids),
    )
    photo_counts: dict[str, int] = {}
    if conv_ids:
        for conv_id, count in db.execute(
            select(Photo.conversation_id, func.count(Photo.id))
            .where(Photo.marketplace.is_(None), Photo.conversation_id.in_(conv_ids))
            .group_by(Photo.conversation_id)
        ).all():
            photo_counts[conv_id] = int(count)
    return {
        "revisions": revisions_by_conv,
        "fields": fields_by_conv,
        "readiness": readiness_by_conv,
        "direct": direct_summaries,
        "notes": notes_by_conv,
        "statuses": own_statuses,
        "unsent": unsent_ids,
        "photos": photo_counts,
        "holds": holds_by_conv,
    }


def _item_and_haystack(conv: Conversation, context: dict[str, Any]):
    doc = context["fields"].get(conv.id) or {}
    notes = context["notes"][conv.id]
    labels = inventory_labels.item_labels(notes, doc)
    direct = context["direct"].get(conv.id) or {}
    sold = {m for m, rec in direct.items() if rec.get("state") == "sold"} | {
        str(m).lower()
        for m, when in ((notes.get("vendooDates") or {}).get("soldByMarketplace") or {}).items()
        if when
    }
    own_status = context["statuses"].get(conv.id)
    if own_status is not None:
        sold.update(own_status.sold_on)
    if own_status is not None and (
        own_status.own
        or notes.get("vendooStatus") in item_status.VENDOO_STATUSES
        or conv.status not in item_status.VENDOO_STATUSES
    ):
        effective_status = own_status.status
    else:
        effective_status = conv.status
    removed = set(removed_marketplaces(notes, {
        m: str(rec["listing_url"]) for m, rec in direct.items() if rec.get("listing_url")
    }))
    imported = {str(m).lower() for m in (notes.get("vendooMarketplaces") or []) if isinstance(m, str)}
    live_markets = sorted(
        ({m for m, rec in direct.items() if rec.get("state") in LIVE_STATES} | (imported - removed)) - sold
    )
    sold_markets = sorted(sold)
    has_unsent = conv.id in context["unsent"]
    ready_to_list, sched_status, sched_at, val_status, val_error_count = context["readiness"].get(
        conv.id, (False, None, None, None, None)
    )
    val_valid = True if val_status == "valid" else False if val_status == "error" else None
    title = str(doc.get("title") or conv.title or "Untitled")
    sku = str(doc.get("sku") or notes.get("sku") or "")
    brand = str(doc.get("brand") or "")
    seller_notes = str(notes.get("sellerNotes") or "")
    haystack = " ".join([title, sku, brand, " ".join(labels), seller_notes]).casefold()
    item = {
        "conversation_id": conv.id,
        "title": title,
        "status": effective_status,
        "price": doc.get("price"),
        "cost": doc.get("cost"),
        "quantity": doc.get("quantity"),
        "sku": sku or None,
        "brand": brand or None,
        "condition": doc.get("condition") or None,
        "labels": labels,
        "live_marketplaces": live_markets,
        "sold_marketplaces": sold_markets,
        "unsent_edits": has_unsent,
        "draft_hold_reason": context["holds"].get(conv.id),
        "ready_to_list": ready_to_list,
        "scheduled_status": sched_status,
        "scheduled_publish_at": sched_at.isoformat() if sched_at else None,
        "validation_status": val_status,
        "validation_valid": val_valid,
        "validation_error_count": val_error_count,
        "photo_count": context["photos"].get(conv.id, 0),
        "favorite": bool(conv.favorite),
        "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
    }
    return item, haystack


def _sort_merged(rows: list[tuple[Any, datetime | None, str]], *, postgres: bool):
    non_null = sorted(
        (row for row in rows if row[1] is not None),
        key=lambda row: (row[1], row[2]),
        reverse=True,
    )
    nulls = sorted(
        (row for row in rows if row[1] is None),
        key=lambda row: row[2],
        reverse=True,
    )
    return nulls + non_null if postgres else non_null + nulls


def search(
    db: Session,
    *,
    query_text: str,
    status_filter: str | None,
    marketplace_filter: str | None,
    unsent_only: bool,
    unscheduled_only: bool,
    favorites_only: bool,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    json_sql = _JsonSql(db)
    if json_sql.postgres and not json_sql.can_guard:
        # pg_input_is_valid arrived in Postgres 16; the hosted database and CI use 16.
        # Keep the old full-scan semantics rather than risk an invalid notes cast.
        return _legacy_search(
            db,
            query_text=query_text,
            status_filter=status_filter,
            marketplace_filter=marketplace_filter,
            unsent_only=unsent_only,
            unscheduled_only=unscheduled_only,
            favorites_only=favorites_only,
            limit=limit,
            offset=offset,
        )

    unsent_ids: set[str] | None = None
    if unsent_only:
        unsent_ids = _unsent_ids_for_shop(
            db,
            favorites_only=favorites_only,
            unscheduled_only=unscheduled_only,
        )
        if not unsent_ids:
            return {"total": 0, "offset": offset, "limit": limit, "items": []}

    structural_fallback = bool(status_filter or marketplace_filter)
    fallback_ids = (
        _fallback_ids(
            db,
            favorites_only=favorites_only,
            unscheduled_only=unscheduled_only,
            unsent_ids=unsent_ids,
            include_marketplace=bool(marketplace_filter),
        )
        if structural_fallback else set()
    )
    if query_text:
        fallback_ids |= _text_fallback_ids(
            db,
            json_sql,
            favorites_only=favorites_only,
            unscheduled_only=unscheduled_only,
            unsent_ids=unsent_ids,
        )

    def _fallback_predicates():
        predicates = []
        if structural_fallback:
            predicates.extend(_fallback_conditions(include_marketplace=bool(marketplace_filter)))
        if query_text:
            _haystack, non_ascii, revision_label_fallback = _text_expressions(json_sql, True)
            predicates.append(func.coalesce(non_ascii, False))
            predicates.append(revision_label_fallback)
        return predicates

    if len(fallback_ids) > 800:
        main_fallback_filter = ~or_(*_fallback_predicates())
    elif fallback_ids:
        main_fallback_filter = Conversation.id.not_in(list(fallback_ids))
    else:
        main_fallback_filter = None
    listing_joined = bool(query_text)
    filters = []
    if main_fallback_filter is not None:
        filters.append(main_fallback_filter)
    if favorites_only:
        filters.append(Conversation.favorite.is_(True))
    if unscheduled_only:
        filters.append(or_(
            Listing.scheduled_status.is_(None),
            Listing.scheduled_status.not_in(_SCHEDULED_STATUSES),
        ))
    if unsent_ids is not None:
        filters.append(Conversation.id.in_(unsent_ids))
    if status_filter:
        effective_status = _status_expressions(json_sql)
        filters.append(effective_status == status_filter)
    if marketplace_filter:
        filters.append(_marketplace_live_expression(json_sql, marketplace_filter))
    if query_text:
        haystack, non_ascii, _revision_label_fallback = _text_expressions(json_sql, listing_joined)
        filters.append(~func.coalesce(non_ascii, False))
        filters.append(
            func.lower(haystack).contains(query_text, autoescape=True)
        )

    def _base_query(columns):
        query = select(*columns).select_from(Conversation).outerjoin(
            Listing,
            and_(Listing.conversation_id == Conversation.id, Listing.user_id == Conversation.user_id),
        )
        if listing_joined:
            query = query.outerjoin(
                ListingRevision,
                and_(
                    ListingRevision.id == Listing.current_revision_id,
                    ListingRevision.user_id == Conversation.user_id,
                ),
            )
        if filters:
            query = query.where(*filters)
        return query

    fallback_rows: list[tuple[Any, datetime | None, str]] = []
    fallback_matches = 0
    if fallback_ids:
        if len(fallback_ids) <= 800:
            fallback_query = select(Conversation).where(Conversation.id.in_(list(fallback_ids)))
        else:
            fallback_query = select(Conversation).select_from(Conversation).outerjoin(
                Listing,
                and_(Listing.conversation_id == Conversation.id, Listing.user_id == Conversation.user_id),
            )
            if query_text:
                fallback_query = fallback_query.outerjoin(
                    ListingRevision,
                    and_(
                        ListingRevision.id == Listing.current_revision_id,
                        ListingRevision.user_id == Conversation.user_id,
                    ),
                )
            fallback_query = fallback_query.where(or_(*_fallback_predicates()))
            if favorites_only:
                fallback_query = fallback_query.where(Conversation.favorite.is_(True))
            if unscheduled_only:
                fallback_query = fallback_query.where(or_(
                    Listing.scheduled_status.is_(None),
                    Listing.scheduled_status.not_in(_SCHEDULED_STATUSES),
                ))
            if unsent_ids is not None:
                fallback_query = fallback_query.where(Conversation.id.in_(unsent_ids))
        fallback_convs = list(db.scalars(fallback_query).all())
        if fallback_convs:
            fallback_context = _load_page_context(db, fallback_convs)
            for conv in fallback_convs:
                item, haystack = _item_and_haystack(conv, fallback_context)
                if status_filter and item["status"] != status_filter:
                    continue
                if marketplace_filter and marketplace_filter not in item["live_marketplaces"]:
                    continue
                if unsent_only and not item["unsent_edits"]:
                    continue
                if unscheduled_only and item["scheduled_status"] in _SCHEDULED_STATUSES:
                    continue
                if query_text and query_text not in haystack:
                    continue
                fallback_rows.append((item, conv.updated_at, conv.id))
            fallback_matches = len(fallback_rows)

    ordered = _base_query([Conversation.id, Conversation.updated_at]).order_by(
        Conversation.updated_at.desc(), Conversation.id.desc(),
    )
    postgres = json_sql.postgres
    if fallback_matches:
        total_main = int(db.scalar(_base_query([func.count()])) or 0)
        main_rows = db.execute(ordered.limit(offset + limit)).all()
        merged = [
            ({"__row_id": row[0]}, row[1], row[0]) for row in main_rows
        ] + fallback_rows
        merged = _sort_merged(merged, postgres=postgres)
        page_entries = merged[offset : offset + limit]
        total = total_main + fallback_matches
    else:
        page_query = _base_query([
            Conversation.id,
            Conversation.updated_at,
            func.count().over().label("total"),
        ]).order_by(
            Conversation.updated_at.desc(), Conversation.id.desc(),
        ).offset(offset).limit(limit)
        rows = db.execute(page_query).all()
        if rows:
            total = int(rows[0][2])
            page_entries = [({"__row_id": row[0]}, row[1], row[0]) for row in rows]
        else:
            total = int(db.scalar(_base_query([func.count()])) or 0)
            page_entries = []

    if not page_entries:
        return {"total": total, "offset": offset, "limit": limit, "items": []}
    page_ids = [entry[2] for entry in page_entries]
    page_convs_by_id = {
        conv.id: conv
        for conv in db.scalars(select(Conversation).where(Conversation.id.in_(page_ids))).all()
    }
    page_convs = [page_convs_by_id[conv_id] for conv_id in page_ids if conv_id in page_convs_by_id]
    page_context = _load_page_context(db, page_convs)
    items_by_id = {}
    for conv in page_convs:
        item, _haystack = _item_and_haystack(conv, page_context)
        items_by_id[conv.id] = item
    items = [items_by_id[conv_id] for conv_id in page_ids if conv_id in items_by_id]
    return {"total": total, "offset": offset, "limit": limit, "items": items}


def _legacy_search(
    db: Session,
    *,
    query_text: str,
    status_filter: str | None,
    marketplace_filter: str | None,
    unsent_only: bool,
    unscheduled_only: bool,
    favorites_only: bool,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    """Pre-SQL fallback for Postgres servers before 16 (no pg_input_is_valid guard)."""
    query = select(Conversation).order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    if favorites_only:
        query = query.where(Conversation.favorite.is_(True))
    convs = list(db.scalars(query).all())
    if not convs:
        return {"total": 0, "offset": offset, "limit": limit, "items": []}
    context = _load_page_context(db, convs)
    matched = []
    for conv in convs:
        item, haystack = _item_and_haystack(conv, context)
        if status_filter and item["status"] != status_filter:
            continue
        if marketplace_filter and marketplace_filter not in item["live_marketplaces"]:
            continue
        if unsent_only and not item["unsent_edits"]:
            continue
        if unscheduled_only and item["scheduled_status"] in _SCHEDULED_STATUSES:
            continue
        if query_text and query_text not in haystack:
            continue
        matched.append(item)
    return {"total": len(matched), "offset": offset, "limit": limit, "items": matched[offset : offset + limit]}
