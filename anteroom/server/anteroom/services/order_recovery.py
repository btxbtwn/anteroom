"""Recover order-line evidence through direct read APIs. Never notify or delist."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
import re
import xml.etree.ElementTree as ET

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.services import marketplace_connections
from anteroom.services.api_job_lock import start_gate
from anteroom.services.ebay_client import EbayClient, NS, assert_identity, digest, trading_xml
from anteroom.services.etsy_workspace import EtsyClient
from anteroom.services.relay_sales import find_listing_ids, reconcile_unmatched
from anteroom.services.sale_matching import replace_stand_in

PAGE_SIZE = 25
MAX_PAGES = 4000


class RecoveryError(ValueError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class OrderLine:
    order_id: str
    line_id: str
    listing_id: str
    quantity: int | None
    status: str
    sold_at: datetime | None
    modified_at: datetime | None


def _time(value) -> datetime | None:
    try:
        if type(value) in (int, float):
            result = datetime.fromtimestamp(value, UTC)
        else:
            result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(UTC).replace(tzinfo=None) if result.tzinfo else result
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _id(value) -> str:
    result = str(value or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", result):
        raise RecoveryError("The marketplace returned an unreadable order identity. This page was not saved.")
    return result


def _listing_id(marketplace: str, value) -> str:
    result = str(value or "")
    pattern = r"[1-9][0-9]{0,19}" if marketplace == "etsy" else r"[0-9]{9,15}"
    if not re.fullmatch(pattern, result):
        raise RecoveryError("The marketplace returned an invalid listing identity. This page was not saved.")
    return result


def _quantity(value) -> int | None:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,8}", value):
        return int(value)
    return None


def _etsy_lines(receipt: dict) -> list[OrderLine]:
    # Etsy sends title-case statuses ("Paid", "Fully Refunded").
    status = str(receipt.get("status") or "").lower()
    states = {"canceled": "cancelled", "fully refunded": "refunded", "partially refunded": "partially_refunded"}
    if status in states:
        state = states[status]
    elif status in {"paid", "completed"} and receipt.get("is_paid") is True:
        state = "paid"
    else:
        return []
    transactions = receipt.get("transactions")
    if not isinstance(transactions, list) or any(not isinstance(row, dict) for row in transactions):
        raise RecoveryError("Etsy returned unreadable order lines. This page was not saved.")
    order_id = _id(receipt.get("receipt_id"))
    modified = _time(receipt.get("updated_timestamp") or receipt.get("update_timestamp"))
    sold = _time(receipt.get("create_timestamp"))
    return [OrderLine(order_id, _id(row.get("transaction_id")), _listing_id("etsy", row.get("listing_id")),
                      _quantity(row.get("quantity")), state, sold, modified) for row in transactions]


def _ebay_lines(order: ET.Element) -> list[OrderLine]:
    def text(path):
        return order.findtext(path, namespaces=NS)

    status = text("e:OrderStatus")
    if status == "Cancelled":
        state = "cancelled"
    elif status == "CancelPending":
        state = "cancellation_pending"
    elif (status in {"Active", "Completed", "InProcess"} and text("e:CheckoutStatus/e:Status") == "Complete"
          and text("e:CheckoutStatus/e:eBayPaymentStatus") == "NoPaymentFailure" and _time(text("e:PaidTime"))):
        state = "paid"
    else:
        return []
    order_id = _id(text("e:OrderID"))
    modified = _time(text("e:CheckoutStatus/e:LastModifiedTime"))
    sold = _time(text("e:PaidTime"))
    # Trading OrderLineItemID matches ORDER_CONFIRMATION notifications.
    # Fulfillment REST lineItemId identifies a different namespace.
    return [OrderLine(order_id, _id(row.findtext("e:OrderLineItemID", namespaces=NS)),
                      _listing_id("ebay", row.findtext("e:Item/e:ItemID", namespaces=NS)),
                      _quantity(row.findtext("e:QuantityPurchased", namespaces=NS)), state, sold, modified)
            for row in order.findall("e:TransactionArray/e:Transaction", NS)]


async def _ebay_payment(client: EbayClient, lines: list[OrderLine]) -> tuple[list[OrderLine], dict | None]:
    """The order's lines with their payment status, and the Fulfillment order that holds its amounts."""
    if not lines or lines[0].status != "paid":
        return lines, None
    # Fulfillment supplies payment/refund status. Its lineItemId is never used
    # as a ledger key: the Trading IDs above remain the notification identity.
    detail = await client.request("GET", f"/sell/fulfillment/v1/order/{lines[0].order_id}")
    if not isinstance(detail, dict) or detail.get("orderId") != lines[0].order_id:
        raise RecoveryError("eBay did not verify this order's payment identity. This page was not saved.")
    status = {"PAID": "paid", "FULLY_REFUNDED": "refunded", "PARTIALLY_REFUNDED": "partially_refunded"}.get(detail.get("orderPaymentStatus") or "")
    if status is None:
        return [], None
    modified = _time(detail.get("lastModifiedDate"))
    return [replace(line, status=status, modified_at=max(filter(None, (line.modified_at, modified)), default=None)) for line in lines], detail


