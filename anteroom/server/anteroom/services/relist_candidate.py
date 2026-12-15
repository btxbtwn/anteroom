"""Internal, attempt-bound General replacements. Preparation never writes a listing revision."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import dataclass

from sqlalchemy.orm import Session

from anteroom.models.automation import MarketplaceRefresh, MarketplaceRelistLog, MarketplaceRelistRule
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.repositories.queries import ListingRepo
from anteroom.services import direct_preflight, listing_persistence
from anteroom.services.listing_result import ListingProblem
from anteroom.services.seller_overrides import (
    CANONICAL_PRICE, apply_price_policy, capture_locked, get_path, locked_paths, price_for,
    reconcile_followed_fields, restore_locked, set_path, sync_unlocked_prices, write_locks,
)
from anteroom.services.unsent_edits import normalized_listing_hash


@dataclass(frozen=True)
class RelistCandidate:
    conversation_id: str
    marketplace: str
    old_listing_id: str
    source_revision_id: str
    refresh_id: str
    title: str
    description: str
    price: float
    tags: tuple[str, ...] | None = None
    replace_locked_copy: bool = False
    managed: bool = False


def check_price(rule: MarketplaceRelistRule, price: float) -> None:
    from anteroom.services.auto_relist import WHOLE_DOLLAR_RELIST, effective_price_floor

    floor = effective_price_floor(rule)
    if (not math.isfinite(price) or price <= 0 or round(price, 2) != price
            or (rule.marketplace in WHOLE_DOLLAR_RELIST and int(price) != price)
            or (floor is not None and price < max(round(floor * 1.20, 2), floor + 3))):
        raise ListingProblem("The replacement price does not meet the marketplace rule.")


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def require_available(db: Session, conv_id: str, source_id: str) -> ListingRevision:
    from anteroom.services.draft_scheduling import is_sold_or_has_sale, revision_quantity

    conv = db.get(Conversation, conv_id, with_for_update=True, populate_existing=True)
    listing = db.get(Listing, conv_id, populate_existing=True)
    source = db.get(ListingRevision, source_id, populate_existing=True)
    if (not conv or not listing or listing.current_revision_id != source_id
            or not source or source.conversation_id != conv_id or not isinstance(source.listing_json, dict)
            or conv.status == "sold" or is_sold_or_has_sale(db, conv) or revision_quantity(source) == 0):
        raise ListingProblem("The item changed, sold or is out of stock. Review the replacement.")
    return source


def general_price_locked_by_seller(
    db: Session, conv_id: str, market: str, old_listing_id: str, source: ListingRevision,
) -> bool:
    """True when General price is seller-locked without a subsequent Auto-Relist floor drop."""
    data = source.listing_json if isinstance(source.listing_json, dict) else {}
    if "price" not in locked_paths(data):
        return False
    log_rev_ids = {
        rev_id for (rev_id,) in db.query(MarketplaceRelistLog.price_revision_id).filter(
            MarketplaceRelistLog.conversation_id == conv_id,
            MarketplaceRelistLog.marketplace == market,
            MarketplaceRelistLog.status == "completed",
            MarketplaceRelistLog.new_listing_id == old_listing_id,
            MarketplaceRelistLog.price_revision_id.isnot(None),
        )
    }
    if not log_rev_ids:
        return True
    seen: set[str] = set()
    rev: ListingRevision | None = source
    while rev is not None and rev.id not in seen:
        seen.add(rev.id)
        if rev.id in log_rev_ids:
            return rev.source not in {"auto_relist", "auto_relist_refresh"}
        if rev.source not in {"auto_relist", "auto_relist_refresh"}:
            parent = db.get(ListingRevision, rev.parent_revision_id) if rev.parent_revision_id else None
            parent_json = parent.listing_json if parent and isinstance(parent.listing_json, dict) else {}
            rev_json = rev.listing_json if isinstance(rev.listing_json, dict) else {}
            if rev_json.get("price") != parent_json.get("price") or (
                "price" in locked_paths(rev_json) and "price" not in locked_paths(parent_json)
            ):
                return True
        rev = db.get(ListingRevision, rev.parent_revision_id) if rev.parent_revision_id else None
    return True


def _locked_only_by_auto_relist(
    db: Session, conv_id: str, market: str, old_listing_id: str,
    source: ListingRevision, path: str, value: object,
) -> bool:
    has_log = db.query(MarketplaceRelistLog.id).filter(
        MarketplaceRelistLog.conversation_id == conv_id,
        MarketplaceRelistLog.marketplace == market,
        MarketplaceRelistLog.status == "completed",
        MarketplaceRelistLog.new_listing_id == old_listing_id,
        MarketplaceRelistLog.new_price == value,
    ).first() is not None
    if not has_log:
        return False
    seen: set[str] = set()
    rev: ListingRevision | None = source
    while rev is not None and rev.id not in seen:
        seen.add(rev.id)
        data = rev.listing_json if isinstance(rev.listing_json, dict) else {}
        if path not in locked_paths(data) or get_path(data, path) != value:
            return False
        parent = db.get(ListingRevision, rev.parent_revision_id) if rev.parent_revision_id else None
        parent_data = parent.listing_json if parent and isinstance(parent.listing_json, dict) else {}
        if parent is not None and path in locked_paths(parent_data) and get_path(parent_data, path) == value:
            rev = parent
            continue
        return rev.source in {"auto_relist", "auto_relist_refresh"}
    return False


def freeze(db: Session, candidate: RelistCandidate, attempt_id: str, rule_id: str) -> dict:
    from anteroom.services.native_marketplaces import ListRequest, photo_versions, preflight_snapshot

    conv_id, market = candidate.conversation_id, candidate.marketplace
    source = require_available(db, conv_id, candidate.source_revision_id)
    if (not candidate.title.strip() or not candidate.description.strip() or not candidate.refresh_id.strip()
            or not math.isfinite(candidate.price) or candidate.price <= 0):
        raise ListingProblem("The replacement needs a title, description, valid price and refresh ID.")
    listing = copy.deepcopy(source.listing_json)
    listing.update(title=candidate.title, description=candidate.description, price=candidate.price)
    if candidate.tags is not None:
        listing["tags"] = list(candidate.tags)
    locks = locked_paths(source.listing_json)
    changed = {field for field in ("title", "description", "tags", "price")
               if listing.get(field) != source.listing_json.get(field)}
    locked_changes = locks & changed
    price_locked = "price" in locked_changes and (
        not candidate.managed
        or general_price_locked_by_seller(db, conv_id, market, candidate.old_listing_id, source)
    )
    copy_locked = bool((locked_changes - {"price"}) and not candidate.replace_locked_copy)
    if price_locked or copy_locked:
        raise ListingProblem("The replacement would overwrite seller-locked fields.")
    pending_peers = (
        {
            peer for (peer,) in db.query(MarketplaceRefresh.marketplace).filter(
                MarketplaceRefresh.conversation_id == conv_id,
                MarketplaceRefresh.marketplace != market,
                MarketplaceRefresh.status.in_(("queued", "preparing", "staged")),
            )
        }
        if candidate.managed
        else set()
    )
    live_elsewhere = {
        other for (other,) in db.query(MarketplaceListing.marketplace).filter(
            MarketplaceListing.conversation_id == conv_id,
            MarketplaceListing.marketplace != market,
            MarketplaceListing.state.in_(LIVE_STATES),
        )
        if other in CANONICAL_PRICE and other not in pending_peers
    }
    protected = capture_locked(listing)
    reconcile_followed_fields(source.listing_json, listing)
    apply_price_policy(source.listing_json, listing)
    restore_locked(listing, protected)
    if "price" not in locks or (candidate.managed and not price_locked):
        write_locks(listing, locked_paths(listing) - {"price"})
    # A confirmed price drop pins the native price. Only release the pin
    # written by Auto-Relist, never an unrelated seller override.
    path = CANONICAL_PRICE[market]
    if candidate.managed and path in locks and _locked_only_by_auto_relist(
        db, conv_id, market, candidate.old_listing_id, source, path, get_path(listing, path),
    ):
        write_locks(listing, locked_paths(listing) - {path})
        sync_unlocked_prices(listing)
    held_prices: set[str] = set()
    for other in live_elsewhere:
        before = price_for(source.listing_json, other)
        if before is not None and price_for(listing, other) != before:
            set_path(listing, CANONICAL_PRICE[other], before)
            held_prices.add(CANONICAL_PRICE[other])
    if held_prices:
        write_locks(listing, locked_paths(listing) | held_prices)
    snapshot, photos = preflight_snapshot(db, conv_id, market, ListRequest(revision_id=source.id, confirm=True), listing)
    gaps = direct_preflight.gaps(snapshot, market, direct_preflight.Context(db=db))
    for gap in gaps:
        if gap.get("blocking") or gap.get("required"):
            raise ListingProblem(gap["message"])
    price = price_for(snapshot, market)
    if not photos or price is None or not math.isfinite(price) or price <= 0:
        raise ListingProblem("The replacement needs photos and a valid marketplace price.")
    rule = db.get(MarketplaceRelistRule, rule_id)
    if not rule or not rule.enabled or rule.marketplace != market:
        raise ListingProblem("The marketplace rule changed.")
    if candidate.managed:
        from anteroom.services.listing_refresh import viable

        if not viable(rule, price, price):
            raise ListingProblem("The final marketplace price is too close to the floor.", "comps_below_threshold")
    check_price(rule, price)
    return {
        "attempt_id": attempt_id, "refresh_id": candidate.refresh_id, "rule_id": rule_id, "managed": candidate.managed,
        "source_hash": digest(source.listing_json), "listing": listing,
        "snapshot_hash": digest(snapshot), "photos": digest(photo_versions(photos)), "price": price,
    }


def load(db: Session, attempt_id: str, conv_id: str, market: str, source_id: str,
         rule_id: str, *, publishing: bool) -> MarketplaceRelistLog:
    from anteroom.services.auto_relist import delete_receipt

    row = db.get(MarketplaceRelistLog, attempt_id, with_for_update=True, populate_existing=True)
    if (not row or row.status != "relist_pending" or row.native_job_id or row.conversation_id != conv_id
            or row.marketplace != market or row.original_revision_id != source_id or not row.candidate
            or row.candidate["attempt_id"] != row.id or row.candidate["rule_id"] != rule_id):
        raise ListingProblem("The replacement attempt is no longer eligible.")
    rule = db.get(MarketplaceRelistRule, rule_id)
    if not rule or not rule.enabled or rule.marketplace != market:
        raise ListingProblem("The marketplace rule changed.")
    check_price(rule, row.candidate["price"])
    from anteroom.services import clock, listing_refresh

    if not listing_refresh.validate(db, row.candidate, rule, conv_id, source_id, row.old_listing_id or "",
                                    clock.naive_utc_now()):
        raise ListingProblem("The staged refresh is no longer authorized or fresh.")
    if publishing:
        receipt = delete_receipt(db, row)
        if not receipt or receipt.get("state") != "deleted" or receipt.get("candidate_id") != row.id:
            raise ListingProblem("The replacement has no matching confirmed delete.")
    else:
        from anteroom.services.marketplace_delist import listings

        live = listings(db, conv_id).get(market) or {}
        if live.get("listing_id") != row.old_listing_id or live.get("state") not in {"live", "failed"}:
            raise ListingProblem("The original marketplace listing changed before deletion.")
    source = require_available(db, conv_id, source_id)
    if digest(source.listing_json) != row.candidate["source_hash"]:
        raise ListingProblem("The source listing changed during replacement.")
    return row


def materialize(db: Session, row: MarketplaceRelistLog) -> str:
    """Record exactly what was sent. Never replace an edit made during a remote write."""
    assert row.candidate and row.original_revision_id
    conv_id, source = row.conversation_id, row.original_revision_id
    body = copy.deepcopy(row.candidate["listing"])
    current = db.get(Listing, conv_id, with_for_update=True, populate_existing=True)
    original = db.get(ListingRevision, source)
    if (current and current.current_revision_id == source and original
            and digest(original.listing_json) == row.candidate["source_hash"]):
        revision = listing_persistence.save_revision(
            db, conv_id, body, source="auto_relist_refresh", parent_revision_id=source,
            expected_revision_id=source, commit=False, verbatim=True,
        )
    else:
        revision = ListingRepo(db).insert_revision(
            conv_id, body, "auto_relist_refresh", source, normalized_hash=normalized_listing_hash(body),
        )
    row.price_revision_id = revision.id
    return revision.id
