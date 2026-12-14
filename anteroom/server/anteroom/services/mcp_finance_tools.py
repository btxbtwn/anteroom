"""MCP tools for orders, profit and loss, business expenses, and inventory summary.

Read tools read through the service each Anteroom screen uses (Sales records,
Profit & Loss, Expenses, Analytics) so an agent sees the seller's numbers, not
a second calculation. Expense write tools (create_expense, update_expense,
delete_expense) use the same ``business_expenses`` validation and persistence
service as the Expenses screen, require ``analytics: write`` permission, and
never reach a marketplace. Buyer names, addresses, emails and messages are
never returned.
"""
from __future__ import annotations

import csv
import io
import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, cast, get_args

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from anteroom.models.business_expense import BusinessExpense
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import LIVE_STATES
from anteroom.models.marketplace_sale import ORDER_STATUSES
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.services import inventory_facets, ledger_exports, profit_and_loss, sales_ledger
from anteroom.services.business_expenses import (
    Category,
    Expense,
    ExpenseInput,
    entries,
    round_cents,
    save,
)
from anteroom.services.inventory_analytics import load_rows, summarize
from anteroom.services.inventory_labels import MAX_LABEL_LENGTH
from anteroom.services.marketplace_delist import removed_marketplaces
from anteroom.services.mcp_schema import (
    DELETE_ANNOTATIONS,
    IDEMPOTENT_WRITE_ANNOTATIONS,
    WRITE_ANNOTATIONS,
    prop,
    tool_def,
)
from anteroom.services.vendoo_import import parse_notes

# Longest period one call reads, so a call on a large inventory answers in time.
MAX_PERIOD_DAYS = 366
DEFAULT_PERIOD_DAYS = 30
MAX_PAGE = 100
MAX_OFFSET = 10_000
MAX_CSV_ROWS = 5_000
DEFAULT_CSV_ROWS = 2_000
_CSV_STATUSES = ("active", "draft", "sold")
_CSV_COLUMNS = (
    "conversation_id", "title", "status", "labels", "sku", "brand",
    "price", "cost", "listed_date", "sold_date", "created_date",
)
CATEGORIES = get_args(Category)
_P_AND_L_MODES = get_args(profit_and_loss.AccountingMode)

_PAGE = {
    "limit": prop("integer", minimum=1, maximum=MAX_PAGE, default=25),
    "offset": prop("integer", minimum=0, maximum=MAX_OFFSET, default=0),
}
_DEFAULT_START = prop("string", f"First day, ISO YYYY-MM-DD (default {DEFAULT_PERIOD_DAYS - 1} days before end).")
_DEFAULT_END = prop("string", "Last day, ISO YYYY-MM-DD, today or earlier (default today, UTC).")

_EXPENSE_FIELDS: dict[str, Any] = {
    "date": prop("string", "Expense date, ISO YYYY-MM-DD."),
    "amount": prop(
        "number",
        "Amount in major currency units (e.g. 36.00; negative for a refund/credit). "
        "Required for all categories except mileage, where it is calculated from distance and mileage_rate_cents.",
    ),
    "category": prop("string", "Expense category.", enum=CATEGORIES),
    "currency": prop("string", "3-letter uppercase ISO currency code (default USD).", default="USD", min_length=3, max_length=3),
    "vendor": prop("string", "Store, supplier, or payee name.", max_length=256),
    "description": prop("string", "Short description of what was bought.", max_length=512),
    "notes": prop("string", "Optional private bookkeeping notes.", max_length=4096),
    "label": prop(
        "string",
        "Optional inventory label to link this expense to (only allowed when category is inventory_purchases; cannot contain commas).",
        max_length=MAX_LABEL_LENGTH,
    ),
    "distance": prop("number", "Mileage only: trip distance (> 0).", exclusive_min=0),
    "distance_unit": prop("string", "Mileage only: distance unit.", enum=["mi", "km"]),
    "mileage_rate_cents": prop("number", "Mileage only: reimbursement rate in cents per unit (e.g. 76 for 76c/mi).", exclusive_min=0),
    "origin_destination": prop("string", "Mileage only: trip route (e.g. 'Home to Salvation Army').", max_length=512),
}

