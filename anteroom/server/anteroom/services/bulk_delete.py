"""Seller-reviewed delete of selected items from Anteroom. Nothing is delisted.

Deleting here removes the item, its photos and its history from Anteroom only.
An item still live on a marketplace is refused: deleting it would leave that
listing up with nothing in Anteroom to delist it from, so the seller delists it
or marks it not listed first. The seller reviews the items and confirms once;
each item must still match its review when it is deleted.
"""
from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.background_task import BackgroundTask
from anteroom.models.bundle import BundleComponent
from anteroom.models.conversation import Conversation
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.models.listing import Listing
from anteroom.models.marketplace_listing import LIVE_STATES, UNSETTLED_STATES
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ListingRepo
from anteroom.services.api_job_lock import start_gate
from anteroom.services.background_tasks import ACTIVE as ACTIVE_TASK_STATUSES
from anteroom.services.vendoo_import import parse_notes

MAX_ITEMS = 300


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_ids: list[str] = Field(min_length=1, max_length=MAX_ITEMS)


class ReviewedRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    conversation_id: str
    review_token: str = Field(pattern=r"^[a-f0-9]{64}$")


class DeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    rows: list[ReviewedRow] = Field(min_length=1, max_length=MAX_ITEMS)
    confirm: bool = False


def _name(marketplace: str) -> str:
    from anteroom.services.bulk_marketplace import NAMES

    return NAMES.get(marketplace, marketplace)


def _review_row_from_data(
    db: Session,
    conv_id: str,
    conv: Conversation | None,
    *,
    has_active_task: bool,
    has_active_job: bool,
    bundle_block: str | None,
    paid_sales: list[str],
    records: dict,
    known: dict | None,
    current_revision_id: str | None,
    hosted: bool = False,
) -> dict:
    from anteroom.services import item_status
    from anteroom.services.marketplace_delist import listing_id, listings, reported_sales

    row = {"conversation_id": conv_id, "title": None, "skip_reason": None, "warning": None, "review_token": None}
    if conv is None:
        row["skip_reason"] = "This item is no longer in Anteroom."
        return row
    row["title"] = conv.title or "Untitled item"
    if has_active_task:
        row["skip_reason"] = "Wait for the draft task to finish, or stop it first."
        return row
    if has_active_job:
        row["skip_reason"] = "A job is running on this item. Wait for it to finish."
        return row
    if bundle_block:
        row["skip_reason"] = bundle_block
        return row
    notes = parse_notes(conv.notes)
    if conv.status == "sold" or paid_sales or reported_sales(notes):
        row["skip_reason"] = "This item has recorded sales and cannot be deleted so your sales records stay intact."
        return row
    unsettled = [name for name, record in records.items() if record.get("state") in UNSETTLED_STATES]
    if unsettled:
        row["skip_reason"] = f"Check the last {', '.join(map(_name, unsettled))} action first; Anteroom has not confirmed it."
        return row
    known_map = known if known is not None else listings(db, conv_id, conv=conv, native=records)
    live = [name for name, entry in known_map.items()
            if entry.get("listing_id") and entry.get("state") != "deleted" and not entry.get("sold_here")]
    raw_marks = notes.get("marketplaceMarks")
    marks = raw_marks if isinstance(raw_marks, dict) else {}
    raw_delists = notes.get("marketplaceDelists")
    delists = raw_delists if isinstance(raw_delists, dict) else {}
    for name, record in records.items():
        if name in live or record.get("state") not in LIVE_STATES:
            continue
        record_listing_id = record.get("listing_id") or listing_id(name, record.get("listing_url"))
        raw_mark = marks.get(name)
        mark = raw_mark if isinstance(raw_mark, dict) else {}
        raw_delist = delists.get(name)
        delist_rec = raw_delist if isinstance(raw_delist, dict) else {}
        if record_listing_id and (
            (mark.get("state") == "not_listed" and mark.get("listing_id") == record_listing_id)
            or (delist_rec.get("state") == "deleted" and delist_rec.get("listing_id") == record_listing_id)
        ):
            continue
        live.append(name)
    if live:
        row["skip_reason"] = (f"Still listed on {', '.join(map(_name, live))}. Delist it or mark it not listed first; "
                              "deleting it here would not take the listing down.")
        return row
    warnings: list[str] = []
    if conv.status == "active":
        if hosted:
            derived = item_status.status_for(db, conv_id, notes)
            if not (derived.own and derived.status == "draft"):
                row["skip_reason"] = (
                    "This item is marked as listed. Delist it or mark it not listed first; "
                    "deleting it here would not take the listing down."
                )
                return row
        else:
            warnings.append("This item is marked as listed from an earlier import. Deleting it here does not delist it on the marketplace.")
    draft_markets = [
        name for name, record in records.items()
        if record.get("state") == "draft" or record.get("draft_url")
    ]
    if draft_markets:
        warnings.append(
            "Deleting this item removes it from Anteroom only and does not delete anything on a marketplace. "
            f"A private draft may still exist on {', '.join(map(_name, draft_markets))}."
        )
    if warnings:
        row["warning"] = " ".join(warnings)
    basis = [conv.id, conv.title, conv.notes, conv.status, str(conv.updated_at),
             current_revision_id, sorted(records.items()), sorted(known_map.items()), paid_sales]
    row["review_token"] = hashlib.sha256(json.dumps(basis, sort_keys=True, default=str).encode()).hexdigest()
    return row


