"""Seller-owned financial records on the direct order-line ledger."""
from __future__ import annotations
from typing import cast as type_cast
from sqlalchemy.engine import CursorResult

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
import hashlib
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation, utcnow
from anteroom.models.marketplace_sale import OTHER_MARKETPLACE, MarketplaceSale
from anteroom.services.api_job_lock import start_gate

AMOUNTS = ("item_revenue", "shipping_credit", "refunds", "fees", "shipping_cost", "item_cost")
MARKETPLACES = ("ebay", "etsy", "poshmark", "mercari", "depop")
# Where a sale can be recorded: the marketplaces, plus anywhere else (in person, Instagram).
SALE_MARKETPLACES = (*MARKETPLACES, OTHER_MARKETPLACE)
PAGE_SIZE = 50
BASIS_FIELDS = ("marketplace", "order_id", "line_id", "listing_id", "conversation_id", "quantity", "order_status", "order_updated_at", "order_observed_at")


class LedgerError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class FinancialEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    item_revenue: str | None = None
    shipping_credit: str | None = None
    refunds: str | None = None
    fees: str | None = None
    shipping_cost: str | None = None
    item_cost: str | None = None

    @field_validator(*AMOUNTS, mode="before")
    @classmethod
    def money(cls, value, info):
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise PydanticCustomError("money_amount", "Enter money as a decimal string.")
        value = value.strip()
        pattern = r"-?[0-9]{1,12}(?:\.[0-9]{1,4})?" if info.field_name == "fees" else r"[0-9]{1,12}(?:\.[0-9]{1,4})?"
        if not re.fullmatch(pattern, value):
            raise PydanticCustomError("money_amount", "Use a decimal amount with up to four decimal places. Only net fees may be negative.")
        return format(Decimal(value), "f")


class FinancialSave(FinancialEntry):
    sold_on: date | None = None
    expected_revision: int = Field(ge=0, strict=True)
    expected_order_basis: str = Field(pattern=r"^[a-f0-9]{64}$")


def _iso(value):
    return value.replace(tzinfo=UTC).isoformat() if isinstance(value, datetime) else value


def order_basis(sale: MarketplaceSale, fields: tuple[str, ...] = BASIS_FIELDS) -> str:
    values = [_iso(getattr(sale, field)) for field in fields]
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def edit_basis(sale: MarketplaceSale) -> str:
    """The order a ledger edit was made against: ``order_basis`` without when a read last saw the order.

    Every order-history read restamps ``order_observed_at`` on the open orders it
    sees, and a restamp alone announces no change (#2496), so the ledger keeps
    the value it read: an edit made since still saves.
    """
    return order_basis(sale, tuple(field for field in BASIS_FIELDS if field != "order_observed_at"))


_CURRENCY_RE = re.compile(r"\A[A-Z]{3}\Z")
_AMOUNT_RE = re.compile(r"\A[0-9]{1,12}(?:\.[0-9]{1,4})?\Z")
_FEE_RE = re.compile(r"\A-?[0-9]{1,12}(?:\.[0-9]{1,4})?\Z")


def _parse_money_fast(value: object, *, allow_negative: bool) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("not str")
    stripped = value.strip()
    pattern = _FEE_RE if allow_negative else _AMOUNT_RE
    if not pattern.match(stripped):
        raise ValueError("bad format")
    # Fast path for canonical strings with no redundant leading zeros (matches format(Decimal(s), "f")).
    if stripped[0] == "-":
        body = stripped[1:]
        if len(body) == 1 or body[0] != "0" or body[1] == ".":
            return stripped
    elif len(stripped) == 1 or stripped[0] != "0" or stripped[1] == ".":
        return stripped
    return format(Decimal(stripped), "f")


def _validate_financial_dict(raw: dict) -> dict | None:
    """Fast exact equivalent of ``FinancialEntry.model_validate(...).model_dump()``."""
    currency = raw.get("currency")
    if not isinstance(currency, str) or not _CURRENCY_RE.match(currency):
        return None
    try:
        return {
            "currency": currency,
            "item_revenue": _parse_money_fast(raw.get("item_revenue"), allow_negative=False),
            "shipping_credit": _parse_money_fast(raw.get("shipping_credit"), allow_negative=False),
            "refunds": _parse_money_fast(raw.get("refunds"), allow_negative=False),
            "fees": _parse_money_fast(raw.get("fees"), allow_negative=True),
            "shipping_cost": _parse_money_fast(raw.get("shipping_cost"), allow_negative=False),
            "item_cost": _parse_money_fast(raw.get("item_cost"), allow_negative=False),
        }
    except ValueError:
        return None


