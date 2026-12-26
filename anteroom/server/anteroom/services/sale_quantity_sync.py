"""Opt-in multi-quantity auto-adjustment after a sale and 60-day sale detection tracker.

Safety invariants preserved:
- Auto-adjust quantity is OFF by default (`sale_auto_adjust_quantity`).
- Cancelled, refunded, and cancellation-pending orders are never acted upon.
- Multi-quantity items with remaining stock are NEVER delisted; their remaining
  quantity is synced across live marketplaces, and on Mercari (which caps
  listing quantity at 1) a fresh single-quantity listing is relisted when
  stock remains after a Mercari sale and the tracked listing ID is swapped
  atomically.
- No DB session is ever held open across marketplace/extension network awaits.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale, SaleSyncEvent
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.services import auto_relist, listing_persistence
from anteroom.services.marketplace_delist import MARKETPLACES, DelistError, delist, listings, listings_for
from anteroom.services.marketplace_identity import listing_id as extract_listing_id
from anteroom.services.vendoo_import import parse_notes

log = logging.getLogger("anteroom.sale_quantity_sync")

TRACKER_WINDOW = timedelta(days=60)
MERCARI_MAX_QUANTITY = 1
FIRST_RETRY = timedelta(minutes=5)
MAX_RETRY = timedelta(hours=1)
NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}


class SaleSyncError(ValueError):
    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).isoformat()
    return value.isoformat() + "Z"


def _retry_delay(attempts: int) -> timedelta:
    return min(FIRST_RETRY * 2 ** min(max(attempts - 1, 0), 10), MAX_RETRY)


def resolve_sku(db: Session, conv: Conversation | None) -> str | None:
    """Resolve the item SKU from the current listing revision or saved notes."""
    if conv is None:
        return None
    return resolve_skus(db, [conv])[conv.id]


def resolve_skus(db: Session, convs: list[Conversation]) -> dict[str, str | None]:
    """``resolve_sku`` for many items, in one query.

    It reads each current revision's small stored fields, never the whole
    marketplace form: one form per item held the seller's connection (#2104).
    """
    fields = {conv_id: current for conv_id, current in db.execute(
        select(Listing.conversation_id, ListingRevision.inventory_fields)
        .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
        .where(Listing.conversation_id.in_({conv.id for conv in convs})))} if convs else {}
    skus: dict[str, str | None] = {}
    for conv in convs:
        skus[conv.id] = None
        current = fields.get(conv.id)
        if isinstance(current, dict):
            raw_sku = current.get("sku")
            if isinstance(raw_sku, str) and raw_sku.strip():
                skus[conv.id] = raw_sku.strip()
                continue
        notes = parse_notes(conv.notes)
        for key in ("sku", "vendooSku"):
            val = notes.get(key)
            if isinstance(val, str) and val.strip():
                skus[conv.id] = val.strip()
                break
    return skus


def _current_revision_and_qty(db: Session, conv_id: str) -> tuple[str | None, int | None, dict[str, Any]]:
    listing = db.query(Listing).filter_by(conversation_id=conv_id).first()
    if not listing or not listing.current_revision_id:
        return None, None, {}
    rev = db.get(ListingRevision, listing.current_revision_id)
    if not rev or not isinstance(rev.listing_json, dict):
        return None, None, {}
    raw_qty = rev.listing_json.get("quantity")
    qty = raw_qty if type(raw_qty) is int else None
    return rev.id, qty, dict(rev.listing_json)


def _event_key(db: Session, sale_id: str, target_marketplace: str, action: str) -> dict[str, str]:
    return {"user_id": getattr(db, "user_id", LOCAL_USER_ID), "sale_id": sale_id,
            "target_marketplace": target_marketplace, "action": action}


def _check_tracker_write_lease(db: Session) -> None:
    # Core writes bypass the seller session's before_flush hook.
    if (lease := db.info.get("background_lease")) is not None:
        from anteroom.services.background_tasks import check_write_lease

        check_write_lease(db, *lease)


def _insert_sync_event(db: Session, key: dict[str, str], **values: Any) -> SaleSyncEvent | None:
    _check_tracker_write_lease(db)
    insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(SaleSyncEvent).values(**key, **values).on_conflict_do_nothing(index_elements=list(key))
    return db.scalars(statement.returning(SaleSyncEvent)).one_or_none()


def record_sync_event(
    db: Session,
    *,
    sale_id: str,
    conversation_id: str | None,
    sku: str | None,
    sold_marketplace: str,
    target_marketplace: str,
    action: str,
    status: str,
    target_listing_id: str | None = None,
    new_listing_id: str | None = None,
    previous_quantity: int | None = None,
    new_quantity: int | None = None,
    native_job_id: str | None = None,
    error: str | None = None,
    next_retry_at: datetime | None = None,
    increment_attempts: bool = True,
    commit: bool = True,
) -> SaleSyncEvent:
    """Insert or update the per-marketplace sync outcome for a detected sale."""
    moment = _now()
    key = _event_key(db, sale_id, target_marketplace, action)
    lookup = db.query(SaleSyncEvent).filter_by(**key).with_for_update()
    row = lookup.one_or_none()
    if row is None:
        row = _insert_sync_event(
            db, key,
            conversation_id=conversation_id,
            sku=sku,
            sold_marketplace=sold_marketplace,
            target_listing_id=target_listing_id,
            new_listing_id=new_listing_id,
            previous_quantity=previous_quantity,
            new_quantity=new_quantity,
            status=status,
            native_job_id=native_job_id,
            attempts=1 if increment_attempts else 0,
            error=error,
            next_retry_at=next_retry_at,
            created_at=moment,
            updated_at=moment,
        )
        if row is not None:
            if commit:
                db.commit()
            return row
        row = lookup.one()
    if conversation_id is not None:
        row.conversation_id = conversation_id
    if sku is not None:
        row.sku = sku
    if target_listing_id is not None:
        row.target_listing_id = target_listing_id
    if new_listing_id is not None:
        row.new_listing_id = new_listing_id
    if previous_quantity is not None:
        row.previous_quantity = previous_quantity
    if new_quantity is not None:
        row.new_quantity = new_quantity
    if native_job_id is not None:
        row.native_job_id = native_job_id
    row.status = status
    if increment_attempts:
        row.attempts = int(row.attempts or 0) + 1
    row.error = error
    row.next_retry_at = next_retry_at
    row.updated_at = _now()
    if commit:
        db.commit()
    return row


def _set_event_native_job_id(db: Session, event_id: str, native_job_id: str) -> None:
    row = db.get(SaleSyncEvent, event_id)
    if row is None:
        return
    row.native_job_id = native_job_id
    row.updated_at = _now()
    db.commit()


def _reconcile_pending_sync_event(db: Session, row: SaleSyncEvent) -> SaleSyncEvent:
    """Reconcile an in-flight or previously interrupted sync write before allowing another dispatch."""
    if row.status != "pending" or row.action not in ("mercari_relist", "adjust_quantity"):
        return row
    from anteroom.models.job import Job

    job = db.get(Job, row.native_job_id) if row.native_job_id else None
    ml_repo = MarketplaceListingRepo(db)
    if row.conversation_id:
        ml = (
            (ml_repo.row(row.conversation_id, row.target_marketplace, job_id=row.native_job_id) if row.native_job_id else None)
            or ml_repo.row(row.conversation_id, row.target_marketplace)
        )
    else:
        ml = None
    in_flight = job is not None and job.status in ("queued", "dispatched", "running", "in_progress")
    if in_flight:
        return row

    if row.action == "mercari_relist":
        if row.native_job_id:
            if (
                ml is not None
                and ml.job_id == row.native_job_id
                and ml.state in LIVE_STATES
                and ml.listing_id
                and ml.listing_id != row.target_listing_id
            ):
                if row.conversation_id:
                    auto_relist.swap_tracked_listing_id(
                        db,
                        row.conversation_id,
                        "mercari",
                        old_listing_id=row.target_listing_id,
                        new_listing_id=str(ml.listing_id),
                        new_listing_url=ml.listing_url,
                        now=_now(),
                        connection_id=ml.connection_id,
                        job_id=row.native_job_id,
                    )
                row.status = "succeeded"
                row.new_listing_id = str(ml.listing_id)
                row.error = None
                row.next_retry_at = None
                row.updated_at = _now()
                db.commit()
                return row
            if job is not None and job.status in ("failed", "cancelled", "canceled", "completed"):
                row.status = "failed"
                row.error = row.error or f"Previous Mercari relist job ended with status {job.status}."
                row.next_retry_at = _now() + _retry_delay(int(row.attempts or 1))
                row.updated_at = _now()
                db.commit()
                return row
            return row

        # No native_job_id recorded: only promote if a newer live listing ID appeared.
        if (
            ml is not None
            and ml.state in LIVE_STATES
            and ml.listing_id
            and ml.listing_id != row.target_listing_id
            and ml.updated_at is not None
            and row.created_at is not None
            and ml.updated_at >= row.created_at
        ):
            if row.conversation_id:
                auto_relist.swap_tracked_listing_id(
                    db,
                    row.conversation_id,
                    "mercari",
                    old_listing_id=row.target_listing_id,
                    new_listing_id=str(ml.listing_id),
                    new_listing_url=ml.listing_url,
                    now=_now(),
                )
            row.status = "succeeded"
            row.new_listing_id = str(ml.listing_id)
            row.error = None
            row.next_retry_at = None
            row.updated_at = _now()
            db.commit()
            return row
        return row

    # adjust_quantity
    if row.native_job_id and job is not None:
        if job.status == "completed" and (ml is None or (ml.job_id == row.native_job_id and ml.state in LIVE_STATES)):
            row.status = "succeeded"
            row.error = None
            row.next_retry_at = None
            row.updated_at = _now()
            db.commit()
            return row
        if job.status in ("failed", "cancelled", "canceled"):
            row.status = "failed"
            row.error = row.error or f"Previous quantity sync job ended with status {job.status}."
            row.next_retry_at = _now() + _retry_delay(int(row.attempts or 1))
            row.updated_at = _now()
            db.commit()
            return row
    return row


def _save_quantity_revision(db: Session, conv_id: str, new_quantity: int, *, commit: bool) -> tuple[str | None, int | None]:
    rev_id, prev_qty, payload = _current_revision_and_qty(db, conv_id)
    if rev_id is None:
        return None, prev_qty
    if prev_qty == new_quantity:
        return rev_id, prev_qty
    payload["quantity"] = int(new_quantity)
    saved = listing_persistence.save_revision(
        db,
        conv_id,
        payload,
        source="sale_quantity_sync",
        parent_revision_id=rev_id,
        expected_revision_id=rev_id,
        commit=commit,
    )
    return saved.id, prev_qty


def _auto_adjust_active(*, fresh: bool = True) -> bool:
    """Auto-adjust quantity is a sub-option under Delist after a sale and requires both toggles on."""
    from anteroom.services.user_settings import auto_adjust_quantity_enabled, autodelist_enabled

    return autodelist_enabled(fresh=fresh) and auto_adjust_quantity_enabled(fresh=fresh)


def _load_adjustment_plan(db: Session, sale_id: str, remaining: int) -> dict[str, Any] | None:
    if not _auto_adjust_active(fresh=True):
        return None
    sale = db.get(MarketplaceSale, sale_id)
    if sale is None:
        return None
    if sale.order_status not in PAID_STATUSES:
        return None
    if not sale.conversation_id:
        return None
    conv = db.get(Conversation, sale.conversation_id)
    if conv is None:
        return None
    sku = resolve_sku(db, conv)
    known = listings(db, conv.id, conv=conv)
    revision_id, prev_qty = _save_quantity_revision(db, conv.id, remaining, commit=True)
    targets: list[dict[str, Any]] = []
    for market in MARKETPLACES:
        entry = known.get(market) or {}
        if market == sale.marketplace:
            # Mercari caps quantity at 1; when a multi-qty item sells on Mercari and stock remains,
            # automatically relist a fresh single-quantity Mercari listing.
            if market == "mercari" and remaining > 0:
                targets.append({
                    "marketplace": "mercari",
                    "action": "mercari_relist",
                    "listing_id": entry.get("listing_id") or sale.listing_id,
                    "target_quantity": MERCARI_MAX_QUANTITY,
                })
            continue
        if entry.get("state") != "live" or not entry.get("listing_id") or entry.get("sold_here"):
            continue
        if market == "mercari":
            targets.append({
                "marketplace": "mercari",
                "action": "adjust_quantity",
                "listing_id": entry.get("listing_id"),
                "target_quantity": MERCARI_MAX_QUANTITY,
                "skip_reason": "Mercari already lists 1 unit (platform maximum).",
            })
        else:
            targets.append({
                "marketplace": market,
                "action": "adjust_quantity",
                "listing_id": entry.get("listing_id"),
                "target_quantity": remaining,
            })
    return {
        "sale_id": sale.id,
        "conversation_id": conv.id,
        "sold_marketplace": sale.marketplace,
        "sku": sku,
        "revision_id": revision_id,
        "previous_quantity": prev_qty,
        "remaining": remaining,
        "targets": targets,
    }


def _session_factory(provided=None):
    if provided is not None:
        return provided
    from anteroom.services.service_context import current

    context = current()
    if context is not None:
        return context.session_factory
    from anteroom.database import SessionLocal

    return SessionLocal


def _format_adjust_sentence(updated: list[str], relisted: list[str], failed: dict[str, str]) -> str:
    parts: list[str] = []
    if updated:
        names = ", ".join(NAMES.get(m, m) for m in updated)
        parts.append(f"Updated remaining quantity on {names}.")
    if relisted:
        names = ", ".join(NAMES.get(m, m) for m in relisted)
        parts.append(f"Relisted a fresh single-quantity listing on {names}.")
    if failed:
        names = ", ".join(NAMES.get(m, m) for m in failed)
        parts.append(f"Could not update quantity on {names}; retry from the 60-day sale tracker.")
    if not parts:
        return "Stock remains; no other live listings needed a quantity update."
    return " ".join(parts)


async def _quantity_opted_out() -> bool:
    return not await asyncio.to_thread(_auto_adjust_active, fresh=True)


def _quantity_skipped() -> dict[str, Any]:
    return {"ok": False, "skipped": True, "error": "Auto-adjust quantity was turned off."}


async def _default_updater(
    conv_id: str,
    marketplace: str,
    listing_id: str | None,
    new_qty: int,
    sale_id: str,
    *,
    session_factory=None,
    require_setting: bool = True,
) -> dict[str, Any]:
    """Send only stock, pinned to the live offer verified for this paid sale."""
    from anteroom.services.automation_actions import _turn
    from anteroom.services.ebay_client import EbayClient, segment
    from anteroom.services.sale_inventory import stock_after_sale

    if marketplace != "ebay":
        return {
            "ok": False,
            "unsupported": True,
            "error": f"No quantity-only update is available for {NAMES.get(marketplace, marketplace)}. Adjust stock on the marketplace.",
        }

    def binding() -> tuple[str | None, str | None]:
        if require_setting and not _auto_adjust_active(fresh=True):
            return None, "disabled"
        with _session_factory(session_factory)() as db:
            sale = db.get(MarketplaceSale, sale_id)
            if (not sale or sale.conversation_id != conv_id or sale.marketplace == marketplace
                    or sale.order_status not in PAID_STATUSES or not listing_id or new_qty <= 0):
                return None, "ineligible"
            stock = stock_after_sale(db, conv_id, sale.marketplace, sale.listing_id)
            if stock.get("remaining") != new_qty:
                return None, "ineligible"
            row = MarketplaceListingRepo(db).row(conv_id, marketplace)
            if (row and row.state in LIVE_STATES and not row.ebay_variant_offers and not row.ebay_group_key
                    and (row.ebay_listing_id or row.listing_id) == listing_id):
                return row.ebay_offer_id, None
            return None, "ineligible"

    try:
        async with _turn(marketplace):
            if require_setting and await _quantity_opted_out():
                return _quantity_skipped()
            offer_id, reason = await asyncio.to_thread(binding)
            if reason == "disabled":
                return _quantity_skipped()
            if not offer_id:
                return {"ok": False, "error": "The paid sale, remaining stock, or live eBay offer could not be verified."}
            client = await EbayClient.connect()
            offer = await client.request("GET", f"/sell/inventory/v1/offer/{segment(offer_id)}")
            rechecked_offer_id, rechecked_reason = await asyncio.to_thread(binding)
            if rechecked_reason == "disabled":
                return _quantity_skipped()
            if (offer.get("status") != "PUBLISHED" or not offer.get("sku")
                    or str((offer.get("listing") or {}).get("listingId")) != listing_id
                    or rechecked_offer_id != offer_id):
                return {"ok": False, "error": "The live offer or sale changed before the quantity update."}
            if require_setting and await _quantity_opted_out():
                return _quantity_skipped()
            reply = await client.request("POST", "/sell/inventory/v1/bulk_update_price_quantity", body={"requests": [{
                "sku": offer["sku"], "offers": [{"offerId": offer_id, "availableQuantity": new_qty}],
            }]})
            rows = reply.get("responses") or []
            if (len(rows) == 1 and str(rows[0].get("offerId")) == offer_id
                    and rows[0].get("statusCode") == 200 and not rows[0].get("errors")):
                return {"ok": True}
            return {"ok": False, "error": "eBay did not confirm the quantity update for this offer."}
    except Exception as exc:  # noqa: BLE001 - report provider failures in the sale tracker
        return {"ok": False, "error": str(exc)}


async def _default_mercari_relister(
    conv_id: str,
    revision_id: str,
    *,
    sale_id: str,
    event_id: str | None = None,
    session_factory=None,
    require_setting: bool = True,
) -> dict[str, Any]:
    from anteroom.services.automation_actions import _turn, wait_for_native_result
    from anteroom.services.native_marketplaces import ListRequest, list_now

    factory = _session_factory(session_factory)

    def check_eligibility() -> str | None:
        from anteroom.services.sale_inventory import stock_after_sale

        if require_setting and not _auto_adjust_active(fresh=True):
            return "disabled"
        with factory() as db:
            sale = db.get(MarketplaceSale, sale_id)
            if (not sale or sale.marketplace != "mercari" or sale.conversation_id != conv_id
                    or sale.order_status not in PAID_STATUSES):
                return "ineligible"
            stock = stock_after_sale(db, conv_id, "mercari", sale.listing_id)
            if not (stock["status"] == "remaining" and (stock["remaining"] or 0) > 0):
                return "ineligible"
            return None

    try:
        async with _turn("mercari"):
            blocked = await asyncio.to_thread(check_eligibility)
            if blocked == "disabled":
                return {"ok": False, "skipped": True, "error": "Skipped because auto-adjust quantity is turned off."}
            if blocked is not None:
                return {"ok": False, "error": "The Mercari sale or remaining stock could not be verified."}
            if require_setting and await _quantity_opted_out():
                return _quantity_skipped()
            res = await list_now(
                conv_id, "mercari", ListRequest(revision_id=revision_id, confirm=True),
                count_for_plan=False, automation=True,
            )
            dispatched_job_id = res.get("job_id")
            if event_id and dispatched_job_id:
                def _save_job(eid=event_id, jid=str(dispatched_job_id)):
                    with factory() as db:
                        _set_event_native_job_id(db, eid, jid)

                await asyncio.to_thread(_save_job)
            res = await wait_for_native_result(conv_id, "mercari", res, session_factory=session_factory)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    ok = res.get("state") in LIVE_STATES and not res.get("error")
    new_id_val = res.get("listing_id") or extract_listing_id("mercari", res.get("listing_url"))
    return {
        "ok": ok and bool(new_id_val),
        "listing_id": new_id_val,
        "listing_url": res.get("listing_url"),
        "error": res.get("error"),
        "timed_out": bool(res.get("timed_out")),
        "native_job_id": res.get("job_id"),
    }


async def adjust_quantities_for_sale(
    sale_id: str,
    remaining: int,
    *,
    session_factory=None,
    updater=None,
    relister=None,
) -> dict[str, Any]:
    """Decrement remaining quantity on other live marketplaces (and relist Mercari if needed).

    Never runs for sold-out items (``remaining <= 0``) or cancelled/refunded orders.
    """
    if remaining <= 0:
        return {"sale_id": sale_id, "remaining": remaining, "events": [], "note": ""}
    factory = _session_factory(session_factory)

    def _load():
        with factory() as db:
            return _load_adjustment_plan(db, sale_id, remaining)

    plan = await asyncio.to_thread(_load)
    if not plan:
        return {"sale_id": sale_id, "remaining": remaining, "events": [], "note": ""}

    conv_id = plan["conversation_id"]
    revision_id = plan["revision_id"]
    prev_qty = plan["previous_quantity"]
    sold_market = plan["sold_marketplace"]
    sku = plan["sku"]

    updated_markets: list[str] = []
    relisted_markets: list[str] = []
    failed_markets: dict[str, str] = {}
    recorded: list[dict[str, Any]] = []

    def _dispatch_block_reason() -> tuple[str | None, str]:
        if not _auto_adjust_active(fresh=True):
            return "Skipped because auto-adjust quantity was turned off.", "paid"
        with factory() as db:
            sale = db.get(MarketplaceSale, sale_id)
            if not sale or sale.conversation_id != conv_id:
                return "Skipped because the underlying sale is no longer linked to this listing.", "cancelled"
            if sale.order_status not in PAID_STATUSES:
                return "Skipped because the order was cancelled, refunded, or placed under cancellation review.", sale.order_status
            return None, sale.order_status

    def _record_skip_batch(targets_to_skip: list[dict[str, Any]], reason: str, order_status: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with factory() as db:
            for item in targets_to_skip:
                row = record_sync_event(
                    db,
                    sale_id=sale_id,
                    conversation_id=conv_id,
                    sku=sku,
                    sold_marketplace=sold_market,
                    target_marketplace=item["marketplace"],
                    action=item["action"],
                    target_listing_id=item.get("listing_id"),
                    previous_quantity=prev_qty,
                    new_quantity=item["target_quantity"],
                    status="skipped",
                    error=reason,
                    next_retry_at=None,
                    increment_attempts=False,
                )
                out.append(_event_out(row, order_status=order_status))
        return out

    targets = plan["targets"]
    for idx, target in enumerate(targets):
        market = target["marketplace"]
        action = target["action"]
        listing_id = target.get("listing_id")
        target_qty = target["target_quantity"]

        if target.get("skip_reason"):
            recorded.extend(await asyncio.to_thread(_record_skip_batch, [target], target["skip_reason"], "paid"))
            continue

        block_reason, current_order_status = await asyncio.to_thread(_dispatch_block_reason)
        if block_reason is not None:
            recorded.extend(await asyncio.to_thread(_record_skip_batch, targets[idx:], block_reason, current_order_status))
            break

        if not revision_id:
            err = "Listing has no saved revision to sync quantity."
            failed_markets[market] = err

            def _rec_no_rev(m=market, a=action, lid=listing_id, tq=target_qty, e=err):
                with factory() as db:
                    row = record_sync_event(
                        db,
                        sale_id=sale_id,
                        conversation_id=conv_id,
                        sku=sku,
                        sold_marketplace=sold_market,
                        target_marketplace=m,
                        action=a,
                        target_listing_id=lid,
                        previous_quantity=prev_qty,
                        new_quantity=tq,
                        status="failed",
                        error=e,
                        next_retry_at=_now() + FIRST_RETRY,
                    )
                    return _event_out(row, order_status="paid")

            recorded.append(await asyncio.to_thread(_rec_no_rev))
            continue

        # Persist pending event before external dispatch; reconcile any prior pending event
        # so an interrupted or in-flight write cannot be duplicated.
        def _prepare_dispatch(m=market, a=action, lid=listing_id, tq=target_qty):
            with factory() as db:
                key = _event_key(db, sale_id, m, a)
                lookup = db.query(SaleSyncEvent).filter_by(**key)
                existing = lookup.one_or_none()
                moment = _now()
                pending = dict(
                    status="pending",
                    error="Sync dispatched; awaiting marketplace confirmation.",
                    next_retry_at=None,
                    native_job_id=None,
                    conversation_id=conv_id,
                    new_quantity=tq,
                    updated_at=moment,
                )
                if existing is None:
                    inserted = _insert_sync_event(
                        db, key, **pending, sold_marketplace=sold_market, sku=sku,
                        target_listing_id=lid, previous_quantity=prev_qty, created_at=moment, attempts=1,
                    )
                    if inserted is not None:
                        event_id = inserted.id
                        db.commit()
                        return {"dispatch": True, "event_id": event_id}
                    existing = lookup.one()
                else:
                    existing = _reconcile_pending_sync_event(db, existing)
                    if existing.status not in ("succeeded", "pending"):
                        # Another process may already have claimed this retry.
                        _check_tracker_write_lease(db)
                        claimed_id = db.scalar(update(SaleSyncEvent).where(
                            SaleSyncEvent.id == existing.id,
                            SaleSyncEvent.status == existing.status,
                            SaleSyncEvent.attempts == existing.attempts,
                        ).values(
                            **pending, attempts=existing.attempts + 1,
                            sku=sku if sku is not None else existing.sku,
                            target_listing_id=lid if lid is not None else existing.target_listing_id,
                            previous_quantity=prev_qty if prev_qty is not None else existing.previous_quantity,
                        ).returning(SaleSyncEvent.id))
                        if claimed_id is not None:
                            db.commit()
                            return {"dispatch": True, "event_id": claimed_id}
                        existing = lookup.populate_existing().one()
                return {"dispatch": False, "event": _event_out(existing, order_status="paid")}

        prep = await asyncio.to_thread(_prepare_dispatch)
        if not prep["dispatch"]:
            recorded.append(prep["event"])
            if prep["event"]["status"] == "succeeded":
                if action == "mercari_relist":
                    relisted_markets.append("mercari")
                else:
                    updated_markets.append(market)
            continue

        event_id = prep["event_id"]

        if action == "mercari_relist":
            res = (
                await relister(conv_id, revision_id)
                if relister is not None
                else await _default_mercari_relister(
                    conv_id,
                    revision_id,
                    sale_id=sale_id,
                    event_id=event_id,
                    session_factory=factory,
                    require_setting=True,
                )
            )
            if res.get("skipped"):
                skip_err = str(res.get("error") or "Auto-adjust quantity was turned off.")
                recorded.extend(await asyncio.to_thread(_record_skip_batch, targets[idx:], skip_err, current_order_status))
                break
            ok = bool(res.get("ok") and res.get("listing_id"))
            timed_out = bool(res.get("timed_out")) and not ok
            new_lid = str(res["listing_id"]) if ok and res.get("listing_id") else None
            new_url = res.get("listing_url")
            err = None if ok else str(res.get("error") or "Mercari did not confirm the fresh single-quantity relist.")
            job_id = res.get("native_job_id")

            def _rec_mercari(
                lid=listing_id,
                nlid=new_lid,
                nurl=new_url,
                is_ok=ok,
                is_timeout=timed_out,
                jid=job_id,
                e=err,
            ):
                with factory() as db:
                    if is_ok and nlid:
                        auto_relist.swap_tracked_listing_id(
                            db,
                            conv_id,
                            "mercari",
                            old_listing_id=lid,
                            new_listing_id=nlid,
                            new_listing_url=nurl,
                            now=_now(),
                        )
                    status = "succeeded" if is_ok else ("pending" if is_timeout else "failed")
                    row = record_sync_event(
                        db,
                        sale_id=sale_id,
                        conversation_id=conv_id,
                        sku=sku,
                        sold_marketplace=sold_market,
                        target_marketplace="mercari",
                        action="mercari_relist",
                        target_listing_id=lid,
                        new_listing_id=nlid,
                        previous_quantity=prev_qty,
                        new_quantity=MERCARI_MAX_QUANTITY,
                        native_job_id=str(jid) if jid else None,
                        status=status,
                        error=e,
                        next_retry_at=None if (is_ok or is_timeout) else _now() + FIRST_RETRY,
                        increment_attempts=False,
                    )
                    return _event_out(row, order_status="paid")

            recorded.append(await asyncio.to_thread(_rec_mercari))
            if ok:
                relisted_markets.append("mercari")
            elif not timed_out:
                failed_markets["mercari"] = err or "Failed"
        else:
            res = (
                await updater(conv_id, market, revision_id, target_qty)
                if updater is not None
                else await _default_updater(
                    conv_id,
                    market,
                    listing_id,
                    target_qty,
                    sale_id,
                    session_factory=factory,
                    require_setting=True,
                )
            )
            if res.get("skipped"):
                skip_err = str(res.get("error") or "Auto-adjust quantity was turned off.")
                recorded.extend(await asyncio.to_thread(_record_skip_batch, targets[idx:], skip_err, current_order_status))
                break
            ok = bool(res.get("ok"))
            timed_out = bool(res.get("timed_out")) and not ok
            unsupported = bool(res.get("unsupported")) and not ok
            err = None if ok else str(res.get("error") or f"{NAMES.get(market, market)} did not confirm the quantity update.")
            job_id = res.get("native_job_id")

            def _rec_update(
                m=market,
                lid=listing_id,
                tq=target_qty,
                is_ok=ok,
                is_timeout=timed_out,
                is_unsupported=unsupported,
                jid=job_id,
                e=err,
            ):
                with factory() as db:
                    if is_ok:
                        listing = MarketplaceListingRepo(db).row(conv_id, m)
                        if listing is not None:
                            listing.listed_quantity = tq
                    status = "succeeded" if is_ok else ("pending" if is_timeout else "failed")
                    row = record_sync_event(
                        db,
                        sale_id=sale_id,
                        conversation_id=conv_id,
                        sku=sku,
                        sold_marketplace=sold_market,
                        target_marketplace=m,
                        action="adjust_quantity",
                        target_listing_id=lid,
                        previous_quantity=prev_qty,
                        new_quantity=tq,
                        native_job_id=str(jid) if jid else None,
                        status=status,
                        error=e,
                        next_retry_at=None if (is_ok or is_timeout or is_unsupported) else _now() + FIRST_RETRY,
                        increment_attempts=False,
                    )
                    return _event_out(row, order_status="paid")

            recorded.append(await asyncio.to_thread(_rec_update))
            if ok:
                updated_markets.append(market)
            elif not timed_out:
                failed_markets[market] = err or "Failed"

    note = _format_adjust_sentence(updated_markets, relisted_markets, failed_markets)
    return {
        "sale_id": sale_id,
        "remaining": remaining,
        "events": recorded,
        "note": note,
    }


def record_delist_outcomes(
    db: Session,
    sale_ids: list[str],
    conv_id: str,
    live_targets: dict[str, str | None],
    result: dict[str, dict[str, Any]],
) -> None:
    """Persist per-marketplace auto-delist outcomes into the 60-day sale tracker."""
    conv = db.get(Conversation, conv_id)
    sku = resolve_sku(db, conv)
    # Acquire tracker row locks in the same order across concurrent batches.
    sales = db.query(MarketplaceSale).filter(MarketplaceSale.id.in_(sale_ids)).order_by(MarketplaceSale.id).all()
    for sale in sales:
        for market, listing_id in sorted(live_targets.items()):
            entry = result.get(market) or {}
            state = entry.get("state")
            if state == "deleted":
                status = "succeeded"
                error = None
                next_retry = None
            elif state == "failed":
                status = "failed"
                error = str(entry.get("error") or "The marketplace did not confirm the delete.")
                attempts = int(entry.get("attempts") or 1)
                next_retry = _now() + _retry_delay(attempts)
            else:
                status = "pending"
                error = entry.get("error")
                next_retry = _now() + FIRST_RETRY
            record_sync_event(
                db,
                sale_id=sale.id,
                conversation_id=conv_id,
                sku=sku,
                sold_marketplace=sale.marketplace,
                target_marketplace=market,
                action="delist",
                target_listing_id=listing_id,
                status=status,
                error=error,
                next_retry_at=next_retry,
                commit=False,
            )
    db.commit()


def _event_out(row: SaleSyncEvent, *, order_status: str) -> dict[str, Any]:
    retryable = (
        row.status in {"failed", "pending"}
        and order_status in PAID_STATUSES
        and bool(row.conversation_id)
    )
    return {
        "eventId": row.id,
        "marketplace": row.target_marketplace,
        "action": row.action,
        "status": row.status,
        "attempts": int(row.attempts or 0),
        "error": row.error,
        "listingId": row.target_listing_id,
        "newListingId": row.new_listing_id,
        "previousQuantity": row.previous_quantity,
        "newQuantity": row.new_quantity,
        "nextRetryAt": _iso(row.next_retry_at),
        "updatedAt": _iso(row.updated_at),
        "retryable": retryable,
    }


def tracker_60_days(db: Session, *, limit: int = 200) -> dict[str, Any]:
    """Unified 60-day sale detection tracker with SKU, timestamps, outcomes, retry state, and errors."""
    from anteroom.services.sale_inventory import stocks_after_sales
    from anteroom.services.user_settings import auto_adjust_quantity_enabled, autodelist_enabled

    since = _now() - TRACKER_WINDOW
    sales = (
        db.query(MarketplaceSale)
        .filter(func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at) >= since)
        .order_by(func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at).desc())
        .limit(min(max(limit, 1), 500))
        .all()
    )
    sale_ids = [s.id for s in sales]
    conv_ids = {s.conversation_id for s in sales if s.conversation_id}
    convs = {
        c.id: c
        for c in db.query(Conversation).filter(Conversation.id.in_(conv_ids)).all()
    } if conv_ids else {}
    events_by_sale: dict[str, list[SaleSyncEvent]] = {}
    if sale_ids:
        for ev in (
            db.query(SaleSyncEvent)
            .filter(SaleSyncEvent.sale_id.in_(sale_ids))
            .order_by(SaleSyncEvent.updated_at.desc())
            .all()
        ):
            events_by_sale.setdefault(ev.sale_id, []).append(ev)

    # Read every item's SKU, listings and stock together: one read per sale held
    # the seller's connection for as long as the tracker was long.
    sku_cache = resolve_skus(db, list(convs.values()))
    listings_cache = listings_for(db, list(convs.values()))
    stock_cache = stocks_after_sales(db, [(sale.conversation_id, sale.marketplace, sale.listing_id)
                                          for sale in sales if sale.conversation_id in convs])

    entries: list[dict[str, Any]] = []
    totals = {"succeeded": 0, "failed": 0, "pending": 0, "skipped": 0}

    for sale in sales:
        conv = convs.get(sale.conversation_id) if sale.conversation_id else None
        sku: str | None = None
        if conv is not None:
            sku = sku_cache[conv.id]
            stock = stock_cache[(conv.id, sale.marketplace, sale.listing_id)]
        else:
            stock = {"status": "unknown", "remaining": None}

        sale_events = events_by_sale.get(sale.id, [])
        outcomes = [_event_out(ev, order_status=sale.order_status) for ev in sale_events]
        seen_markets = {ev.target_marketplace for ev in sale_events}

        # Include any other live/failed marketplace listings not yet represented in SaleSyncEvent
        # so failed delists or pending items always appear in the 60-day tracker.
        if conv is not None and sale.order_status in PAID_STATUSES:
            known = listings_cache.get(conv.id, {})
            for market in MARKETPLACES:
                if market == sale.marketplace or market in seen_markets:
                    continue
                entry = known.get(market) or {}
                if not entry.get("listing_id") or entry.get("sold_here"):
                    continue
                state = entry.get("state")
                if state == "deleted":
                    outcomes.append({
                        "eventId": None,
                        "marketplace": market,
                        "action": "delist",
                        "status": "succeeded",
                        "attempts": int(entry.get("attempts") or 1),
                        "error": None,
                        "listingId": entry.get("listing_id"),
                        "newListingId": None,
                        "previousQuantity": None,
                        "newQuantity": None,
                        "nextRetryAt": None,
                        "updatedAt": entry.get("at"),
                        "retryable": False,
                    })
                elif state == "failed":
                    outcomes.append({
                        "eventId": None,
                        "marketplace": market,
                        "action": "delist",
                        "status": "failed",
                        "attempts": int(entry.get("attempts") or 1),
                        "error": entry.get("error") or "The marketplace did not confirm the delete.",
                        "listingId": entry.get("listing_id"),
                        "newListingId": None,
                        "previousQuantity": None,
                        "newQuantity": None,
                        "nextRetryAt": None,
                        "updatedAt": entry.get("at"),
                        "retryable": True,
                    })
                elif state == "live" and stock.get("status") == "sold_out":
                    outcomes.append({
                        "eventId": None,
                        "marketplace": market,
                        "action": "delist",
                        "status": "pending",
                        "attempts": 0,
                        "error": None,
                        "listingId": entry.get("listing_id"),
                        "newListingId": None,
                        "previousQuantity": None,
                        "newQuantity": None,
                        "nextRetryAt": None,
                        "updatedAt": entry.get("at"),
                        "retryable": True,
                    })

        if not sku and sale_events:
            sku = next((ev.sku for ev in sale_events if ev.sku), None)

        for outcome in outcomes:
            st = outcome["status"]
            if st in totals:
                totals[st] += 1

        entries.append({
            "saleId": sale.id,
            "conversationId": sale.conversation_id,
            "title": conv.title if conv else None,
            "sku": sku,
            "soldOn": sale.marketplace,
            "orderId": sale.order_id,
            "orderStatus": sale.order_status,
            "source": sale.source,
            "quantity": sale.quantity,
            "stockStatus": stock["status"],
            "remainingQuantity": stock["remaining"],
            "soldAt": _iso(sale.sold_at or sale.received_at),
            "receivedAt": _iso(sale.received_at),
            "outcomes": outcomes,
        })

    return {
        "windowDays": TRACKER_WINDOW.days,
        "autodelist": autodelist_enabled(),
        "autoAdjustQuantity": auto_adjust_quantity_enabled(),
        "summary": {
            "totalSales": len(entries),
            **totals,
        },
        "entries": entries,
    }


async def retry_sync_event(
    event_id: str,
    *,
    session_factory=None,
    delister=None,
    updater=None,
    relister=None,
    skip_if_settled: bool = False,
) -> dict[str, Any]:
    """One-click retry for a failed or pending delist / quantity-adjust / Mercari-relist event."""
    from anteroom.services.sale_inventory import stock_after_sale

    factory = _session_factory(session_factory)

    def _load() -> dict[str, Any]:
        with factory() as db:
            row = db.get(SaleSyncEvent, event_id, with_for_update=True)
            if row is None:
                raise SaleSyncError("Sale sync event not found.", status_code=404)
            sale = db.get(MarketplaceSale, row.sale_id)
            if sale is None:
                raise SaleSyncError("Underlying sale record not found.", status_code=404)
            if sale.order_status not in PAID_STATUSES:
                raise SaleSyncError(
                    "Cannot retry because this order is cancelled, refunded, or awaiting cancellation review.",
                    status_code=409,
                )
            row_conv_id = row.conversation_id
            if not row_conv_id:
                raise SaleSyncError("This sale is not linked to an Anteroom listing.", status_code=409)

            if skip_if_settled and row.status in ("succeeded", "skipped"):
                return {"already_settled": _event_out(row, order_status=sale.order_status)}

            was_pending = row.status == "pending"
            row = _reconcile_pending_sync_event(db, row)
            if (was_pending or skip_if_settled) and row.status in ("succeeded", "skipped"):
                return {"already_settled": _event_out(row, order_status=sale.order_status)}
            if row.status == "pending" and row.action in ("mercari_relist", "adjust_quantity"):
                raise SaleSyncError(
                    "A sync attempt is still pending verification on the marketplace; wait for it to settle before retrying.",
                    status_code=409,
                )

            stock = stock_after_sale(db, row_conv_id, sale.marketplace, sale.listing_id)
            if row.action == "delist":
                if stock.get("status") != "sold_out":
                    raise SaleSyncError(
                        "Stock remains or could not be verified. Cannot delist while inventory remains.",
                        status_code=409,
                    )
                if not row.target_listing_id:
                    raise SaleSyncError(
                        "Cannot retry delist without a pinned target listing ID.",
                        status_code=409,
                    )
                verified_qty: int | None = None
                rev_id, _qty, _payload = _current_revision_and_qty(db, row_conv_id)
                attempts_now = int(row.attempts or 0)
            elif row.action in ("adjust_quantity", "mercari_relist"):
                rem = stock.get("remaining")
                if stock.get("status") not in (None, "remaining") or type(rem) is not int or rem <= 0:
                    raise SaleSyncError(
                        "Stock is sold out or could not be verified. Cannot adjust quantity or relist without verified remaining stock.",
                        status_code=409,
                    )
                if row.action == "adjust_quantity" and not row.target_listing_id:
                    raise SaleSyncError(
                        "Cannot retry quantity update without a pinned target listing ID.",
                        status_code=409,
                    )
                verified_qty = MERCARI_MAX_QUANTITY if row.action == "mercari_relist" else rem
                if row.action == "adjust_quantity":
                    rev_id, _prev = _save_quantity_revision(db, row_conv_id, verified_qty, commit=False)
                else:
                    rev_id, _qty, _payload = _current_revision_and_qty(db, row_conv_id)
                # Persist pending state before dispatching any external marketplace write.
                row.status = "pending"
                row.native_job_id = None
                row.new_quantity = verified_qty
                row.error = "Sync dispatched; awaiting marketplace confirmation."
                row.next_retry_at = None
                row.updated_at = _now()
                db.commit()
                attempts_now = int(row.attempts or 0)
            else:
                raise SaleSyncError(f"Unsupported sync action: {row.action}")

            return {
                "event_id": row.id,
                "sale_id": row.sale_id,
                "conversation_id": row.conversation_id,
                "sku": row.sku,
                "sold_marketplace": row.sold_marketplace,
                "target_marketplace": row.target_marketplace,
                "action": row.action,
                "target_listing_id": row.target_listing_id,
                "previous_quantity": row.previous_quantity,
                "new_quantity": verified_qty,
                "attempts": attempts_now,
                "order_status": sale.order_status,
                "revision_id": rev_id,
            }

    info = await asyncio.to_thread(_load)
    if "already_settled" in info:
        return info["already_settled"]

    action = info["action"]
    conv_id = info["conversation_id"]
    market = info["target_marketplace"]
    new_listing_id: str | None = None
    new_listing_url: str | None = None
    native_job_id: str | None = None
    ok = False
    skipped = False
    timed_out = False
    unsupported = False
    error: str | None = None

    if action == "delist":
        try:
            if delister is not None:
                res = await delister(conv_id, market)
                ok = bool(res.get("ok"))
                error = None if ok else str(res.get("error") or "The marketplace did not confirm the delete.")
            else:
                res = await delist(
                    conv_id,
                    [market],
                    confirm=True,
                    sale_id=info["sale_id"],
                    expected={market: info["target_listing_id"]},
                )
                entry = res.get(market) or {}
                ok = entry.get("state") == "deleted"
                error = None if ok else str(entry.get("error") or "The marketplace did not confirm the delete.")
        except DelistError as exc:
            ok = False
            error = str(exc)
    elif action == "mercari_relist":
        if not info["revision_id"]:
            error = "Listing has no saved revision to relist."
        else:
            res = (
                await relister(conv_id, info["revision_id"])
                if relister is not None
                else await _default_mercari_relister(
                    conv_id,
                    info["revision_id"],
                    sale_id=info["sale_id"],
                    event_id=info["event_id"],
                    session_factory=factory,
                    require_setting=True,
                )
            )
            ok = bool(res.get("ok") and res.get("listing_id"))
            skipped = bool(res.get("skipped")) and not ok
            timed_out = bool(res.get("timed_out")) and not ok and not skipped
            native_job_id = str(res["native_job_id"]) if res.get("native_job_id") else None
            new_listing_id = str(res["listing_id"]) if ok and res.get("listing_id") else None
            new_listing_url = res.get("listing_url")
            error = None if ok else str(res.get("error") or "Mercari did not confirm the fresh single-quantity relist.")
    elif action == "adjust_quantity":
        if not info["revision_id"]:
            error = "Listing has no saved revision to update."
        else:
            qty = int(info["new_quantity"])
            res = (
                await updater(conv_id, market, info["revision_id"], qty)
                if updater is not None
                else await _default_updater(
                    conv_id,
                    market,
                    info["target_listing_id"],
                    qty,
                    info["sale_id"],
                    session_factory=factory,
                    require_setting=True,
                )
            )
            ok = bool(res.get("ok"))
            skipped = bool(res.get("skipped")) and not ok
            timed_out = bool(res.get("timed_out")) and not ok and not skipped
            unsupported = bool(res.get("unsupported")) and not ok and not skipped
            native_job_id = str(res["native_job_id"]) if res.get("native_job_id") else None
            error = None if ok else str(res.get("error") or f"{NAMES.get(market, market)} did not confirm the quantity update.")
    else:
        raise SaleSyncError(f"Unsupported sync action: {action}")

    next_attempts = info["attempts"] + (0 if skipped else 1)
    final_status = "succeeded" if ok else ("skipped" if skipped else ("pending" if timed_out else "failed"))
    next_retry = None if (ok or skipped or timed_out or unsupported) else _now() + _retry_delay(next_attempts)

    def _save():
        with factory() as db:
            if action == "mercari_relist" and ok and new_listing_id:
                auto_relist.swap_tracked_listing_id(
                    db,
                    conv_id,
                    "mercari",
                    old_listing_id=info["target_listing_id"],
                    new_listing_id=new_listing_id,
                    new_listing_url=new_listing_url,
                    now=_now(),
                )
            if action == "adjust_quantity" and ok:
                listing = MarketplaceListingRepo(db).row(conv_id, market)
                if listing is not None:
                    listing.listed_quantity = int(info["new_quantity"])
            row = record_sync_event(
                db,
                sale_id=info["sale_id"],
                conversation_id=conv_id,
                sku=info["sku"],
                sold_marketplace=info["sold_marketplace"],
                target_marketplace=market,
                action=action,
                target_listing_id=info["target_listing_id"],
                new_listing_id=new_listing_id,
                previous_quantity=info["previous_quantity"],
                new_quantity=info["new_quantity"] if action != "delist" else None,
                native_job_id=native_job_id,
                status=final_status,
                error=error,
                next_retry_at=next_retry,
                increment_attempts=not skipped,
            )
            return _event_out(row, order_status=info["order_status"])

    return await asyncio.to_thread(_save)


def _is_chrome_disconnect_error(error: str | None) -> bool:
    if not error:
        return False
    lowered = str(error).strip().lower()
    return "connect chrome" in lowered or "open anteroom in chrome" in lowered


def _quantity_followup_enabled() -> bool:
    from anteroom.services.mac_workspace import account_shown

    return _auto_adjust_active(fresh=True) and not account_shown()


async def retry_due_sync_events(
    *,
    session_factory=None,
    chrome_reconnected: bool = False,
) -> list[dict[str, Any]]:
    """Automatically retry due post-sale quantity adjustments and Mercari single-qty relists.

    Follows the same opt-in guards as ``sale_delist_followup``: both
    **Delist the other marketplaces** and **Auto-adjust quantity** must be on,
    only paid sales within the 14-day follow-up window are retried, pending
    (unconfirmed) events are only reconciled read-only and never blindly resent,
    and Mercari relists wait cleanly while Chrome is disconnected.
    """
    from anteroom.services.extension_connection import chrome_unavailable_for
    from anteroom.services.sale_delist_followup import WINDOW

    if not await asyncio.to_thread(_quantity_followup_enabled):
        return []
    factory = _session_factory(session_factory)

    def _due_event_ids() -> list[str]:
        now = _now()
        since = now - WINDOW
        with factory() as db:
            rows = (
                db.query(SaleSyncEvent, MarketplaceSale)
                .join(MarketplaceSale, MarketplaceSale.id == SaleSyncEvent.sale_id)
                .filter(
                    MarketplaceSale.order_status.in_(PAID_STATUSES),
                    func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at) >= since,
                    SaleSyncEvent.action.in_(("adjust_quantity", "mercari_relist")),
                    SaleSyncEvent.status.in_(("failed", "pending")),
                )
                .order_by(SaleSyncEvent.updated_at.asc())
                .all()
            )
            due_ids: list[str] = []
            for row, _sale in rows:
                if row.status == "pending":
                    # Settle finished jobs read-only; never blindly retry an in-flight write.
                    row = _reconcile_pending_sync_event(db, row)
                    if row.status != "failed":
                        continue
                if row.next_retry_at is None:
                    continue
                if row.action == "mercari_relist" and chrome_unavailable_for("mercari", db=db, allow_cloud=False):
                    # Chrome is disconnected: wait without burning attempts or pushing backoff out.
                    continue
                immediate = (
                    chrome_reconnected
                    and row.action == "mercari_relist"
                    and _is_chrome_disconnect_error(row.error)
                )
                if immediate or row.next_retry_at <= now:
                    due_ids.append(row.id)
            return due_ids

    results: list[dict[str, Any]] = []
    for event_id in await asyncio.to_thread(_due_event_ids):
        if not await asyncio.to_thread(_quantity_followup_enabled):
            break
        try:
            outcome = await retry_sync_event(event_id, session_factory=factory, skip_if_settled=True)
        except SaleSyncError as exc:
            log.info("Post-sale quantity sync retry skipped for event %s: %s", event_id, exc)
            continue
        except Exception:  # noqa: BLE001 - one failed retry must not stop the rest
            log.exception("Post-sale quantity sync retry failed for event %s", event_id)
            continue
        results.append(outcome)
    return results