TOOLS: list[dict[str, Any]] = [
    tool_def(
        "search_orders",
        "Search orders",
        "List individual sales (order lines) across eBay, Etsy, Poshmark, Mercari, Depop and sales recorded "
        "elsewhere, as Sales records shows them: marketplace, date, item (ID, title, SKU), status, sale price, "
        "fees, shipping, net, cost and profit, with totals for every match. Filter by date range (default the "
        f"last {DEFAULT_PERIOD_DAYS} days, at most {MAX_PERIOD_DAYS} days), marketplace, text (title, SKU or "
        "order ID) and order status. No buyer details. For period KPIs use get_sales_analytics; for the "
        "income statement use get_profit_and_loss.",
        {
            "start": _DEFAULT_START,
            "end": _DEFAULT_END,
            "marketplace": prop("string", "Only sales on this marketplace; 'other' is a sale recorded elsewhere.", enum=sales_ledger.SALE_MARKETPLACES),
            "query": prop("string", "Text in the item title, SKU or order ID.", max_length=200),
            "status": prop("string", "Only orders in this status.", enum=ORDER_STATUSES),
            "sort": prop("string", enum=["newest", "oldest"], default="newest"),
            **_PAGE,
        },
    ),
    tool_def(
        "get_profit_and_loss",
        "Get profit and loss",
        "Read the Profit & Loss report for a period, exactly as Anteroom's Profit & Loss screen shows it: "
        "gross sales, collected shipping, refunds, net revenue, cost of goods (accrual) or inventory "
        "purchases (cash), marketplace fees, shipping costs, operating expenses by category and net profit, "
        "one report per currency, with how many sales lack figures. Default period is this month to date; "
        f"at most {MAX_PERIOD_DAYS} days, ending today or earlier. For the individual sales use search_orders; "
        "for the individual expenses use search_expenses.",
        {
            "start": prop("string", "First day, ISO YYYY-MM-DD (default the 1st of this month)."),
            "end": _DEFAULT_END,
            "mode": prop("string", "accrual counts cost of goods sold; cash counts inventory purchases when paid.", enum=_P_AND_L_MODES, default="accrual"),
        },
    ),
    tool_def(
        "search_expenses",
        "Search business expenses",
        "List the seller's business expenses (supplies, labels, fees, subscriptions, mileage, inventory "
        "purchases) with totals per currency and category for every match. Filter by date range (default the "
        f"last {DEFAULT_PERIOD_DAYS} days, at most {MAX_PERIOD_DAYS} days), category, inventory label and text "
        "in the vendor, description, notes or label. For how expenses affect profit use get_profit_and_loss.",
        {
            "start": _DEFAULT_START,
            "end": prop("string", "Last day, ISO YYYY-MM-DD (default today, UTC)."),
            "category": prop("string", enum=CATEGORIES),
            "label": prop("string", "Only inventory purchase expenses attached to this inventory label (case-insensitive).", max_length=MAX_LABEL_LENGTH),
            "query": prop("string", "Text in the vendor, description, notes or label.", max_length=200),
            **_PAGE,
        },
    ),
    tool_def(
        "create_expense",
        "Create business expense",
        "Record a new business expense in Anteroom (inventory purchase, shipping supplies, software, mileage, "
        "etc.). Pass category='inventory_purchases' and label to link an inventory purchase to an inventory "
        "label for pooled cost of goods. Saved in Anteroom only; never contacts a marketplace.",
        _EXPENSE_FIELDS,
        required=["date", "category"],
        annotations=WRITE_ANNOTATIONS,
    ),
    tool_def(
        "update_expense",
        "Update business expense",
        "Update an existing business expense in Anteroom. Pass expense_id and expected_revision (from "
        "search_expenses or create_expense) plus any fields to change; omitted fields keep their current "
        "values. Pass clear_label=true to unlink an inventory label. Saved in Anteroom only; never contacts "
        "a marketplace.",
        {
            "expense_id": prop("string", "Expense ID from search_expenses or create_expense.", min_length=1, max_length=200),
            "expected_revision": prop("integer", "Current revision from search_expenses or create_expense.", minimum=1),
            **_EXPENSE_FIELDS,
            "clear_label": prop("boolean", "Set true to clear the linked inventory label."),
        },
        required=["expense_id", "expected_revision"],
        annotations=IDEMPOTENT_WRITE_ANNOTATIONS,
    ),
    tool_def(
        "delete_expense",
        "Delete business expense",
        "Permanently delete a business expense in Anteroom. Pass expense_id, expected_revision (from "
        "search_expenses or create_expense), and confirm=true. Saved in Anteroom only; never contacts "
        "a marketplace.",
        {
            "expense_id": prop("string", "Expense ID from search_expenses or create_expense.", min_length=1, max_length=200),
            "expected_revision": prop("integer", "Current revision from search_expenses or create_expense.", minimum=1),
            "confirm": prop("boolean", "Must be true to permanently delete the expense."),
        },
        required=["expense_id", "expected_revision", "confirm"],
        annotations=DELETE_ANNOTATIONS,
    ),
    tool_def(
        "get_inventory_summary",
        "Get inventory summary",
        "Snapshot of the inventory right now: item counts by status (active, draft, sold, failed, working), "
        "live items and asking value per marketplace, total asking value and cost basis of active stock, "
        "and how long active items have been listed (age buckets, oldest items). Takes no period. For sales "
        "over a period use get_sales_analytics; to find specific items use search_inventory.",
    ),
    tool_def(
        "export_inventory_csv",
        "Export inventory CSV",
        "Export the seller's Anteroom inventory as formula-safe CSV text with conversation_id, title, status, "
        "labels (including bin labels), sku, brand, price, cost, listed_date, sold_date, and created_date. "
        "Filter by status, label, text query, or listed_start/listed_end ISO dates, and page with limit/offset. "
        "Read-only; never contacts marketplaces or includes buyer details. For period KPIs use "
        "get_inventory_summary; for full listing fields use get_listing.",
        {
            "status": prop("string", "Only items in this inventory status.", enum=_CSV_STATUSES),
            "label": prop("string", "Only items wearing this label (case-insensitive).", max_length=100),
            "query": prop("string", "Text in the title, SKU, brand, or labels.", max_length=200),
            "listed_start": prop("string", "Only items listed on or after this ISO date (YYYY-MM-DD)."),
            "listed_end": prop("string", "Only items listed on or before this ISO date (YYYY-MM-DD)."),
            "limit": prop("integer", minimum=1, maximum=MAX_CSV_ROWS, default=DEFAULT_CSV_ROWS),
            "offset": prop("integer", minimum=0, default=0),
        },
    ),
]