def _connection(identity, expected: str | None, connected_at: str) -> str:
    if identity[1] != connected_at:
        raise RecoveryError("The marketplace connection changed. Restart recovery for this account.", 409)
    connection = digest(identity)
    if expected is not None and expected != connection:
        raise RecoveryError("The marketplace connection changed. Restart recovery for this account.", 409)
    return connection


async def _read(marketplace: str, start: datetime, end: datetime, page: int, expected_connection: str | None, connected_at: str):
    if marketplace == "etsy":
        client = await EtsyClient.connect()
        connection = _connection(client.identity, expected_connection, connected_at)
        payload = await client.read("/receipts", {
            "limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE, "sort_on": "updated", "sort_order": "desc",
            "min_last_modified": int(start.replace(tzinfo=UTC).timestamp()),
            "max_last_modified": int(end.replace(tzinfo=UTC).timestamp()),
        })
        rows, count = payload.get("results"), payload.get("count")
        if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows) or len(rows) > PAGE_SIZE
                or type(count) is not int or count < 0 or (not rows and (page - 1) * PAGE_SIZE < count)):
            raise RecoveryError("Etsy returned an unreadable order page. Nothing on this page was saved.")
        return [(_etsy_lines(row), row) for row in rows], page * PAGE_SIZE < count, client.assert_current, connection, None, client.shop_id
    client = await EbayClient.connect()
    connection = _connection(client.seller, expected_connection, connected_at)
    root = ET.Element("GetOrdersRequest", xmlns=NS["e"])
    fields = {"OrderRole": "Seller", "OrderStatus": "All", "DetailLevel": "ReturnAll", "SortingOrder": "Descending",
              "ModTimeFrom": start.isoformat() + "Z", "ModTimeTo": end.isoformat() + "Z"}
    for key, value in fields.items():
        ET.SubElement(root, key).text = value
    pagination = ET.SubElement(root, "Pagination")
    ET.SubElement(pagination, "EntriesPerPage").text = str(PAGE_SIZE)
    ET.SubElement(pagination, "PageNumber").text = str(page)
    response = (await client.request("POST", "/ws/api.dll", xml=trading_xml(root), call="GetOrders"))["xml"]
    orders = response.find("e:OrderArray", NS)
    more = response.findtext("e:HasMoreOrders", namespaces=NS)
    if orders is None or more not in {"true", "false"}:
        raise RecoveryError("eBay returned an unreadable order page. Nothing on this page was saved.")
    rows = orders.findall("e:Order", NS)
    if len(rows) > PAGE_SIZE or (not rows and more == "true"):
        raise RecoveryError("eBay returned an incomplete order page. Retry this page.")
    limit = asyncio.Semaphore(4)

    async def payment(row):
        async with limit:
            return await _ebay_payment(client, _ebay_lines(row))

    results = await asyncio.gather(*(payment(row) for row in rows), return_exceptions=True)
    verified_orders: list[tuple[list[OrderLine], dict | None]] = []
    for result in results:
        if isinstance(result, BaseException):
            raise result
        verified_orders.append(result)
    return verified_orders, more == "true", lambda: assert_identity(client.seller), connection, client, client.seller[0]