def review_row(db: Session, conv_id: str, *, hosted: bool = False) -> dict:
    """Whether this item can be deleted from Anteroom, with a token for it as it is now."""
    from anteroom.services import bundles

    conv = db.get(Conversation, conv_id, populate_existing=True)
    if conv is None:
        return {"conversation_id": conv_id, "title": None, "skip_reason": "This item is no longer in Anteroom.",
                "warning": None, "review_token": None}
    has_active_task = bool(db.query(BackgroundTask.id).filter(
        BackgroundTask.conversation_id == conv_id,
        BackgroundTask.status.in_(ACTIVE_TASK_STATUSES),
    ).first())
    if has_active_task:
        return {"conversation_id": conv_id, "title": conv.title or "Untitled item",
                "skip_reason": "Wait for the draft task to finish, or stop it first.",
                "warning": None, "review_token": None}
    has_active_job = bool(db.query(Job.id).filter(
        Job.conversation_id == conv_id, Job.status.in_(ACTIVE_JOB_STATUSES),
    ).first())
    if has_active_job:
        return {"conversation_id": conv_id, "title": conv.title or "Untitled item",
                "skip_reason": "A job is running on this item. Wait for it to finish.",
                "warning": None, "review_token": None}
    bundle_block = bundles.bundle_delete_block(db, conv_id)
    if bundle_block:
        return {"conversation_id": conv_id, "title": conv.title or "Untitled item",
                "skip_reason": bundle_block, "warning": None, "review_token": None}
    paid_sales = [
        sale_id
        for (sale_id,) in db.query(MarketplaceSale.id).filter(
            MarketplaceSale.conversation_id == conv_id,
            MarketplaceSale.order_status.in_(PAID_STATUSES),
        ).order_by(MarketplaceSale.id.asc()).all()
    ]
    records = MarketplaceListingRepo(db).for_conversation(conv_id)
    listing = ListingRepo(db).get_current(conv_id)
    return _review_row_from_data(
        db, conv_id, conv,
        has_active_task=False, has_active_job=False, bundle_block=None,
        paid_sales=paid_sales, records=records, known=None,
        current_revision_id=listing.current_revision_id if listing else None,
        hosted=hosted,
    )


