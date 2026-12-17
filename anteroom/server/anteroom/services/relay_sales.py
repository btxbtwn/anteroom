"""Turn relay events into sales the seller can act on.

The relay sends IDs only. An eBay ORDER_CONFIRMATION names an order which is
read through the same verified order reader as catch-up; an Etsy order.paid
names the receipt, whose lines Studio reads through the relay's Etsy forwarding. Each line becomes one
MarketplaceSale, matched to the Studio listing whose Vendoo-reported URL on
that marketplace carries the same listing ID. Nothing here delists: a sale
waits for the seller.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_connection import MarketplaceListingHistory
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import marketplace_connections
from anteroom.services.marketplace_identity import listing_id as listing_id_from_url
from anteroom.services.sale_matching import replace_stand_in
from anteroom.services.vendoo_import import parse_notes

log = logging.getLogger("anteroom.relay_sales")


def _same_id(marketplace: str, candidate: str | None, expected: str) -> bool:
    if not candidate:
        return False
    return (candidate.lower() if marketplace == "poshmark" else candidate) == expected


def matching_listings(
    db: Session,
    marketplace: str,
    listing_id: str | None,
    *,
    connection_id: str | None = None,
) -> list[Conversation]:
    """Exact identity matches across direct records, ended listing history, saved imports, and seller links."""
    if not listing_id:
        return []
    if marketplace == "poshmark":
        listing_id = listing_id.lower()
    matches: dict[str, Conversation] = {}
    direct_query = db.query(MarketplaceListing).filter(
        MarketplaceListing.marketplace == marketplace,
        or_(
            MarketplaceListing.listing_id == listing_id,
            MarketplaceListing.ebay_listing_id == listing_id,
            MarketplaceListing.listing_url.contains(listing_id),
        ),
    )
    if connection_id is not None:
        direct_query = direct_query.filter(
            or_(MarketplaceListing.connection_id == connection_id, MarketplaceListing.connection_id.is_(None))
        )
    for row in direct_query.all():
        if (
            _same_id(marketplace, row.listing_id, listing_id)
            or _same_id(marketplace, row.ebay_listing_id, listing_id)
            or listing_id_from_url(marketplace, row.listing_url) == listing_id
        ):
            conv = db.get(Conversation, row.conversation_id)
            if conv:
                matches[conv.id] = conv
    history_query = db.query(MarketplaceListingHistory).filter(
        MarketplaceListingHistory.marketplace == marketplace,
        or_(
            MarketplaceListingHistory.listing_id == listing_id,
            MarketplaceListingHistory.ebay_listing_id == listing_id,
            MarketplaceListingHistory.listing_url.contains(listing_id),
        ),
    )
    if connection_id is not None:
        history_query = history_query.filter(
            or_(
                MarketplaceListingHistory.connection_id == connection_id,
                MarketplaceListingHistory.connection_id.is_(None),
            )
        )
    for hist in history_query.all():
        if (
            _same_id(marketplace, hist.listing_id, listing_id)
            or _same_id(marketplace, hist.ebay_listing_id, listing_id)
            or listing_id_from_url(marketplace, hist.listing_url) == listing_id
        ):
            conv = db.get(Conversation, hist.conversation_id)
            if conv:
                matches[conv.id] = conv
    rows = db.query(Conversation).filter(Conversation.notes.contains(listing_id)).all()
    for conv in rows:
        notes = parse_notes(conv.notes)
        urls = notes.get("vendooListingUrls") or {}
        marks = notes.get("marketplaceMarks") or {}
        mark = marks.get(marketplace) if isinstance(marks, dict) else None
        linked = [urls.get(marketplace) if isinstance(urls, dict) else None,
                  mark.get("url") if isinstance(mark, dict) and mark.get("state") == "listed" else None]
        if any(listing_id_from_url(marketplace, url) == listing_id for url in linked):
            matches[conv.id] = conv
    return list(matches.values())


def find_listing(
    db: Session,
    marketplace: str,
    listing_id: str | None,
    *,
    connection_id: str | None = None,
) -> Conversation | None:
    """Assign a sale only when exactly one local item owns its listing reference."""
    matches = matching_listings(db, marketplace, listing_id, connection_id=connection_id)
    if len(matches) > 1:
        log.warning("%s sale has ambiguous listing ownership across %s items; left unmatched", marketplace, len(matches))
    return matches[0] if len(matches) == 1 else None


def reconcile_unmatched(db: Session, *, conversation_id: str | None = None, marketplace: str | None = None) -> int:
    """Match previously received sales to exact listing links, without remote actions.

    Dismissed sales and existing assignments are left alone. Duplicate local
    owners remain unresolved. A sale linked here replaces the Vendoo copy or
    Mark as sold that stood for it. Nothing here notifies, publishes, or delists.
    """
    pending = db.query(
        MarketplaceSale.id,
        MarketplaceSale.marketplace,
        MarketplaceSale.listing_id,
        MarketplaceSale.connection_id,
    ).filter(
        MarketplaceSale.state == "new", MarketplaceSale.conversation_id.is_(None), MarketplaceSale.listing_id.isnot(None),
    )
    if marketplace:
        pending = pending.filter(MarketplaceSale.marketplace == marketplace)
    owners: dict[tuple[str, str | None, str | None], str | None] = {}
    linked: list[str] = []
    for sale_id, marketplace, item_id, conn_id in pending.yield_per(100):
        key = (marketplace, item_id, conn_id)
        if key not in owners:
            owner = find_listing(db, marketplace, item_id, connection_id=conn_id)
            owners[key] = owner.id if owner else None
        owner_id = owners[key]
        if not owner_id or (conversation_id and owner_id != conversation_id):
            continue
        # Re-check assignment and state when writing, so an overlapping refresh
        # cannot take a sale another request just assigned or dismissed.
        if db.query(MarketplaceSale).filter(
            MarketplaceSale.id == sale_id, MarketplaceSale.conversation_id.is_(None), MarketplaceSale.state == "new",
        ).update({"conversation_id": owner_id}, synchronize_session=False):
            linked.append(sale_id)
    from anteroom.services.draft_scheduling import unschedule_on_sale

    for sale_id in linked:
        sale = db.get(MarketplaceSale, sale_id, populate_existing=True)
        if sale is not None:
            replace_stand_in(db, sale)
            if sale.conversation_id:
                unschedule_on_sale(db, sale.conversation_id)
    db.commit()
    return len(linked)


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC).replace(tzinfo=None)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def find_sale_line(db: Session, marketplace: str, order_id: str, line_id: str,
                   listing_id: str | None) -> MarketplaceSale | None:
    """Match exact line IDs or an eBay item/transaction pair, never a listing alone.

    Trading supplies ItemID-TransactionID; some relay events supply only the
    transaction suffix. An alias is accepted only against an existing row with
    the same order and exact listing ID. Keep the existing row and its money.
    """
    query = db.query(MarketplaceSale).filter_by(marketplace=marketplace, order_id=order_id)
    if marketplace == 'ebay' and db.get_bind().dialect.name == 'postgresql':
        # Both writers must observe the other's committed identity before inserting
        # another representation of the same line. The lock ends at commit/rollback.
        db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))'),
                   {'identity': f'ebay-sale:{getattr(db, "user_id", "local")}:{order_id}'})
    exact = query.filter_by(line_id=line_id).first()
    if exact is not None:
        return exact
    if marketplace != 'ebay' or not listing_id or not re.fullmatch(r'[0-9]{9,15}', listing_id):
        return None
    prefix = listing_id + '-'
    if re.fullmatch(r'[0-9]+', line_id):
        alias = prefix + line_id
    elif line_id.startswith(prefix) and re.fullmatch(r'[0-9]+', line_id[len(prefix):]):
        alias = line_id[len(prefix):]
    else:
        return None
    return query.filter_by(line_id=alias, listing_id=listing_id).first()


def record_sale(
    db: Session,
    *,
    marketplace: str,
    order_id: str,
    line_id: str,
    listing_id: str | None,
    quantity: int | None,
    sold_at: datetime | None,
    conversation_id: str | None = None,
    connection_id: str | None = None,
) -> MarketplaceSale | None:
    """Store one sold line, once. Returns the new row, or None if already known.

    ``conversation_id`` is the item a check read the listing for. It decides the
    owner even when the marketplace link alone cannot: a sale always protects
    the listing it was found on.
    """
    exists = find_sale_line(db, marketplace, order_id, line_id, listing_id)
    if exists:
        if connection_id is not None and exists.connection_id is None:
            exists.connection_id = connection_id
            db.commit()
        return None
    conv = db.get(Conversation, conversation_id) if conversation_id else None
    if conv is None:
        conv = find_listing(db, marketplace, listing_id, connection_id=connection_id)
    sale = MarketplaceSale(
        marketplace=marketplace,
        connection_id=connection_id,
        order_id=order_id,
        line_id=line_id,
        listing_id=listing_id,
        quantity=quantity,
        conversation_id=conv.id if conv else None,
        sold_at=sold_at,
    )
    db.add(sale)
    try:
        db.flush()
        replace_stand_in(db, sale)
        if conv is not None:
            from anteroom.services import bundles
            from anteroom.services.draft_scheduling import unschedule_on_sale

            bundles.reconcile_bundle_sale(db, conv.id, sale)
            unschedule_on_sale(db, conv.id)
            record_sale_event(db, sale)
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    log.info(
        "%s sale %s/%s recorded%s", marketplace, order_id, line_id,
        f" for listing {conv.id}" if conv else " (no matching listing)",
    )
    return sale


def record_sale_event(
    db: Session,
    sale: MarketplaceSale,
    *,
    actor_type: str = "webhook",
    actor_label: str | None = None,
    surface: str = "webhook",
) -> None:
    """Append the per-item sale audit row in the caller's transaction."""
    if not sale.conversation_id:
        return
    from anteroom.services import item_events

    item_events.record_event(
        db,
        sale.conversation_id,
        "sale_recorded",
        actor_type=actor_type,
        actor_label=actor_label if actor_label is not None else sale.marketplace,
        surface=surface,
        connection_id=sale.connection_id,
        marketplace=sale.marketplace,
        payload={
            "order_id": sale.order_id,
            "listing_id": sale.listing_id,
            "quantity": sale.quantity,
        },
    )


