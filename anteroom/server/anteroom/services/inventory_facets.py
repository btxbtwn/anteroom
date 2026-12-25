"""Display facets derived from the inventory's database projections."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from sqlalchemy.orm import Session
from anteroom.repositories.queries import ConversationRepo

def scheduled_publish_iso(when: datetime | None) -> str | None:
    # The schedule stores UTC without a timezone in the database.
    return when.isoformat() + "Z" if when is not None else None


def _facet(sku: Any, price: Any, stored_etsy_eligible: Any, etsy: Any, ebay: Any,
           scheduled_publish_at: datetime | None,
           quantity: Any = None, draft_hold_reason: str | None = None) -> dict[str, Any]:
    text = str(sku or "").strip()
    try:
        amount = float(price) if price is not None and str(price) != "" else None
    except (TypeError, ValueError):
        amount = None
    if stored_etsy_eligible is not None:
        is_etsy_ok = bool(stored_etsy_eligible)
    else:
        from anteroom.services.etsy_fields import etsy_eligible

        # json_value hands back a dict; JSON text is still accepted.
        try:
            specifics = json.loads(etsy) if isinstance(etsy, str) else etsy
        except json.JSONDecodeError:
            specifics = None
        listing = {
            "etsy_specifics": specifics if isinstance(specifics, dict) else {},
            "ebay_specifics": ebay,
        }
        is_etsy_ok = etsy_eligible(listing)
    return {
        "sku": text or None,
        "price": amount,
        "quantity": quantity if isinstance(quantity, int) and not isinstance(quantity, bool) else None,
        "etsy_eligible": is_etsy_ok,
        "scheduled_publish_at": scheduled_publish_iso(scheduled_publish_at),
        "draft_hold_reason": draft_hold_reason or None,
    }


def listing_facets(db: Session) -> dict[str, dict[str, Any]]:
    return {conv_id: _facet(*values) for conv_id, *values in ConversationRepo(db).listing_facet_rows()}


def listing_facets_and_revisions(db: Session) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Load both display facets and current revision IDs in a single query."""
    facets: dict[str, dict[str, Any]] = {}
    revisions: dict[str, str] = {}
    for conv_id, revision_id, joined_rev_id, *values in ConversationRepo(db).listing_facet_and_revision_rows():
        if revision_id:
            revisions[conv_id] = revision_id
        if joined_rev_id is not None:
            facets[conv_id] = _facet(*values)
    return facets, revisions


def listing_facet(db: Session, conv_id: str) -> dict[str, Any]:
    row = ConversationRepo(db).listing_facet_row(conv_id)
    return _facet(*row) if row else {
        "sku": None, "price": None, "quantity": None, "etsy_eligible": True, "scheduled_publish_at": None,
        "draft_hold_reason": None,
    }