async def recover_ebay_notification(
    order_id: str,
    *,
    session_factory,
    expected_account_id: str | None = None,
) -> list[str]:
    """Treat a notification as an order hint; use the same verified keys as catch-up.

    Notification and Trading order-line IDs are different namespaces. Never
    construct a key from a notification's flattened, position-dependent IDs.
    """
    order_id = _id(order_id)
    client = await EbayClient.connect()
    if expected_account_id is not None and str(client.seller[0]) != str(expected_account_id):
        raise RecoveryError("This sale belongs to a different eBay account than the connected one.", 409)
    root = ET.Element("GetOrdersRequest", xmlns=NS["e"])
    ET.SubElement(root, "OrderRole").text = "Seller"
    ET.SubElement(root, "OrderStatus").text = "All"
    ET.SubElement(root, "DetailLevel").text = "ReturnAll"
    ET.SubElement(ET.SubElement(root, "OrderIDArray"), "OrderID").text = order_id
    response = (await client.request("POST", "/ws/api.dll", xml=trading_xml(root), call="GetOrders"))["xml"]
    rows = response.findall("e:OrderArray/e:Order", NS)
    if len(rows) != 1 or rows[0].findtext("e:OrderID", namespaces=NS) != order_id:
        raise RecoveryError("eBay did not verify the notified order. This event will be retried.")
    lines, detail = await _ebay_payment(client, _ebay_lines(rows[0]))
    observed = datetime.now(UTC).replace(tzinfo=None)

    def store():
        with session_factory() as db:
            with start_gate():
                assert_identity(client.seller)
                conn_id = marketplace_connections.active_connection_id(db, "ebay", account_id=client.seller[0])
                before = {row.id for row in db.query(MarketplaceSale).filter_by(marketplace="ebay", order_id=order_id).all()}
                result = _save(
                    db, "ebay", lines, observed, connection_id=conn_id,
                    actor_type="webhook", actor_label="ebay", surface="webhook",
                )
                if result["conflicts"]:
                    raise RecoveryError("The notified order conflicts with a saved line. This event will be retried.")
            reconcile_unmatched(db, marketplace="ebay")
            return [row.id for row in db.query(MarketplaceSale).filter_by(marketplace="ebay", order_id=order_id).all()
                    if row.id not in before and row.order_status in PAID_STATUSES]

    created = await asyncio.to_thread(store)
    await _record_amounts(session_factory, "ebay", [(order_id, detail)], observed, client)
    return created


async def _record_amounts(session_factory, marketplace: str, orders: list[tuple[str, dict | None]], observed: datetime,
                          client: EbayClient | None) -> None:
    """Add each order's money after its lines are saved. Amounts never fail the order read itself."""
    from anteroom.services import order_amounts

    try:
        await order_amounts.record(session_factory, marketplace, orders, observed, client)
    except Exception:  # noqa: BLE001 - the sale stays recorded; its amounts are retried later
        logging.getLogger(__name__).warning("%s order amounts could not be recorded; the next check will retry", marketplace)


def _save_page(
    session_factory,
    marketplace: str,
    lines: list[OrderLine],
    observed: datetime,
    verify,
    account_id: str | None = None,
) -> tuple[dict, int]:
    with session_factory() as db:
        counts: dict[str, int] = {}
        for attempt in range(2):
            try:
                with start_gate():
                    verify()
                    conn_id = marketplace_connections.active_connection_id(db, marketplace, account_id=account_id)
                    counts = _save(db, marketplace, lines, observed, connection_id=conn_id)
                break
            except IntegrityError:
                db.rollback()
                if attempt:
                    raise RecoveryError("Orders changed during recovery. Retry this page.", 409) from None
            except BaseException:
                db.rollback()
                raise
        return counts, reconcile_unmatched(db, marketplace=marketplace)


def _ebay_line_alias(line_id: str, listing_id: str | None) -> str | None:
    import re

    if not listing_id or not re.fullmatch(r"[0-9]{9,15}", listing_id):
        return None
    prefix = listing_id + "-"
    if re.fullmatch(r"[0-9]+", line_id):
        return prefix + line_id
    if line_id.startswith(prefix) and re.fullmatch(r"[0-9]+", line_id[len(prefix):]):
        return line_id[len(prefix):]
    return None