def _first(ids: dict, key: str) -> str | None:
    values = ids.get(key) or []
    return str(values[0]) if values else None


EtsyReceiptReader = Callable[[str, str], Awaitable[dict]]


async def etsy_lines(event: dict, read_receipt: EtsyReceiptReader) -> list[dict]:
    ids = event.get("ids") or {}
    shop_id = str(event.get("accountId") or _first(ids, "shop_id") or "") or None
    receipt_id = _first(ids, "receipt_id")
    if not shop_id or not receipt_id:
        return []
    receipt = await read_receipt(shop_id, receipt_id)
    lines = []
    for txn in receipt.get("transactions") or []:
        listing_id = txn.get("listing_id")
        transaction_id = txn.get("transaction_id")
        if listing_id is None and transaction_id is None:
            continue
        lines.append({
            "order_id": receipt_id,
            "line_id": str(transaction_id if transaction_id is not None else listing_id),
            "listing_id": str(listing_id) if listing_id is not None else None,
            "quantity": txn.get("quantity"),
            "sold_at": _parse_time(txn.get("paid_timestamp") or receipt.get("created_timestamp")),
            "account_id": shop_id,
        })
    return lines


SALE_EVENTS = {("ebay", "ORDER_CONFIRMATION"), ("etsy", "order.paid")}


