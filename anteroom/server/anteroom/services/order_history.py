"""Sales from each Chrome marketplace's own order history, with its amounts.

On Depop, Poshmark and Mercari, Anteroom records a sale only
from an order the marketplace reports: its ID, its lines and its money. A
listing that merely reads sold is not a sale: sellers mark listings sold for
sales made elsewhere.

Each read stores new orders and updates open ones. An order the marketplace
reports for a listing replaces what stood in for it before:

- a listing-only report from the old sold check (order, line and listing all
  the listing's ID);
- the seller's Mark as sold on that marketplace for that item; and
- the Vendoo sale kept for that item on that marketplace.

The item cost the seller recorded on any of them is kept. Amounts the seller
edited on a line are never overwritten. Nothing on any marketplace changes.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from types import SimpleNamespace

from sqlalchemy.orm import Session

from anteroom.models.marketplace_sale import ORDER_STATUSES, MarketplaceSale
from anteroom.services.sale_check_freshness import record_success

log = logging.getLogger("anteroom.order_history")

HISTORY_MARKETS = ("depop", "poshmark", "mercari")
CAPABILITY = "marketplace.sales_history"
# Totals Anteroom keeps per line; item cost is the seller's, never the marketplace's.
TOTALS = ("item_revenue", "shipping_credit", "refunds", "fees", "shipping_cost")
# A sale this recent is new to the seller: it is announced, and may delist the
# item elsewhere when they turned that on. Older history is recorded quietly.
ANNOUNCE_WITHIN = timedelta(days=3)
# A first read can walk a shop's whole history, one order page at a time.
READ_TIMEOUT_S = 20 * 60
MAX_ORDERS = 2000
MAX_LINES = 50
CENT = Decimal("0.01")
POSHMARK_FEE_PARSER_VERSION = 2
# Stamped on Poshmark amounts read by a Bridge that reported no fixed parser, so
# an older Bridge re-reads a doubled order at most once (#2683).
_POSHMARK_LEGACY_FEE_READ = 1
_POSHMARK_FIXED_BRIDGE_VERSION = (0, 2, 111)
_POSHMARK_FEE_TOLERANCE = Decimal("0.02")

_ORDER_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_LISTING_ID = {
    "poshmark": re.compile(r"^[a-f0-9]{24}$"),
    "mercari": re.compile(r"^m\d{6,}$"),
    "depop": re.compile(r"^[a-z0-9][a-z0-9-]{0,200}$"),
}


class HistoryError(ValueError):
    pass


@dataclass(frozen=True)
class Line:
    line_id: str
    listing_id: str
    alt_ids: tuple[str, ...]
    weight: Decimal | None
    item_revenue: Decimal | None


@dataclass(frozen=True)
class Order:
    order_id: str
    status: str
    final: bool
    sold_at: datetime | None
    currency: str
    totals: dict[str, Decimal | None]
    lines: tuple[Line, ...]


def _money(value) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"-?\d{1,9}(\.\d{1,4})?", value):
        raise HistoryError("unreadable amount")
    return Decimal(value)


def _moment(value) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise HistoryError("unreadable date") from exc
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed


def parse_orders(marketplace: str, raw: object, *, seller_region: str | None = None) -> list[Order]:
    """The orders the extension sent, checked field by field. Anything malformed rejects the whole read."""
    if marketplace not in _LISTING_ID or not isinstance(raw, dict) or not isinstance(raw.get("orders"), list):
        raise HistoryError("unreadable orders")
    if len(raw["orders"]) > MAX_ORDERS:
        raise HistoryError("too many orders")
    pattern = _LISTING_ID[marketplace]
    currency = "CAD" if marketplace == "poshmark" and seller_region == "CA" else "USD"
    orders: dict[str, Order] = {}
    for item in raw["orders"]:
        if not isinstance(item, dict):
            raise HistoryError("unreadable order")
        order_id = str(item.get("order_id") or "")
        status = item.get("status")
        totals = item.get("totals")
        lines = item.get("lines")
        if (not _ORDER_ID.fullmatch(order_id) or status not in ORDER_STATUSES or not isinstance(totals, dict)
                or not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES or item.get("currency") != currency):
            raise HistoryError("unreadable order")
        parsed_lines = []
        for line in lines:
            if not isinstance(line, dict):
                raise HistoryError("unreadable line")
            line_id = str(line.get("line_id") or "")
            listing_id = str(line.get("listing_id") or "")
            alt_ids = line.get("alt_ids") or []
            if (not _ORDER_ID.fullmatch(line_id) and not pattern.fullmatch(line_id)) or not pattern.fullmatch(listing_id) \
                    or not isinstance(alt_ids, list) or not all(isinstance(alt, str) and _ORDER_ID.fullmatch(alt) for alt in alt_ids):
                raise HistoryError("unreadable line")
            parsed_lines.append(Line(line_id, listing_id, tuple(alt_ids[:5]), _money(line.get("weight")), _money(line.get("item_revenue"))))
        if len({line.line_id for line in parsed_lines}) != len(parsed_lines):
            raise HistoryError("duplicate lines")
        orders[order_id] = Order(order_id, status, item.get("final") is True, _moment(item.get("sold_at")), currency,
                                 {field: _money(totals.get(field)) for field in TOTALS}, tuple(parsed_lines))
    return list(orders.values())


def _split(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Share ``total`` across lines by weight, to the cent, adding up exactly."""
    if len(weights) == 1:
        return [total]
    positive = [weight if weight and weight > 0 else Decimal(0) for weight in weights]
    base = sum(positive) or Decimal(len(weights))
    shares = [(weight if sum(positive) else Decimal(1)) / base * total for weight in positive]
    rounded = [share.quantize(CENT, rounding=ROUND_HALF_UP) for share in shares]
    rounded[-1] += total - sum(rounded)
    return rounded