def financial_values(
    sale: MarketplaceSale,
    *,
    cache: dict[str, tuple[dict | None, bool]] | None = None,
) -> tuple[dict | None, bool]:
    if cache is not None and sale.id in cache:
        cached_data, cached_stale = cache[sale.id]
        return (dict(cached_data) if cached_data is not None else None), cached_stale
    raw = sale.financials
    if raw is None:
        result: tuple[dict | None, bool] = (None, False)
    elif not isinstance(raw, dict):
        result = (None, True)
    else:
        data = _validate_financial_dict(raw)
        if data is None:
            result = (None, True)
        else:
            result = (data, raw.get("order_basis") != order_basis(sale))
    if cache is not None:
        cache[sale.id] = (dict(result[0]) if result[0] is not None else None, result[1])
    return result


def totals(data: dict | None, stale: bool = False) -> tuple[str | None, str | None]:
    if data is None or stale:
        return None, None
    values = {key: Decimal(data[key]) if data.get(key) is not None else None for key in AMOUNTS}
    revenue, shipping_credit = values["item_revenue"], values["shipping_credit"]
    # The forms never ask for refunds; none recorded means none happened.
    refunds = values["refunds"] if values["refunds"] is not None else Decimal(0)
    fees, shipping_cost, item_cost = (values[key] for key in ("fees", "shipping_cost", "item_cost"))
    net = revenue + shipping_credit - refunds if revenue is not None and shipping_credit is not None else None
    profit = (net - fees - shipping_cost - item_cost
              if net is not None and fees is not None and shipping_cost is not None and item_cost is not None else None)
    return format(net, "f") if net is not None else None, format(profit, "f") if profit is not None else None


def sale_out(
    sale: MarketplaceSale,
    title: str | None,
    *,
    financials_cache: dict[str, tuple[dict | None, bool]] | None = None,
    include_edit_basis: bool = True,
    include_totals: bool = True,
) -> dict:
    from anteroom.services.vendoo_sales_archive import LEGACY_ORDER_ID, ORDER_ID

    financials, stale = financial_values(sale, cache=financials_cache)
    net, profit = totals(financials, stale) if include_totals else (None, None)
    raw = sale.financials if isinstance(sale.financials, dict) else {}
    order_id = ORDER_ID if sale.order_id == LEGACY_ORDER_ID else sale.order_id
    return {"id": sale.id, "marketplace": sale.marketplace, "order_id": order_id, "line_id": sale.line_id,
            "listing_id": sale.listing_id, "quantity": sale.quantity, "order_status": sale.order_status, "source": sale.source,
            "alert_state": sale.state, "conversation_id": sale.conversation_id, "title": title,
            "sold_at": _iso(sale.sold_at), "received_at": _iso(sale.received_at),
            "financials": financials, "financials_stale": stale, "financial_revision": sale.financial_revision,
            "financials_updated_at": raw.get("updated_at"),
            "order_basis": edit_basis(sale) if include_edit_basis else None,
            "net_revenue": net, "profit": profit}


def get_sale(db: Session, sale_id: str) -> dict:
    from anteroom.services.sales_records import records
    from anteroom.services.vendoo_sales_archive import ensure_archived

    ensure_archived(db)
    row = db.query(MarketplaceSale, Conversation.title).outerjoin(Conversation, Conversation.id == MarketplaceSale.conversation_id).filter(MarketplaceSale.id == sale_id).first()
    if row is None:
        raise LedgerError("Sale record not found.", 404)
    found = next((record for record in records(db, row[0].conversation_id) if record["id"] == sale_id), None)
    if found is None:
        raise LedgerError("Sale record not found.", 404)
    from anteroom.services import sale_returns

    returned = sale_returns.get_return(db, sale_id)
    found["return"] = sale_returns.return_view(returned) if returned is not None else None
    return found