def _save(
    db: Session,
    marketplace: str,
    lines: list[OrderLine],
    observed: datetime,
    *,
    connection_id: str | None = None,
    actor_type: str = "system",
    actor_label: str | None = None,
    surface: str = "unknown",
) -> dict:
    from sqlalchemy import text

    from anteroom.models.listing import Listing
    from anteroom.models.sale_return import SaleReturn

    counts = {"recorded": 0, "updated": 0, "unchanged": 0, "conflicts": 0}
    unique = {}
    for line in lines:
        key = (line.order_id, line.line_id)
        if key in unique and unique[key] != line:
            raise RecoveryError("The marketplace returned conflicting duplicate order lines. This page was not saved.")
        unique[key] = line
    if not unique:
        return counts

    ordered_keys = sorted(unique)
    order_ids = sorted({order_id for order_id, _line_id in ordered_keys})
    if marketplace == "ebay" and db.get_bind().dialect.name == "postgresql":
        # Acquire all order locks in deterministic sorted order in one round trip.
        owner_prefix = f"ebay-sale:{getattr(db, 'user_id', 'local')}:"
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:prefix || oid, 0)) FROM unnest(CAST(:oids AS text[])) AS oid"),
            {"prefix": owner_prefix, "oids": order_ids},
        )

    existing_rows = (
        db.query(MarketplaceSale)
        .filter(MarketplaceSale.marketplace == marketplace, MarketplaceSale.order_id.in_(order_ids))
        .all()
    )
    by_order_line: dict[tuple[str, str], MarketplaceSale] = {}
    by_order: dict[str, list[MarketplaceSale]] = {}
    for row in existing_rows:
        if row.order_id is not None and row.line_id is not None:
            by_order_line[(row.order_id, row.line_id)] = row
        if row.order_id is not None:
            by_order.setdefault(row.order_id, []).append(row)

    def _lookup_sale(line: OrderLine) -> MarketplaceSale | None:
        exact = by_order_line.get((line.order_id, line.line_id))
        if exact is not None:
            return exact
        if marketplace != "ebay":
            return None
        alias = _ebay_line_alias(line.line_id, line.listing_id)
        if alias is None:
            return None
        candidate = by_order_line.get((line.order_id, alias))
        if candidate is not None and candidate.listing_id == line.listing_id:
            return candidate
        return None

    matched_sale_ids: set[str] = set()
    existing_conv_ids: set[str] = set()
    lookup_keys: list[tuple[str, str | None, str | None]] = []
    for key in ordered_keys:
        line = unique[key]
        sale = _lookup_sale(line)
        if sale is not None:
            matched_sale_ids.add(sale.id)
            if sale.conversation_id:
                existing_conv_ids.add(sale.conversation_id)
        else:
            fallback_ids = {line.listing_id, line.order_id}
            if not any(row.line_id in fallback_ids for row in by_order.get(line.order_id, ())):
                lookup_keys.append((marketplace, line.listing_id, connection_id))

    resolved_owners = find_listing_ids(db, lookup_keys) if lookup_keys else {}

    returned_sale_ids: set[str] = (
        {row[0] for row in db.query(SaleReturn.sale_id).filter(SaleReturn.sale_id.in_(matched_sale_ids)).all()}
        if matched_sale_ids
        else set()
    )
    scheduled_conv_ids: set[str] = (
        {
            row[0]
            for row in db.query(Listing.conversation_id)
            .filter(Listing.conversation_id.in_(existing_conv_ids), Listing.scheduled_status == "scheduled")
            .all()
        }
        if existing_conv_ids
        else set()
    )

    # All recovery batches acquire order locks in the same order.
    refunded_conversations: set[str] = set()
    mutated = False
    for key in ordered_keys:
        line = unique[key]
        sale = _lookup_sale(line)
        if sale is None:
            # Older ID-only notices could use a listing/order ID when their
            # line ID was absent. Do not silently turn that into a second sale.
            fallback_ids = {line.listing_id, line.order_id}
            possible = any(row.line_id in fallback_ids for row in by_order.get(line.order_id, ()))
            if possible:
                counts["conflicts"] += 1
                continue
            owner_id = resolved_owners.get((marketplace, line.listing_id, connection_id))
            sale = MarketplaceSale(marketplace=marketplace, connection_id=connection_id, order_id=line.order_id,
                                   line_id=line.line_id, listing_id=line.listing_id, quantity=line.quantity,
                                   order_status=line.status, order_updated_at=line.modified_at,
                                   order_observed_at=observed, sold_at=line.sold_at,
                                   conversation_id=owner_id)
            db.add(sale)
            db.flush()
            mutated = True
            by_order_line[(line.order_id, line.line_id)] = sale
            by_order.setdefault(line.order_id, []).append(sale)
            replace_stand_in(db, sale)
            if owner_id is not None and line.status not in {"cancelled", "refunded"}:
                from anteroom.services import bundles
                from anteroom.services.draft_scheduling import unschedule_on_sale
                from anteroom.services.relay_sales import record_sale_event

                bundles.reconcile_bundle_sale(db, owner_id, sale)
                unschedule_on_sale(db, owner_id)
                record_sale_event(
                    db,
                    sale,
                    actor_type=actor_type,
                    actor_label=actor_label,
                    surface=surface,
                )
            counts["recorded"] += 1
            continue
        if sale.listing_id and sale.listing_id != line.listing_id:
            counts["conflicts"] += 1
            continue
        if connection_id is not None and sale.connection_id is None:
            sale.connection_id = connection_id
            mutated = True
        if sale.id in returned_sale_ids:
            counts["unchanged"] += 1
            continue
        if ((sale.order_observed_at and sale.order_observed_at > observed)
                or (sale.order_updated_at and line.modified_at and line.modified_at < sale.order_updated_at)
                or (sale.order_status in {"cancelled", "refunded"} and line.status not in {"cancelled", "refunded"}
                    and (not sale.order_updated_at or not line.modified_at or line.modified_at <= sale.order_updated_at))):
            counts["unchanged"] += 1
            continue
        previous_status = sale.order_status
        changed = (sale.order_status != line.status or (line.quantity is not None and sale.quantity != line.quantity) or sale.listing_id is None)
        needs_write = (
            changed
            or (line.sold_at is not None and sale.sold_at is None)
            or (line.modified_at is not None and sale.order_updated_at != line.modified_at)
            or sale.order_observed_at is None
        )
        if needs_write:
            sale.listing_id = line.listing_id
            if line.quantity is not None:
                sale.quantity = line.quantity
            if line.sold_at is not None and sale.sold_at is None:
                sale.sold_at = line.sold_at
            sale.order_status = line.status
            if line.modified_at is not None:
                sale.order_updated_at = line.modified_at
            if changed or sale.order_observed_at is None:
                sale.order_observed_at = observed
            mutated = True
        if sale.conversation_id and line.status not in {"cancelled", "refunded"} and sale.conversation_id in scheduled_conv_ids:
            from anteroom.services.draft_scheduling import unschedule_on_sale

            if unschedule_on_sale(db, sale.conversation_id):
                mutated = True
                scheduled_conv_ids.discard(sale.conversation_id)
        if sale.conversation_id and line.status in {"cancelled", "refunded"} and previous_status != line.status:
            refunded_conversations.add(sale.conversation_id)
        counts["updated" if changed else "unchanged"] += 1
    if refunded_conversations:
        from anteroom.services.sale_returns import reconcile_refunded_items

        db.flush()
        reconcile_refunded_items(db, refunded_conversations)
        mutated = True
    if mutated:
        db.commit()
    return counts