def line_amounts(order: Order) -> list[dict[str, Decimal | None]]:
    """Each line's share of the order's totals. A line's own sale price is used when every line has one."""
    weights = [line.weight or Decimal(0) for line in order.lines]
    amounts: list[dict[str, Decimal | None]] = [{} for _ in order.lines]
    for field in TOTALS:
        total = order.totals[field]
        if field == "item_revenue" and all(line.item_revenue is not None for line in order.lines):
            shares: list[Decimal | None] = [line.item_revenue for line in order.lines]
        elif total is None:
            shares = [None] * len(order.lines)
        else:
            shares = list(_split(total, weights))
        for row, share in zip(amounts, shares, strict=True):
            row[field] = share
    return amounts


def _parse_semver(version: str | None) -> tuple[int, ...] | None:
    if not version:
        return None
    parts = version.strip().split(".")
    if not parts or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _desktop_bridge_has_fixed_poshmark_fees() -> bool:
    from anteroom.services.extension_connection import current_extension

    version = getattr(current_extension(), "version", None)
    parsed = _parse_semver(version if isinstance(version, str) else None)
    return parsed is None or parsed >= _POSHMARK_FIXED_BRIDGE_VERSION


def _poshmark_single_fee(currency: str, revenue: Decimal) -> Decimal:
    """Poshmark's single selling fee: $2.95 under $15 USD ($3.95 under $20 CAD), else 20%."""
    if currency == "CAD":
        return Decimal("3.95") if revenue < Decimal("20") else (revenue * Decimal("0.20")).quantize(CENT, rounding=ROUND_HALF_UP)
    return Decimal("2.95") if revenue < Decimal("15") else (revenue * Decimal("0.20")).quantize(CENT, rounding=ROUND_HALF_UP)


def _needs_poshmark_fee_refresh(lines: list[dict]) -> bool:
    """True for a legacy settled Poshmark order whose stored fees exceed one selling fee.

    Before Bridge 0.2.111, Poshmark's parser summed pm_fee_amount and commission_amount,
    doubling fees on orders from mid-September 2026 onward. Re-read only affected orders
    once, without disturbing seller-edited amounts or orders already read by parser v2+.
    An order an older parser already re-read carries the legacy stamp and waits until a
    fixed parser's read clears it (``release_legacy_poshmark_reads``).
    """
    if not lines or any(line.get("source") == "seller" for line in lines):
        return False
    if all(type(line.get("fee_parser_version")) is int for line in lines):
        return False
    total_revenue = Decimal(0)
    total_fees = Decimal(0)
    currency = "USD"
    for line in lines:
        if line.get("currency") == "CAD":
            currency = "CAD"
        raw_rev = line.get("item_revenue")
        raw_fee = line.get("fees")
        if raw_rev is None or raw_fee is None:
            return False
        try:
            total_revenue += Decimal(str(raw_rev))
            total_fees += Decimal(str(raw_fee))
        except InvalidOperation:
            return False
    return total_revenue > 0 and total_fees > _poshmark_single_fee(currency, total_revenue) + _POSHMARK_FEE_TOLERANCE