async def handle_event(
    event: dict,
    *,
    session_factory: Callable[[], Session],
    read_etsy_receipt: EtsyReceiptReader,
) -> list[str]:
    """Record the sales in one relay event. Returns the new sale IDs.

    eBay's account deletion deletes that account's data (``ebay_account_deletion``).
    Other events (listing changes) are acknowledged and left alone for now.
    """
    source, kind = event.get("source"), event.get("eventType")
    if (source, kind) not in SALE_EVENTS:
        if (source, kind) == ("ebay", "MARKETPLACE_ACCOUNT_DELETION"):
            from anteroom.services import ebay_account_deletion

            # Vault or Keychain reads and database deletes: keep them off the event loop.
            account_id = str(event.get("accountId") or _first(event.get("ids") or {}, "userId") or "") or None
            await asyncio.to_thread(ebay_account_deletion.purge, account_id, session_factory)
        return []
    from anteroom.services.user_settings import sale_detection_enabled

    if not sale_detection_enabled(str(source)):
        return []
    ids = event.get("ids") or {}
    if source == "ebay":
        from anteroom.services.order_recovery import recover_ebay_notification

        order_id = _first(ids, "orderId")
        event_account_id = str(event.get("accountId") or _first(ids, "userId") or "") or None
        if not order_id:
            return []
        kwargs: dict[str, Any] = {"session_factory": session_factory}
        if event_account_id is not None:
            kwargs["expected_account_id"] = event_account_id
        return await recover_ebay_notification(order_id, **kwargs)
    shop_id = str(event.get("accountId") or _first(ids, "shop_id") or "") or None
    lines = await etsy_lines(event, read_etsy_receipt)
    # The sales are written on a worker thread: a commit on the event loop
    # would stop every other request while it waits for the database.
    return await asyncio.to_thread(_record_lines, session_factory, str(source), lines, shop_id)


def _record_lines(
    session_factory: Callable[[], Session],
    marketplace: str,
    lines: list[dict],
    account_id: str | None = None,
) -> list[str]:
    created = []
    with session_factory() as db:
        conn_id = marketplace_connections.active_connection_id(db, marketplace, account_id=account_id)
        for line in lines:
            line_conn_id = (
                marketplace_connections.active_connection_id(db, marketplace, account_id=line.get("account_id"))
                if line.get("account_id") and line.get("account_id") != account_id
                else conn_id
            )
            sale = record_sale(
                db,
                marketplace=marketplace,
                order_id=line["order_id"],
                line_id=line["line_id"],
                listing_id=line.get("listing_id"),
                quantity=line.get("quantity"),
                sold_at=line.get("sold_at"),
                connection_id=line_conn_id,
            )
            if sale:
                created.append(sale.id)
    return created