async def recover(marketplace: str, start: date, end: date, page: int, connected_at: str, connection: str | None = None,
                  through: datetime | None = None, *, session_factory=None) -> dict:
    """Read one page of orders, then save it. No database connection is held while the marketplace answers."""
    today = datetime.now(UTC).date()
    if marketplace not in {"ebay", "etsy"} or not 1 <= page <= MAX_PAGES:
        raise RecoveryError("Choose eBay or Etsy and a valid recovery page.", 422)
    if start < today - timedelta(days=89) or end > today or start > end or (end - start).days > 29:
        raise RecoveryError("Choose up to 30 days within the last 90 days, through today (UTC).", 422)
    if page > 1 and (connection is None or through is None):
        raise RecoveryError("Start recovery at page one to verify the connection and time boundary.", 422)
    observed = datetime.now(UTC).replace(tzinfo=None)
    start_at = datetime.combine(start, time.min)
    end_at = min(datetime.combine(end + timedelta(days=1), time.min) - timedelta(seconds=1), observed)
    if through is not None:
        if through.tzinfo is None:
            raise RecoveryError("Use a UTC recovery boundary returned by the first page.", 422)
        boundary = through.astimezone(UTC).replace(tzinfo=None)
        if boundary < start_at or boundary > end_at:
            raise RecoveryError("The recovery boundary is outside the selected dates.", 422)
        end_at = boundary
    read, more, verify, connection, client, account_id = await _read(marketplace, start_at, end_at, page, connection, connected_at)
    orders = [lines for lines, _ in read]
    lines = [line for order in orders for line in order]
    if session_factory is None:
        from anteroom import database
        session_factory = database.SessionLocal
    counts, matched = await asyncio.to_thread(_save_page, session_factory, marketplace, lines, observed, verify, account_id)
    await _record_amounts(session_factory, marketplace, [(order[0].order_id, source) for order, source in read if order], observed, client)
    return {"marketplace": marketplace, "connection": connection, "through": end_at.replace(tzinfo=UTC).isoformat(), "page": page, "nextPage": page + 1 if more and page < MAX_PAGES else None,
            "ordersScanned": len(orders), "skippedOrders": sum(not order for order in orders), "matched": matched,
            "truncated": more and page == MAX_PAGES, **counts}