def settled_orders(db: Session, marketplace: str, *, refresh_poshmark_fees: bool = True) -> list[str]:
    """Orders read before that the marketplace said would not change, so their detail need not be read again."""
    settled: dict[str, bool] = {}
    order_lines: dict[str, list[dict]] = {}
    for order_id, financials in db.query(MarketplaceSale.order_id, MarketplaceSale.financials).filter(
            MarketplaceSale.marketplace == marketplace, MarketplaceSale.source == "marketplace").all():
        is_dict = isinstance(financials, dict)
        final = is_dict and financials.get("order_final") is True
        settled[order_id] = settled.get(order_id, True) and final
        if is_dict:
            order_lines.setdefault(order_id, []).append(financials)
    return [
        order_id for order_id, final in settled.items()
        if final and not (marketplace == "poshmark" and refresh_poshmark_fees
                          and _needs_poshmark_fee_refresh(order_lines.get(order_id, [])))
    ]


def release_legacy_poshmark_reads(db: Session) -> int:
    """Drop the legacy stamp once a fixed parser answered, so doubled orders are re-read next sync."""
    released = 0
    for sale in db.query(MarketplaceSale).filter(
            MarketplaceSale.marketplace == "poshmark", MarketplaceSale.source == "marketplace").all():
        raw = sale.financials if isinstance(sale.financials, dict) else None
        version = raw.get("fee_parser_version") if raw else None
        if raw and type(version) is int and version < POSHMARK_FEE_PARSER_VERSION:
            sale.financials = {key: value for key, value in raw.items() if key != "fee_parser_version"}
            released += 1
    if released:
        db.commit()
    return released


def _amounts(financials: dict) -> dict:
    """A sale's stored amounts without the stamps of the read that saved them."""
    from anteroom.models.seller_change import UNANNOUNCED

    stamps = UNANNOUNCED["marketplace_sales"]["financials"] or ()
    return {key: value for key, value in financials.items() if key not in stamps}


def _preload_sales_and_placeholders(
    db: Session,
    marketplace: str,
    order_ids: set[str],
    listing_ids: set[str],
) -> tuple[dict[tuple[str, str], MarketplaceSale], dict[str, list[MarketplaceSale]], dict[str, list[MarketplaceSale]]]:
    """Load existing sales and listing-only placeholders for a page in one query."""
    from sqlalchemy import or_

    filters = []
    if order_ids:
        filters.append(MarketplaceSale.order_id.in_(order_ids))
    if listing_ids:
        filters.append(MarketplaceSale.listing_id.in_(listing_ids))
    if not filters:
        return {}, {}, {}
    rows = (
        db.query(MarketplaceSale)
        .filter(MarketplaceSale.marketplace == marketplace, or_(*filters))
        .all()
    )
    by_order_line: dict[tuple[str, str], MarketplaceSale] = {}
    by_order: dict[str, list[MarketplaceSale]] = {}
    placeholders_by_listing: dict[str, list[MarketplaceSale]] = {}
    for row in rows:
        if row.order_id is not None and row.line_id is not None:
            by_order_line[(row.order_id, row.line_id)] = row
        if row.order_id is not None:
            by_order.setdefault(row.order_id, []).append(row)
        if row.source == "marketplace" and row.order_id == row.line_id == row.listing_id and row.listing_id is not None:
            placeholders_by_listing.setdefault(row.listing_id, []).append(row)
    return by_order_line, by_order, placeholders_by_listing