def preview(db: Session, body: PreviewRequest, *, hosted: bool = False) -> dict:
    """Review only. Nothing is deleted. Batch-preloads per-item state in constant queries."""
    from anteroom.services import bundles, marketplace_delist

    unique_ids = list(dict.fromkeys(body.conversation_ids))
    if not unique_ids:
        return {"rows": []}

    convs = {
        conv.id: conv
        for conv in db.query(Conversation).filter(Conversation.id.in_(unique_ids)).populate_existing().all()
    }
    present_ids = list(convs)
    if not present_ids:
        return {
            "rows": [
                {"conversation_id": cid, "title": None, "skip_reason": "This item is no longer in Anteroom.",
                 "warning": None, "review_token": None}
                for cid in unique_ids
            ]
        }

    active_tasks = {
        row[0] for row in db.execute(
            select(BackgroundTask.conversation_id)
            .where(BackgroundTask.conversation_id.in_(present_ids), BackgroundTask.status.in_(ACTIVE_TASK_STATUSES))
            .distinct()
        )
    }
    active_jobs = {
        row[0] for row in db.execute(
            select(Job.conversation_id)
            .where(Job.conversation_id.in_(present_ids), Job.status.in_(ACTIVE_JOB_STATUSES))
            .distinct()
        )
    }
    comp_ids = {
        row[0] for row in db.execute(
            select(BundleComponent.component_conversation_id)
            .where(BundleComponent.component_conversation_id.in_(present_ids))
            .distinct()
        )
    }
    bundle_ids = {
        row[0] for row in db.execute(
            select(BundleComponent.bundle_conversation_id)
            .where(BundleComponent.bundle_conversation_id.in_(present_ids))
            .distinct()
        )
    }
    bundle_blocks: dict[str, str] = {
        cid: "This item is part of a bundle. Unbundle it before deleting it."
        for cid in comp_ids
    }
    for bid in bundle_ids:
        if bid not in bundle_blocks:
            if blk := bundles.bundle_delete_block(db, bid):
                bundle_blocks[bid] = blk

    paid_sales_by_conv: dict[str, list[str]] = {}
    for conv_id, sale_id in db.execute(
        select(MarketplaceSale.conversation_id, MarketplaceSale.id)
        .where(MarketplaceSale.conversation_id.in_(present_ids), MarketplaceSale.order_status.in_(PAID_STATUSES))
        .order_by(MarketplaceSale.id.asc())
    ):
        if conv_id is not None:
            paid_sales_by_conv.setdefault(conv_id, []).append(sale_id)

    records_by_conv = MarketplaceListingRepo(db).for_conversations(present_ids)
    # Only run listings_for on items that aren't already skipped before the live-listing check.
    need_known_convs = [
        convs[cid] for cid in present_ids
        if cid not in active_tasks
        and cid not in active_jobs
        and cid not in bundle_blocks
        and convs[cid].status != "sold"
        and not paid_sales_by_conv.get(cid)
        and not any(r.get("state") in UNSETTLED_STATES for r in records_by_conv.get(cid, {}).values())
    ]
    known_by_conv = (
        marketplace_delist.listings_for(db, need_known_convs, native=records_by_conv)
        if need_known_convs
        else {}
    )
    revisions_by_conv = {
        conv_id: rev_id
        for conv_id, rev_id in db.execute(
            select(Listing.conversation_id, Listing.current_revision_id)
            .where(Listing.conversation_id.in_(present_ids))
        )
    }

    rows = [
        _review_row_from_data(
            db, cid, convs.get(cid),
            has_active_task=cid in active_tasks,
            has_active_job=cid in active_jobs,
            bundle_block=bundle_blocks.get(cid),
            paid_sales=paid_sales_by_conv.get(cid, []),
            records=records_by_conv.get(cid, {}),
            known=known_by_conv.get(cid, {}),
            current_revision_id=revisions_by_conv.get(cid),
            hosted=hosted,
        )
        for cid in unique_ids
    ]
    return {"rows": rows}


def delete(db: Session, body: DeleteRequest) -> dict:
    """Delete each reviewed item that still matches its review. Never contacts a marketplace."""
    from fastapi import HTTPException

    from anteroom.services.listing_delete import ListingBusy, delete_listing

    if body.confirm is not True:
        raise HTTPException(400, "Review and confirm the items to delete first.")
    deleted, skipped, seen = [], [], set()
    for reviewed in body.rows:
        conv_id = reviewed.conversation_id
        if conv_id in seen:
            continue
        seen.add(conv_id)
        try:
            with start_gate():
                db.expire_all()
                current = review_row(db, conv_id)
                if current["skip_reason"]:
                    raise ValueError(current["skip_reason"])
                if current["review_token"] != reviewed.review_token:
                    raise ValueError("This item changed since the review. Review again.")
                delete_listing(db, conv_id)
            deleted.append(conv_id)
        except (ValueError, ListingBusy, LookupError) as exc:
            db.rollback()
            skipped.append({"conversation_id": conv_id, "reason": str(exc)})
    return {"deleted": deleted, "skipped": skipped}