_WRITE_TOOLS = frozenset({"create_expense", "update_expense", "delete_expense"})
PERMISSIONS: dict[str, tuple[str, str]] = {
    tool["name"]: ("analytics", "write" if tool["name"] in _WRITE_TOOLS else "read")
    for tool in TOOLS
}


def _date(args: dict[str, Any], key: str) -> date | None:
    value = args.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be an ISO date string (YYYY-MM-DD).")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(f"{key} must be an ISO date string (YYYY-MM-DD).") from exc


def _period(args: dict[str, Any], default_start) -> tuple[date, date]:
    end = _date(args, "end") or datetime.now(UTC).date()
    start = _date(args, "start") or default_start(end)
    if end < start:
        raise ValueError("end must be on or after start.")
    if (end - start).days + 1 > MAX_PERIOD_DAYS:
        raise ValueError(f"Choose a period of at most {MAX_PERIOD_DAYS} days; ask for longer periods one year at a time.")
    return start, end


def _last_days(end: date) -> date:
    return end - timedelta(days=DEFAULT_PERIOD_DAYS - 1)


def _int(args: dict[str, Any], key: str, default: int, maximum: int | None, minimum: int = 0) -> int:
    value = args.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer.")
    clamped = max(minimum, value)
    return min(maximum, clamped) if maximum is not None else clamped