def save_orders(
    db: Session,
    marketplace: str,
    orders: list[Order],
    observed: datetime,
    *,
    fee_parser_version: int | None = None,
) -> dict:
    """Store each order line once, replacing what stood in for it. Returns counts and the sales to announce."""
    from anteroom.models.bundle import BundleComponent
    from anteroom.models.listing import Listing
    from anteroom.models.sale_return import SaleReturn
    from anteroom.services.hosted_database import note_changes
    from anteroom.services.relay_sales import find_listing_ids
    from anteroom.services.sale_matching import carry_over, replace_stand_in
    from anteroom.services.sales_ledger import edit_basis, financial_values, order_basis

    counts = {"recorded": 0, "updated": 0, "replaced": 0}
    announce: list[str] = []
    if not orders:
        return {**counts, "announce": announce}

    entries = [
        (order, line, money)
        for order in orders
        for line, money in zip(order.lines, line_amounts(order), strict=True)
    ]
    if not entries:
        return {**counts, "announce": announce}

    all_order_ids = {order.order_id for order, _line, _money in entries}
    all_listing_ids = {
        lid
        for _order, line, _money in entries
        for lid in (line.listing_id, *line.alt_ids)
        if lid
    }
    by_order_line, by_order, placeholders_by_listing = _preload_sales_and_placeholders(
        db, marketplace, all_order_ids, all_listing_ids,
    )

    matched_sale_ids: set[str] = set()
    existing_conv_ids: set[str] = set()
    lookup_keys: list[tuple[str, str | None, str | None]] = []
    for order, line, _money in entries:
        sale = by_order_line.get((order.order_id, line.line_id))
        if sale is None:
            key_set = {line.line_id, *line.alt_ids, line.listing_id}
            sale = next((row for row in by_order.get(order.order_id, ()) if row.line_id in key_set), None)
        if sale is not None:
            matched_sale_ids.add(sale.id)
            if sale.conversation_id:
                existing_conv_ids.add(sale.conversation_id)
        if sale is None or not sale.conversation_id:
            lookup_keys.append((marketplace, line.listing_id, None))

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
    bundle_conv_ids: set[str] = (
        {
            row[0]
            for row in db.query(BundleComponent.bundle_conversation_id)
            .filter(BundleComponent.bundle_conversation_id.in_(existing_conv_ids))
            .distinct()
            .all()
        }
        if existing_conv_ids
        else set()
    )

    refunded_conversations: set[str] = set()
    mutated = False
    deleted_placeholder_ids: set[str] = set()
    for order, line, money in entries:
        keys = {line.line_id, *line.alt_ids, line.listing_id}
        sale = by_order_line.get((order.order_id, line.line_id))
        if sale is None:
            sale = next((row for row in by_order.get(order.order_id, ()) if row.line_id in keys), None)

        placeholders: list[MarketplaceSale] = []
        seen_ph: set[str] = set()
        for lid in (line.listing_id, *line.alt_ids):
            for row in placeholders_by_listing.get(lid, ()):
                if row is not sale and row.id not in deleted_placeholder_ids and row.id not in seen_ph:
                    seen_ph.add(row.id)
                    placeholders.append(row)

        conversation_id = sale.conversation_id if sale else None
        if not conversation_id:
            owner_id = resolved_owners.get((marketplace, line.listing_id, None))
            conversation_id = owner_id or next(
                (row.conversation_id for row in placeholders if row.conversation_id), None
            )
        if placeholders:
            for row in placeholders:
                deleted_placeholder_ids.add(row.id)
                db.delete(row)
            db.flush()
            mutated = True

        fresh = sale is None
        if not fresh and sale is not None and sale.id in returned_sale_ids:
            # A seller-recorded return owns the local disposition and amounts.
            # Leave the whole order basis untouched so a paid order cannot undo it or stale it.
            counts["updated"] += 1
            continue

        raw = sale.financials if (sale is not None and isinstance(sale.financials, dict)) else {}
        next_sold_at = order.sold_at if (order.sold_at is not None and "sold_on" not in raw) else (sale.sold_at if sale is not None else None)
        if not fresh and sale is not None and not placeholders:
            core_same = (
                sale.line_id == line.line_id
                and sale.listing_id == line.listing_id
                and sale.quantity == 1
                and sale.order_status == order.status
                and sale.conversation_id == conversation_id
                and sale.sold_at == next_sold_at
                and sale.order_observed_at is not None
            )
            if core_same:
                if raw.get("source") == "seller":
                    # An open order whose seller-edited amounts are not yet marked stale
                    # must still restamp order_observed_at so it transitions to needs-review (#2496).
                    financials_same = (
                        order.final
                        or sale.order_observed_at == observed
                        or financial_values(sale)[1]
                    )
                else:
                    candidate_fin: dict[str, object] = {
                        "currency": order.currency,
                        **{field: format(value, "f") if value is not None else None for field, value in money.items()},
                        "item_cost": raw.get("item_cost"),
                        "order_basis": order_basis(sale),
                        "updated_at": raw.get("updated_at"),
                        "source": "marketplace",
                        "order_final": order.final,
                    }
                    if marketplace == "poshmark":
                        candidate_fin["fee_parser_version"] = (
                            fee_parser_version if fee_parser_version is not None else _POSHMARK_LEGACY_FEE_READ
                        )
                    financials_same = (
                        _amounts(candidate_fin) == _amounts(raw)
                        and raw.get("order_basis") == candidate_fin["order_basis"]
                        and raw.get("order_final") == order.final
                        and (
                            marketplace != "poshmark"
                            or raw.get("fee_parser_version") == candidate_fin["fee_parser_version"]
                        )
                    )
                if financials_same:
                    if conversation_id and order.status not in {"cancelled", "refunded"}:
                        if conversation_id in scheduled_conv_ids:
                            from anteroom.services.draft_scheduling import unschedule_on_sale

                            if unschedule_on_sale(db, conversation_id):
                                mutated = True
                                scheduled_conv_ids.discard(conversation_id)
                        if conversation_id in bundle_conv_ids:
                            from anteroom.services import bundles

                            bundles.reconcile_bundle_sale(db, conversation_id, sale)
                            mutated = True
                    counts["updated"] += 1
                    continue

        before = None if sale is None else (edit_basis(sale), sale.sold_at)
        was_stale = sale is not None and financial_values(sale)[1]
        newly_linked = sale is not None and not sale.conversation_id and bool(conversation_id)
        if sale is None:
            recent = order.sold_at is not None and observed - order.sold_at <= ANNOUNCE_WITHIN
            sale = MarketplaceSale(marketplace=marketplace, order_id=order.order_id, line_id=line.line_id,
                                   source="marketplace", state="new" if recent and order.status == "paid" else "dismissed",
                                   received_at=observed, resolved_at=None if recent else observed)
            db.add(sale)
        sale.line_id = line.line_id
        sale.listing_id = line.listing_id
        sale.quantity = 1
        previous_status = sale.order_status
        sale.order_status = order.status
        sale.order_observed_at = observed
        sale.conversation_id = conversation_id
        raw = sale.financials if isinstance(sale.financials, dict) else {}
        if order.sold_at is not None and "sold_on" not in raw:
            sale.sold_at = order.sold_at
        db.flush()
        mutated = True
        by_order_line[(order.order_id, sale.line_id)] = sale
        if sale not in by_order.get(order.order_id, ()):
            by_order.setdefault(order.order_id, []).append(sale)
        if conversation_id and order.status not in {"cancelled", "refunded"}:
            if fresh or newly_linked or conversation_id in scheduled_conv_ids:
                from anteroom.services.draft_scheduling import unschedule_on_sale

                if unschedule_on_sale(db, conversation_id):
                    scheduled_conv_ids.discard(conversation_id)
        if conversation_id and order.status in {"cancelled", "refunded"} and previous_status != order.status:
            refunded_conversations.add(conversation_id)
        for row in placeholders:
            carry_over(sale, row)
        replaced = len(placeholders) + (fresh and replace_stand_in(db, sale) is not None)
        counts["replaced"] += replaced
        raw = sale.financials if isinstance(sale.financials, dict) else {}
        if raw.get("source") != "seller":
            financials: dict[str, object] = {
                "currency": order.currency,
                **{field: format(value, "f") if value is not None else None for field, value in money.items()},
                "item_cost": raw.get("item_cost"), "order_basis": order_basis(sale),
                "updated_at": observed.replace(tzinfo=UTC).isoformat(),
                "source": "marketplace", "order_final": order.final,
            }
            if marketplace == "poshmark":
                # Stamp only what this read's parser verified: amounts from an
                # older parser replace a v2 stamp with the legacy one.
                financials["fee_parser_version"] = (
                    fee_parser_version if fee_parser_version is not None else _POSHMARK_LEGACY_FEE_READ)
            # Every read restamps when it saw an open order. A read that found
            # the order and its amounts as they were is no new revision, so
            # a ledger edit open meanwhile still saves.
            if (placeholders or before != (edit_basis(sale), sale.sold_at)
                    or _amounts(financials) != _amounts(raw)):
                sale.financial_revision = (sale.financial_revision or 0) + 1
            sale.financials = financials
        elif financial_values(sale)[1] != was_stale:
            # The seller's amounts were saved against the order as it stood.
            # A restamp alone announces nothing (#2496), but this one turns
            # them into amounts to review, so open screens must hear of it.
            note_changes(db, MarketplaceSale.__tablename__)
        if conversation_id and order.status not in {"cancelled", "refunded"}:
            if fresh or newly_linked or conversation_id in bundle_conv_ids:
                from anteroom.services import bundles

                bundles.reconcile_bundle_sale(db, conversation_id, sale)
            if fresh:
                from anteroom.services.relay_sales import record_sale_event

                record_sale_event(
                    db,
                    sale,
                    actor_type="system",
                    actor_label=marketplace,
                    surface="unknown",
                )
        counts["recorded" if fresh else "updated"] += 1
        if fresh and sale.state == "new":
            announce.append(sale.id)
    if refunded_conversations:
        from anteroom.services.sale_returns import reconcile_refunded_items

        db.flush()
        reconcile_refunded_items(db, refunded_conversations)
        mutated = True
    if mutated:
        db.commit()
    return {**counts, "announce": announce}