def save_financials(db: Session, sale_id: str, body: FinancialSave, *, tz_name: str = "UTC") -> dict:
    tz = resolve_zone(tz_name)
    if body.sold_on is not None and not date(1970, 1, 1) <= body.sold_on <= datetime.now(tz).date():
        raise LedgerError("Choose a sale date from 1970 through today.")
    with start_gate():
        from anteroom.services.vendoo_sales_archive import ensure_archived

        ensure_archived(db)
        sale = db.get(MarketplaceSale, sale_id, populate_existing=True)
        if sale is None:
            raise LedgerError("Sale record not found.", 404)
        if edit_basis(sale) != body.expected_order_basis:
            raise LedgerError("The order or its item link changed. Reload the record before saving.", 409)
        data = body.model_dump(exclude={"expected_revision", "expected_order_basis", "sold_on"})
        # The record form asks what Mark as sold asks. Amounts it leaves out
        # (a marketplace's refund, an imported item cost) stay as they were.
        kept = sale.financials if isinstance(sale.financials, dict) else {}
        for key in ("refunds", "item_cost"):
            if key not in body.model_fields_set:
                data[key] = kept.get(key)
        data.update(order_basis=order_basis(sale), updated_at=_iso(utcnow()), source="seller")
        values: dict = {"financials": data, "financial_revision": MarketplaceSale.financial_revision + 1}
        if "sold_on" in body.model_fields_set:
            data["sold_on"] = body.sold_on.isoformat() if body.sold_on else None
            if body.sold_on is None:
                values["sold_at"] = None
            else:
                existing_day = (
                    (sale.sold_at if sale.sold_at.tzinfo is not None else sale.sold_at.replace(tzinfo=UTC))
                    .astimezone(tz)
                    .date()
                    if sale.sold_at is not None
                    else None
                )
                if existing_day != body.sold_on:
                    values["sold_at"] = datetime.combine(body.sold_on, time(12), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        elif "sold_on" in kept:
            # A date the seller set or cleared earlier marks the sale's date as
            # theirs; an amounts-only save keeps it so order syncs leave it alone.
            data["sold_on"] = kept["sold_on"]
        conditions = [MarketplaceSale.id == sale_id, MarketplaceSale.financial_revision == body.expected_revision]
        conditions.extend(getattr(MarketplaceSale, key) == getattr(sale, key) for key in BASIS_FIELDS)
        try:
            result = db.execute(update(MarketplaceSale).where(*conditions).values(**values).execution_options(synchronize_session=False))
            if type_cast(CursorResult, result).rowcount != 1:
                db.rollback()
                raise LedgerError("The financial record changed. Reload it before saving.", 409)
            db.commit()
        except BaseException:
            db.rollback()
            raise
    db.expire_all()
    return get_sale(db, sale_id)


def resolve_zone(tz_name: str | None) -> ZoneInfo:
    raw = (tz_name or "").strip() or "UTC"
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _record_moment(row: dict) -> datetime | None:
    raw = row["sold_at"] or row["received_at"]
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def sale_records(db: Session, start: date, end: date, marketplace: str | None = None, conversation_id: str | None = None,
                 q: str = "", attention: str = "all", sort: str = "newest", tz_name: str = "UTC", *, release: bool = False,
                 include_edit_basis: bool = True, out_sales_by_id: dict[str, MarketplaceSale] | None = None,
                 preloaded_records: list[dict] | None = None):
    from anteroom.services.sales_records import records

    tz = resolve_zone(tz_name)
    if start > end or start < date(1970, 1, 1) or end > datetime.now(tz).date():
        raise LedgerError("Choose a valid date range from 1970 through today.")
    if marketplace is not None and marketplace not in SALE_MARKETPLACES:
        raise LedgerError("Choose a supported marketplace.")
    if attention not in {"all", "missing", "review", "loss"} or sort not in {"newest", "oldest", "title"}:
        raise LedgerError("Choose a supported sales filter and sort order.")
    start_utc = datetime(start.year, start.month, start.day, tzinfo=tz).astimezone(UTC)
    end_utc = (datetime(end.year, end.month, end.day, tzinfo=tz) + timedelta(days=1)).astimezone(UTC)
    search = q.strip().casefold()
    source = preloaded_records if preloaded_records is not None else records(
        db, conversation_id, release=release, include_edit_basis=include_edit_basis, out_sales_by_id=out_sales_by_id,
    )
    rows = [row for row in source
            if (moment := _record_moment(row)) is not None and start_utc <= moment < end_utc
            and (marketplace is None or row["marketplace"] == marketplace)
            and (not search or search in " ".join(str(row.get(key) or "") for key in ("title", "order_id", "line_id", "marketplace")).casefold())
            and (attention == "all" or attention == "missing" and bool(row["missing_sale_data"])
                 or attention == "review" and row["financials_stale"]
                 or attention == "loss" and row["profit"] is not None and Decimal(row["profit"]) < 0)]
    if sort == "title":
        return sorted(rows, key=lambda row: ((row["title"] or "").casefold(), row["id"]))
    return sorted(rows, key=lambda row: (row["sold_at"] or row["received_at"], row["id"]), reverse=sort == "newest")


def summary(rows) -> dict:
    from anteroom.services.sales_records import missing_counts

    groups = {}
    count, unmatched, unrecorded, stale_count = 0, 0, 0, 0
    for row in rows:
        count += 1
        unmatched += row["conversation_id"] is None
        data, stale = row["financials"], row["financials_stale"]
        stale_count += stale
        if data is None or not any(data[key] is not None for key in AMOUNTS):
            unrecorded += 1
            continue
        group = groups.setdefault(data["currency"], {"currency": data["currency"], "lines": 0, "net_known": 0, "profit_known": 0,
                                                   "net_revenue": Decimal(0), "profit": Decimal(0)})
        group["lines"] += 1
        if "net_revenue" in row and "profit" in row:
            net, profit = row["net_revenue"], row["profit"]
        else:
            net, profit = totals(data, stale)
        if net is not None:
            group["net_known"] += 1
            group["net_revenue"] += Decimal(net)
        if profit is not None:
            group["profit_known"] += 1
            group["profit"] += Decimal(profit)
    for group in groups.values():
        group["net_revenue"] = format(group["net_revenue"], "f") if group["net_known"] else None
        group["profit"] = format(group["profit"], "f") if group["profit_known"] else None
    return {"lines": count, "unmatched": unmatched, "needs_review": stale_count,
            # Sales missing any amount, and which amounts: what the Missing sale data filter shows.
            "missing_records": sum(1 for row in rows if row["missing_sale_data"]),
            "missing_counts": missing_counts([row["missing_sale_data"] for row in rows]),
            # Removal note: lines with no amount at all. Replaced by missing_records and
            # missing_counts; kept until 2027-02-01 for iPhone builds that still read it.
            "unrecorded": unrecorded,
            "currencies": [groups[key] for key in sorted(groups)]}


def list_sales(db: Session, start: date, end: date, marketplace: str | None = None, conversation_id: str | None = None, page: int = 1,
               q: str = "", attention: str = "all", sort: str = "newest", tz_name: str = "UTC", *, release: bool = False) -> dict:
    sales_by_id: dict[str, MarketplaceSale] = {}
    records = sale_records(
        db, start, end, marketplace, conversation_id, q, attention, sort,
        tz_name=tz_name, release=release, include_edit_basis=False, out_sales_by_id=sales_by_id,
    )
    totals = summary(records)
    rows = records[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    from anteroom.services import sale_returns

    returns = sale_returns.returns_by_sale(db, [row["id"] for row in rows])
    for row in rows:
        row["return"] = returns.get(row["id"])
    totals["returns"] = sale_returns.summary(db, [row["id"] for row in records])
    for row in rows:
        if row["order_basis"] is None and row["id"] in sales_by_id:
            row["order_basis"] = edit_basis(sales_by_id[row["id"]])
    return {"rows": rows, "summary": totals, "page": page, "has_more": page * PAGE_SIZE < totals["lines"]}


class SellerSale(FinancialEntry):
    """A sale the seller records with Mark as sold, on a marketplace or anywhere else."""
    marketplace: str
    sold_on: date
    quantity: int = Field(default=1, ge=1, le=10_000, strict=True)
    # One per form submission, so a double click records one sale.
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def record_seller_sale(db: Session, conv_id: str, body: SellerSale) -> dict:
    """Record a sale with its amounts. Never touches a marketplace.

    A sale on a named marketplace that leaves no units also marks that
    marketplace sold, so Delist never removes the listing that sold. The
    response lists the other live listings, for the seller to delist through
    the confirmed Delist if they choose; nothing is delisted here.
    """
    from anteroom.services import marketplace_delist
    from anteroom.services.item_status import status_for
    from anteroom.services.vendoo_import import parse_notes

    if body.marketplace not in SALE_MARKETPLACES:
        raise LedgerError("Choose where the item sold.")
    from anteroom.services import bundles

    if blocked := bundles.bundle_block(db, conv_id):
        raise LedgerError(blocked, 409)
    today = datetime.now(UTC).date()
    if body.sold_on > today or body.sold_on < date(1970, 1, 1):
        raise LedgerError("Choose the day it sold, today or earlier.")
    order_id = f"seller-{body.request_id}"
    with start_gate():
        conv = db.get(Conversation, conv_id)
        if conv is None:
            raise LedgerError("Item not found.", 404)
        existing = db.query(MarketplaceSale).filter_by(marketplace=body.marketplace, order_id=order_id, line_id="1").first()
        if existing is not None:
            if existing.conversation_id != conv_id:
                raise LedgerError("This sale was recorded for another item.", 409)
        else:
            before = status_for(db, conv_id, parse_notes(conv.notes))
            left = before.quantity - before.units_sold
            if left < body.quantity:
                raise LedgerError(
                    "This item is already sold. Change the amounts on its sale in Sales records, or raise its quantity if you have more."
                    if left <= 0 else f"Only {left} of {before.quantity} left to sell.", 409)
            known = marketplace_delist.listings(db, conv_id).get(body.marketplace) or {} if body.marketplace in MARKETPLACES else {}
            sold_at = utcnow().replace(tzinfo=None) if body.sold_on == today else datetime.combine(body.sold_on, time(12))
            sale = MarketplaceSale(
                marketplace=body.marketplace, order_id=order_id, line_id="1", listing_id=known.get("listing_id"),
                quantity=body.quantity, order_status="paid", conversation_id=conv_id, source="seller",
                # The seller made the record, so there is no alert to review.
                state="dismissed", sold_at=sold_at, resolved_at=utcnow(),
            )
            amounts = body.model_dump(include={"currency", *AMOUNTS})
            if any(amounts[key] is not None for key in AMOUNTS):
                sale.financials = {**amounts, "order_basis": order_basis(sale), "updated_at": _iso(utcnow()), "source": "seller"}
                sale.financial_revision = 1
            from anteroom.services.draft_scheduling import unschedule_on_sale

            db.add(sale)
            db.flush()
            bundles.reconcile_bundle_sale(db, conv_id, sale)
            unschedule_on_sale(db, conv_id)
            db.commit()
            existing = sale
        sale_id = existing.id
        status = status_for(db, conv_id, parse_notes(conv.notes))
        if status.status == "sold" and body.marketplace in MARKETPLACES:
            listing = marketplace_delist.listings(db, conv_id).get(body.marketplace) or {}
            if not listing.get("sold_here"):
                marketplace_delist._mark(db, conv_id, body.marketplace, "sold", None)
    listings = marketplace_delist.listings(db, conv_id)
    offer = [] if status.status != "sold" else [
        name for name, entry in listings.items()
        if name != body.marketplace and entry.get("listing_id") and not entry.get("sold_here")
        and entry.get("state") not in {"deleted", "deleting"}
    ]
    return {"sale": get_sale(db, sale_id), "status": status.status, "units_sold": status.units_sold,
            "quantity": status.quantity, "listings": listings, "delist_offer": offer}


def delete_seller_sale(db: Session, sale_id: str, expected_revision: int) -> dict:
    """Delete a sale the seller recorded. Never touches a marketplace.

    A sale a marketplace reported is refused: the next order check would bring
    it back. When the deleted sale was the one that marked its marketplace
    sold, that mark goes too, so the item no longer counts the sale.
    """
    from anteroom.models.business_expense import BusinessExpense
    from anteroom.models.sale_return import SaleReturn
    from anteroom.repositories.queries import LISTING_STATUSES, sync_settlement
    from anteroom.services import marketplace_delist
    from anteroom.services.item_status import status_for
    from anteroom.services.vendoo_import import parse_notes

    with start_gate():
        sale = db.get(MarketplaceSale, sale_id, populate_existing=True)
        if sale is None:
            raise LedgerError("Sale record not found.", 404)
        if sale.source != "seller":
            raise LedgerError("Only sales you recorded can be deleted. A sale the marketplace reported comes back the next time "
                              "Anteroom checks; cancel or refund it on the marketplace instead.", 409)
        conv_id, marketplace, recorded = sale.conversation_id, sale.marketplace, marketplace_delist._time(sale.received_at)
        try:
            # Fence this item's projection against another process starting
            # generation or changing its marks. SQLite serializes the DELETE
            # writer; Postgres holds this row through the final commit.
            conv = db.query(Conversation).filter(Conversation.id == conv_id).populate_existing().with_for_update().first() if conv_id else None
            returned = db.query(SaleReturn).filter(SaleReturn.sale_id == sale_id).one_or_none()
            if returned is not None:
                return_expense_id = returned.return_expense_id
                db.delete(returned)
                if return_expense_id:
                    expense = db.get(BusinessExpense, return_expense_id)
                    if expense is not None:
                        db.delete(expense)
                db.flush()
            result = db.execute(delete(MarketplaceSale).where(
                MarketplaceSale.id == sale_id, MarketplaceSale.financial_revision == expected_revision,
            ).execution_options(synchronize_session=False))
            if type_cast(CursorResult, result).rowcount != 1:
                db.rollback()
                raise LedgerError("This sale changed. Reload it before deleting.", 409)
            if conv is not None:
                # SQLite's SELECT does not lock; reread after the DELETE has
                # acquired its writer lock, before touching the projection.
                db.refresh(conv)
            if conv is not None and marketplace in MARKETPLACES:
                clear_returned_sold_mark(db, conv, marketplace, sale_id, recorded)
            if conv is not None and conv.status in LISTING_STATUSES:
                # Once the last local sale is removed, the read-time sweep
                # has no "own" evidence to replace a cached Sold label.
                status = status_for(db, conv.id, parse_notes(conv.notes)).status
                if conv.status == "sold" and status != "sold" and not conv.settled_by_seller:
                    # Undo automatic settlement, not Keep open: a later sale
                    # must still be able to settle the item again.
                    conv.settled_at = None
                conv.status = status
                sync_settlement(conv, status, backfill=True)
            if conv is not None:
                from anteroom.services import bundles

                bundles.sync_bundle_components_after_sale_delete(db, conv.id)
            # The sale, its mark and inventory projection change together.
            db.commit()
        except BaseException:
            db.rollback()
            raise
        db.expire_all()
    return {"deleted": sale_id}


def clear_returned_sold_mark(
    db: Session, conv: Conversation, marketplace: str, sale_id: str, received_at,
) -> None:
    """Remove the marketplace sold mark that a returned sale left on its item."""
    from anteroom.models.marketplace_sale import PAID_STATUSES
    from anteroom.services import marketplace_delist
    from anteroom.services.vendoo_import import merge_notes, parse_notes

    if marketplace not in MARKETPLACES:
        return
    marks = marketplace_delist._notes_dict(parse_notes(conv.notes), "marketplaceMarks")
    mark = marks.get(marketplace)
    marked = marketplace_delist._time(mark.get("at")) if isinstance(mark, dict) and mark.get("state") == "sold" else None
    recorded = marketplace_delist._time(received_at)
    others = db.query(MarketplaceSale.id).filter(
        MarketplaceSale.conversation_id == conv.id,
        MarketplaceSale.marketplace == marketplace,
        MarketplaceSale.order_status.in_(PAID_STATUSES),
        MarketplaceSale.id != sale_id,
    ).first()
    if marked and recorded and marked >= recorded and others is None:
        conv.notes = merge_notes(conv.notes, {"marketplaceMarks": {
            name: value for name, value in marks.items() if name != marketplace
        }})