def _choice(args: dict[str, Any], key: str, allowed, default: str | None = None) -> str | None:
    value = args.get(key)
    if value is None or value == "":
        return default
    if not isinstance(value, str) or value.strip().lower() not in allowed:
        raise ValueError(f"{key} must be one of: {', '.join(allowed)}.")
    return value.strip().lower()


def _text(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 200:
        raise ValueError(f"{key} must be text of at most 200 characters.")
    return value.strip().casefold()


def _amount(cents: int) -> str:
    return format(Decimal(cents) / 100, ".2f")


def _search_orders(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    start, end = _period(args, _last_days)
    marketplace = _choice(args, "marketplace", sales_ledger.SALE_MARKETPLACES)
    status = _choice(args, "status", ORDER_STATUSES)
    sort = _choice(args, "sort", ("newest", "oldest"), "newest") or "newest"
    query = _text(args, "query")
    limit = _int(args, "limit", 25, MAX_PAGE, minimum=1)
    offset = _int(args, "offset", 0, MAX_OFFSET)
    rows = sales_ledger.sale_records(db, start, end, marketplace, sort=sort)
    skus = {conv_id: facet["sku"] for conv_id, facet in inventory_facets.listing_facets(db).items() if facet["sku"]}
    matched = [
        row for row in rows
        if (status is None or row["order_status"] == status)
        and (not query or query in " ".join(
            str(value or "") for value in (row["title"], skus.get(row["conversation_id"]), row["order_id"])
        ).casefold())
    ]
    totals = sales_ledger.summary(matched)
    page = matched[offset:offset + limit]
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "total": len(matched),
        "offset": offset,
        "limit": limit,
        "has_more": offset + limit < len(matched),
        "summary": {key: totals[key] for key in ("lines", "unmatched", "needs_review", "missing_records", "currencies")},
        "orders": [_order(row, skus.get(row["conversation_id"])) for row in page],
    }


def _order(row: dict[str, Any], sku: str | None) -> dict[str, Any]:
    money = row["financials"] or {}
    return {
        "sale_id": row["id"],
        "marketplace": row["marketplace"],
        "order_id": row["order_id"],
        "sold_at": row["sold_at"] or row["received_at"],
        "status": row["order_status"],
        "quantity": row["quantity"],
        "recorded_by": row["source"],
        "item": {"conversation_id": row["conversation_id"], "title": row["title"], "sku": sku},
        "currency": money.get("currency"),
        "sale_price": money.get("item_revenue"),
        "shipping_charged": money.get("shipping_credit"),
        "refunds": money.get("refunds"),
        "fees": money.get("fees"),
        "shipping_cost": money.get("shipping_cost"),
        "net": row["net_revenue"],
        "cost": money.get("item_cost"),
        "profit": row["profit"],
        "figures_need_review": row["financials_stale"],
        "missing": row["missing_sale_data"],
    }


def _month_start(end: date) -> date:
    return end.replace(day=1)


def _profit_and_loss(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    start, end = _period(args, _month_start)
    mode = _choice(args, "mode", _P_AND_L_MODES, "accrual") or "accrual"
    reports = profit_and_loss.report(db, start, end, cast(profit_and_loss.AccountingMode, mode))
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "mode": mode,
        "note": "Amounts are in each report's currency; amount_cents is exact.",
        "currencies": [{
            "currency": report.currency,
            "incomplete_sales": report.incomplete_sales,
            "lines": [{"label": line.label, "amount_cents": line.amount_cents, "amount": _amount(line.amount_cents)}
                      for line in report.lines],
        } for report in reports],
    }


def _serialize_expense(row: BusinessExpense | Expense) -> dict[str, Any]:
    return {
        "id": row.id,
        "revision": row.revision,
        "date": row.incurred_date.isoformat(),
        "amount_cents": row.amount_cents,
        "amount": _amount(row.amount_cents),
        "currency": row.currency,
        "category": row.category,
        "accounting_type": row.accounting_type,
        "label": row.label,
        "vendor": row.vendor,
        "description": row.description,
        "notes": row.notes,
        "distance": format(row.distance, "f") if row.distance is not None else None,
        "distance_unit": row.distance_unit,
        "mileage_rate_cents": format(row.mileage_rate_cents, "f") if row.mileage_rate_cents is not None else None,
        "origin_destination": row.origin_destination,
    }


def _search_expenses(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    start, end = _period(args, _last_days)
    category = _choice(args, "category", CATEGORIES)
    raw_label = args.get("label")
    label: str | None = None
    if raw_label is not None and raw_label != "":
        if not isinstance(raw_label, str) or len(raw_label.strip()) > MAX_LABEL_LENGTH:
            raise ValueError(f"label must be text of at most {MAX_LABEL_LENGTH} characters.")
        label = raw_label.strip() or None
    query = _text(args, "query")
    limit = _int(args, "limit", 25, MAX_PAGE, minimum=1)
    offset = _int(args, "offset", 0, MAX_OFFSET)
    rows = [
        row for row in db.scalars(entries(start, end, cast(Category | None, category), label))
        if not query or query in f"{row.vendor} {row.description} {row.notes} {row.label or ''}".casefold()
    ]
    totals: dict[str, dict[str, Any]] = {}
    for row in rows:
        group = totals.setdefault(row.currency, {"count": 0, "amount_cents": 0, "by_category": {}})
        group["count"] += 1
        group["amount_cents"] += row.amount_cents
        by = group["by_category"].setdefault(row.category, {"count": 0, "amount_cents": 0})
        by["count"] += 1
        by["amount_cents"] += row.amount_cents
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "total": len(rows),
        "offset": offset,
        "limit": limit,
        "has_more": offset + limit < len(rows),
        "totals": [{
            "currency": currency, "count": group["count"], "amount_cents": group["amount_cents"],
            "amount": _amount(group["amount_cents"]),
            "by_category": [{"category": name, **values, "amount": _amount(values["amount_cents"])}
                            for name, values in sorted(group["by_category"].items())],
        } for currency, group in sorted(totals.items())],
        "expenses": [_serialize_expense(row) for row in rows[offset:offset + limit]],
    }


def _parse_decimal(raw: Any, key: str) -> Decimal:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError(f"{key} must be a finite number.")
    if isinstance(raw, float) and not math.isfinite(raw):
        raise ValueError(f"{key} must be a finite number.")
    text = raw.strip() if isinstance(raw, str) else str(raw)
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{key} must be a finite number.") from exc
    if not dec.is_finite():
        raise ValueError(f"{key} must be a finite number.")
    return dec


def _amount_to_cents(raw: Any) -> int:
    return round_cents(_parse_decimal(raw, "amount") * 100)


def _optional_str(args: dict[str, Any], key: str, default: str) -> str:
    if key not in args or args[key] is None:
        return default
    value = args[key]
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string.")
    return value


def _format_validation_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    msg = str(err.get("msg") or "Invalid expense data.")
    if msg.startswith("Value error, "):
        msg = msg[len("Value error, "):]
    loc = [str(part) for part in err.get("loc") or ()]
    if loc and loc[0] not in msg.lower():
        return f"{'.'.join(loc)}: {msg}"
    return msg


def _parse_expense_input(args: dict[str, Any], existing: BusinessExpense | None = None) -> ExpenseInput:
    if existing is None:
        incurred_date = _date(args, "date")
        if incurred_date is None:
            raise ValueError("date is required (ISO YYYY-MM-DD).")
        category = _choice(args, "category", CATEGORIES)
        if category is None:
            raise ValueError(f"category is required and must be one of: {', '.join(CATEGORIES)}.")
    else:
        incurred_date = _date(args, "date") if "date" in args and args["date"] is not None else existing.incurred_date
        if incurred_date is None:
            raise ValueError("date must be an ISO date string (YYYY-MM-DD).")
        category = (
            _choice(args, "category", CATEGORIES)
            if "category" in args and args["category"] is not None
            else existing.category
        )
        if category is None:
            raise ValueError(f"category must be one of: {', '.join(CATEGORIES)}.")

    raw_currency = args.get("currency")
    if raw_currency is None or raw_currency == "":
        currency = existing.currency if existing is not None else "USD"
    elif isinstance(raw_currency, str):
        currency = raw_currency.strip().upper()
    else:
        raise ValueError("currency must be a 3-letter uppercase ISO currency code (e.g. USD).")

    if "amount" in args and args["amount"] is not None:
        amount_cents = _amount_to_cents(args["amount"])
    elif existing is not None:
        amount_cents = existing.amount_cents
    elif category == "mileage":
        # ExpenseInput.validate_trip recomputes amount_cents from distance * mileage_rate_cents.
        amount_cents = 1
    else:
        raise ValueError("amount is required for non-mileage expenses (e.g. 36.00).")

    clear_label = args.get("clear_label")
    if clear_label is not None and not isinstance(clear_label, bool):
        raise ValueError("clear_label must be true or false.")
    if clear_label is True:
        if "label" in args and args["label"] not in (None, ""):
            raise ValueError("Pass either label or clear_label, not both.")
        label: str | None = None
    elif "label" in args:
        raw_label = args["label"]
        if raw_label is None or raw_label == "":
            label = None
        else:
            label = raw_label
    else:
        label = existing.label if existing is not None else None

    trip_source = existing if existing is not None and existing.category == "mileage" and category == "mileage" else None
    distance = (
        _parse_decimal(args["distance"], "distance")
        if "distance" in args and args["distance"] is not None
        else (trip_source.distance if trip_source is not None else None)
    )
    distance_unit = (
        args["distance_unit"]
        if "distance_unit" in args and args["distance_unit"] is not None
        else (trip_source.distance_unit if trip_source is not None else None)
    )
    mileage_rate_cents = (
        _parse_decimal(args["mileage_rate_cents"], "mileage_rate_cents")
        if "mileage_rate_cents" in args and args["mileage_rate_cents"] is not None
        else (trip_source.mileage_rate_cents if trip_source is not None else None)
    )
    if "origin_destination" in args and args["origin_destination"] is not None:
        raw_route = args["origin_destination"]
        if not isinstance(raw_route, str):
            raise ValueError("origin_destination must be a string.")
        origin_destination: str | None = raw_route
    else:
        origin_destination = trip_source.origin_destination if trip_source is not None else None

    payload: dict[str, Any] = {
        "incurred_date": incurred_date,
        "amount_cents": amount_cents,
        "currency": currency,
        "category": category,
        "vendor": _optional_str(args, "vendor", existing.vendor if existing is not None else ""),
        "description": _optional_str(args, "description", existing.description if existing is not None else ""),
        "notes": _optional_str(args, "notes", existing.notes if existing is not None else ""),
        "label": label,
        "distance": distance,
        "distance_unit": distance_unit,
        "mileage_rate_cents": mileage_rate_cents,
        "origin_destination": origin_destination,
    }
    try:
        return ExpenseInput.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(_format_validation_error(exc)) from exc


def _find_expense(db: Session, args: dict[str, Any]) -> BusinessExpense:
    expense_id = args.get("expense_id")
    if not isinstance(expense_id, str) or not expense_id.strip():
        raise ValueError("expense_id is required.")
    expected_revision = args.get("expected_revision")
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
        raise ValueError("expected_revision must be a positive integer.")
    expense = db.get(BusinessExpense, expense_id.strip())
    if expense is None:
        raise ValueError("Expense not found.")
    if expense.revision != expected_revision:
        raise ValueError("This expense changed elsewhere. Search expenses again to get the latest revision.")
    return expense


def _create_expense(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    body = _parse_expense_input(args)
    saved = save(db, BusinessExpense(import_source="manual"), body)
    db.commit()
    return {
        "ok": True,
        "expense": _serialize_expense(saved),
        "note": "Saved in Anteroom only; never contacts a marketplace.",
    }


def _update_expense(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    expense = _find_expense(db, args)
    body = _parse_expense_input(args, existing=expense)
    try:
        saved = save(db, expense, body)
        db.commit()
    except StaleDataError as exc:
        raise ValueError("This expense changed elsewhere. Search expenses again to get the latest revision.") from exc
    return {
        "ok": True,
        "expense": _serialize_expense(saved),
        "note": "Updated in Anteroom only; never contacts a marketplace.",
    }


def _delete_expense(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    if args.get("confirm") is not True:
        raise ValueError("Set confirm=true to permanently delete this expense.")
    expense = _find_expense(db, args)
    deleted_id = expense.id
    try:
        db.delete(expense)
        db.commit()
    except StaleDataError as exc:
        raise ValueError("This expense changed elsewhere. Search expenses again to get the latest revision.") from exc
    return {
        "ok": True,
        "deleted_id": deleted_id,
        "note": "Deleted in Anteroom only; never contacts a marketplace.",
    }


def _inventory_summary(db: Session, _args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    rows = load_rows(db)
    snapshot = summarize(rows, range_id="all", now=now)
    stock = snapshot["inventory"]
    active = {row.conversation_id: row.price for row in rows if row.status == "active" and row.stock}
    per_market: dict[str, dict[str, Any]] = {}
    for marketplace, conv_id in _live_listings(db, set(active)):
        entry = per_market.setdefault(marketplace, {"marketplace": marketplace, "live_items": 0, "asking_value": 0.0})
        entry["live_items"] += 1
        entry["asking_value"] += active[conv_id]
    return {
        "as_of": now.isoformat(),
        "items_by_status": {key: int(stock[key]) for key in ("active", "draft", "sold", "failed", "working")},
        "active": {
            "asking_value": stock["asking_value"],
            "cost_basis": stock["cost_value"],
            "items_with_cost": stock["cost_known"],
            "items_without_cost": int(stock["active"]) - stock["cost_known"],
            "listed_90_days_or_more": {"count": stock["stale_count"], "asking_value": stock["stale_value"]},
            "no_list_date": stock["undated_count"],
        },
        "marketplaces": sorted(({**entry, "asking_value": round(entry["asking_value"], 2)} for entry in per_market.values()),
                               key=lambda entry: (-entry["live_items"], entry["marketplace"])),
        "aging": [{key: row[key] for key in ("label", "count", "asking_value")} for row in snapshot["aging"]],
        "oldest": snapshot["oldest"],
    }


def _live_listings(db: Session, conv_ids: set[str]) -> list[tuple[str, str]]:
    """(marketplace, item) for each active item's live listings, as search_inventory reads them."""
    direct = MarketplaceListingRepo(db).summaries()
    live: list[tuple[str, str]] = []
    for conv_id, raw_notes in db.execute(select(Conversation.id, Conversation.notes)):
        if conv_id not in conv_ids:
            continue
        notes = parse_notes(raw_notes)
        mine = direct.get(conv_id) or {}
        sold = {m for m, rec in mine.items() if rec.get("state") == "sold"} | {
            str(m).lower() for m, when in ((notes.get("vendooDates") or {}).get("soldByMarketplace") or {}).items() if when
        }
        removed = set(removed_marketplaces(notes, {m: str(rec["listing_url"]) for m, rec in mine.items() if rec.get("listing_url")}))
        imported = {str(m).lower() for m in (notes.get("vendooMarketplaces") or []) if isinstance(m, str)}
        markets = ({m for m, rec in mine.items() if rec.get("state") in LIVE_STATES} | (imported - removed)) - sold
        live.extend((marketplace, conv_id) for marketplace in sorted(markets))
    return live


def _iso_day(value: datetime | None) -> str:
    return value.date().isoformat() if value is not None else ""


def _export_inventory_csv(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    status = _choice(args, "status", _CSV_STATUSES)
    raw_label = args.get("label")
    label_cf = ""
    if raw_label is not None and raw_label != "":
        if not isinstance(raw_label, str) or len(raw_label) > 100:
            raise ValueError("label must be text of at most 100 characters.")
        label_cf = raw_label.strip().casefold()
    query = _text(args, "query")
    listed_start = _date(args, "listed_start")
    listed_end = _date(args, "listed_end")
    if listed_start and listed_end and listed_end < listed_start:
        raise ValueError("listed_end must be on or after listed_start.")
    limit = _int(args, "limit", DEFAULT_CSV_ROWS, MAX_CSV_ROWS, minimum=1)
    offset = _int(args, "offset", 0, None)

    by_conv: dict[str, tuple[Any, datetime | None]] = {}
    for row in load_rows(db):
        existing = by_conv.get(row.conversation_id)
        if existing is None:
            by_conv[row.conversation_id] = (row, row.sold_at)
        elif row.sold_at is not None and (existing[1] is None or row.sold_at > existing[1]):
            by_conv[row.conversation_id] = (existing[0], row.sold_at)

    skus = {conv_id: str(facet["sku"]) for conv_id, facet in inventory_facets.listing_facets(db).items() if facet["sku"]}
    created_by_conv: dict[str, datetime | None] = {
        conv_id: created_at for conv_id, created_at in db.execute(select(Conversation.id, Conversation.created_at))
    }

    matched: list[tuple[date, str, list[str]]] = []
    for conv_id, (row, sold_at) in by_conv.items():
        if status and row.status != status:
            continue
        if label_cf and not any(lbl.casefold() == label_cf for lbl in row.labels):
            continue
        listed_day = row.listed_at.date() if row.listed_at is not None else None
        if listed_start and (listed_day is None or listed_day < listed_start):
            continue
        if listed_end and (listed_day is None or listed_day > listed_end):
            continue
        sku = skus.get(conv_id, "")
        created_at = created_by_conv.get(conv_id)
        if query and query not in f"{row.title} {sku} {row.brand} {' '.join(row.labels)}".casefold():
            continue
        sort_day = listed_day or (created_at.date() if created_at is not None else date.min)
        matched.append((
            sort_day,
            conv_id,
            [
                ledger_exports.text(conv_id),
                ledger_exports.text(row.title),
                ledger_exports.text(row.status),
                ledger_exports.text(", ".join(row.labels)),
                ledger_exports.text(sku),
                ledger_exports.text(row.brand),
                ledger_exports.number(row.price),
                ledger_exports.number(row.cost),
                _iso_day(row.listed_at),
                _iso_day(sold_at),
                _iso_day(created_at),
            ],
        ))

    matched.sort(key=lambda entry: (-entry[0].toordinal(), entry[1]))
    page = matched[offset:offset + limit]
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_CSV_COLUMNS)
    for _, _, csv_row in page:
        writer.writerow(csv_row)
    return {
        "total": len(matched),
        "returned": len(page),
        "offset": offset,
        "limit": limit,
        "has_more": offset + limit < len(matched),
        "columns": list(_CSV_COLUMNS),
        "csv": buf.getvalue(),
    }


HANDLERS = {
    "search_orders": _search_orders,
    "get_profit_and_loss": _profit_and_loss,
    "search_expenses": _search_expenses,
    "create_expense": _create_expense,
    "update_expense": _update_expense,
    "delete_expense": _delete_expense,
    "get_inventory_summary": _inventory_summary,
    "export_inventory_csv": _export_inventory_csv,
}