def is_listing_report(sale: MarketplaceSale) -> bool:
    """A listing the old sold check read as sold: no order, and amounts the seller never confirmed."""
    raw = sale.financials if isinstance(sale.financials, dict) else {}
    return (sale.source == "marketplace" and sale.order_id == sale.line_id == sale.listing_id
            and raw.get("source") != "seller")


def clear_listing_reports(db: Session, marketplace: str) -> int:
    """Remove the old sold check's listing-only reports once the whole order history has been read.

    Every real sale on this marketplace now has its order, so a report with no
    order behind it was a listing that only looked sold.
    """
    rows = [row for row in db.query(MarketplaceSale).filter(
        MarketplaceSale.marketplace == marketplace, MarketplaceSale.order_id == MarketplaceSale.line_id).all()
        if is_listing_report(row)]
    for row in rows:
        db.delete(row)
    db.commit()
    return len(rows)


def bridge_can_read(marketplace: str | None = None) -> bool:
    if marketplace:
        from anteroom.services import cloud_sessions

        if cloud_sessions.has_active_session(marketplace):
            return True
    from anteroom.services.extension_connection import current_extension

    extension_manager = current_extension()
    return extension_manager.connected and CAPABILITY in extension_manager.capabilities


async def sync(marketplace: str, *, session_factory=None) -> dict:
    """Read this marketplace's orders through Cloud or Chrome and store them. Nothing on the marketplace changes."""
    from anteroom.services import browser_bridge, cloud_marketplace, cloud_sessions
    from anteroom.services.api_job_lock import start_gate
    from anteroom.services.hosted_browser_relay import ChromeReadError
    from anteroom.services.relay_sales import reconcile_unmatched

    if session_factory is None:
        from anteroom.database import SessionLocal

        session_factory = SessionLocal
    if marketplace not in HISTORY_MARKETS:
        return {"ok": False, "error": "Sales are not read from this marketplace."}
    use_cloud = await asyncio.to_thread(cloud_sessions.has_active_session, marketplace)
    if not use_cloud and not bridge_can_read():
        return {"ok": False, "error": "Update the Anteroom Chrome extension to read sales from this marketplace."}
    from anteroom.services.service_context import current

    context = current()
    refresh_poshmark_fees = use_cloud or context is not None or _desktop_bridge_has_fixed_poshmark_fees()

    def read_settled() -> list:
        with session_factory() as db:
            return settled_orders(db, marketplace, refresh_poshmark_fees=refresh_poshmark_fees)

    settled = await asyncio.to_thread(read_settled)
    try:
        from anteroom.services.hosted_browser_relay import relay_for
        from anteroom.services.seller_region import seller_region

        payload = {"marketplace": marketplace, "settled": settled}
        if marketplace == "poshmark" and (await asyncio.to_thread(seller_region)).country == "CA":
            payload["seller_region"] = "CA"
        if use_cloud:
            raw = await cloud_marketplace.execute(
                marketplace,
                {"type": "marketplace.sales_history", "payload": payload},
                timeout=READ_TIMEOUT_S,
            )
        elif context is not None:
            raw = await relay_for(context.acting_user_id).read("marketplace.sales_history", payload, READ_TIMEOUT_S)
        else:
            raw = await browser_bridge.request(SimpleNamespace(id=None), "marketplace.sales_history",
                                               payload, timeout=READ_TIMEOUT_S)
    except (
        browser_bridge.BrowserBridgeError,
        ChromeReadError,
        cloud_marketplace.CloudExecutionUnavailable,
        cloud_sessions.CloudSessionError,
    ) as exc:
        return {"ok": False, "error": str(exc)}
    if not isinstance(raw, dict) or raw.get("skipped") is True:
        return {"ok": False, "skipped": True}
    if raw.get("ok") is not True:
        code = raw.get("error_code") or raw.get("error")
        messages = {
            "signed_out": (
                "Your cloud session expired. Reconnect it in Settings."
                if use_cloud else "Sign in to this marketplace in Chrome."
            ),
            "challenge": (
                "The marketplace asked for a browser check. Open it in Chrome and reconnect in Settings."
                if use_cloud else "Open this marketplace in Chrome and finish its browser check, then try again."
            ),
            "rate_limited": "The marketplace is limiting sales reads. Wait a few minutes, then try again.",
            "network": "The marketplace did not answer the sales read. Try again shortly.",
            "schema_drift": "The marketplace returned sales Anteroom can't read. Saved records were kept.",
            "rejected": "The marketplace refused the sales read. Saved records were kept.",
        }
        return {"ok": False, "error": messages.get(code, "Couldn't read sales.") if isinstance(code, str) else "Couldn't read sales."}
    try:
        orders = parse_orders(marketplace, raw, seller_region=payload.get("seller_region"))
    except HistoryError:
        log.warning("%s returned orders Anteroom could not read", marketplace)
        return {"ok": False, "error": "The marketplace returned sales Anteroom can't read. Nothing was saved."}
    unreadable = raw.get("unreadable") if type(raw.get("unreadable")) is int else 0
    more = raw.get("more") is True
    partial = raw.get("partial") is True
    raw_parser_version = raw.get("parser_version")
    fee_parser_version = (
        raw_parser_version
        if marketplace == "poshmark" and type(raw_parser_version) is int
        and raw_parser_version >= POSHMARK_FEE_PARSER_VERSION
        else None
    )
    observed = datetime.now(UTC).replace(tzinfo=None)

    def store() -> dict:
        from anteroom.services.vendoo_sales_archive import ensure_archived

        with session_factory() as db:
            with start_gate():
                ensure_archived(db)
                result = save_orders(db, marketplace, orders, observed, fee_parser_version=fee_parser_version)
                if fee_parser_version is not None:
                    release_legacy_poshmark_reads(db)
                if not more and not unreadable and not partial:
                    result["cleared"] = clear_listing_reports(db, marketplace)
            result["matched"] = reconcile_unmatched(db, marketplace=marketplace)
            if not unreadable:
                record_success(db, marketplace, observed)
            db.commit()
            return result

    result = await asyncio.to_thread(store)
    announce = result.pop("announce")
    if announce:
        from anteroom.services.marketplace_accounts import announce_sales

        await announce_sales(announce, session_factory=session_factory)
    log.info("%s sales read: %s", marketplace, result)
    return {"ok": True, "orders": len(orders), "more": more, "unreadable": unreadable, **result}
